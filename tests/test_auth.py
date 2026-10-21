"""인증 경계·기본 거부·본문 상한 (외부API설계 §4·§5·§7·§11 인증)."""

import json

import pytest
from fastapi import APIRouter, Depends
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import text
from starlette.routing import Mount, Route

from app.core import auth
from app.core.app_factory import auth_count, create_app
from app.core.auth import require_partner, require_session
from app.core.config import get_settings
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

AUTH = (require_partner, require_session)


def test_every_route_declares_exactly_one_auth_dependency():
    """구조적 기본 거부: 최종 라우트 트리는 전부 APIRoute이고, /health 외 모든 라우트는 require_partner 또는
    require_session(callable 동일성) 중 정확히 하나를 가진다."""
    routes = api.app.app.routes
    assert all(isinstance(r, APIRoute) for r in routes)  # Route·Mount 등 검사 밖 라우트 없음
    assert {r.path for r in routes} == {
        "/api/v1/health", "/api/v1/sessions", "/api/v1/sessions/{session_id}", "/api/v1/trace",
        "/api/v1/session", "/api/v1/session/complete", "/api/v1/session/cancel",
    }
    for route in routes:
        calls = [d.call for d in route.dependant.dependencies]
        if route.path == "/api/v1/health":
            assert calls == [] and route.methods == {"GET"}
            continue
        assert auth_count(route, AUTH) == 1 and (calls.count(require_partner) + calls.count(require_session)) == 1
        assert (require_session in calls) == route.path.startswith("/api/v1/session/") or route.path == "/api/v1/session"
    assert client().get("/api/v1/health").status_code == 200
    with TestClient(api.app):  # 기동(lifespan) 재검사도 통과
        pass


def _fake_auth():
    return None


_fake_auth.__photoguard_auth__ = True  # 예전 표시 속성만 흉내 낸 가짜 인증


def test_guard_rejects_unguarded_routes():
    """R7 F11 음성 시험: Starlette Route·Mount, 표시만 붙인 가짜 의존성, 인증 없는 업무 라우트는 모두 기동 거부."""

    def ok():
        return {}

    async def plain(request):
        return None

    def with_route(route):
        router = APIRouter()
        router.routes.append(route)
        return router

    marker_only = APIRouter()
    marker_only.add_api_route("/fake", ok, dependencies=[Depends(_fake_auth)])
    def open_endpoint():
        return {}

    public_business = APIRouter()
    public_business.add_api_route("/open", open_endpoint)
    nested = APIRouter()
    nested.add_api_route("/nested", ok, dependencies=[Depends(lambda s=Depends(require_session): s)])  # 간접 선언도 불인정
    for router in (with_route(Route("/plain", plain)), with_route(Mount("/m", app=plain)), marker_only,
                   public_business, nested):
        with pytest.raises(RuntimeError):
            create_app("x", [router], auth=AUTH)
    # create_app 뒤에 추가된 라우트는 기동(lifespan) 검사에서 걸린다
    good = APIRouter()
    good.add_api_route("/ok", ok, dependencies=[Depends(require_partner)])
    app = create_app("x", [good], auth=AUTH)
    app.app.router.routes.append(Route("/late", plain))
    with pytest.raises(RuntimeError):
        with TestClient(app):
            pass


def test_guard_exempts_only_registered_health_and_docs_route_objects(monkeypatch):
    """R8 F11: 예외는 경로가 아니라 create_app이 등록한 라우트 객체다. 운영(app_debug=false)에서는 health뿐이라
    문서 경로의 무인증 POST Route도 거부되고, 같은 경로의 health 흉내도 거부된다. 디버그 모드도 FastAPI가 실제 등록한
    문서 라우트 객체만 예외다."""

    async def plain(request):
        return None

    def spoof(route):
        router = APIRouter()
        router.routes.append(route)
        return router

    assert get_settings().app_debug is False
    for route in (Route("/docs/oauth2-redirect", plain, methods=["POST"]), Route("/api/v1/docs", plain),
                  Route("/api/v1/openapi.json", plain), Route("/api/v1/health", plain, methods=["GET"])):
        with pytest.raises(RuntimeError):
            create_app("x", [spoof(route)], auth=AUTH)
    health_like = APIRouter()
    health_like.add_api_route("/health", lambda: {"status": "ok"}, methods=["GET"])  # 인증 없는 APIRoute도 health가 아니다
    with pytest.raises(RuntimeError):
        create_app("x", [health_like], auth=AUTH)
    assert [r.path for r in create_app("x", [], auth=AUTH).app.routes] == ["/api/v1/health"]  # 운영: 문서 라우트 없음
    monkeypatch.setattr(get_settings(), "app_debug", True)
    debug_app = create_app("x", [], auth=AUTH).app
    assert {r.path for r in debug_app.routes} == {"/api/v1/openapi.json", "/api/v1/docs", "/docs/oauth2-redirect", "/api/v1/health"}
    with TestClient(debug_app) as c:  # 기동 재검사 통과, 문서는 열린다
        assert c.get("/api/v1/docs").status_code == 200
    for route in (Route("/docs/oauth2-redirect", plain, methods=["POST"]), Route("/api/v1/docs", plain)):
        with pytest.raises(RuntimeError):  # 같은 경로라도 FastAPI가 등록한 객체가 아니면 거부
            create_app("x", [spoof(route)], auth=AUTH)
    late = create_app("x", [], auth=AUTH)
    late.app.router.routes.append(Route("/docs/oauth2-redirect", plain, methods=["POST"]))
    with pytest.raises(RuntimeError):
        with TestClient(late):
            pass


def test_session_auth_rate_limited_by_ip_before_lookup(monkeypatch):
    """R7 F6: 형식이 맞는 임의 토큰을 반복해도 접속 IP 기준 제한에 걸린다 (DB 조회 전)."""
    monkeypatch.setattr(auth, "SESSION_AUTH_PER_MINUTE", 3)
    for _ in range(3):
        assert browser(new_token()).get("/api/v1/session").status_code == 401
    r = browser(new_token()).get("/api/v1/session")
    assert r.status_code == 429 and r.json()["code"] == "RATE_LIMITED"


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


def test_partner_ip_allowlist(partner):
    """허용목록이 있으면 등록된 서버 IP에서만 키가 통한다. 목록이 비면 제한 없음, 해제하면 다시 통과."""
    from types import SimpleNamespace

    from app import cli
    from tests.conftest import ORIGIN

    def call(ip: str):
        c = TestClient(api.app, base_url=ORIGIN, headers={"Origin": ORIGIN}, client=(ip, 40000))
        return c.get(f"/api/v1/sessions/s_{'0' * 16}", headers={"Authorization": f"Bearer {partner['key']}"}).status_code

    assert call("203.0.113.5") == 404  # 허용목록 없음 → 인증 통과(세션만 없음)
    cli.set_partner_ips(SimpleNamespace(partner_id=partner["id"], cidrs=["203.0.113.0/24", "2001:db8::/32"]))
    assert call("203.0.113.5") == 404 and call("2001:db8::1") == 404
    assert call("198.51.100.7") == 401  # 목록 밖
    cli.set_partner_ips(SimpleNamespace(partner_id=partner["id"], cidrs=[]))  # 해제
    assert call("198.51.100.7") == 404
    with pytest.raises(SystemExit):
        cli.set_partner_ips(SimpleNamespace(partner_id=partner["id"], cidrs=["not-an-ip"]))


def test_set_partner_urls_updates_and_validates(partner, callback_server):
    """도메인 변경: 검사 통과 시 두 주소 교체, live 규칙 위반·env 불일치는 중단."""
    from types import SimpleNamespace

    from app import cli
    from app.models import Partner

    new_cb = callback_server.url.replace("/result", "/result2")
    cli.set_partner_urls(SimpleNamespace(partner_id=partner["id"], env="test", callback=new_cb, return_url="http://partner.test/back"))
    with auth.transaction() as db:
        row = db.get(Partner, partner["id"])
        assert row.callback_url == new_cb and row.return_url == "http://partner.test/back"
    for bad in (SimpleNamespace(partner_id=partner["id"], env="live", callback=new_cb, return_url="http://partner.test/back"),
                SimpleNamespace(partner_id=partner["id"], env="test", callback="ftp://x/y", return_url="http://partner.test/back")):
        with pytest.raises(SystemExit):
            cli.set_partner_urls(bad)
