"""distribution·verdict·notification 시험 (상세설계 §5 경쟁, §6, §3 권한표).

사진·버전·객체·스냅샷은 관리자 계정으로 직접 만든다 (photo-service에 의존하지 않음).
경쟁 시나리오는 두 가지로 재현한다.
- ③ 렌더링 직후(_render_marked 감싸기)에 다른 흐름의 결과 상태를 커밋 → ④ 승인 거부
- 다른 연결이 학급 잠금을 실제로 쥔 동안 요청이 lock_class에서 기다리게 한 뒤 변경 커밋 → 직렬화 증명
운영 코드에는 시험용 훅을 두지 않는다.
"""

import asyncio
import io
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from PIL import Image
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.storage import object_store
from app.models import (
    AccessLog,
    ClassTeacher,
    DistToken,
    Notification,
    Photo,
    PhotoVersion,
    StoredObject,
    User,
    VersionChild,
)
from photoguard.marking import format_token
from tests.conftest import admin_engine
from tests.locks import class_locked, in_thread, wait_for_lock_waiter
from tests.test_identity import _invite, _register

dist = pytest.importorskip("app.services.distribution")
verdict = pytest.importorskip("app.services.verdict")

# 시험 데이터 강제용 고정 SQL (바인딩만 사용)
_GRANT = text(
    "UPDATE consent.child_consent_state SET effective = true, version = version + 1 WHERE child_id = :c RETURNING version"
)
_EXPIRE_SOON = text(
    "UPDATE photo.photos SET share_ends_at = clock_timestamp() + interval '1500 milliseconds' WHERE id = :photo"
)
_UNAPPROVE_ALL = text("UPDATE dist.tokens SET approved_at = NULL")
_REVOKE_PROVENANCE = text(
    "UPDATE identity.class_teachers SET can_lookup_provenance = false WHERE class_id = :class AND teacher_id = :teacher"
)
_DISABLE_USER = text("UPDATE identity.users SET status = 'disabled', auth_version = auth_version + 1 WHERE id = :user")


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), (40, 120, 200)).save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _uid(login_id: str) -> uuid.UUID:
    with Session(admin_engine) as db:
        return db.execute(select(User.id).where(User.login_id == login_id)).scalar_one()


def _count(stmt) -> int:
    with Session(admin_engine) as db:
        return db.execute(stmt).scalar_one()


def _add_version(db: Session, photo: Photo, snapshot: dict, version_no: int) -> PhotoVersion:
    obj = StoredObject(class_id=photo.class_id, state="active")
    db.add(obj)
    db.flush()
    object_store().put(obj.id, _jpeg())
    v = PhotoVersion(photo_id=photo.id, class_id=photo.class_id, version_no=version_no, object_id=obj.id, width=800,
                     height=600, reviewer_id=photo.created_by, full_review_confirmed=True,
                     no_exposed_confirmed=not snapshot, input_metadata_found=False)
    db.add(v)
    db.flush()
    db.add_all([VersionChild(version_id=v.id, child_id=c, class_id=photo.class_id, consent_version=n)
                for c, n in snapshot.items()])
    photo.current_version_id = v.id
    return v


def _photo(class_id, snapshot: dict, *, status="active", days=30) -> str:
    with Session(admin_engine) as db, db.begin():
        photo = Photo(class_id=uuid.UUID(class_id), status=status, created_by=_uid("teacher-a"),
                      share_ends_at=datetime.now(UTC) + timedelta(days=days))
        db.add(photo)
        db.flush()
        _add_version(db, photo, snapshot, 1)
        return str(photo.id)


def _grant(child_id) -> int:
    """보호자 동의 결과 상태(유효 동의, version+1)를 커밋하고 새 버전을 돌려준다."""
    with admin_engine.begin() as conn:
        return conn.execute(_GRANT, {"c": child_id}).scalar_one()


def _guardian(api, t, class_id, alias="하늘"):
    child, inv = _invite(t, class_id, alias)
    _g, r, login_id = _register(api, inv["code"])
    assert r.status_code == 201
    link = next(x for x in t.get(f"/api/identity/classes/{class_id}/guardian-links").json() if x["child_id"] == child)
    assert t.post(f"/api/identity/guardian-links/{link['link_id']}/decision", json={"decision": "verify"}).status_code == 200
    return api().login(login_id), child, link["link_id"], login_id


@pytest.fixture
def scene(api, world):
    t = api().login("teacher-a")
    g, child, link_id, login_id = _guardian(api, t, world["class_a"])
    version = _grant(child)
    photo = _photo(world["class_a"], {child: version})
    return {**world, "t": t, "g": g, "child": child, "link": link_id, "guardian_login": login_id, "photo": photo}


def _tokens(photo_id):
    with Session(admin_engine) as db:
        return db.execute(select(DistToken).where(DistToken.photo_id == uuid.UUID(photo_id))).scalars().all()


def _img(client, photo_id, size="thumb"):
    return client.get(f"/api/distribution/photos/{photo_id}/image", params={"size": size})


# ---------------------------------------------------------------- 정상 흐름


def test_guardian_gets_marked_image_and_approved_token(scene):
    r = _img(scene["g"], scene["photo"], "full")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "image/jpeg"
    assert r.headers["cache-control"] == "no-store, private"
    assert r.headers["content-disposition"] == 'attachment; filename="photo.jpg"'
    assert r.headers["x-content-type-options"] == "nosniff"
    assert Image.open(io.BytesIO(r.content)).size == (800, 600)
    assert r.content != _jpeg()  # 공통본이 아니다
    [tok] = _tokens(scene["photo"])
    assert tok.approved_at is not None and tok.recipient_user_id == _uid(scene["guardian_login"])
    assert Image.open(io.BytesIO(_img(scene["g"], scene["photo"]).content)).size == (480, 360)


def test_approved_token_is_reused_per_recipient_and_version(scene):
    """같은 (버전, 수령자, 목적)은 승인된 발급 행 하나를 재사용한다 — 요청마다 행이 늘지 않고 번호가 같다 (OWASP A04)."""
    first = _img(scene["g"], scene["photo"], "full")
    assert first.status_code == 200
    [tok] = _tokens(scene["photo"])
    for size in ("thumb", "full", "thumb"):
        assert _img(scene["g"], scene["photo"], size).status_code == 200
    assert [(t.id, t.token, t.approved_at) for t in _tokens(scene["photo"])] == [(tok.id, tok.token, tok.approved_at)]
    assert _img(scene["g"], scene["photo"], "full").content == first.content  # 같은 번호 → 같은 배포본
    # 다른 수령자(담임)는 자기 번호를 따로 받는다
    assert _img(scene["t"], scene["photo"]).status_code == 200
    assert len({t.token for t in _tokens(scene["photo"])}) == 2


def test_album_lists_minimal_fields_and_blocked_placeholder(scene):
    blocked = _photo(scene["class_a"], {}, status="blocked")
    _photo(scene["class_a"], {}, days=-1)  # 공유 기간 만료 → 목록·배포 모두 제외
    _photo(scene["class_a"], {}, status="deleting")
    album = scene["g"].get(f"/api/distribution/classes/{scene['class_a']}/album").json()
    assert {a["photo_id"]: a["status"] for a in album} == {scene["photo"]: "active", blocked: "blocked"}
    assert all(set(a) == {"photo_id", "scope", "status", "created_at"} for a in album)
    assert _img(scene["g"], blocked).status_code == 404


def test_expired_share_is_blocked(scene):
    expired = _photo(scene["class_a"], {}, days=-1)
    assert _img(scene["g"], expired).status_code == 404
    assert _img(scene["t"], expired).status_code == 404


def test_other_class_guardian_and_pending_guardian_get_404(api, scene):
    tb = api().login("teacher-b")
    other, *_ = _guardian(api, tb, scene["class_b"], alias="별")
    assert _img(other, scene["photo"]).status_code == 404
    assert other.get(f"/api/distribution/classes/{scene['class_a']}/album").status_code == 404
    assert _img(tb, scene["photo"]).status_code == 404

    _, inv = _invite(scene["t"], scene["class_a"], alias="구름")
    pending, r, _ = _register(api, inv["code"])
    assert r.status_code == 201
    assert _img(pending, scene["photo"]).status_code == 404
    assert pending.get(f"/api/distribution/classes/{scene['class_a']}/album").status_code == 404
    assert len(_tokens(scene["photo"])) == 0


def test_not_consented_snapshot_is_refused_and_album_shows_blocked(scene):
    # 관계 확인 등으로 동의 버전이 바뀌었는데 사진 상태는 그대로인 경우 → 스냅샷 불일치
    _grant(scene["child"])
    assert _img(scene["g"], scene["photo"]).status_code == 404
    album = scene["g"].get(f"/api/distribution/classes/{scene['class_a']}/album").json()
    assert album[0]["status"] == "blocked"


# ---------------------------------------------------------------- 경쟁: ③과 ④ 사이에 커밋 (상세설계 §5)

RACES = {
    "withdrawal": [
        text("UPDATE consent.child_consent_state SET effective = false, version = version + 1 WHERE child_id = :child"),
        text("UPDATE photo.photos SET status = 'blocked', revision = revision + 1 WHERE id = :photo"),
    ],
    "report": [
        text("INSERT INTO photo.reports (id, photo_id, class_id, reporter_id, kind, created_at) "
             "VALUES (gen_random_uuid(), :photo, :class, :guardian, 'looks_wrong', now())"),
        text("UPDATE photo.photos SET status = 'blocked', blocked_reason = 'report', revision = revision + 1 "
             "WHERE id = :photo"),
    ],
    "delete": [text("UPDATE photo.photos SET status = 'deleting', revision = revision + 1 WHERE id = :photo")],
    "link_revoked": [
        text("UPDATE identity.guardian_links SET status = 'revoked', decided_at = now() WHERE id = :link"),
        text("UPDATE consent.child_consent_state SET effective = false, version = version + 1 WHERE child_id = :child"),
    ],
    "class_closed": [text("UPDATE identity.classes SET status = 'closed' WHERE id = :class")],
    "account_disabled": [
        text("UPDATE identity.users SET status = 'disabled', auth_version = auth_version + 1 WHERE id = :guardian")
    ],
    "share_expired": [text("UPDATE photo.photos SET share_ends_at = now() - interval '1 second' WHERE id = :photo")],
    # 철회 후 재동의: 유효 동의는 참이지만 버전이 바뀌어 옛 버전은 되살아나지 않는다 (I2)
    "regranted": [
        text("UPDATE consent.child_consent_state SET effective = true, version = version + 2 WHERE child_id = :child")
    ],
}


def _params(scene) -> dict:
    return {"child": scene["child"], "photo": scene["photo"], "class": scene["class_a"], "link": scene["link"],
            "guardian": str(_uid(scene["guardian_login"]))}


def _after_render(monkeypatch, fn):
    """③ 렌더링이 끝난 직후(④ 승인 전)에 fn을 실행한다. 운영 코드의 훅이 아니라 시험에서 함수를 감싼다."""
    calls = []
    original = dist._render_marked

    def wrapper(*args, **kwargs):
        out = original(*args, **kwargs)
        calls.append(1)
        fn()
        return out

    monkeypatch.setattr(dist, "_render_marked", wrapper)
    return calls


def _commit_race(scene, race):
    def commit():
        with admin_engine.begin() as conn:
            for stmt in RACES[race]:
                conn.execute(stmt, _params(scene))

    return commit


def _assert_no_image(r, status=404):
    assert r.status_code == status
    assert r.headers["content-type"].startswith("application/json")  # 이미지 바이트 없음 (I3)
    assert b"\xff\xd8" not in r.content


@pytest.mark.parametrize("race", sorted(RACES))
def test_change_committed_before_approval_refuses_image(scene, monkeypatch, race):
    calls = _after_render(monkeypatch, _commit_race(scene, race))
    r = _img(scene["g"], scene["photo"])
    assert calls
    _assert_no_image(r)
    [tok] = _tokens(scene["photo"])
    assert tok.approved_at is None


@pytest.mark.parametrize("race", ["withdrawal", "account_disabled", "share_expired"])
def test_reused_token_still_passes_full_recheck(scene, monkeypatch, race):
    """재사용 경로에도 승인 UPDATE만 없을 뿐 ④ 재검사는 그대로 적용된다."""
    assert _img(scene["g"], scene["photo"]).status_code == 200
    [tok] = _tokens(scene["photo"])
    calls = _after_render(monkeypatch, _commit_race(scene, race))
    r = _img(scene["g"], scene["photo"])
    assert calls
    _assert_no_image(r)
    assert [(t.id, t.approved_at) for t in _tokens(scene["photo"])] == [(tok.id, tok.approved_at)]


@pytest.mark.parametrize("race", ["withdrawal", "link_revoked", "account_disabled"])
def test_change_committed_while_request_waits_for_class_lock(scene, race):
    """다른 연결이 학급 잠금을 쥐고 있는 동안 요청이 ④ lock_class에서 기다리다가, 잠금을 쥔 쪽이 변경을 커밋하면
    요청은 커밋된 상태를 다시 읽고 거부해야 한다 (I1 — 잠금이 없으면 이 시험은 대기 확인 단계에서 실패한다)."""
    with class_locked(scene["class_a"]) as conn:
        result = in_thread(lambda: _img(scene["g"], scene["photo"]))
        wait_for_lock_waiter("svc_distribution")
        for stmt in RACES[race]:
            conn.execute(stmt, _params(scene))
        time.sleep(0.2)  # 커밋 전 잠시 더 쥐고 있어도 요청은 기다린다
    _assert_no_image(result())
    [tok] = _tokens(scene["photo"])
    assert tok.approved_at is None


def test_share_expires_while_waiting_for_class_lock(scene):
    """만료 직전에 시작한 요청이 잠금을 기다리는 사이 공유기간이 지나면 승인하지 않는다 (R4-F4: now()는 트랜잭션
    시작 시각이라 대기 후에도 참일 수 있다 → clock_timestamp()로 판정)."""
    with admin_engine.begin() as conn:
        conn.execute(_EXPIRE_SOON, {"photo": scene["photo"]})
    expires = time.monotonic() + 1.5
    with class_locked(scene["class_a"]):
        result = in_thread(lambda: _img(scene["g"], scene["photo"]))
        wait_for_lock_waiter("svc_distribution")
        time.sleep(max(0.0, expires - time.monotonic()) + 0.3)  # 잠금을 쥔 채 만료 경계를 넘긴다
    _assert_no_image(result())
    [tok] = _tokens(scene["photo"])
    assert tok.approved_at is None


def test_approval_commit_failure_sends_no_bytes(scene, monkeypatch):
    """승인 커밋이 실패하면 렌더된 버퍼를 보내지 않는다 (I3)."""
    rendered = threading.Event()
    _after_render(monkeypatch, rendered.set)

    def fail_commit(session):
        if rendered.is_set():
            raise OperationalError("COMMIT", None, ConnectionError("simulated commit failure"))

    event.listen(Session, "before_commit", fail_commit)
    try:
        r = _img(scene["g"], scene["photo"])
    finally:
        event.remove(Session, "before_commit", fail_commit)
    assert rendered.is_set()
    _assert_no_image(r, 500)
    [tok] = _tokens(scene["photo"])
    assert tok.approved_at is None


def test_republish_between_render_and_approval_refuses_old_version(scene, monkeypatch):
    def republish():
        with Session(admin_engine) as db, db.begin():
            photo = db.get(Photo, uuid.UUID(scene["photo"]))
            old = photo.current_version_id
            db.get(PhotoVersion, old).status = "superseded"
            _add_version(db, photo, {}, 2)
            photo.revision += 1

    original = dist._render_marked
    _after_render(monkeypatch, republish)
    _assert_no_image(_img(scene["g"], scene["photo"]))
    [tok] = _tokens(scene["photo"])
    assert tok.approved_at is None
    monkeypatch.setattr(dist, "_render_marked", original)
    assert _img(scene["g"], scene["photo"]).status_code == 200  # 새 버전은 정상 배포


def test_token_unique_collision_retries_in_new_transaction(scene, monkeypatch):
    taken, fresh = dist.new_token(), dist.new_token()
    with Session(admin_engine) as db, db.begin():
        photo = db.get(Photo, uuid.UUID(scene["photo"]))
        db.add(DistToken(token=taken, class_id=photo.class_id, photo_id=photo.id, version_id=photo.current_version_id,
                         recipient_user_id=_uid("teacher-a"), purpose="class_share"))
    monkeypatch.setattr(dist, "new_token", lambda: taken)
    assert _img(scene["g"], scene["photo"]).status_code == 503  # 3회 모두 충돌

    seq = iter([taken, taken, fresh])
    monkeypatch.setattr(dist, "new_token", lambda: next(seq))
    assert _img(scene["g"], scene["photo"]).status_code == 200
    mine = [t for t in _tokens(scene["photo"]) if t.recipient_user_id == _uid(scene["guardian_login"])]
    assert [t.token for t in mine] == [fresh] and mine[0].approved_at is not None


def test_render_slots_exhausted_is_503(scene, monkeypatch):
    monkeypatch.setattr(dist, "_RENDER_SLOTS", threading.BoundedSemaphore(1))
    assert dist._RENDER_SLOTS.acquire(blocking=False)
    assert _img(scene["g"], scene["photo"]).status_code == 503


def test_send_slots_bound_in_flight_responses(scene, monkeypatch):
    """진행 중인 이미지 응답 상한(R4-F6): 가득 차면 렌더·발급 전에 503, 전송·거부가 끝나면 슬롯을 돌려준다."""
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(dist, "_SEND_SLOTS", slots)
    assert slots.acquire(blocking=False)
    assert _img(scene["g"], scene["photo"]).status_code == 503
    assert _tokens(scene["photo"]) == []
    slots.release()

    assert _img(scene["g"], scene["photo"], "full").status_code == 200
    assert _img(scene["g"], str(uuid.uuid4())).status_code == 404
    assert slots.acquire(blocking=False)  # 성공·거부 응답 모두 슬롯을 반환했다
    slots.release()


def _run_response(jpeg: bytes, send_delay: float) -> list[dict]:
    sent: list[dict] = []

    async def send(message):
        sent.append(message)
        await asyncio.sleep(send_delay)

    async def receive():
        await asyncio.sleep(60)
        return {"type": "http.disconnect"}

    asyncio.run(dist._ImageResponse(jpeg)({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send))
    return [m for m in sent if m["type"] == "http.response.body"]


def test_image_response_chunks_deadline_and_slot_release(monkeypatch):
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(dist, "_SEND_SLOTS", slots)
    data = bytes(range(256)) * (5 * dist._SEND_CHUNK // 256 + 7)

    assert slots.acquire(blocking=False)
    bodies = _run_response(data, 0)
    assert all(len(m["body"]) <= dist._SEND_CHUNK for m in bodies)
    assert b"".join(bytes(m["body"]) for m in bodies) == data and bodies[-1]["more_body"] is False
    assert slots.acquire(blocking=False)  # 전송 완료 → 반환

    monkeypatch.setattr(dist, "_SEND_DEADLINE_S", 0.15)
    bodies = _run_response(data, 0.1)  # 느린 수신자: 조각 하나에 0.1초
    assert len(bodies) < 3 and all(m.get("more_body") for m in bodies)  # 전체 전송 상한에서 끊는다
    assert slots.acquire(blocking=False)  # 시간 초과 → 반환
    slots.release()


# ---------------------------------------------------------------- verdict (출처 조회)


def _lookup(client, class_id, photo_id, token, reason="외부 유출 확인 요청"):
    return client.post("/api/verdict/lookup",
                       json={"class_id": class_id, "photo_id": photo_id, "token": token, "reason": reason})


def _audit_count():
    return _count(select(func.count()).select_from(AccessLog).where(AccessLog.action == "provenance_lookup"))


@pytest.fixture
def issued(scene):
    assert _img(scene["g"], scene["photo"]).status_code == 200
    [tok] = _tokens(scene["photo"])
    return {**scene, "token": format_token(tok.token)}


def test_designated_teacher_match(issued):
    r = _lookup(issued["t"], issued["class_a"], issued["photo"], issued["token"])
    body = r.json()
    assert r.status_code == 200 and body["result"] == "match"
    assert body["recipient"] == {"display_name": "보호자", "child_aliases": ["하늘"]}
    assert body["version_no"] == 1 and body["notice"] == "누가 퍼뜨렸는지를 알려주는 것은 아니에요"
    assert _lookup(issued["t"], issued["class_a"], issued["photo"], issued["token"].replace("-", "")).json()["result"] == "match"
    assert _audit_count() == 2


def test_no_match_cases_are_indistinguishable(issued):
    other_photo = _photo(issued["class_a"], {})
    wrong_photo = _lookup(issued["t"], issued["class_a"], other_photo, issued["token"])
    unknown = _lookup(issued["t"], issued["class_a"], issued["photo"], format_token(bytes(8)))
    # 미승인 발급(경쟁으로 승인 실패) 행은 조회 대상이 아니다
    with admin_engine.begin() as conn:
        conn.execute(_UNAPPROVE_ALL)
    unapproved = _lookup(issued["t"], issued["class_a"], issued["photo"], issued["token"])
    for r in (wrong_photo, unknown, unapproved):
        assert r.status_code == 200 and r.json() == {"result": "unknown", "notice": "누가 퍼뜨렸는지를 알려주는 것은 아니에요"}
    assert _audit_count() == 3
    with Session(admin_engine) as db:
        row = db.execute(select(AccessLog.actor_id, AccessLog.reason)
                         .where(AccessLog.action == "provenance_lookup").limit(1)).one()
    assert row.reason == "외부 유출 확인 요청" and row.actor_id == _uid("teacher-a")


def test_lookup_requires_designated_teacher_of_that_class(api, issued):
    # 같은 반 담임이지만 출처 조회 권한이 없는 교사
    with Session(admin_engine) as db, db.begin():
        db.add(ClassTeacher(class_id=uuid.UUID(issued["class_a"]), teacher_id=_uid("teacher-b")))
    tb = api().login("teacher-b")
    assert _lookup(tb, issued["class_a"], issued["photo"], issued["token"]).status_code == 404
    # 다른 반 학급 ID로 조회 (지정 교사지만 담당 학급 아님)
    assert _lookup(issued["t"], issued["class_b"], issued["photo"], issued["token"]).status_code == 404
    assert _lookup(issued["g"], issued["class_a"], issued["photo"], issued["token"]).status_code == 404
    assert _audit_count() == 0


@pytest.mark.parametrize("change", ["designation_revoked", "account_disabled"])
def test_lookup_rechecks_designation_under_lock(issued, monkeypatch, change):
    """요청 인증 후 출처조회 지정 회수·계정 비활성화가 커밋되면 조회하지 않는다 (R4-F3: 잠금 아래 현재 권한 재확인)."""
    teacher = _uid("teacher-a")
    stmt, params = {
        "designation_revoked": (_REVOKE_PROVENANCE, {"class": issued["class_a"], "teacher": teacher}),
        "account_disabled": (_DISABLE_USER, {"user": teacher}),
    }[change]
    original = verdict.rate_limit

    def commit_then_rate_limit(*args):
        with admin_engine.begin() as conn:
            conn.execute(stmt, params)
        original(*args)

    monkeypatch.setattr(verdict, "rate_limit", commit_then_rate_limit)
    r = _lookup(issued["t"], issued["class_a"], issued["photo"], issued["token"])
    assert r.status_code == 404 and "보호자" not in r.text
    assert _audit_count() == 0


def test_lookup_input_validation(issued):
    assert _lookup(issued["t"], issued["class_a"], issued["photo"], "0123-4567-89AB-CDEG").status_code == 422
    assert _lookup(issued["t"], issued["class_a"], issued["photo"], issued["token"], reason="    짧음  ").status_code == 422
    r = issued["t"].post("/api/verdict/lookup", json={"class_id": issued["class_a"], "photo_id": issued["photo"],
                                                      "token": issued["token"], "reason": "사유 입력함", "recipient": "x"})
    assert r.status_code == 422


# ---------------------------------------------------------------- notification


def test_notifications_own_only(api, world):
    ta, tb = _uid("teacher-a"), _uid("teacher-b")
    with Session(admin_engine, expire_on_commit=False) as db, db.begin():
        mine = Notification(class_id=uuid.UUID(world["class_a"]), recipient_user_id=ta, kind="photo_reported")
        theirs = Notification(class_id=uuid.UUID(world["class_b"]), recipient_user_id=tb, kind="consent_withdrawn")
        db.add_all([mine, theirs])
    a = api().login("teacher-a")
    rows = a.get("/api/notification/notifications").json()
    assert [r["id"] for r in rows] == [str(mine.id)] and rows[0]["read_at"] is None
    assert set(rows[0]) == {"id", "kind", "photo_id", "child_id", "created_at", "read_at"}
    assert a.post(f"/api/notification/notifications/{theirs.id}/read").status_code == 404
    assert a.post(f"/api/notification/notifications/{uuid.uuid4()}/read").status_code == 404
    assert a.post(f"/api/notification/notifications/{mine.id}/read").status_code == 200
    assert a.get("/api/notification/notifications").json()[0]["read_at"] is not None
    with Session(admin_engine) as db:
        assert db.execute(select(Notification.read_at).where(Notification.id == theirs.id)).scalar_one() is None


def test_guardian_has_no_notifications(api, scene):
    assert scene["g"].get("/api/notification/notifications").status_code == 404
