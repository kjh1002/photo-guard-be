"""시연·개발용 "가상 알림장" (제휴사 역할). 제품 코드가 아니며 배포 이미지에 포함되지 않는다.

    PG_CLI_URL=... python scripts/demo_host.py --api http://localhost:8080 --port 9000 \\
        --callback-host host.docker.internal        # api 컨테이너에서 이 PC로 오는 주소 (Linux: docker0 IP)

하는 일: test 제휴사 자동 등록 → http://localhost:9000 에서 "사진 등록하기" → 우리 화면으로 이동 →
완료 후 콜백 수신(타임스탬프·서명·사진 해시 검증, 멱등) → 받은 사진을 메모리에 두고 앨범에 표시.
실제 제휴사 구현 예시는 docs/연동가이드.md 참고.
"""

import argparse
import hashlib
import hmac
import html
import json
import logging
import secrets
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import httpx
from email.parser import BytesParser
from email.policy import HTTP

from app.cli import create_partner as cli_create_partner

log = logging.getLogger("demo_host")


def parse_multipart(content_type: str, body: bytes) -> dict[str, bytes]:
    """{part 이름: 바이트}. 표준 라이브러리 email 파서로 multipart/form-data를 읽는다."""
    msg = BytesParser(policy=HTTP).parsebytes(f"Content-Type: {content_type}\r\n\r\n".encode() + body)
    return {part.get_param("name", header="content-disposition"): part.get_payload(decode=True) for part in msg.iter_parts()}

# 가상 아동 (동명이인 포함). 실제 아동 정보가 아니다.
CHILDREN = [
    {"id": "k-1", "name": "하늘", "consent": "granted"},
    {"id": "k-2", "name": "서준", "consent": "granted"},
    {"id": "k-3", "name": "다은", "consent": "denied"},
    {"id": "k-4", "name": "지우", "consent": "unknown"},
    {"id": "k-5", "name": "하늘", "consent": "granted"},
]
PAGE = """<!doctype html><meta charset="utf-8"><title>가상 알림장</title>
<style>body{{font-family:sans-serif;max-width:860px;margin:40px auto;padding:0 16px}}
.ph{{display:inline-block;width:260px;margin:8px;vertical-align:top}} img{{width:100%;border-radius:8px}}
button{{font-size:16px;padding:10px 18px}} .n{{background:#eef;padding:12px;border-radius:8px}}</style>
<h1>가상 알림장 · 무지개반</h1>
<p class="n">{notice}</p>
<form method="post" action="/start"><button>사진 등록하기</button></form>
<h2>앨범 (받은 사진 {count}장)</h2>{album}"""


class Host:
    def __init__(self, api: str, api_key: str, secret: str):
        self.api, self.api_key, self.secret = api, api_key, secret
        self.photos: list[dict] = []
        self.seen: set[str] = set()

    def create_session(self) -> str:
        with httpx.Client(timeout=10) as c:
            r = c.post(
                f"{self.api}/api/v1/sessions",
                headers={"Authorization": f"Bearer {self.api_key}", "Idempotency-Key": secrets.token_hex(8)},
                json={"class_name": "무지개반", "modes": ["group", "individual"], "children": CHILDREN},
            )
        r.raise_for_status()
        return r.json()["url"]

    def receive(self, headers: dict, body: bytes) -> tuple[int, dict]:
        """연동가이드의 수신 절차: 타임스탬프 창 → 서명 → 사진 해시 → 멱등."""
        ts = headers.get("PhotoGuard-Timestamp", "")
        if not ts.isdigit() or abs(time.time() - int(ts)) > 300:
            return 400, {"error": "timestamp"}
        parts = parse_multipart(headers["Content-Type"], body)
        payload_bytes, photo = parts["payload"], parts["photo"]
        expected = "v1=" + hmac.new(self.secret.encode(), f"{ts}.".encode() + payload_bytes, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, headers.get("PhotoGuard-Signature", "")):
            return 401, {"error": "signature"}
        payload = json.loads(payload_bytes)
        if hashlib.sha256(photo).hexdigest() != payload["image"]["sha256"]:
            return 400, {"error": "photo hash"}
        if payload["delivery_id"] not in self.seen:  # 같은 delivery_id 재전송은 저장하지 않고 같은 ACK
            self.seen.add(payload["delivery_id"])
            self.photos.append({"payload": payload, "photo": photo})
        return 200, {"delivery_id": payload["delivery_id"], "status": "stored"}


def make_handler(host: Host):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # 기본 로그는 쿼리까지 남기므로 경로만
            log.info("%s %s", self.command, self.path.split("?")[0])

        def _send(self, status: int, body: bytes, ctype: str = "text/html; charset=utf-8", extra: dict | None = None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path == "/":
                return self._send(200, self._page("알림장 앱이라고 생각하고 '사진 등록하기'를 눌러 주세요.").encode())
            if url.path == "/return":
                q = parse_qs(url.query)
                result = q.get("photoguard_result", ["?"])[0]
                text = {"delivered": "사진을 받았어요. 앨범에 추가됐어요.", "cancelled": "등록을 그만뒀어요.",
                        "delivery_unknown": "전달 확인이 안 됐어요. 앨범을 확인해 주세요.", "failed": "사진을 받지 못했어요."
                        }.get(result, f"결과: {result}")
                return self._send(200, self._page(text).encode())
            if url.path.startswith("/photos/"):
                try:
                    item = host.photos[int(url.path.rsplit("/", 1)[1])]
                except (ValueError, IndexError):
                    return self._send(404, b"")
                return self._send(200, item["photo"], "image/jpeg", {"Cache-Control": "no-store"})
            self._send(404, b"")

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(min(length, 12 * 1024 * 1024))
            if self.path == "/start":
                return self._send(303, b"", extra={"Location": host.create_session()})
            if self.path == "/callback":
                status, ack = host.receive(dict(self.headers), body)
                return self._send(status, json.dumps(ack).encode(), "application/json")
            self._send(404, b"")

        def _page(self, notice: str) -> str:
            album = "".join(
                f'<div class="ph"><img src="/photos/{i}"><br>'
                f'{"개별" if p["payload"]["mode"] == "individual" else "단체"} · 보여주는 아이: '
                f'{html.escape(", ".join(p["payload"]["exposed_child_ids"]) or "없음")}</div>'
                for i, p in enumerate(host.photos)
            )
            return PAGE.format(notice=html.escape(notice), count=len(host.photos), album=album)

    return Handler


def main() -> None:
    logging.basicConfig(format="%(message)s", level=logging.INFO)
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8080")
    ap.add_argument("--port", type=int, default=9000)
    ap.add_argument("--callback-host", default="host.docker.internal")
    args = ap.parse_args()

    class PartnerArgs:
        name, env = "가상 알림장(데모)", "test"
        callback = f"http://{args.callback_host}:{args.port}/callback"
        return_url = f"http://localhost:{args.port}/return"

    _, api_key, secret = cli_create_partner(PartnerArgs)  # PG_CLI_URL 필요. 발급값은 이 프로세스 메모리에만
    server = ThreadingHTTPServer(("0.0.0.0", args.port), make_handler(Host(args.api, api_key, secret)))  # nosec B104 — 컨테이너에서 접근해야 하는 로컬 데모
    log.info("가상 알림장: http://localhost:%d  (Ctrl+C 로 종료)", args.port)
    server.serve_forever()


if __name__ == "__main__":
    main()
