"""통합시험 하네스: compose의 실제 PostgreSQL·Redis를 사용한다 (외부API설계 §11).

- API는 실제 역할 svc_api로 접속해 GRANT까지 검증한다. 제휴사는 CLI 함수(svc_cli)로 만든다.
- `callback_server`: 표준 라이브러리 스레드 HTTP 서버가 제휴사 콜백 수신처 역할을 한다 (앱이 프로세스 안에서 실행되므로 127.0.0.1 접근 가능).
- 각 시험 전에 모든 테이블을 비우고 Redis를 초기화한다.
"""

import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from sqlalchemy.engine import URL

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
ORIGIN = "https://testserver"
RETURN_URL = "https://partner.example/photoguard/return?class=c-55&photoguard_result=stale"
CHILDREN = [
    {"id": "k-1", "name": "하늘", "consent": "granted"},
    {"id": "k-2", "name": "하늘", "consent": "denied"},
    {"id": "k-3", "name": "서준", "consent": "unknown"},
]


def _load_env() -> dict[str, str]:
    if not ENV_FILE.exists():
        pytest.exit("run scripts/gen-env.sh and `docker compose up -d postgres redis` first", returncode=2)
    pairs = (line.split("=", 1) for line in ENV_FILE.read_text().splitlines() if "=" in line and not line.startswith("#"))
    return {k: v for k, v in pairs}


_env = _load_env()
# 시험은 매번 모든 테이블을 비우므로 시험 전용 DB·Redis DB를 반드시 명시해야 한다 (개발 데이터 삭제 방지)
os.environ["PG_ALLOW_TEST_PARTNERS"] = "1"  # 시험은 test 제휴사(사설 콜백)를 쓴다 (보안점검 2026-10-21 #4)
TEST_DB = os.environ.get("PG_TEST_DB", "")
if not re.fullmatch(r"photoguard_t[0-9]+", TEST_DB) or TEST_DB == _env["POSTGRES_DB"]:
    pytest.exit("set PG_TEST_DB=photoguard_tN (a dedicated test database) — see scripts/check.sh", returncode=2)
try:
    TEST_REDIS_DB = int(os.environ.get("REDIS_TEST_DB", ""))
except ValueError:
    TEST_REDIS_DB = 0
if not 1 <= TEST_REDIS_DB <= 15:
    pytest.exit("set REDIS_TEST_DB=N (1..15, dedicated to tests)", returncode=2)


def _pg_url(user: str, password: str) -> str:
    url = URL.create(drivername="postgresql+psycopg", username=user, password=password, host="127.0.0.1", port=5432,
                     database=TEST_DB)
    return url.render_as_string(hide_password=False)


os.environ["DATABASE_URL"] = _pg_url("svc_api", _env["SVC_API_DB_PASSWORD"])
os.environ["PG_ADMIN_URL"] = _pg_url(_env["POSTGRES_USER"], _env["POSTGRES_PASSWORD"])
os.environ["PG_CLI_URL"] = _pg_url("svc_cli", _env["SVC_CLI_DB_PASSWORD"])
os.environ["REDIS_URL"] = f"redis://:{_env['REDIS_PASSWORD']}@127.0.0.1:6379/{TEST_REDIS_DB}"
for _key in ("PARTNER_PEPPER", "SESSION_PEPPER", "SECRETS_KEY"):
    os.environ[_key] = _env[_key]
os.environ["ALLOWED_ORIGINS"] = f'["{ORIGIN}"]'

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, func, select, text  # noqa: E402

from app import cli  # noqa: E402
from app.core.security import redis_client  # noqa: E402
from app.models import Base  # noqa: E402
from app.services import api  # noqa: E402

admin_engine = create_engine(os.environ["PG_ADMIN_URL"], hide_parameters=True)


@pytest.fixture(autouse=True)
def clean_state():
    with admin_engine.begin() as conn:
        # 파괴 작업 직전에 실제 접속 대상을 다시 확인한다
        if conn.execute(select(func.current_database())).scalar_one() != TEST_DB:
            pytest.exit("connected database is not the test database", returncode=2)
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())
    redis_client().flushdb()
    yield


# ---------------------------------------------------------------- HTTP 클라이언트·요청 도우미


def client(**headers) -> TestClient:
    return TestClient(api.app, base_url=ORIGIN, headers={"Origin": ORIGIN, **headers})


def bearer(key: str) -> TestClient:
    return client(Authorization=f"Bearer {key}")


def browser(token: str) -> TestClient:
    return client(**{"X-Session-Token": token})


def session_body(**over) -> dict:
    return {"class_name": "무지개반", "modes": ["group", "individual"], "state": "opaque-1", "children": CHILDREN, **over}


def create_session(key: str, body: dict | None = None, **headers):
    return bearer(key).post("/api/v1/sessions", json=body or session_body(), headers=headers)


def open_session(key: str, body: dict | None = None) -> dict:
    """세션 생성 + 브라우저 조회(opened). 생성 응답을 돌려준다."""
    created = create_session(key, body)
    assert created.status_code == 201, created.text
    opened = browser(created.json()["session_token"]).get("/api/v1/session")
    assert opened.status_code == 200, opened.text
    return created.json()


def jpeg(size=(640, 480)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (120, 160, 200)).save(out, "JPEG")
    return out.getvalue()


def complete(token: str, exposed: list[str], mode: str = "group", data: bytes | None = None, mime: str = "image/jpeg",
             full_review: bool = True, no_exposed: bool | None = None):
    form = {
        "mode": mode, "exposed_child_ids": json.dumps(exposed),
        "full_review_confirmed": "true" if full_review else "false",
        "no_exposed_confirmed": "true" if (not exposed if no_exposed is None else no_exposed) else "false",
    }
    return browser(token).post("/api/v1/session/complete", data=form, files={"file": ("x.jpg", data or jpeg(), mime)})


def session_row(session_id: str):
    with admin_engine.begin() as conn:
        return conn.execute(text("SELECT * FROM sessions WHERE id = :id"), {"id": session_id}).mappings().one()


def force(session_id: str, **values) -> None:
    """시험용 상태 강제 (관리자 접속). 만료는 expires_at를 과거로 돌린다."""
    sets = ", ".join(f"{k} = :{k}" for k in values)
    with admin_engine.begin() as conn:
        conn.execute(text(f"UPDATE sessions SET {sets} WHERE id = :id"), {"id": session_id, **values})  # noqa: S608 시험 전용


# ---------------------------------------------------------------- 제휴사·콜백 서버


class _Handler(BaseHTTPRequestHandler):
    """제휴사 수신처 흉내. server.mode로 응답을 고른다: ack·reject·error·mismatch·redirect·drop·sleep·timeout·big·drip·bigheaders·manyheaders."""

    def log_message(self, *args):  # 시험 출력에 요청 라인을 남기지 않는다
        pass

    def do_POST(self):
        srv = self.server
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        srv.received.append({"path": self.path, "headers": dict(self.headers), "body": body})
        mode = srv.mode
        if mode == "sleep":
            time.sleep(srv.delay)
            mode = "ack"
        if mode == "drop":
            self.close_connection = True  # 응답 없이 끊는다 (연결 오류 → 재시도)
            return
        if mode == "timeout":
            time.sleep(srv.delay)
            return
        if mode == "redirect":
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.end_headers()
            return
        if mode == "drip":  # 헤더는 정상, 본문을 0.5초마다 1바이트씩 끝없이 흘린다 (소켓 timeout보다 짧은 간격)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "100000")
            self.end_headers()
            try:
                while True:
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.5)
            except OSError:  # 클라이언트가 기한에 끊었다
                return
        if mode in ("bigheaders", "manyheaders"):  # 정상 ACK 본문이지만 헤더가 상한(8KiB·50개)을 넘는다
            self.send_response(200)
            if mode == "bigheaders":
                for i in range(2):
                    self.send_header(f"X-Pad-{i}", "x" * 8000)
            else:
                for i in range(60):
                    self.send_header(f"X-H-{i}", "1")
            mode = "ack"
            self.send_header("Content-Type", "application/json")
            raw = json.dumps({"delivery_id": self.headers.get("PhotoGuard-Delivery-Id"), "status": "stored"}).encode()
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        status, payload = {
            "ack": (200, {"delivery_id": self.headers.get("PhotoGuard-Delivery-Id"), "status": "stored"}),
            "reject": (400, {"error": "bad"}),
            "error": (500, {"error": "boom"}),
            "mismatch": (200, {"delivery_id": self.headers.get("PhotoGuard-Delivery-Id"), "status": "queued"}),
            "big": (200, {"pad": "x" * 5000}),
        }[mode]
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST


def start_callback_server(tls_context=None) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    if tls_context is not None:
        server.socket = tls_context.wrap_socket(server.socket, server_side=True)
    server.mode, server.received, server.delay = "ack", [], 0.0
    scheme = "https" if tls_context is not None else "http"
    server.url = f"{scheme}://127.0.0.1:{server.server_address[1]}/photoguard/result"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def callback_server():
    server = start_callback_server()
    yield server
    server.shutdown()
    server.server_close()


def new_partner(env: str = "test", callback: str | None = None, return_url: str = RETURN_URL, name: str = "키즈노트") -> dict:
    """CLI 함수로 제휴사 등록. 발급값을 돌려준다 (시험에서만 캡처)."""
    args = SimpleNamespace(name=name, env=env, callback=callback, return_url=return_url)
    partner_id, key, secret = cli.create_partner(args)
    return {"id": partner_id, "key": key, "secret": secret, "callback": callback}


@pytest.fixture
def partner(callback_server) -> dict:
    return new_partner(callback=callback_server.url)


# ---------------------------------------------------------------- 수신 측 검증 (연동가이드 예제와 같은 규칙)


def parse_multipart(content_type: str, body: bytes) -> dict[str, tuple[dict, bytes]]:
    boundary = content_type.split("boundary=", 1)[1].encode()
    parts = {}
    for chunk in body.split(b"--" + boundary)[1:-1]:
        head, _, content = chunk[2:].partition(b"\r\n\r\n")  # 앞 CRLF 제거
        headers = dict(line.split(": ", 1) for line in head.decode().split("\r\n"))
        name = headers["Content-Disposition"].split('name="', 1)[1].split('"', 1)[0]
        parts[name] = (headers, content[:-2])  # 뒤 CRLF 제거
    return parts


def verify_delivery(received: dict, secret: str) -> dict:
    """타임스탬프 창 → 서명 → 사진 해시 → delivery_id. 통과하면 payload를 돌려준다."""
    headers = received["headers"]
    parts = parse_multipart(headers["Content-Type"], received["body"])
    payload_bytes, photo = parts["payload"][1], parts["photo"][1]
    timestamp = headers["PhotoGuard-Timestamp"]
    assert abs(time.time() - int(timestamp)) <= 300
    expected = "v1=" + hmac.new(secret.encode(), f"{timestamp}.".encode() + payload_bytes, hashlib.sha256).hexdigest()
    assert hmac.compare_digest(expected, headers["PhotoGuard-Signature"])
    payload = json.loads(payload_bytes)
    assert hashlib.sha256(photo).hexdigest() == payload["image"]["sha256"] and len(photo) == payload["image"]["bytes"]
    assert payload["delivery_id"] == headers["PhotoGuard-Delivery-Id"] == payload["session_id"]
    return payload


class LogCapture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(self.format(record))


@pytest.fixture
def logs():
    """앱 로거는 propagate=False라 caplog가 받지 못한다. 직접 핸들러를 붙인다."""
    handler = LogCapture()
    for name in ("photoguard", "photoguard.cli"):
        logging.getLogger(name).addHandler(handler)
    yield handler.lines
    for name in ("photoguard", "photoguard.cli"):
        logging.getLogger(name).removeHandler(handler)


def new_token() -> str:
    return "st_" + secrets.token_urlsafe(32)
