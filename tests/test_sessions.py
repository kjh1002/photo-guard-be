"""세션 수명주기·멱등성·동시성·노출 규칙 (외부API설계 §3·§4·§5·§11 세션·규칙)."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import text

from app import cli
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
    assert not redis_client().keys("idem:*")  # 멱등 응답(토큰 포함)은 Redis에 두지 않는다 (R7 F12)
    redis_client().flushdb()  # Redis 유실·재시작 뒤에도 원장 행의 암호화 응답으로 같은 응답을 준다
    r = create_session(partner["key"], **{"Idempotency-Key": "order-1"})
    assert r.status_code == 201 and r.json() == first.json()
    force(first.json()["session_id"], state="cancelled")
    r = create_session(partner["key"], **{"Idempotency-Key": "order-1"})
    assert r.status_code == 409 and r.json()["code"] == "IDEMPOTENCY_CONFLICT"  # 종결 뒤: 재응답도 새 세션도 아니다 (R8)
    assert _session_count() == 2  # 같은 키로 새 세션을 조용히 만들지 않는다 (다른 제휴사 1건 포함)
    with admin_engine.begin() as conn:
        conn.execute(text("UPDATE sessions SET idem_response_enc = NULL"))  # 응답이 없는 행(구버전·손상)은 409
    assert create_session(partner["key"], **{"Idempotency-Key": "order-1"}).status_code == 409
    assert create_session(partner["key"], **{"Idempotency-Key": "x" * 65}).status_code == 422
    assert create_session(partner["key"], **{"Idempotency-Key": "bad key"}).status_code == 422


def test_idempotent_replay_stops_at_expiry(partner):
    """R8: 만료된 세션은 201 재응답이 아니라 409 — 과거 expires_at로 재현."""
    first = create_session(partner["key"], **{"Idempotency-Key": "order-2"})
    assert first.status_code == 201
    _sql(EXPIRE_NOW, first.json()["session_id"])
    r = create_session(partner["key"], **{"Idempotency-Key": "order-2"})
    assert r.status_code == 409 and r.json()["code"] == "IDEMPOTENCY_CONFLICT"
    assert first.json()["session_token"] not in r.text and _session_count() == 1


def test_redis_outage_during_creation_is_503_and_leaves_no_usable_session(partner, monkeypatch):
    """스냅샷은 DB 커밋보다 먼저, advisory lock 밖에서 쓴다. Redis 장애면 503이고 행이 남지 않는다 —
    브라우저는 열 수 없고, Redis 복구 뒤 같은 멱등키 재요청은 새 세션으로 201."""
    from app.core.errors import Busy

    def redis_down(*args, **kwargs):
        raise Busy()

    monkeypatch.setattr(api.sessions, "put_snapshot", redis_down)
    r = create_session(partner["key"], **{"Idempotency-Key": "order-3"})
    assert r.status_code == 503 and r.json()["code"] == "BUSY" and "session_token" not in r.text
    with admin_engine.begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM sessions")).scalar_one() == 0
    assert not redis_client().keys("sess:*")
    monkeypatch.undo()
    r = create_session(partner["key"], **{"Idempotency-Key": "order-3"})
    assert r.status_code == 201  # Redis 복구 뒤 같은 멱등키는 새 세션
    assert create_session(partner["key"]).status_code == 201


def _only_session_id() -> str:
    with admin_engine.begin() as conn:
        return conn.execute(text("SELECT id FROM sessions")).scalar_one()


def test_active_session_cap(partner, monkeypatch):
    monkeypatch.setattr(api, "MAX_ACTIVE_SESSIONS", 2)
    assert create_session(partner["key"]).status_code == 201
    sid = create_session(partner["key"]).json()["session_id"]
    r = create_session(partner["key"])
    assert r.status_code == 429 and r.json()["code"] == "RATE_LIMITED"
    force(sid, state="cancelled")  # 종료된 세션은 상한에서 빠진다
    assert create_session(partner["key"]).status_code == 201


def _session_count() -> int:
    with admin_engine.begin() as conn:
        return conn.execute(text("SELECT count(*) FROM sessions")).scalar_one()


EXPIRE_NOW = "UPDATE sessions SET expires_at = clock_timestamp() - interval '1 millisecond' WHERE id = :id"
DEADLINE_PASSED = "UPDATE sessions SET processing_deadline = clock_timestamp() - interval '1 second' WHERE id = :id"
DEADLINE_AHEAD = "UPDATE sessions SET processing_deadline = clock_timestamp() + interval '1 minute' WHERE id = :id"


def _sql(statement: str, session_id: str) -> None:
    with admin_engine.begin() as conn:
        conn.execute(text(statement), {"id": session_id})


def test_concurrent_creation_is_atomic_per_partner(partner, monkeypatch):
    """R7 F5: 같은 멱등키 동시 요청은 행 1개·같은 응답, 활성 상한 경계의 동시 요청은 상한을 넘지 않는다."""
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(lambda _: create_session(partner["key"], **{"Idempotency-Key": "same"}), range(6)))
    assert [r.status_code for r in results] == [201] * 6, [r.text for r in results]
    assert len({r.text for r in results}) == 1 and _session_count() == 1
    monkeypatch.setattr(api, "MAX_ACTIVE_SESSIONS", 3)
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(lambda i: create_session(partner["key"], **{"Idempotency-Key": f"k-{i}"}), range(6)))
    assert sorted(r.status_code for r in results) == [201, 201, 429, 429, 429, 429]
    assert _session_count() == 3
    assert create_session(partner["key"], **{"Idempotency-Key": "same"}).status_code == 201  # 상한에서도 멱등 재조회는 된다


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
    assert sessions.move(created["session_id"], ("opened",), "opened") is False  # 복귀·열기도 만료 조건
    assert sessions.move(created["session_id"], ("opened",), "expired") is True


def _expire_before(monkeypatch, new: str):
    """전이 직전(인증 뒤)에 만료되는 상황: 해당 전이의 UPDATE 직전에 expires_at를 과거로 돌린다."""
    original = sessions.move

    def racing_move(session_id, expected, target, owner=None, **values):
        if target == new:
            _sql(EXPIRE_NOW, session_id)
        return original(session_id, expected, target, owner, **values)

    monkeypatch.setattr(api.sessions, "move", racing_move)


def test_expiry_between_auth_and_transition_ends_as_expired(partner, monkeypatch):
    """R7 F4: 인증은 통과했지만 전이 직전에 만료 → 410 SESSION_CLOSED(expired), 원장은 expired."""
    created = create_session(partner["key"]).json()
    _expire_before(monkeypatch, "opened")  # created → opened
    r = browser(created["session_token"]).get("/api/v1/session")
    assert r.status_code == 410 and parse_qs(urlsplit(r.json()["return_url"]).query)["photoguard_result"] == ["expired"]
    assert session_row(created["session_id"])["state"] == "expired"
    monkeypatch.undo()
    created = open_session(partner["key"])
    _expire_before(monkeypatch, "processing")  # opened → processing 선점
    r = complete(created["session_token"], ["k-1"])
    assert r.status_code == 410 and r.json()["code"] == "SESSION_CLOSED"
    assert session_row(created["session_id"])["state"] == "expired"
    assert not redis_client().exists(f"sess:{created['session_id']}")


def test_pre_send_revert_after_expiry_becomes_expired(partner, monkeypatch):
    """전송 전 실패(422)로 복귀하려는 순간 만료 → opened가 아니라 expired로 정리된다."""
    created = open_session(partner["key"])
    _expire_before(monkeypatch, "opened")  # processing → opened 복귀
    assert complete(created["session_token"], ["k-9"]).status_code == 422
    assert session_row(created["session_id"])["state"] == "expired"


def test_expiry_condition_uses_statement_time_not_transaction_start(partner):
    """R7 F4: 행 잠금을 기다리는 동안 만료되면 거부된다 (now()는 트랜잭션 시작 시각이라 통과시켰다)."""
    sid = open_session(partner["key"])["session_id"]
    pool = ThreadPoolExecutor(1)
    with admin_engine.connect() as conn, conn.begin():
        conn.execute(text("SELECT 1 FROM sessions WHERE id = :id FOR UPDATE"), {"id": sid})
        fut = pool.submit(sessions.move, sid, ("opened",), "processing", attempt_id="x")
        time.sleep(0.5)  # move의 UPDATE가 잠금을 기다리는 동안(트랜잭션은 이미 시작됨) 만료시킨다
        conn.execute(text(EXPIRE_NOW), {"id": sid})
    assert fut.result(timeout=10) is False
    pool.shutdown()
    assert session_row(sid)["state"] == "opened"


def test_stale_processing_converges_to_delivery_unknown(partner):
    """R7 F3: 프로세스 종료·DB 장애로 결과 기록이 안 된 processing은 처리 기한 뒤 delivery_unknown으로 수렴한다."""
    created = open_session(partner["key"])
    sid, token = created["session_id"], created["session_token"]
    force(sid, state="processing", attempt_id="dead")
    _sql(DEADLINE_AHEAD, sid)
    assert bearer(partner["key"]).get(f"/api/v1/sessions/{sid}").json()["state"] == "processing"  # 기한 전엔 그대로
    assert browser(token).get("/api/v1/session").status_code == 409
    _sql(DEADLINE_PASSED, sid)
    status = bearer(partner["key"]).get(f"/api/v1/sessions/{sid}").json()
    assert (status["state"], status["error_code"]) == ("delivery_unknown", "PROCESSING_INTERRUPTED")
    assert session_row(sid)["completed_at"] is not None and not redis_client().exists(f"sess:{sid}")
    r = browser(token).get("/api/v1/session")  # 다시 열지 않는다
    assert r.status_code == 410 and parse_qs(urlsplit(r.json()["return_url"]).query)["photoguard_result"] == ["delivery_unknown"]
    assert complete(token, ["k-1"]).status_code == 410


def test_stale_processing_with_null_deadline_converges_after_expiry(partner):
    """R8 F3: 기한 도입 전 행(processing_deadline NULL)도 영구 processing이 아니다 — 만료 + 90초 뒤 수렴. migrate는 백필한다."""
    created = open_session(partner["key"])
    sid, token = created["session_id"], created["session_token"]
    force(sid, state="processing", attempt_id="old", processing_deadline=None)
    assert bearer(partner["key"]).get(f"/api/v1/sessions/{sid}").json()["state"] == "processing"  # 만료 전엔 그대로
    _sql("UPDATE sessions SET expires_at = clock_timestamp() - interval '89 seconds' WHERE id = :id", sid)
    assert bearer(partner["key"]).get(f"/api/v1/sessions/{sid}").json()["state"] == "processing"  # 유예 90초 안
    _sql("UPDATE sessions SET expires_at = clock_timestamp() - interval '91 seconds' WHERE id = :id", sid)
    status = bearer(partner["key"]).get(f"/api/v1/sessions/{sid}").json()
    assert (status["state"], status["error_code"]) == ("delivery_unknown", "PROCESSING_INTERRUPTED")
    assert browser(token).get("/api/v1/session").status_code == 410
    other = open_session(partner["key"])["session_id"]
    force(other, state="processing", attempt_id="old", processing_deadline=None)
    cli.migrate(None)  # 백필: NULL 기한 → expires_at + 90초
    row = session_row(other)
    assert row["processing_deadline"] == row["expires_at"] + timedelta(seconds=90) and row["state"] == "processing"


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
    _sql(DEADLINE_AHEAD, sid)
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


def test_complete_attempts_limited_per_session_and_partner(partner, monkeypatch):
    """R7 F6: 유효 토큰으로 완료 검증 실패를 반복해도 세션당·제휴사당 상한에서 429."""
    monkeypatch.setattr(api, "COMPLETE_PER_SESSION", 3)
    created = open_session(partner["key"])
    sid, token = created["session_id"], created["session_token"]
    for _ in range(3):
        assert complete(token, ["k-9"]).status_code == 422
    r = complete(token, ["k-1"])
    assert r.status_code == 429 and r.json()["code"] == "RATE_LIMITED"
    assert session_row(sid)["state"] == "opened"
    monkeypatch.setattr(api, "COMPLETE_PER_PARTNER", 3)  # 위 3회(세션 제한에 걸린 4번째는 제휴사 카운터 전)로 소진됐다
    r = complete(open_session(partner["key"])["session_token"], ["k-1"])
    assert r.status_code == 429 and r.json()["code"] == "RATE_LIMITED"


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


def test_exposure_rules_enforced_before_any_delivery(partner, callback_server, monkeypatch):
    monkeypatch.setattr(api, "COMPLETE_PER_SESSION", 20)  # 아래 11회 시도는 세션당 완료 시도 상한(10) 밖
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


def test_partner_upload_cap_is_per_tenant(partner):
    """보안점검 2026-10-27: 제휴사별 동시 업로드 상한. 한 제휴사가 상한에 닿아도 다른 제휴사는 영향이 없고,
    상한에 걸린 완료는 503 BUSY 뒤 세션이 opened로 복귀한다."""
    from app.core import upload
    from tests.conftest import complete, new_partner, session_row

    held = [upload.PartnerUploadSlot(partner["id"]) for _ in range(upload.PER_PARTNER_UPLOADS)]
    assert all(slot._acquire() for slot in held)  # A가 상한까지 점유
    assert upload.PartnerUploadSlot(partner["id"])._acquire() is False  # 상한 초과는 즉시 거부
    try:
        other = new_partner(callback=partner["callback"], name="다른회사")
        mine = open_session(partner["key"])
        r = complete(mine["session_token"], ["k-1"])
        assert r.status_code == 503 and r.json()["code"] == "BUSY"
        assert session_row(mine["session_id"])["state"] == "opened"  # 전송 전 실패 → 재시도 가능
        theirs = open_session(other["key"])
        assert complete(theirs["session_token"], ["k-1"]).status_code == 200  # 다른 테넌트는 정상
    finally:
        for slot in held:
            slot._release()
    assert complete(mine["session_token"], ["k-1"]).status_code == 200  # 해제 뒤 A도 정상
    assert not redis_client().keys("upload-partner:*")  # 마지막 해제 뒤 카운터 키가 남지 않는다


def test_finished_session_tokens_do_not_consume_partner_complete_budget(partner, callback_server, monkeypatch):
    done = open_session(partner["key"])
    assert complete(done["session_token"], ["k-1"]).json()["result"] == "delivered"
    monkeypatch.setattr(api, "COMPLETE_PER_PARTNER", 3)
    for _ in range(5):
        assert complete(done["session_token"], ["k-1"]).status_code == 410
    victim = open_session(partner["key"])
    assert complete(victim["session_token"], ["k-1"]).status_code == 200


def test_busy_rejection_refunds_session_complete_budget(partner, callback_server, monkeypatch):
    from app.core import jobs
    from app.core.errors import Busy

    monkeypatch.setattr(api, "COMPLETE_PER_SESSION", 2)
    real = jobs.normalize_isolated

    def busy(*args, **kwargs):
        raise Busy()

    monkeypatch.setattr(jobs, "normalize_isolated", busy)
    created = open_session(partner["key"])
    for _ in range(3):
        assert complete(created["session_token"], ["k-1"]).status_code == 503
    monkeypatch.setattr(jobs, "normalize_isolated", real)
    r = complete(created["session_token"], ["k-1"])
    assert r.status_code == 200 and r.json()["result"] == "delivered", r.text


def test_losing_the_open_to_processing_race_is_not_charged(partner, callback_server, monkeypatch):
    monkeypatch.setattr(api, "COMPLETE_PER_PARTNER", 1)
    real_move = sessions.move
    lost = {"once": True}

    def move(session_id, expected, new, *args, **kwargs):
        if lost["once"] and expected == ("opened",) and new == "processing":
            lost["once"] = False
            return False
        return real_move(session_id, expected, new, *args, **kwargs)

    monkeypatch.setattr(sessions, "move", move)
    created = open_session(partner["key"])
    assert complete(created["session_token"], ["k-1"]).status_code == 409
    r = complete(created["session_token"], ["k-1"])
    assert r.status_code == 200 and r.json()["result"] == "delivered", r.text


def test_partner_limit_rejection_refunds_session_budget(partner, callback_server, monkeypatch):
    monkeypatch.setattr(api, "COMPLETE_PER_SESSION", 2)
    monkeypatch.setattr(api, "COMPLETE_PER_PARTNER", 0)
    created = open_session(partner["key"])
    for _ in range(3):
        r = complete(created["session_token"], ["k-1"])
        assert r.status_code == 429 and r.json()["code"] == "RATE_LIMITED"
    assert session_row(created["session_id"])["state"] == "opened"
    monkeypatch.setattr(api, "COMPLETE_PER_PARTNER", 300)
    r = complete(created["session_token"], ["k-1"])
    assert r.status_code == 200 and r.json()["result"] == "delivered", r.text

