"""통합시험 하네스: compose의 실제 PostgreSQL·Redis를 사용한다 (상세설계 §14).

- 서비스마다 실제 DB 역할(svc_*)로 접속해 GRANT·RLS까지 검증한다.
- `gateway`는 nginx처럼 /api/<서비스>/ 경로로 각 서비스 앱에 분배하는 시험용 ASGI 앱이다.
- 각 시험 전에 모든 테이블을 비우고 Redis를 초기화한다.
"""

import os
import secrets
import tempfile
from pathlib import Path

import pytest

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
SERVICES = ("identity", "consent", "photo", "distribution", "verdict", "notification")
ORIGIN = "https://testserver"


def _load_env() -> dict[str, str]:
    if not ENV_FILE.exists():
        pytest.exit("run scripts/gen-env.sh and `docker compose up -d postgres redis` first", returncode=2)
    pairs = (line.split("=", 1) for line in ENV_FILE.read_text().splitlines() if "=" in line and not line.startswith("#"))
    return {k: v for k, v in pairs}


_env = _load_env()
# 시험은 매번 모든 테이블을 비우므로 시험 전용 DB·Redis DB를 반드시 명시해야 한다 (R3-F4: 개발 데이터 삭제 방지)
_test_db = os.environ.get("PG_TEST_DB", "")
_test_redis = os.environ.get("REDIS_TEST_DB", "")
if not _test_db.startswith("photoguard_t") or _test_db == _env["POSTGRES_DB"]:
    pytest.exit("set PG_TEST_DB=photoguard_tN (a dedicated test database) — see scripts/check.sh", returncode=2)
if not _test_redis.isdigit() or _test_redis == "0":
    pytest.exit("set REDIS_TEST_DB=N (N>0, dedicated to tests)", returncode=2)
_db = f"127.0.0.1:5432/{_test_db}"
for _svc in SERVICES:
    _pw = _env[f"SVC_{_svc.upper()}_DB_PASSWORD"]
    os.environ[f"DATABASE_URL_{_svc.upper()}"] = f"postgresql+psycopg://svc_{_svc}:{_pw}@{_db}"
os.environ["DATABASE_URL"] = os.environ["DATABASE_URL_IDENTITY"]
os.environ["PG_ADMIN_URL"] = f"postgresql+psycopg://{_env['POSTGRES_USER']}:{_env['POSTGRES_PASSWORD']}@{_db}"
os.environ["PG_CLI_URL"] = f"postgresql+psycopg://svc_cli:{_env['SVC_CLI_DB_PASSWORD']}@{_db}"
os.environ["REDIS_URL"] = f"redis://:{_env['REDIS_PASSWORD']}@127.0.0.1:6379/{_test_redis}"
os.environ["STORAGE_DIR"] = tempfile.mkdtemp(prefix="pg-objects-")
os.environ["INVITE_PEPPER"] = _env["INVITE_PEPPER"]
os.environ["STORAGE_KEY"] = _env["STORAGE_KEY"]
os.environ["ALLOWED_ORIGINS"] = f'["{ORIGIN}"]'

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.core.security import hash_password, redis_client  # noqa: E402
from app.models import Base, ClassTeacher, ConsentText, SchoolClass, User  # noqa: E402

admin_engine = create_engine(os.environ["PG_ADMIN_URL"], hide_parameters=True)
PASSWORD = "correct-horse-battery"


def gateway():
    import importlib

    apps = {}
    for svc in SERVICES:
        try:
            apps[svc] = importlib.import_module(f"app.services.{svc}").app
        except ModuleNotFoundError:
            continue

    async def app(scope, receive, send):
        if scope["type"] == "http":
            parts = scope["path"].split("/")
            target = apps.get(parts[2]) if len(parts) > 2 and parts[1] == "api" else None
            if target is not None:
                await target(scope, receive, send)
                return
            await send({"type": "http.response.start", "status": 404, "headers": []})
            await send({"type": "http.response.body", "body": b""})

    return app


@pytest.fixture(autouse=True)
def clean_state():
    tables = ", ".join(f'{t.schema}."{t.name}"' for t in Base.metadata.sorted_tables)
    with admin_engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {tables} CASCADE"))  # 시험 전용: 메타데이터의 고정 테이블 목록
    redis_client().flushdb()
    yield


class Api:
    """브라우저처럼 쿠키를 유지하고, 로그인 후 CSRF 토큰을 자동으로 붙이는 시험 클라이언트."""

    def __init__(self):
        self.client = TestClient(gateway(), base_url=ORIGIN, headers={"Origin": ORIGIN})
        self.csrf = ""

    def request(self, method: str, url: str, **kwargs):
        headers = kwargs.pop("headers", {})
        if self.csrf:
            headers.setdefault("X-CSRF-Token", self.csrf)
        return self.client.request(method, url, headers=headers, **kwargs)

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def post(self, url, **kw):
        return self.request("POST", url, **kw)

    def put(self, url, **kw):
        return self.request("PUT", url, **kw)

    def delete(self, url, **kw):
        return self.request("DELETE", url, **kw)

    def login(self, login_id: str, password: str = PASSWORD):
        r = self.post("/api/identity/login", json={"login_id": login_id, "password": password})
        assert r.status_code == 200, r.text
        self.csrf = self.get("/api/identity/me").json()["csrf_token"]
        return self


@pytest.fixture
def api():
    return Api


@pytest.fixture
def world():
    """교사 2명, 학급 2개(A·B), 각 학급 아동 2명, 활성 동의문. CLI와 동일하게 관리자 계정으로 생성."""
    with Session(admin_engine) as db, db.begin():
        a, b = SchoolClass(name="무지개반"), SchoolClass(name="햇살반")
        t1 = User(role="teacher", login_id="teacher-a", display_name="김선생", password_hash=hash_password(PASSWORD))
        t2 = User(role="teacher", login_id="teacher-b", display_name="이선생", password_hash=hash_password(PASSWORD))
        db.add_all([a, b, t1, t2])
        db.flush()
        db.add_all([
            ClassTeacher(class_id=a.id, teacher_id=t1.id, can_lookup_provenance=True),
            ClassTeacher(class_id=b.id, teacher_id=t2.id),
            ConsentText(purpose="class_share", version=1, body="반 친구 가족들에게 얼굴 보여주기", active=True),
        ])
        return {"class_a": str(a.id), "class_b": str(b.id), "teacher_a": "teacher-a", "teacher_b": "teacher-b"}


def new_login_id() -> str:
    return "g-" + secrets.token_hex(4)
