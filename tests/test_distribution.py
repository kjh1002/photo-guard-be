"""distribution·verdict·notification 시험 (상세설계 §5 경쟁 훅, §6, §3 권한표).

사진·버전·객체·스냅샷은 관리자 계정으로 직접 만든다 (photo-service에 의존하지 않음).
경쟁 시나리오는 ③ 렌더링과 ④ 승인 사이 훅에서 다른 흐름의 결과 상태를 커밋해 재현한다.
"""

import io
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from PIL import Image
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.storage import object_store
from app.models import ClassTeacher, DistToken, Notification, Photo, PhotoVersion, StoredObject, VersionChild
from photoguard.marking import format_token
from tests.conftest import admin_engine
from tests.test_identity import _invite, _register

dist = pytest.importorskip("app.services.distribution")


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), (40, 120, 200)).save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _uid(login_id: str) -> uuid.UUID:
    with admin_engine.connect() as conn:
        return conn.execute(text("SELECT id FROM identity.users WHERE login_id = :l"), {"l": login_id}).scalar_one()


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
        return conn.execute(text(
            "UPDATE consent.child_consent_state SET effective = true, version = version + 1 "
            "WHERE child_id = :c RETURNING version"), {"c": child_id}).scalar_one()


def _guardian(api, t, class_id, alias="하늘"):
    child, inv = _invite(t, class_id, alias)
    g, r, login_id = _register(api, inv["code"])
    assert r.status_code == 201
    link = [x for x in t.get(f"/api/identity/classes/{class_id}/guardian-links").json() if x["child_id"] == child][0]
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
    assert len({t.token for t in _tokens(scene["photo"])}) == 2  # 요청마다 새 번호


def test_album_lists_minimal_fields_and_blocked_placeholder(scene):
    blocked = _photo(scene["class_a"], {}, status="blocked")
    _photo(scene["class_a"], {}, days=-1)  # 공유 기간 만료 → 목록·배포 모두 제외
    _photo(scene["class_a"], {}, status="deleting")
    album = scene["g"].get(f"/api/distribution/classes/{scene['class_a']}/album").json()
    assert {a["photo_id"]: a["status"] for a in album} == {scene["photo"]: "active", blocked: "blocked"}
    assert all(set(a) == {"photo_id", "status", "created_at"} for a in album)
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
        "UPDATE consent.child_consent_state SET effective = false, version = version + 1 WHERE child_id = :child",
        "UPDATE photo.photos SET status = 'blocked', revision = revision + 1 WHERE id = :photo",
    ],
    "report": [
        "INSERT INTO photo.reports (id, photo_id, class_id, reporter_id, kind, created_at) "
        "VALUES (gen_random_uuid(), :photo, :class, :guardian, 'looks_wrong', now())",
        "UPDATE photo.photos SET status = 'blocked', blocked_reason = 'report', revision = revision + 1 WHERE id = :photo",
    ],
    "delete": ["UPDATE photo.photos SET status = 'deleting', revision = revision + 1 WHERE id = :photo"],
    "link_revoked": [
        "UPDATE identity.guardian_links SET status = 'revoked', decided_at = now() WHERE id = :link",
        "UPDATE consent.child_consent_state SET effective = false, version = version + 1 WHERE child_id = :child",
    ],
    "class_closed": ["UPDATE identity.classes SET status = 'closed' WHERE id = :class"],
    "account_disabled": ["UPDATE identity.users SET status = 'disabled', auth_version = auth_version + 1 WHERE id = :guardian"],
    "share_expired": ["UPDATE photo.photos SET share_ends_at = now() - interval '1 second' WHERE id = :photo"],
    # 철회 후 재동의: 유효 동의는 참이지만 버전이 바뀌어 옛 버전은 되살아나지 않는다 (I2)
    "regranted": ["UPDATE consent.child_consent_state SET effective = true, version = version + 2 WHERE child_id = :child"],
}


def _hook_commit(monkeypatch, fn):
    calls = []

    def hook():
        calls.append(1)
        fn()

    monkeypatch.setattr(dist, "_before_approve", hook)
    return calls


@pytest.mark.parametrize("race", sorted(RACES))
def test_change_committed_before_approval_refuses_image(scene, monkeypatch, race):
    params = {"child": scene["child"], "photo": scene["photo"], "class": scene["class_a"], "link": scene["link"],
              "guardian": str(_uid(scene["guardian_login"]))}

    def commit():
        with admin_engine.begin() as conn:
            for sql in RACES[race]:
                conn.execute(text(sql), params)

    calls = _hook_commit(monkeypatch, commit)
    r = _img(scene["g"], scene["photo"])
    assert calls and r.status_code == 404
    assert r.headers["content-type"].startswith("application/json")  # 이미지 바이트 없음 (I3)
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

    _hook_commit(monkeypatch, republish)
    assert _img(scene["g"], scene["photo"]).status_code == 404
    [tok] = _tokens(scene["photo"])
    assert tok.approved_at is None
    monkeypatch.setattr(dist, "_before_approve", None)
    assert _img(scene["g"], scene["photo"]).status_code == 200  # 새 버전은 정상 배포


def test_token_unique_collision_retries_in_new_transaction(scene, monkeypatch):
    taken = bytes.fromhex("00112233445566ff")
    with Session(admin_engine) as db, db.begin():
        photo = db.get(Photo, uuid.UUID(scene["photo"]))
        db.add(DistToken(token=taken, class_id=photo.class_id, photo_id=photo.id, version_id=photo.current_version_id,
                         recipient_user_id=_uid("teacher-a"), purpose="class_share"))
    fresh = bytes.fromhex("aabbccddeeff0011")
    seq = iter([taken, taken, fresh])
    monkeypatch.setattr(dist, "new_token", lambda: next(seq))
    assert _img(scene["g"], scene["photo"]).status_code == 200
    mine = [t for t in _tokens(scene["photo"]) if t.recipient_user_id == _uid(scene["guardian_login"])]
    assert [t.token for t in mine] == [fresh] and mine[0].approved_at is not None

    monkeypatch.setattr(dist, "new_token", lambda: taken)
    assert _img(scene["g"], scene["photo"]).status_code == 503  # 3회 모두 충돌


def test_render_slots_exhausted_is_503(scene, monkeypatch):
    import threading

    monkeypatch.setattr(dist, "_RENDER_SLOTS", threading.BoundedSemaphore(1))
    assert dist._RENDER_SLOTS.acquire(blocking=False)
    assert _img(scene["g"], scene["photo"]).status_code == 503


# ---------------------------------------------------------------- verdict (출처 조회)


def _lookup(client, class_id, photo_id, token, reason="외부 유출 확인 요청"):
    return client.post("/api/verdict/lookup",
                       json={"class_id": class_id, "photo_id": photo_id, "token": token, "reason": reason})


def _audit_count():
    with admin_engine.connect() as conn:
        return conn.execute(text("SELECT count(*) FROM audit.access_logs WHERE action = 'provenance_lookup'")).scalar()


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
    unknown = _lookup(issued["t"], issued["class_a"], issued["photo"], "0000-0000-0000-0000")
    # 미승인 발급(경쟁으로 승인 실패) 행은 조회 대상이 아니다
    with admin_engine.begin() as conn:
        conn.execute(text("UPDATE dist.tokens SET approved_at = NULL"))
    unapproved = _lookup(issued["t"], issued["class_a"], issued["photo"], issued["token"])
    for r in (wrong_photo, unknown, unapproved):
        assert r.status_code == 200 and r.json() == {"result": "unknown", "notice": "누가 퍼뜨렸는지를 알려주는 것은 아니에요"}
    assert _audit_count() == 3
    with admin_engine.connect() as conn:
        row = conn.execute(text("SELECT actor_id, reason, target_id FROM audit.access_logs WHERE action = 'provenance_lookup' LIMIT 1")).one()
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
    with admin_engine.connect() as conn:
        assert conn.execute(text("SELECT read_at FROM audit.notifications WHERE id = :i"), {"i": theirs.id}).scalar() is None


def test_guardian_has_no_notifications(api, scene):
    assert scene["g"].get("/api/notification/notifications").status_code == 404
