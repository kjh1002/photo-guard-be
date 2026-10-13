"""시연·개발용 "가상 알림장" (제휴사 역할). 제품 코드가 아니며 배포 이미지에 포함되지 않는다.

    PG_CLI_URL=... python scripts/demo_host.py --api http://localhost:8080 --port 9000 --callback-port 9001 \\
        --callback-host host.docker.internal        # api 컨테이너에서 이 PC로 오는 주소 (Linux: docker0 IP)

하는 일: test 제휴사 자동 등록 → http://localhost:9000 에서 "사진 등록하기" → 우리 화면으로 이동 →
완료 후 콜백 수신(타임스탬프·서명·사진 해시 검증, 멱등) → 받은 사진을 메모리에 두고 앨범에 표시.
리스너 2개: 화면·앨범(/, /start, /return, /photos/*)은 127.0.0.1에만, 콜백(/callback)은 컨테이너가 닿는 인터페이스에 연다 (R7 F13).
발급값(API 키·서명 비밀)은 출력하지 않고 이 프로세스 메모리에만 둔다. 실제 제휴사 구현 예시는 docs/examples/receiver_example.py.
"""

import argparse
import hashlib
import hmac
import html
import json
import logging
import secrets
import threading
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
    def __init__(self, api: str, partner_id: str, api_key: str, secret: str):
        self.api, self.partner_id, self.api_key, self.secret = api, partner_id, api_key, secret
        self.photos: list[dict] = []
        self.seen: dict[str, str] = {}  # delivery_id → 내용 해시
        self.lock = threading.Lock()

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
        """연동가이드의 수신 절차: 타임스탬프 창 → 서명 → partner_id·delivery_id → 사진 해시 → 멱등(내용 해시 비교)."""
        ts = headers.get("PhotoGuard-Timestamp", "")
        if not ts.isdigit() or abs(time.time() - int(ts)) > 300:
            return 400, {"error": "timestamp"}
        parts = parse_multipart(headers["Content-Type"], body)
        payload_bytes, photo = parts["payload"], parts["photo"]
        expected = "v1=" + hmac.new(self.secret.encode(), f"{ts}.".encode() + payload_bytes, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, headers.get("PhotoGuard-Signature", "")):
            return 401, {"error": "signature"}
        payload = json.loads(payload_bytes)
        delivery_id = payload["delivery_id"]
        if payload["partner_id"] != self.partner_id or not (headers.get("PhotoGuard-Delivery-Id") == delivery_id == payload["session_id"]):
            return 400, {"error": "id mismatch"}
        if hashlib.sha256(photo).hexdigest() != payload["image"]["sha256"] or len(photo) != payload["image"]["bytes"]:
            return 400, {"error": "photo hash"}
        digest = hashlib.sha256(payload_bytes + photo).hexdigest()
        with self.lock:
            if self.seen.get(delivery_id, digest) != digest:  # 같은 ID·다른 내용 → 409
                return 409, {"error": "conflict"}
            if delivery_id not in self.seen:  # 같은 ID·같은 내용 재전송은 저장하지 않고 같은 ACK
                self.seen[delivery_id] = digest
                self.photos.append({"payload": payload, "photo": photo})
        return 200, {"delivery_id": delivery_id, "status": "stored"}


class _Handler(BaseHTTPRequestHandler):
    host: Host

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

    def _body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(min(length, 12 * 1024 * 1024))


class UiHandler(_Handler):
    """교사용 화면·앨범. 127.0.0.1에만 열린다 (LAN에서 사진 조회·세션 생성 불가)."""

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
                item = self.host.photos[int(url.path.rsplit("/", 1)[1])]
            except (ValueError, IndexError):
                return self._send(404, b"")
            return self._send(200, item["photo"], "image/jpeg", {"Cache-Control": "no-store"})
        self._send(404, b"")

    def do_POST(self):
        self._body()
        if self.path == "/start":
            return self._send(303, b"", extra={"Location": self.host.create_session()})
        self._send(404, b"")

    def _page(self, notice: str) -> str:
        album = "".join(
            f'<div class="ph"><img src="/photos/{i}"><br>'
            f'{"개별" if p["payload"]["mode"] == "individual" else "단체"} · 보여주는 아이: '
            f'{html.escape(", ".join(p["payload"]["exposed_child_ids"]) or "없음")}</div>'
            for i, p in enumerate(self.host.photos)
        )
        return PAGE.format(notice=html.escape(notice), count=len(self.host.photos), album=album)


class CallbackHandler(_Handler):
    """콜백 수신만. api 컨테이너가 닿아야 하므로 별도 인터페이스에 연다."""

    def do_POST(self):
        body = self._body()
        if self.path != "/callback":
            return self._send(404, b"")
        status, ack = self.host.receive(dict(self.headers), body)
        self._send(status, json.dumps(ack).encode(), "application/json")


def main() -> None:
    logging.basicConfig(format="%(message)s", level=logging.INFO)
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8080")
    ap.add_argument("--port", type=int, default=9000, help="화면·앨범 포트 (127.0.0.1만)")
    ap.add_argument("--callback-port", type=int, default=9001)
    ap.add_argument("--callback-host", default="host.docker.internal", help="api 컨테이너가 이 PC에 닿는 주소")
    ap.add_argument("--callback-bind", default="", help="콜백 리스너를 열 인터페이스. 비우면 모든 인터페이스 (컨테이너에서 접근해야 하는 로컬 데모)")
    args = ap.parse_args()

    class PartnerArgs:
        name, env = "가상 알림장(데모)", "test"
        callback = f"http://{args.callback_host}:{args.callback_port}/callback"
        return_url = f"http://localhost:{args.port}/return"

    partner_id, api_key, secret = cli_create_partner(PartnerArgs, emit=False)  # PG_CLI_URL 필요. 발급값은 출력하지 않는다
    host = Host(args.api, partner_id, api_key, secret)
    UiHandler.host = CallbackHandler.host = host
    ui = ThreadingHTTPServer(("127.0.0.1", args.port), UiHandler)
    callback = ThreadingHTTPServer((args.callback_bind, args.callback_port), CallbackHandler)
    threading.Thread(target=callback.serve_forever, daemon=True).start()
    log.info("가상 알림장: http://localhost:%d  콜백: %s  (Ctrl+C 로 종료)", args.port, PartnerArgs.callback)
    ui.serve_forever()


if __name__ == "__main__":
    main()
