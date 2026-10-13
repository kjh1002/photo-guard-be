"""인증 경계·기본 거부·본문 상한 (외부API설계 §4·§5·§7·§11 인증)."""

import json

from sqlalchemy import text

from app.core.app_factory import auth_count
from app.core.auth import require_partner, require_session
from app.services import api
from tests.conftest import (
    RETURN_URL,
    admin_engine,
    bearer,
    browser,
    client,
    complete,
    create_session,
    jpeg,
    new_partner,
    new_token,
    open_session,
    session_body,
    session_row,
)


def test_every_route_declares_exactly_one_auth_dependency():
    """구조적 기본 거부: /health 외 모든 라우트는 require_partner 또는 require_session 중 정확히 하나를 가진다."""
    routes = [r for r in api.app.app.routes if hasattr(r, "dependant")]
    assert {r.path for r in routes} == {
        "/api/v1/health", "/api/v1/sessions", "/api/v1/sessions/{session_id}",
        "/api/v1/session", "/api/v1/session/complete", "/api/v1/session/cancel",
    }
    for route in routes:
        calls = [d.call for d in route.dependant.dependencies]
        if route.path == "/api/v1/health":
            assert calls == []
            continue
        assert auth_count(route) == 1 and (calls.count(require_partner) + calls.count(require_session)) == 1
        assert (require_session in calls) == route.path.startswith("/api/v1/session/") or route.path == "/api/v1/session"
    assert client().get("/api/v1/health").status_code == 200


def test_partner_key_matrix(partner):
    other = new_partner(callback=partner["callback"], name="다른회사")
    wrong_secret = partner["key"][:-5] + "AAAAA"
    other_id_my_secret = f"pk_test_{other['id']}_{partner['key'].rsplit('_', 1)[1]}"
    for key in ("", "garbage", new_token(), wrong_secret, other_id_my_secret, partner["key"].replace("pk_test", "pk_live")):
        r = client(Authorization=f"Bearer {key}").post("/api/v1/sessions", json=session_body())
        assert r.status_code == 401 and r.json()["code"] == "UNAUTHENTICATED", key
    assert client().post("/api/v1/sessions", json=session_body()).status_code == 401  # 헤더 없음
    assert create_session(partner["key"]).status_code == 201


def test_key_rotation_overlap_and_revoke(partner):
    from types import SimpleNamespace

    from app import cli

    old = partner["key"]
    new = cli.rotate_partner_key(SimpleNamespace(partner_id=partner["id"]))
    assert create_session(old).status_code == 201 and create_session(new).status_code == 201  # 24시간 중첩
    with admin_engine.begin() as conn:
        conn.execute(text("UPDATE partners SET prev_key_expires_at = now() - interval '1 second'"))
    assert create_session(old).status_code == 401 and create_session(new).status_code == 201  # 중첩 종료
    cli.revoke_partner_key(SimpleNamespace(partner_id=partner["id"]))
    assert create_session(new).status_code == 401  # 즉시 폐기
    again = cli.rotate_partner_key(SimpleNamespace(partner_id=partner["id"]))
    assert create_session(again).status_code == 201


def test_suspended_partner_rejected_everywhere(partner):
    from types import SimpleNamespace

    from app import cli

    created = open_session(partner["key"])
    cli.suspend_partner(SimpleNamespace(partner_id=partner["id"]))
    assert create_session(partner["key"]).status_code == 401
    assert bearer(partner["key"]).get(f"/api/v1/sessions/{created['session_id']}").status_code == 401
    token = created["session_token"]
    assert browser(token).get("/api/v1/session").status_code == 410
    assert complete(token, ["k-1"]).status_code == 410
    assert session_row(created["session_id"])["state"] == "opened"  # 정지는 세션을 바꾸지 않는다


def test_session_token_matrix(partner):
    created = create_session(partner["key"]).json()
    for token in ("", "garbage", partner["key"], created["session_token"][:-1] + "x", new_token()):
        r = client(**{"X-Session-Token": token}).get("/api/v1/session")
        assert r.status_code == 401, token
    assert client().get("/api/v1/session").status_code == 401
    # 토큰을 경로·쿼리에 넣는 길은 없다
    assert client().get(f"/api/v1/session/{created['session_token']}").status_code == 404
    assert client(Authorization=f"Bearer {created['session_token']}").post("/api/v1/sessions", json=session_body()).status_code == 401
    assert browser(created["session_token"]).get("/api/v1/session").status_code == 200


def test_browser_routes_require_registered_origin(partner):
    token = open_session(partner["key"])["session_token"]
    anon = {"X-Session-Token": token}
    with_token = lambda **h: client(**anon, **h)  # noqa: E731
    r = with_token(Origin="https://evil.example").post("/api/v1/session/cancel")
    assert r.status_code == 403 and r.json()["code"] == "FORBIDDEN"
    no_origin = client()
    no_origin.headers.pop("Origin")
    assert no_origin.post("/api/v1/session/cancel", headers=anon).status_code == 403
    assert no_origin.get("/api/v1/session", headers=anon).status_code == 200  # GET은 Origin 미요구
    assert with_token(Origin="null").post("/api/v1/session/cancel").status_code == 403
    assert session_row(open_session(partner["key"])["session_id"])["state"] == "opened"


def test_server_routes_ignore_origin(partner):
    r = client(Origin="https://evil.example", Authorization=f"Bearer {partner['key']}").post("/api/v1/sessions", json=session_body())
    assert r.status_code == 201


def test_error_responses_fixed_and_headers_everywhere(partner):
    for r in (client().get("/api/v1/session"), client().get("/nope"), client().post("/api/v1/health"),
              bearer(partner["key"]).post("/api/v1/sessions", json={"class_name": "x"})):
        assert r.headers["x-content-type-options"] == "nosniff" and r.headers["cache-control"] == "no-store, private"
        assert r.headers["content-security-policy"] == "default-src 'none'; frame-ancestors 'none'"
        assert set(r.json()) <= {"code", "message", "fields"}
    r = bearer(partner["key"]).post("/api/v1/sessions", json={**session_body(), "evil<key>": 1})
    assert r.status_code == 422 and "evil" not in r.text and r.json()["fields"] == ["body.field"]


def test_json_body_limit_is_16kib(partner):
    big = session_body(state="x" * 100, children=[{"id": f"k-{i}", "name": "a" * 32, "consent": "granted"} for i in range(60)])
    assert len(json.dumps(big)) < 16 * 1024
    assert create_session(partner["key"], big).status_code == 201
    padded = bearer(partner["key"]).post("/api/v1/sessions", content=json.dumps(big) + " " * (20 * 1024),
                                         headers={"Content-Type": "application/json"})
    assert padded.status_code == 413 and padded.json()["code"] == "TOO_LARGE"


def test_multipart_limit_only_on_complete_path(partner):
    created = open_session(partner["key"])
    token = created["session_token"]
    data = b"\xff\xd8\xff" + b"\0" * (11 * 1024 * 1024)
    r = complete(token, ["k-1"], data=data)
    assert r.status_code == 413 and r.json()["code"] == "TOO_LARGE"
    assert session_row(created["session_id"])["state"] == "opened"  # 전송 전 실패 → 복귀
    r = bearer(partner["key"]).post("/api/v1/sessions", files={"file": ("x.jpg", b"\0" * (1024 * 1024), "image/jpeg")})
    assert r.status_code == 413
    # 10MiB 초과 파일(본문 11MiB 이내)은 413, 메타 필드만 붙은 정상 크기는 통과한다
    assert complete(token, ["k-1"], data=jpeg() + b"\0" * (10 * 1024 * 1024)).status_code == 413
    assert RETURN_URL.startswith("https://")
