"""운영 CLI (외부API설계 §2·§3): 등록 출력·정지·보존기간 정리."""

from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app import cli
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
