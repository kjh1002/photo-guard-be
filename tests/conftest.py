"""통합시험 하네스: compose의 실제 PostgreSQL·Redis를 사용한다 (상세설계 §14).

- 서비스마다 실제 DB 역할(svc_*)로 접속해 GRANT·RLS까지 검증한다.
- `gateway`는 nginx처럼 /api/<서비스>/ 경로로 각 서비스 앱에 분배하는 시험용 ASGI 앱이다.
- 각 시험 전에 모든 테이블을 비우고 Redis를 초기화한다.
"""

import atexit
import os
import re
import secrets
import shutil
import tempfile
from pathlib import Path

import pytest
from sqlalchemy.engine import URL

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
SERVICES = ("identity", "consent", "photo", "distribution", "verdict", "notification")
ORIGIN = "https://testserver"


def _load_env() -> dict[str, str]:
    if not ENV_FILE.exists():
        pytest.exit("run scripts/gen-env.sh and `docker compose up -d postgres redis` first", returncode=2)
    pairs = (line.split("=", 1) for line in ENV_FILE.read_text().splitlines() if "=" in line and not line.startswith("#"))
    return {k: v for k, v in pairs}


_env = _load_env()
# 시험은 매번 모든 테이블을 비우므로 시험 전용 DB·Redis DB를 반드시 명시해야 한다 (R3-F4·R4-F1: 개발 데이터 삭제 방지)
# DB 이름은 정확한 형식만 허용하고, URL은 문자열 결합이 아니라 URL.create로 만든다 (쿼리 문자열 주입 차단)
TEST_DB = os.environ.get("PG_TEST_DB", "")
if not re.fullmatch(r"photoguard_t[0-9]+", TEST_DB) or TEST_DB == _env["POSTGRES_DB"]:
    pytest.exit("set PG_TEST_DB=photoguard_tN (a dedicated test database) — see scripts/check.sh", returncode=2)
try:
    TEST_REDIS_DB = int(os.environ.get("REDIS_TEST_DB", ""))
except ValueError:
    TEST_REDIS_DB = 0
if not 1 <= TEST_REDIS_DB <= 15:  # 정규화한 정수만 사용 ("00" 등으로 0번 DB를 가리키지 못함)
    pytest.exit("set REDIS_TEST_DB=N (1..15, dedicated to tests)", returncode=2)


def _pg_url(user: str, password: str) -> str:
    url = URL.create(
        drivername="postgresql+psycopg", username=user, password=password,
        host="127.0.0.1", port=5432, database=TEST_DB,
    )
    return url.render_as_string(hide_password=False)


for _svc in SERVICES:
    os.environ[f"DATABASE_URL_{_svc.upper()}"] = _pg_url(f"svc_{_svc}", _env[f"SVC_{_svc.upper()}_DB_PASSWORD"])
os.environ["DATABASE_URL"] = os.environ["DATABASE_URL_IDENTITY"]
os.environ["PG_ADMIN_URL"] = _pg_url(_env["POSTGRES_USER"], _env["POSTGRES_PASSWORD"])
os.environ["PG_CLI_URL"] = _pg_url("svc_cli", _env["SVC_CLI_DB_PASSWORD"])
os.environ["REDIS_URL"] = f"redis://:{_env['REDIS_PASSWORD']}@127.0.0.1:6379/{TEST_REDIS_DB}"
_storage_dir = tempfile.mkdtemp(prefix="pg-objects-")
atexit.register(shutil.rmtree, _storage_dir, ignore_errors=True)  # 시험 종료 시 임시 저장소 삭제
os.environ["STORAGE_DIR"] = _storage_dir
os.environ["INVITE_PEPPER"] = _env["INVITE_PEPPER"]
os.environ["SESSION_PEPPER"] = _env["SESSION_PEPPER"]
os.environ["STORAGE_KEY"] = _env["STORAGE_KEY"]
os.environ["ALLOWED_ORIGINS"] = f'["{ORIGIN}"]'

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, func, select, update  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.core.security import hash_password, redis_client  # noqa: E402
from app.models import Base, ClassTeacher, ConsentText, Photo, SchoolClass, User  # noqa: E402
from app.services import consent, distribution, identity, notification, photo, verdict  # noqa: E402

admin_engine = create_engine(os.environ["PG_ADMIN_URL"], hide_parameters=True)
# 시험 세션마다 새로 만드는 시험 계정 비밀번호 (소스에 고정값 없음)
PASSWORD = secrets.token_urlsafe(16)
APPS = {
    "identity": identity.app, "consent": consent.app, "photo": photo.app,
    "distribution": distribution.app, "verdict": verdict.app, "notification": notification.app,
}


def gateway():
    async def app(scope, receive, send):
        if scope["type"] == "http":
            parts = scope["path"].split("/")
            target = APPS.get(parts[2]) if len(parts) > 2 and parts[1] == "api" else None
            if target is not None:
                await target(scope, receive, send)
                return
            await send({"type": "http.response.start", "status": 404, "headers": []})
            await send({"type": "http.response.body", "body": b""})

    return app


@pytest.fixture(autouse=True)
def clean_state():
    with admin_engine.begin() as conn:
        # 파괴 작업 직전에 실제 접속 대상을 다시 확인한다 (R4-F1)
        if conn.execute(select(func.current_database())).scalar_one() != TEST_DB:
            pytest.exit("connected database is not the test database", returncode=2)
        conn.execute(update(Photo).values(current_version_id=None))  # photos ↔ photo_versions 순환 참조 해제
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())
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
