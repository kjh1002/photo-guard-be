"""세션 수명주기·멱등성·동시성·노출 규칙 (외부API설계 §3·§4·§5·§11 세션·규칙)."""

import json
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import text

from app.core import sessions
from app.core.security import redis_client
from app.services import api
from tests.conftest import (
    CHILDREN,
    admin_engine,
    bearer,
    browser,
    complete,
    create_session,
    force,
    new_partner,
    open_session,
    session_body,
    session_row,
)


def test_create_open_and_status(partner):
    r = create_session(partner["key"])
    assert r.status_code == 201
    body = r.json()
    sid, token = body["session_id"], body["session_token"]
    assert sid.startswith("s_") and token.startswith("st_") and body["url"] == f"https://testserver/#/s/{token}"
    row = session_row(sid)
    assert row["state"] == "created" and row["idempotency_key"] is None
    assert redis_client().ttl(f"sess:{sid}") > 800
    view = browser(token).get("/api/v1/session").json()
    assert view == {"session_id": sid, "partner_name": "키즈노트", "class_name": "무지개반", "children": CHILDREN,
                    "modes": ["group", "individual"], "expires_at": body["expires_at"], "state": "opened"}
    assert session_row(sid)["opened_at"] is not None
    assert browser(token).get("/api/v1/session").status_code == 200  # 다시 열기 가능 (opened 유지)
    status = bearer(partner["key"]).get(f"/api/v1/sessions/{sid}").json()
    assert status == {"session_id": sid, "state": "opened", "mode": None, "exposed_count": None, "delivery_attempts": 0,
                      "error_code": None, "created_at": status["created_at"], "completed_at": None}
    assert "children" not in status and "name" not in json.dumps(status)


def test_create_validation(partner):
    bad = [
        session_body(children=[]),
        session_body(children=[{"id": f"k-{i}", "name": "a", "consent": "granted"} for i in range(61)]),
        session_body(children=[CHILDREN[0], CHILDREN[0]]),
        session_body(children=[{"id": "k-1", "name": "x", "consent": "yes"}]),
        session_body(children=[{"id": "k-1", "name": "x" * 33, "consent": "granted"}]),
        session_body(children=[{"id": "k-1", "name": "a\x00b", "consent": "granted"}]),
        session_body(modes=["album"]),
        session_body(modes=["group", "group"]),
        session_body(state="s" * 129),
        session_body(extra=1),
    ]
    for body in bad:
        r = create_session(partner["key"], body)
        assert r.status_code == 422 and r.json()["code"] == "INVALID_INPUT" and "하늘" not in r.text


def test_status_is_scoped_to_partner(partner):
    sid = create_session(partner["key"]).json()["session_id"]
    other = new_partner(callback=partner["callback"], name="다른회사")
    assert bearer(other["key"]).get(f"/api/v1/sessions/{sid}").status_code == 404
    assert bearer(partner["key"]).get("/api/v1/sessions/s_0000000000000000").status_code == 404
    assert bearer(partner["key"]).get("/api/v1/sessions/st_abc").status_code == 422
    assert bearer(partner["key"]).get(f"/api/v1/sessions/{sid}").status_code == 200


def test_idempotency_key_same_and_different_body(partner):
    first = create_session(partner["key"], **{"Idempotency-Key": "order-1"})
    again = create_session(partner["key"], **{"Idempotency-Key": "order-1"})
    assert first.status_code == again.status_code == 201 and first.json() == again.json()
    different = create_session(partner["key"], session_body(class_name="햇살반"), **{"Idempotency-Key": "order-1"})
    assert different.status_code == 409 and different.json()["code"] == "IDEMPOTENCY_CONFLICT"
    other = new_partner(callback=partner["callback"], name="다른회사")
    assert create_session(other["key"], **{"Idempotency-Key": "order-1"}).status_code == 201  # 제휴사별 범위
    redis_client().delete(*[k for k in redis_client().keys("idem:*")])  # 세션 수명이 지난 뒤의 재요청
    r = create_session(partner["key"], **{"Idempotency-Key": "order-1"})
    assert r.status_code == 409  # 같은 키로 새 세션을 조용히 만들지 않는다
    assert create_session(partner["key"], **{"Idempotency-Key": "x" * 65}).status_code == 422
    assert create_session(partner["key"], **{"Idempotency-Key": "bad key"}).status_code == 422


def test_active_session_cap(partner, monkeypatch):
    monkeypatch.setattr(api, "MAX_ACTIVE_SESSIONS", 2)
    assert create_session(partner["key"]).status_code == 201
    sid = create_session(partner["key"]).json()["session_id"]
    r = create_session(partner["key"])
    assert r.status_code == 429 and r.json()["code"] == "RATE_LIMITED"
    force(sid, state="cancelled")  # 종료된 세션은 상한에서 빠진다
    assert create_session(partner["key"]).status_code == 201


def test_expiry_blocks_every_transition(partner):
    created = open_session(partner["key"])
    sid, token = created["session_id"], created["session_token"]
    with admin_engine.begin() as conn:
        conn.execute(text("UPDATE sessions SET expires_at = now() - interval '1 second'"))
    r = browser(token).get("/api/v1/session")
    assert r.status_code == 410 and r.json()["code"] == "SESSION_CLOSED"
    query = parse_qs(urlsplit(r.json()["return_url"]).query)
    assert query["photoguard_result"] == ["expired"] and query["photoguard_session"] == [sid]
    assert session_row(sid)["state"] == "expired" and not redis_client().exists(f"sess:{sid}")
    assert complete(token, ["k-1"]).status_code == 410
    assert browser(token).post("/api/v1/session/cancel").status_code == 409
    assert bearer(partner["key"]).get(f"/api/v1/sessions/{sid}").json()["state"] == "expired"
    assert session_row(sid)["state"] == "expired"  # 재조회가 만료를 되돌리지 않는다


def test_expired_created_session_cannot_be_claimed_even_if_row_still_says_opened(partner):
    """지연 만료 전에 들어온 완료: 선점 UPDATE 자체가 만료 조건으로 거부된다."""
    created = open_session(partner["key"])
    with admin_engine.begin() as conn:
        conn.execute(text("UPDATE sessions SET expires_at = now() - interval '1 second'"))
    assert sessions.move(created["session_id"], ("opened",), "processing", attempt_id="x") is False
    assert sessions.move(created["session_id"], ("opened",), "cancelled") is False


def test_cancel_builds_fixed_return_url(partner):
    created = create_session(partner["key"]).json()
    sid, token = created["session_id"], created["session_token"]
    r = browser(token).post("/api/v1/session/cancel")
    assert r.status_code == 200
    parts = urlsplit(r.json()["return_url"])
    assert (parts.scheme, parts.netloc, parts.path) == ("https", "partner.example", "/photoguard/return")
    assert parse_qs(parts.query) == {"class": ["c-55"], "photoguard_session": [sid], "photoguard_result": ["cancelled"],
                                     "photoguard_state": ["opaque-1"]}  # 기존 photoguard_result=stale 제거
    row = session_row(sid)
    assert row["state"] == "cancelled" and row["completed_at"] is not None and not redis_client().exists(f"sess:{sid}")
    assert browser(token).post("/api/v1/session/cancel").status_code == 409
    r = browser(token).get("/api/v1/session")
    assert r.status_code == 410 and parse_qs(urlsplit(r.json()["return_url"]).query)["photoguard_result"] == ["cancelled"]
    assert complete(token, ["k-1"]).status_code == 410


def test_cancel_and_open_during_processing_are_409(partner):
    created = open_session(partner["key"])
    sid, token = created["session_id"], created["session_token"]
    force(sid, state="processing", attempt_id="a1")
    for r in (browser(token).post("/api/v1/session/cancel"), browser(token).get("/api/v1/session"), complete(token, ["k-1"])):
        assert r.status_code == 409 and r.json()["code"] == "SESSION_PROCESSING"
    assert session_row(sid)["state"] == "processing"


def test_stale_attempt_cannot_revert_or_finish(partner):
    sid = open_session(partner["key"])["session_id"]
    force(sid, state="processing", attempt_id="new")
    assert sessions.move(sid, ("processing",), "opened", "old") is False
    assert sessions.move(sid, ("processing",), "delivered", "old") is False
    assert session_row(sid)["state"] == "processing"
    assert sessions.move(sid, ("processing",), "opened", "new") is True


def test_complete_requires_opened_session(partner):
    created = create_session(partner["key"]).json()
    r = complete(created["session_token"], ["k-1"])
    assert r.status_code == 409 and r.json()["code"] == "CONFLICT"
    assert session_row(created["session_id"])["state"] == "created"


def test_concurrent_complete_only_one_proceeds(partner, callback_server):
    callback_server.mode, callback_server.delay = "sleep", 0.5
    created = open_session(partner["key"])
    token = created["session_token"]
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: complete(token, ["k-1"]), range(2)))
    codes = sorted(r.status_code for r in results)
    assert codes == [200, 409], [r.text for r in results]
    assert next(r for r in results if r.status_code == 200).json()["result"] == "delivered"
    assert len(callback_server.received) == 1
    assert session_row(created["session_id"])["state"] == "delivered"


def test_missing_snapshot_is_410_and_state_unchanged(partner):
    created = open_session(partner["key"])
    sid, token = created["session_id"], created["session_token"]
    redis_client().delete(f"sess:{sid}")
    r = browser(token).get("/api/v1/session")
    assert r.status_code == 410 and r.json()["code"] == "SESSION_GONE"
    r = complete(token, ["k-1"])
    assert r.status_code == 410 and r.json()["code"] == "SESSION_GONE"
    assert session_row(sid)["state"] == "opened"  # 전송 전 실패 → 복귀, 원장은 그대로


def test_exposure_rules_enforced_before_any_delivery(partner, callback_server):
    created = open_session(partner["key"], session_body(modes=["group"]))
    sid, token = created["session_id"], created["session_token"]
    cases = [
        (complete(token, ["k-1", "k-2"]), "CONSENT_REQUIRED"),  # 미동의 노출
        (complete(token, ["k-3"]), "CONSENT_REQUIRED"),  # unknown도 미동의
        (complete(token, ["k-1"], mode="individual"), "MODE_NOT_ALLOWED"),
        (complete(token, ["k-9"]), "INVALID_EXPOSURE"),  # 세션 밖 id
        (complete(token, ["k-1", "k-1"]), "INVALID_EXPOSURE"),  # 중복
        (complete(token, [], no_exposed=False), "INVALID_INPUT"),
        (complete(token, ["k-1"], no_exposed=True), "INVALID_INPUT"),
        (complete(token, ["k-1"], full_review=False), "INVALID_INPUT"),
        (complete(token, ["k-1"], data=b"not an image"), "INVALID_IMAGE"),
        (complete(token, ["k-1"], data=b"<svg/>", mime="image/svg+xml"), "INVALID_IMAGE"),
    ]
    for r, code in cases:
        assert r.status_code == 422 and r.json()["code"] == code, (r.text, code)
        assert session_row(sid)["state"] == "opened"  # 매번 opened로 복귀해 다시 시도할 수 있다
    assert callback_server.received == []
    assert complete(token, [], no_exposed=True).status_code == 200  # 노출 없음도 정상 완료


def test_individual_mode_exactly_one_child(partner, callback_server):
    token = open_session(partner["key"])["session_token"]
    assert complete(token, ["k-1", "k-3"], mode="individual").json()["code"] == "INVALID_EXPOSURE"
    assert complete(token, [], mode="individual", no_exposed=True).json()["code"] == "INVALID_EXPOSURE"
    r = complete(token, ["k-2"], mode="individual")  # 개별 사진은 동의 무관
    assert r.status_code == 200 and r.json()["result"] == "delivered"
    payload = json.loads(callback_server.received[-1]["body"].split(b"\r\n\r\n")[1].split(b"\r\n--")[0])
    assert payload["mode"] == "individual" and payload["exposed_child_ids"] == ["k-2"]
