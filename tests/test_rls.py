"""행 수준 보안·DB 역할 시험 (상세설계 §8). 서비스 역할로 직접 접속해 앱 코드를 거치지 않고 확인한다."""

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.models import Child, GuardianLink, Invite, User
from tests.conftest import SERVICES, admin_engine


def _svc(name):
    return create_engine(os.environ[f"DATABASE_URL_{name.upper()}"], hide_parameters=True)


def _ctx(conn, user_id="", class_ids=""):
    conn.execute(text("SELECT set_config('app.user_id', :u, true), set_config('app.class_ids', :c, true)"),
                 {"u": user_id, "c": class_ids})


@pytest.fixture
def two_classes(world):
    with Session(admin_engine) as db, db.begin():
        ca = Child(class_id=uuid.UUID(world["class_a"]), alias="A1")
        cb = Child(class_id=uuid.UUID(world["class_b"]), alias="B1")
        db.add_all([ca, cb])
        db.flush()
        return {**world, "child_a": ca.id, "child_b": cb.id}


def test_runtime_roles_cannot_bypass_rls():
    with admin_engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname LIKE 'svc\\_%'")).all()
    services = {r.rolname: r for r in rows if r.rolname != "svc_cli"}
    assert set(services) == {f"svc_{s}" for s in SERVICES}
    assert not any(r.rolsuper or r.rolbypassrls for r in services.values())
    cli = next(r for r in rows if r.rolname == "svc_cli")  # 운영 CLI: RLS만 우회, 슈퍼유저 아님 (R3-F2)
    assert not cli.rolsuper


def test_cli_role_cannot_tamper_audit_or_read_password_hashes():
    cli = create_engine(os.environ["PG_CLI_URL"], hide_parameters=True)
    for sql in ("DELETE FROM audit.access_logs", "UPDATE audit.access_logs SET reason = 'x'",
                "SELECT password_hash FROM identity.users", "CREATE TABLE identity.x (id int)"):
        with pytest.raises(DBAPIError):
            with cli.begin() as conn:
                conn.execute(text(sql))


def test_no_context_sees_nothing(two_classes):
    with _svc("distribution").begin() as conn:
        _ctx(conn)
        assert conn.execute(text("SELECT count(*) FROM identity.children")).scalar() == 0


def test_class_context_limits_reads_and_writes(two_classes):
    with _svc("identity").begin() as conn:
        _ctx(conn, class_ids=two_classes["class_a"])
        aliases = conn.execute(text("SELECT alias FROM identity.children")).scalars().all()
        assert aliases == ["A1"]
    with pytest.raises(DBAPIError):  # A반 컨텍스트로 B반 행 생성 → WITH CHECK 위반
        with _svc("identity").begin() as conn:
            _ctx(conn, class_ids=two_classes["class_a"])
            conn.execute(text("INSERT INTO identity.children (id, class_id, alias, created_at) "
                              "VALUES (gen_random_uuid(), :c, 'x', now())"), {"c": two_classes["class_b"]})


def test_invite_policy_binds_link_to_invited_child(two_classes):
    """초대 정책은 초대받은 아동·학급에 대한 본인 pending 관계만 허용한다 (다른 아동 연결 시도 차단)."""
    with Session(admin_engine) as db, db.begin():
        teacher = db.execute(text("SELECT id FROM identity.users WHERE login_id='teacher-a'")).scalar()
        g = User(role="guardian", login_id="rls-g", display_name="g", password_hash="x")
        inv = Invite(class_id=uuid.UUID(two_classes["class_a"]), child_id=two_classes["child_a"], code_hash=b"h" * 32,
                     max_uses=1, expires_at=datetime.now(UTC) + timedelta(hours=1), created_by=teacher)
        db.add_all([g, inv])
        db.flush()
        gid, inv_id = g.id, inv.id

    def insert(child_id, status="pending", guardian=None):
        with Session(_svc("identity")) as db, db.begin():
            _ctx(db, user_id=str(gid))
            db.add(GuardianLink(class_id=uuid.UUID(two_classes["class_a"]), child_id=child_id,
                                guardian_id=guardian or gid, invite_id=inv_id, status=status))

    with pytest.raises(DBAPIError):
        insert(two_classes["child_a"], status="verified")   # 스스로 verified 생성 불가
    with pytest.raises(DBAPIError):
        insert(two_classes["child_a"], guardian=teacher)     # 타인 명의 관계 생성 불가
    insert(two_classes["child_a"])                            # 정상: 본인·초대 아동·pending


def test_access_logs_are_insert_only():
    with pytest.raises(DBAPIError):
        with _svc("verdict").begin() as conn:
            conn.execute(text("SELECT * FROM audit.access_logs"))
    with pytest.raises(DBAPIError):
        with _svc("identity").begin() as conn:
            conn.execute(text("DELETE FROM audit.access_logs"))


def test_service_roles_lack_unneeded_privileges():
    with pytest.raises(DBAPIError):
        with _svc("notification").begin() as conn:
            conn.execute(text("SELECT password_hash FROM identity.users"))
    with pytest.raises(DBAPIError):
        with _svc("distribution").begin() as conn:
            conn.execute(text("UPDATE photo.photos SET status = 'active'"))
