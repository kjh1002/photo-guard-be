"""운영 CLI (외부API설계 §2·§3): 등록 출력·정지·보존기간 정리."""

import os
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from pydantic import ValidationError

from app import cli
from app.core import config
from app.core.security import open_secret
from tests.conftest import admin_engine, create_session, new_partner, session_row


def test_create_partner_stores_hashes_only(partner, logs):
    with admin_engine.begin() as conn:
        row = conn.execute(text("SELECT * FROM partners")).mappings().one()
    assert row["id"] == partner["id"] and row["env"] == "test" and row["status"] == "active"
    assert partner["key"] not in str(row) and partner["secret"] not in str(row)
    assert open_secret(row["webhook_secret_enc"]) == partner["secret"]
    assert partner["key"].startswith(f"pk_test_{partner['id']}_") and partner["secret"].startswith("whsec_")


def test_create_partner_validates_name(callback_server):
    with pytest.raises(SystemExit):
        new_partner(callback=callback_server.url, name="")
    with pytest.raises(SystemExit):
        new_partner(callback=callback_server.url, name="a\x00b")


def test_unknown_partner_id_exits():
    with pytest.raises(SystemExit):
        cli.suspend_partner(SimpleNamespace(partner_id="cp_00000000"))
    with pytest.raises(SystemExit):
        cli.main(["suspend-partner", "not-an-id"])


def test_purge_sessions_removes_only_retention_expired_rows(partner):
    old = create_session(partner["key"]).json()["session_id"]
    recent = create_session(partner["key"]).json()["session_id"]
    with admin_engine.begin() as conn:
        conn.execute(text("UPDATE sessions SET state = 'delivered', expires_at = now() - interval '91 days' WHERE id = :id"), {"id": old})
    assert cli.purge_sessions(None) == 1
    assert session_row(recent)["state"] == "created"
    with admin_engine.begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM sessions")).scalar_one() == 1


def test_drop_legacy_schemas_touches_only_listed_schemas(logs):
    """R8 F10: 지정 스키마는 CASCADE로 지우고, 역할은 지정 스키마 밖 객체를 건드리지 않는다 — 밖에 권한·소유가 남은 역할은
    건너뛰고(NOTICE), 지정 스키마 안만 소유했던 역할은 삭제된다."""
    setup = """
        DROP ROLE IF EXISTS svc_photo, svc_consent;
        CREATE ROLE svc_photo; CREATE ROLE svc_consent;
        CREATE SCHEMA photo; CREATE TABLE photo.t (id int); ALTER TABLE photo.t OWNER TO svc_photo;
        CREATE SCHEMA consent; CREATE TABLE consent.t (id int); ALTER TABLE consent.t OWNER TO svc_consent;
        CREATE TABLE public.keep (id int); GRANT SELECT ON public.keep TO svc_photo; GRANT USAGE ON SCHEMA public TO svc_photo;
        CREATE SCHEMA other_app; CREATE TABLE other_app.t (id int); ALTER TABLE other_app.t OWNER TO svc_photo;
    """
    with admin_engine.begin() as conn:
        conn.execute(text(setup))
    try:
        cli.drop_legacy_schemas(SimpleNamespace(yes=True))
        with admin_engine.begin() as conn:
            schemas = conn.execute(text("SELECT nspname FROM pg_namespace WHERE nspname IN ('photo', 'consent', 'other_app')")).scalars().all()
            roles = conn.execute(text("SELECT rolname FROM pg_roles WHERE rolname IN ('svc_photo', 'svc_consent')")).scalars().all()
            owner = conn.execute(text("SELECT tableowner FROM pg_tables WHERE schemaname = 'other_app' AND tablename = 't'")).scalar_one()
            keep = conn.execute(text("SELECT count(*) FROM public.keep")).scalar_one()
        assert schemas == ["other_app"] and roles == ["svc_photo"] and owner == "svc_photo" and keep == 0  # 밖은 그대로
        assert any("dropping schemas=['consent', 'photo'] roles=['svc_consent', 'svc_photo']" in line for line in logs)
    finally:
        with admin_engine.begin() as conn:
            conn.execute(text("DROP SCHEMA IF EXISTS other_app CASCADE; DROP TABLE IF EXISTS public.keep; "
                              "DROP OWNED BY svc_photo; DROP ROLE IF EXISTS svc_photo, svc_consent"))


def test_settings_errors_never_echo_input_values(monkeypatch):
    """R7 F8: 잘못된 SECRETS_KEY·누락 필드의 검증 오류에 입력값(비밀·환경 사전)이 실리지 않고, 기동은 필드 이름만 남기고 끝난다."""
    monkeypatch.delenv("DATABASE_URL")
    leaked = ("not-base64-SECRETVALUE", os.environ["REDIS_URL"], os.environ["PARTNER_PEPPER"])
    with pytest.raises(ValidationError) as info:
        config.Settings(_env_file=None, secrets_key="not-base64-SECRETVALUE")
    assert not any(v in str(info.value) for v in leaked)
    with pytest.raises(SystemExit) as info:
        config.load_settings(_env_file=None, secrets_key="not-base64-SECRETVALUE")
    message = str(info.value)
    assert message == "invalid settings: database_url, secrets_key" and info.value.__suppress_context__
    assert not any(v in message for v in leaked)
    monkeypatch.setenv("ALLOWED_ORIGINS", "[not-json SECRETVALUE")  # 파싱 실패(SettingsError)도 필드 이름만
    with pytest.raises(SystemExit) as info:
        config.load_settings(_env_file=None)
    assert str(info.value) == "invalid settings: allowed_origins"


def test_test_partners_require_opt_in(callback_server, monkeypatch):
    """보안점검 2026-10-21 #4: PG_ALLOW_TEST_PARTNERS 가 없으면 test 제휴사 등록·주소 교체를 거부한다 (운영 DB의 SSRF 경로 차단)."""
    monkeypatch.delenv("PG_ALLOW_TEST_PARTNERS")
    with pytest.raises(SystemExit):
        new_partner(callback=callback_server.url)
    monkeypatch.setenv("PG_ALLOW_TEST_PARTNERS", "1")
    partner = new_partner(callback=callback_server.url)
    monkeypatch.delenv("PG_ALLOW_TEST_PARTNERS")
    with pytest.raises(SystemExit):
        cli.set_partner_urls(SimpleNamespace(partner_id=partner["id"], env="test", callback=callback_server.url, return_url="http://partner.test/back"))
