import logging
import secrets
import threading

from sqlalchemy import text

from tests.conftest import APPS, ORIGIN, PASSWORD, admin_engine, new_login_id


def _wrong() -> str:
    return secrets.token_urlsafe(12)  # 시험마다 새로 만드는 틀린 비밀번호


def _teacher(api, world, who="teacher_a"):
    return api().login(world[who])


def _invite(t, class_id, alias="하늘", max_uses=2):
    child = t.post(f"/api/identity/classes/{class_id}/children", json={"alias": alias}).json()["child_id"]
    inv = t.post(f"/api/identity/classes/{class_id}/invites", json={"child_id": child, "max_uses": max_uses}).json()
    return child, inv


def _register(api, code, login_id=None):
    g = api()
    login_id = login_id or new_login_id()
    r = g.post("/api/identity/register", json={"invite_code": code, "login_id": login_id, "password": PASSWORD,
                                               "display_name": "보호자"})
    return g, r, login_id


def test_login_logout_and_session_required(api, world):
    anon = api()
    assert anon.get("/api/identity/me").status_code == 401
    t = _teacher(api, world)
    assert t.get("/api/identity/me").json()["role"] == "teacher"
    assert t.post("/api/identity/logout").status_code == 200
    assert t.get("/api/identity/me").status_code == 401


def test_login_failure_is_uniform(api, world):
    a = api().post("/api/identity/login", json={"login_id": "teacher-a", "password": _wrong()})
    b = api().post("/api/identity/login", json={"login_id": "no-such-user", "password": _wrong()})
    assert a.status_code == b.status_code == 401
    assert a.json() == b.json()


def test_login_rate_limited_per_login_id(api, world):
    codes = [api().post("/api/identity/login", json={"login_id": "teacher-b", "password": _wrong()}).status_code
             for _ in range(6)]
    assert codes[-1] == 429


def test_csrf_and_origin_required_for_state_change(api, world):
    t = _teacher(api, world)
    url = f"/api/identity/classes/{world['class_a']}/children"
    assert t.post(url, json={"alias": "a"}, headers={"X-CSRF-Token": "bad"}).status_code == 403
    r = t.client.post(url, json={"alias": "a"}, headers={"X-CSRF-Token": t.csrf, "Origin": "https://evil.example"})
    assert r.status_code == 403
    r = t.client.post(url, json={"alias": "a"}, headers={"X-CSRF-Token": t.csrf, "Origin": "null"})
    assert r.status_code == 403
    # 로그인도 Origin 검사 (로그인 CSRF)
    r = api().client.post("/api/identity/login", json={"login_id": "teacher-a", "password": PASSWORD},
                          headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_invite_register_pending_then_verified(api, world):
    t = _teacher(api, world)
    child, inv = _invite(t, world["class_a"])
    g, r, _ = _register(api, inv["code"])
    assert r.status_code == 201
    g.csrf = g.get("/api/identity/me").json()["csrf_token"]
    pending = g.get("/api/identity/my-children").json()
    assert pending[0]["status"] == "pending" and pending[0]["child_alias"] is None  # 확인 전 별칭 비공개
    assert g.get(f"/api/identity/classes/{world['class_a']}/children").status_code == 404

    link = t.get(f"/api/identity/classes/{world['class_a']}/guardian-links").json()[0]
    assert t.post(f"/api/identity/guardian-links/{link['link_id']}/decision", json={"decision": "verify"}).json() == {"status": "verified"}
    assert g.get("/api/identity/my-children").json()[0]["child_alias"] == "하늘"
    assert g.get("/api/identity/me").json()["children"][0]["child_id"] == child


def test_cross_class_teacher_gets_404(api, world):
    t = _teacher(api, world)
    other = _teacher(api, world, "teacher_b")
    child, inv = _invite(t, world["class_a"])
    assert other.get(f"/api/identity/classes/{world['class_a']}/children").status_code == 404
    assert other.post(f"/api/identity/classes/{world['class_a']}/invites", json={"child_id": child}).status_code == 404
    # B반 교사가 자기 반 경로에 A반 아동 ID를 넣는 조합 공격
    assert other.post(f"/api/identity/classes/{world['class_b']}/invites", json={"child_id": child}).status_code == 404
    assert other.post(f"/api/identity/invites/{inv['invite_id']}/revoke").status_code == 404


def test_invalid_invite_states_are_indistinguishable(api, world):
    t = _teacher(api, world)
    _, inv = _invite(t, world["class_a"], max_uses=1)
    assert _register(api, inv["code"])[1].status_code == 201
    used = _register(api, inv["code"])[1]
    unknown = _register(api, "ZZZZZZZZZZ")[1]
    assert used.status_code == unknown.status_code == 400 and used.json() == unknown.json()
    _, inv2 = _invite(t, world["class_a"], alias="별")
    t.post(f"/api/identity/invites/{inv2['invite_id']}/revoke")
    assert _register(api, inv2["code"])[1].status_code == 400


def test_failed_registration_does_not_consume_invite(api, world):
    t = _teacher(api, world)
    _, inv = _invite(t, world["class_a"], max_uses=1)
    assert _register(api, inv["code"], login_id="teacher-a")[1].status_code == 409  # 중복 아이디
    assert _register(api, inv["code"])[1].status_code == 201  # 차감이 롤백되어 아직 사용 가능


def test_last_invite_use_is_atomic(api, world):
    t = _teacher(api, world)
    _, inv = _invite(t, world["class_a"], max_uses=1)
    results = []
    barrier = threading.Barrier(5)

    def go():
        barrier.wait()
        results.append(_register(api, inv["code"])[1].status_code)

    threads = [threading.Thread(target=go) for _ in range(5)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert sorted(results) == [201, 400, 400, 400, 400]


def test_reinvite_after_revoke_and_no_direct_reverify(api, world):
    t = _teacher(api, world)
    _, inv = _invite(t, world["class_a"])
    g, _, login_id = _register(api, inv["code"])
    link = t.get(f"/api/identity/classes/{world['class_a']}/guardian-links").json()[0]["link_id"]
    t.post(f"/api/identity/guardian-links/{link}/decision", json={"decision": "verify"})
    t.post(f"/api/identity/guardian-links/{link}/decision", json={"decision": "revoke"})
    assert t.post(f"/api/identity/guardian-links/{link}/decision", json={"decision": "verify"}).status_code == 409
    g = api().login(login_id)
    assert g.post("/api/identity/invites/redeem", json={"invite_code": inv["code"]}).status_code == 201
    assert g.post("/api/identity/invites/redeem", json={"invite_code": inv["code"]}).status_code == 409


def test_auth_version_change_invalidates_sessions(api, world):
    t = _teacher(api, world)
    with admin_engine.begin() as conn:
        conn.execute(text("UPDATE identity.users SET auth_version = auth_version + 1 WHERE login_id = 'teacher-a'"))
    assert t.get("/api/identity/me").status_code == 401


def test_only_allowlisted_routes_are_public(api, world):
    """6개 서비스 전체: 공개 라우트는 health와 identity의 login·register뿐, 나머지는 익명이면 401/403."""
    import re

    from app.core.app_factory import is_public
    from app.services import (
        consent,
        distribution,
        identity,
        notification,
        photo,
        verdict,
    )

    modules = {"identity": identity, "consent": consent, "photo": photo, "distribution": distribution,
               "verdict": verdict, "notification": notification}
    assert set(modules) == set(APPS)
    allowed = {f"/api/{svc}/health" for svc in APPS} | {"/api/identity/login", "/api/identity/register"}
    public, checked = set(), 0
    anon = api()
    for svc, module in modules.items():
        health = [r for r in APPS[svc].app.routes if getattr(r, "path", "") == f"/api/{svc}/health"]
        for route, path in [*((r, r.path) for r in health),
                            *((r, f"/api/{svc}{r.path}") for r in module.router.routes)]:
            if is_public(route):
                public.add(path)
                continue
            url = re.sub(r"\{[a-z_]+\}", world["class_a"], path)  # 경로 변수에는 형식만 맞는 UUID
            for method in getattr(route, "methods", set()) - {"HEAD"}:
                r = anon.client.request(method, url, headers={"Origin": ORIGIN})
                assert r.status_code in (401, 403), (method, path, r.status_code)
                checked += 1
    assert public == allowed  # 공개 엔드포인트 허용 목록
    assert checked > 20


def test_validation_errors_never_echo_client_field_names(api, world):
    """임의 키 이름·대문자 키는 'field'로 바뀐다. 직접 만든 RequestValidationError도 같은 처리 (R4-F9)."""
    from fastapi import APIRouter
    from fastapi.exceptions import RequestValidationError
    from fastapi.testclient import TestClient

    from app.core.app_factory import create_app, public

    r = api().post("/api/identity/login", json={"login_id": "teacher-a", "password": PASSWORD,
                                                "evil_key": 1, "SECRET_NAME": 2})
    assert r.status_code == 422 and r.json()["fields"] == ["body.field", "body.field"]

    router = APIRouter()

    @router.post("/manual")
    @public
    def manual():
        raise RequestValidationError([{"loc": ("body", "SECRET_FIELD_NAME")}, {"loc": ("body", "items", 3)},
                                      {"no_loc": True}])

    client = TestClient(create_app("zzcheck", [router]), base_url=ORIGIN, headers={"Origin": ORIGIN})
    r = client.post("/api/zzcheck/manual")
    assert r.status_code == 422 and "SECRET" not in r.text
    assert r.json()["fields"] == ["body.field", "body.items.3", ""]


def test_error_responses_have_security_headers_and_no_echo(api, world):
    secret = _wrong()
    r = api().post("/api/identity/login", json={"login_id": "<script>", "password": secret})
    assert r.status_code == 422
    assert secret not in r.text and "<script>" not in r.text
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "no-store, private"


def test_csrf_token_missing_and_origin_missing_rejected(api, world):
    t = _teacher(api, world)
    url = f"/api/identity/classes/{world['class_a']}/children"
    assert t.client.post(url, json={"alias": "a"}, headers={"Origin": ORIGIN}).status_code == 403  # 토큰 없음
    no_origin = {k: v for k, v in t.client.headers.items() if k.lower() != "origin"}
    t.client.headers.clear()
    t.client.headers.update(no_origin)
    assert t.client.post(url, json={"alias": "a"}, headers={"X-CSRF-Token": t.csrf}).status_code == 403
    # Origin이 없으면 Referer의 origin으로 판정
    r = t.client.post(url, json={"alias": "a"}, headers={"X-CSRF-Token": t.csrf, "Referer": ORIGIN + "/album?x=1"})
    assert r.status_code == 201


def test_register_does_not_reveal_existing_login_id_without_valid_invite(api, world):
    existing = _register(api, "ZZZZZZZZZZ", login_id="teacher-a")[1]
    fresh = _register(api, "ZZZZZZZZZZ")[1]
    assert existing.status_code == fresh.status_code == 400 and existing.json() == fresh.json()


def test_teacher_unassigned_while_waiting_for_lock_cannot_decide(api, world, monkeypatch):
    """요청 시작 후 담임 배정이 해제되면, 학급 잠금을 얻은 뒤 재검증에서 거부된다 (R3-F1)."""
    import app.services.identity as identity

    t = _teacher(api, world)
    _, inv = _invite(t, world["class_a"])
    _register(api, inv["code"])
    link = t.get(f"/api/identity/classes/{world['class_a']}/guardian-links").json()[0]["link_id"]
    real_lock = identity.lock_class

    def unassign_then_lock(db, class_id):
        with admin_engine.begin() as conn:
            conn.execute(text("DELETE FROM identity.class_teachers WHERE class_id = :c"), {"c": world["class_a"]})
        real_lock(db, class_id)

    monkeypatch.setattr(identity, "lock_class", unassign_then_lock)
    r = t.post(f"/api/identity/guardian-links/{link}/decision", json={"decision": "verify"})
    assert r.status_code == 404
    with admin_engine.connect() as conn:
        assert conn.execute(text("SELECT status FROM identity.guardian_links")).scalar() == "pending"


def test_oversized_json_is_413_before_auth_and_origin(api, world):
    """JSON 본문은 실제 수신 16KiB까지만, 인증·Origin 검사보다 먼저 차단된다 (R4-F2)."""
    body = b'{"login_id": "teacher-a", "password": "' + b"a" * (20 * 1024) + b'"}'
    anon = api().client
    del anon.headers["Origin"]  # Origin 없이도 본문 상한이 먼저 적용된다
    r = anon.post("/api/identity/login", content=body, headers={"Content-Type": "application/json"})
    assert r.status_code == 413 and r.json()["code"] == "TOO_LARGE"
    # photo 서비스도 multipart가 아니면 같은 상한 (업로드만 11MiB)
    r = api().client.post(f"/api/photo/photos/{world['class_a']}/reports", content=body,
                          headers={"Content-Type": "application/json"})
    assert r.status_code == 413
    # multipart 예외는 photo 서비스에만 적용된다
    r = api().post("/api/identity/login", content=b"x" * (20 * 1024),
                   headers={"Content-Type": "multipart/form-data; boundary=x"})
    assert r.status_code == 413


def test_password_change_rotates_session_and_invalidates_others(api, world):
    t = _teacher(api, world)
    other = _teacher(api, world)  # 다른 기기의 세션
    old_cookie = t.client.cookies.get("__Host-pg_session")
    new_password = secrets.token_urlsafe(16)
    r = t.post("/api/identity/password", json={"current_password": PASSWORD, "new_password": new_password})
    assert r.status_code == 200
    assert t.client.cookies.get("__Host-pg_session") != old_cookie  # 새 세션 ID
    assert t.get("/api/identity/me").status_code == 200
    assert other.get("/api/identity/me").status_code == 401  # auth_version 증가로 기존 세션 무효
    stale = api()
    stale.client.cookies.set("__Host-pg_session", old_cookie)
    assert stale.get("/api/identity/me").status_code == 401  # 이전 세션 ID 폐기
    assert api().post("/api/identity/login", json={"login_id": world["teacher_a"], "password": PASSWORD}).status_code == 401
    api().login(world["teacher_a"], new_password)


def test_password_change_rejects_wrong_current_and_weak_new(api, world):
    t = _teacher(api, world)
    r = t.post("/api/identity/password", json={"current_password": _wrong(), "new_password": secrets.token_urlsafe(16)})
    assert r.status_code == 400 and r.json()["code"] == "WRONG_PASSWORD"
    weak = [
        "".join(secrets.choice("0123456789") for _ in range(12)),  # 숫자만
        "".join(secrets.choice("abc") for _ in range(12)),         # 서로 다른 문자 3개 이하
        secrets.token_hex(3) + world["teacher_a"],                 # 아이디 포함
    ]
    for new in weak:
        r = t.post("/api/identity/password", json={"current_password": PASSWORD, "new_password": new})
        assert r.status_code == 422 and r.json()["code"] == "WEAK_PASSWORD", new
    assert t.get("/api/identity/me").status_code == 200  # 실패한 변경은 세션에 영향 없음
    api().login(world["teacher_a"])  # 기존 비밀번호 유지


def test_password_change_requires_session_and_csrf(api, world):
    body = {"current_password": PASSWORD, "new_password": secrets.token_urlsafe(16)}
    assert api().post("/api/identity/password", json=body).status_code == 401
    t = _teacher(api, world)
    assert t.post("/api/identity/password", json=body, headers={"X-CSRF-Token": "bad"}).status_code == 403


def test_security_events_are_logged_without_secrets(api, world, caplog):
    logger = logging.getLogger("photoguard")
    logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.WARNING, logger="photoguard"):
            for _ in range(6):
                api().post("/api/identity/login", json={"login_id": "teacher-b", "password": PASSWORD + "x"})
            api().client.post("/api/identity/login", json={"login_id": "teacher-b", "password": PASSWORD},
                              headers={"Origin": "https://evil.example"})
    finally:
        logger.removeHandler(caplog.handler)
    events = [r.getMessage() for r in caplog.records if r.getMessage().startswith("security_event")]
    assert "security_event kind=rate_limited route=identity/login bucket=login-id" in events
    assert "security_event kind=origin_rejected route=identity/login" in events
    assert any(e.startswith("security_event kind=login_failed route=identity/login subject=") for e in events)
    assert not any("teacher-b" in e or PASSWORD in e for e in events)
