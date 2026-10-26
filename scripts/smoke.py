"""실제 compose 스택(nginx → api)으로 연동 시나리오를 확인한다 (외부API설계 §11).

    PG_CLI_URL=postgresql+psycopg://svc_cli:<SVC_CLI_DB_PASSWORD>@127.0.0.1:5432/photoguard \\
        python scripts/smoke.py http://localhost:8080 [--callback-host HOST]

제휴사 수신처는 이 스크립트 안의 작은 HTTP 서버(0.0.0.0:임의 포트)가 맡는다. api 컨테이너가 이 호스트에 닿을 주소가 필요하다.
  - Docker Desktop(macOS/Windows): 기본값 `host.docker.internal`
  - Linux 서버: docker 브리지 주소 (예: `--callback-host 172.17.0.1`, `ip -4 addr show docker0`)
제휴사 등록은 CLI 함수(svc_cli, emit=False → 발급값을 출력하지 않음)로 하고, 나머지는 전부 HTTP로 진행한다. PARTNER_PEPPER·SECRETS_KEY 등은 .env에서 읽는다.
"""

import argparse
import hashlib
import hmac
import io
import json
import logging
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import httpx
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # 레포 루트에서 app 패키지를 찾는다
os.environ.setdefault("DATABASE_URL", os.environ.get("PG_CLI_URL", ""))  # 설정 로딩용. 스모크는 svc_cli만 쓴다
os.environ.setdefault("REDIS_URL", "redis://unused")
os.environ.setdefault("PG_ALLOW_TEST_PARTNERS", "1")  # 스모크는 test 제휴사를 만든다 (보안점검 2026-10-21 #4). 운영 .env 에는 없음

from app import cli  # noqa: E402

log = logging.getLogger("smoke")


def check(cond, msg: str) -> None:
    """실패 시 비정상 종료 코드로 끝낸다 (assert는 -O 실행에서 제거되므로 검증에 쓰지 않는다)."""
    if not cond:
        log.error("SMOKE FAILED: %s", msg)
        sys.exit(1)


# ---------------------------------------------------------------- 가짜 제휴사 수신처 (연동가이드의 검증 규칙)


class Receiver(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        srv = self.server
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        delivery_id = self.headers.get("PhotoGuard-Delivery-Id", "")
        try:
            payload = self._verify(body)
        except ValueError as exc:
            srv.errors.append(str(exc))
            self._reply(400, {"error": "verification failed"})
            return
        digest = hashlib.sha256(body).hexdigest()
        stored = srv.deliveries.get(delivery_id)
        if stored is not None and stored != digest:  # 같은 ID·다른 내용
            self._reply(409, {"error": "conflict"})
            return
        srv.deliveries[delivery_id] = digest  # 같은 ID·같은 내용이면 기존 ACK 반환 (멱등)
        srv.payloads.append(payload)
        self._reply(200, {"delivery_id": delivery_id, "status": "stored"})

    def _verify(self, body: bytes) -> dict:
        boundary = self.headers["Content-Type"].split("boundary=", 1)[1].encode()
        parts = {}
        for chunk in body.split(b"--" + boundary)[1:-1]:
            head, _, content = chunk[2:].partition(b"\r\n\r\n")
            name = head.split(b'name="', 1)[1].split(b'"', 1)[0].decode()
            parts[name] = content[:-2]
        timestamp = self.headers.get("PhotoGuard-Timestamp", "0")
        if abs(time.time() - int(timestamp)) > 300:
            raise ValueError("timestamp window")
        expected = "v1=" + hmac.new(self.server.secret.encode(), f"{timestamp}.".encode() + parts["payload"],
                                    hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, self.headers.get("PhotoGuard-Signature", "")):
            raise ValueError("signature")
        payload = json.loads(parts["payload"])
        if hashlib.sha256(parts["photo"]).hexdigest() != payload["image"]["sha256"]:
            raise ValueError("photo hash")
        if payload["delivery_id"] != self.headers.get("PhotoGuard-Delivery-Id"):
            raise ValueError("delivery id")
        return payload

    def _reply(self, status: int, body: dict) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def start_receiver(secret: str) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("", 0), Receiver)  # 모든 인터페이스: api 컨테이너가 호스트의 이 수신처에 닿아야 한다
    server.secret, server.errors, server.deliveries, server.payloads = secret, [], {}, []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# ---------------------------------------------------------------- 시나리오


def masked_jpeg() -> bytes:
    """가림 처리된 사진처럼 보이는 JPEG (얼굴 자리에 검은 사각형)."""
    im = Image.new("RGB", (1200, 900), (180, 200, 220))
    draw = ImageDraw.Draw(im)
    for x in (200, 500, 800):
        draw.rectangle((x, 300, x + 160, 480), fill=(0, 0, 0))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=85)
    return out.getvalue()


def ok(r: httpx.Response, code: int = 200) -> httpx.Response:
    check(r.status_code == code, f"{r.request.method} {r.url.path} → {r.status_code}, expected {code}: {r.text[:200]}")
    for h in ("x-content-type-options", "cache-control", "x-frame-options"):
        check(h in r.headers, f"missing header {h}")
    return r


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("base_url", nargs="?", default="http://localhost:8080")
    parser.add_argument("--callback-host", default="host.docker.internal", help="api 컨테이너에서 이 호스트에 닿는 주소")
    args = parser.parse_args()
    logging.basicConfig(format="%(message)s", level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # 요청 URL 로그 생략
    base = args.base_url.rstrip("/")

    receiver = start_receiver("")
    callback = f"http://{args.callback_host}:{receiver.server_address[1]}/photoguard/result"
    partner_id, api_key, webhook_secret = cli.create_partner(SimpleNamespace(
        name="스모크알림장", env="test", callback=callback, return_url=f"{base}/partner/return?class=c-55"), emit=False)
    receiver.secret = webhook_secret
    other_id, other_key, _ = cli.create_partner(SimpleNamespace(
        name="다른알림장", env="test", callback=callback, return_url=f"{base}/other/return"), emit=False)
    log.info("1. 제휴사 등록 OK (%s, %s)", partner_id, other_id)

    with httpx.Client(base_url=base, timeout=60, headers={"Authorization": f"Bearer {api_key}"}) as host, \
            httpx.Client(base_url=base, timeout=60, headers={"Origin": base}) as teacher, \
            httpx.Client(base_url=base, timeout=60, headers={"Authorization": f"Bearer {other_key}"}) as other:
        body = {"class_name": "무지개반", "modes": ["group", "individual"], "state": "opaque-123",
                "children": [{"id": "k-1", "name": "하늘", "consent": "granted"},
                             {"id": "k-2", "name": "하늘", "consent": "denied"},
                             {"id": "k-3", "name": "서준", "consent": "unknown"}]}
        created = ok(host.post("/api/v1/sessions", json=body, headers={"Idempotency-Key": "smoke-1"}), 201).json()
        replay = ok(host.post("/api/v1/sessions", json=body, headers={"Idempotency-Key": "smoke-1"}), 201).json()
        check(created == replay, "idempotent replay must return the same response")
        sid, token = created["session_id"], created["session_token"]
        check(token.startswith("st_") and created["url"].endswith(f"#/s/{token}"), "session url")
        log.info("2. 세션 생성·멱등 재요청 OK")

        teacher.headers["X-Session-Token"] = token
        view = ok(teacher.get("/api/v1/session")).json()
        check(view["state"] == "opened" and [c["id"] for c in view["children"]] == ["k-1", "k-2", "k-3"], "session view")
        check(ok(host.get(f"/api/v1/sessions/{sid}")).json()["state"] == "opened", "status opened")
        log.info("3. 브라우저 세션 조회 OK")

        form = {"mode": "group", "exposed_child_ids": json.dumps(["k-1"]), "full_review_confirmed": "true",
                "no_exposed_confirmed": "false"}
        done = ok(teacher.post("/api/v1/session/complete", data=form,
                               files={"file": ("masked.jpg", masked_jpeg(), "image/jpeg")})).json()
        check(done["result"] == "delivered", f"complete result {done['result']} (callback reachable at {callback}?)")
        check("photoguard_session=" + sid in done["return_url"] and "photoguard_result=delivered" in done["return_url"]
              and "photoguard_state=opaque-123" in done["return_url"] and "class=c-55" in done["return_url"], "return url")
        check(receiver.errors == [] and len(receiver.payloads) == 1, f"receiver verification: {receiver.errors}")
        payload = receiver.payloads[0]
        check(payload["exposed_child_ids"] == ["k-1"] and payload["mode"] == "group" and payload["partner_id"] == partner_id,
              "payload contents")
        status = ok(host.get(f"/api/v1/sessions/{sid}")).json()
        check(status["state"] == "delivered" and status["exposed_count"] == 1 and status["delivery_attempts"] == 1
              and status["error_code"] is None and status["completed_at"], f"ledger fields {status}")
        log.info("4. 완료 → 콜백 수신·서명 검증 → delivered OK")

        check(httpx.post(f"{base}/api/v1/sessions", json=body, headers={"Authorization": "Bearer pk_test_x_y"}).status_code == 401,
              "wrong key must be 401")
        check(httpx.post(f"{base}/api/v1/sessions", json=body, headers={"Authorization": f"Bearer {token}"}).status_code == 401,
              "session token as bearer must be 401")
        check(httpx.get(f"{base}/api/v1/session", headers={"X-Session-Token": api_key, "Origin": base}).status_code == 401,
              "api key as session token must be 401")
        second = teacher.post("/api/v1/session/complete", data=form, files={"file": ("m.jpg", masked_jpeg(), "image/jpeg")})
        check(second.status_code in (409, 410), f"second complete {second.status_code}")
        check(other.get(f"/api/v1/sessions/{sid}").status_code == 404, "status from another partner must be 404")
        check(teacher.post("/api/v1/session/cancel").status_code == 409, "cancel on finished session must be 409")
        check(teacher.get("/api/v1/session").status_code == 410, "finished session view must be 410")
        check(httpx.post(f"{base}/api/v1/session/cancel", headers={"X-Session-Token": token, "Origin": "https://evil.example"})
              .status_code == 403, "foreign Origin must be 403")
        log.info("5. 거부 경로(401·403·404·409·410) OK")
    log.info("SMOKE PASSED")


if __name__ == "__main__":
    main()
