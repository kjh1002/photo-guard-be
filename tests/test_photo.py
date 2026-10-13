"""photo-service 통합시험 (상세설계 §3·§5·§10·§11·§14)."""

import asyncio
import io
import json
import multiprocessing
import os
import secrets
import tempfile
import time
import uuid
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import text
from starlette.requests import Request

from app.core import jobs
from app.core.errors import Busy, InvalidImage
from app.core.security import redis_client
from app.services import photo as photo_svc
from tests.conftest import PASSWORD, admin_engine, new_login_id

STORAGE = Path(os.environ["STORAGE_DIR"])


def jpeg(size=(320, 240), **save) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (10, 120, 200)).save(out, "JPEG", **save)
    return out.getvalue()


def upload(t, class_id, children=(), data=None, mime="image/jpeg", url=None, **fields):
    form = {
        "exposed_child_ids": json.dumps([str(c) for c in children]),
        "full_review_confirmed": "true",
        "no_exposed_confirmed": "false" if children else "true",
        **fields,
    }
    return t.post(url or f"/api/photo/classes/{class_id}/photos", data=form,
                  files={"file": ("photo.svg", data or jpeg(), mime)})


def republish(t, photo_id, revision, children=(), **kw):
    return upload(t, None, children, url=f"/api/photo/photos/{photo_id}/versions", expected_revision=str(revision), **kw)


def add_child(t, class_id, alias="하늘", consent=True) -> str:
    child = t.post(f"/api/identity/classes/{class_id}/children", json={"alias": alias}).json()["child_id"]
    if consent:
        force_consent(child)
    return child


def force_consent(child):
    # 동의 서비스와 독립적으로 유효 동의 상태를 강제한다 (관계 확인은 동의를 무효화하므로 그 뒤에 호출)
    with admin_engine.begin() as conn:
        conn.execute(text("UPDATE consent.child_consent_state SET effective = true, version = version + 1 "
                          "WHERE child_id = :c"), {"c": child})


def guardian_of(api, t, class_id, child):
    """확인된 보호자를 만든다. 관계 확인으로 꺼진 아동 동의는 다시 켠다."""
    inv = t.post(f"/api/identity/classes/{class_id}/invites", json={"child_id": child}).json()
    login_id = new_login_id()
    api().post("/api/identity/register", json={"invite_code": inv["code"], "login_id": login_id,
                                               "password": PASSWORD, "display_name": "보호자"})
    link = next(x for x in t.get(f"/api/identity/classes/{class_id}/guardian-links").json() if x["child_id"] == child)
    t.post(f"/api/identity/guardian-links/{link['link_id']}/decision", json={"decision": "verify"})
    force_consent(child)
    return api().login(login_id)


def count(sql, **params):
    with admin_engine.connect() as conn:
        return conn.execute(text(sql), params).scalar()


def files():
    return sorted(p.name for p in STORAGE.iterdir())


@pytest.fixture(autouse=True)
def empty_storage():
    for p in STORAGE.iterdir():
        p.unlink()
    yield


@pytest.fixture
def setup(api, world):
    t = api().login(world["teacher_a"])
    child = add_child(t, world["class_a"])
    return t, world["class_a"], child


def _published(t, class_id, children):
    r = upload(t, class_id, children)
    assert r.status_code == 201, r.text
    return r.json()["photo_id"]


# ---------------------------------------------------------------- 게시


def test_upload_happy_path(setup):
    t, class_id, child = setup
    exif = Image.Exif()
    exif[0x8825] = {1: "N"}
    r = upload(t, class_id, [child], data=jpeg((3000, 1500), exif=exif.tobytes()))
    assert r.status_code == 201, r.text
    assert r.json()["revision"] == 1
    listed = t.get(f"/api/photo/classes/{class_id}/photos").json()
    assert listed[0]["photo_id"] == r.json()["photo_id"] and listed[0]["status"] == "active"
    assert listed[0]["exposed"] == [{"child_id": child, "alias": "하늘"}] and listed[0]["version_no"] == 1
    assert count("SELECT count(*) FROM photo.objects WHERE state = 'active'") == 1
    assert count("SELECT bool_and(input_metadata_found AND width = 2048) FROM photo.photo_versions")
    assert count("SELECT count(*) FROM photo.version_children WHERE consent_version = 2") == 1
    (stored,) = files()
    assert b"\xff\xd8" not in (STORAGE / stored).read_bytes()[:16]  # 디스크에는 암호문만


def test_non_teacher_and_other_class_teacher_get_404(api, world, setup):
    t, class_id, child = setup
    other = api().login(world["teacher_b"])
    assert upload(other, class_id, [child]).status_code == 404
    g = guardian_of(api, t, class_id, child)
    assert upload(g, class_id, [child]).status_code == 404
    photo_id = _published(t, class_id, [child])
    assert other.get(f"/api/photo/classes/{class_id}/photos").status_code == 404
    assert republish(other, photo_id, 1, [child]).status_code == 404
    assert other.delete(f"/api/photo/photos/{photo_id}").status_code == 404


def test_child_of_other_class_rejected_and_nothing_left(api, world, setup):
    t, class_id, child = setup
    tb = api().login(world["teacher_b"])
    foreign = add_child(tb, world["class_b"], "별")
    assert upload(t, class_id, [child, foreign]).status_code == 404
    assert upload(t, class_id, [str(uuid.uuid4())]).status_code == 404
    # 롤백이 확실하므로 예약 객체·파일 모두 정리
    assert count("SELECT count(*) FROM photo.objects") == 0 and files() == []


def test_child_without_effective_consent_conflicts(setup):
    t, class_id, child = setup
    no_consent = add_child(t, class_id, "구름", consent=False)
    r = upload(t, class_id, [child, no_consent])
    assert r.status_code == 409 and r.json()["code"] == "CONSENT_REQUIRED"
    assert no_consent not in r.text and child not in r.text
    assert count("SELECT count(*) FROM photo.photos") == 0 and files() == []


def test_confirmation_fields_required(setup):
    t, class_id, child = setup
    assert upload(t, class_id, [], no_exposed_confirmed="false").status_code == 422
    assert upload(t, class_id, [child], full_review_confirmed="false").status_code == 422
    assert upload(t, class_id, [child, child]).status_code == 422  # 중복
    assert upload(t, class_id, [str(uuid.uuid4()) for _ in range(41)], no_exposed_confirmed="false").status_code == 422
    assert upload(t, class_id, [child], share_days="100000").status_code == 422
    assert upload(t, class_id, [child], unknown="x").status_code == 422
    assert upload(t, class_id, []).status_code == 201


def test_invalid_image_rejected_without_residue(setup):
    t, class_id, child = setup
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"/>'
    assert upload(t, class_id, [child], data=svg, mime="image/svg+xml").json()["code"] == "INVALID_IMAGE"
    png = io.BytesIO()
    Image.new("RGB", (8, 8)).save(png, "PNG")
    assert upload(t, class_id, [child], data=png.getvalue(), mime="image/jpeg").status_code == 422
    assert count("SELECT count(*) FROM photo.objects") == 0 and files() == []


def test_upload_leaves_no_temp_files(setup, monkeypatch, tmp_path):
    t, class_id, child = setup
    spool = tmp_path / "tmp"
    spool.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(spool))
    noise = Image.frombytes("RGB", (1700, 1700), os.urandom(1700 * 1700 * 3))
    big = io.BytesIO()
    noise.save(big, "PNG", compress_level=0)
    assert 8 * 1024 * 1024 < len(big.getvalue()) <= 10 * 1024 * 1024  # 기본 스풀 임계값(1MiB)보다 큼
    assert upload(t, class_id, [child], data=big.getvalue(), mime="image/png").status_code == 201
    assert list(spool.iterdir()) == []


def test_slow_upload_body_hits_total_deadline(monkeypatch):
    """본문을 조금 보내고 멈추는 클라이언트: 전체 수신 상한에서 408로 끝나 슬롯을 계속 잡지 못한다 (R4-F6)."""
    monkeypatch.setattr(photo_svc, "UPLOAD_DEADLINE_SECONDS", 0.3)
    boundary = secrets.token_hex(8)
    first = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a"\r\n'
             "Content-Type: image/jpeg\r\n\r\n").encode() + jpeg()[:100]
    sent = []

    async def receive():
        if not sent:
            sent.append(1)
            return {"type": "http.request", "body": first, "more_body": True}
        await asyncio.sleep(3600)  # 이후 바이트를 보내지 않는다

    scope = {"type": "http", "method": "POST", "path": "/", "query_string": b"",
             "headers": [(b"content-type", f"multipart/form-data; boundary={boundary}".encode())]}
    started = time.monotonic()
    with pytest.raises(photo_svc.UploadTimeout):
        asyncio.run(photo_svc._read_upload(Request(scope, receive), photo_svc.PublishIn))
    assert time.monotonic() - started < 5
    assert photo_svc.UploadTimeout.status == 408


def test_same_teacher_concurrent_upload_busy(api, world, setup):
    """사용자당 동시 업로드 1개(모든 프로세스 공통 Redis 잠금). 다른 교사는 영향 없음 (R4-F6)."""
    t, class_id, child = setup
    uid = t.get("/api/identity/me").json()["user_id"]
    held = redis_client().lock(f"upload-user:{uid}", timeout=60, thread_local=False)
    assert held.acquire(blocking=False)  # 같은 교사의 다른 업로드가 진행 중인 상태
    try:
        r = upload(t, class_id, [child])
        assert r.status_code == 503 and r.json()["code"] == "BUSY"
        tb = api().login(world["teacher_b"])
        assert upload(tb, world["class_b"], []).status_code == 201
    finally:
        held.release()
    assert upload(t, class_id, [child]).status_code == 201
    # 거부·성공 모두 프로세스 슬롯과 사용자 잠금을 반납했다
    assert redis_client().exists(f"upload-user:{uid}") == 0
    slots = [photo_svc._upload_slots.acquire(blocking=False) for _ in range(photo_svc.MAX_UPLOADS)]
    for _ in range(sum(slots)):
        photo_svc._upload_slots.release()
    assert all(slots)


# ---------------------------------------------------------------- 재게시


def test_republish_with_stale_revision_conflicts(api, setup):
    t, class_id, child = setup
    g = guardian_of(api, t, class_id, child)
    photo_id = _published(t, class_id, [child])
    first = files()
    assert g.post(f"/api/photo/photos/{photo_id}/reports", json={"kind": "looks_wrong"}).status_code == 201
    # 신고(revision 2) 이전 검수에 기반한 재게시는 거부
    assert republish(t, photo_id, 1, [child]).status_code == 409
    r = republish(t, photo_id, 2, [child])
    assert r.status_code == 201 and r.json() == {"photo_id": photo_id, "version_no": 2, "revision": 3}
    row = t.get(f"/api/photo/classes/{class_id}/photos").json()[0]
    assert (row["status"], row["blocked_reason"], row["version_no"]) == ("active", None, 2)
    assert count("SELECT count(*) FROM photo.photo_versions WHERE status = 'superseded'") == 1
    # 이전 버전 파일은 삭제, 객체 행은 버전(발급 이력)이 참조하므로 deleting으로 남음
    assert first[0] not in files() and len(files()) == 1
    assert count("SELECT count(*) FROM photo.objects WHERE state = 'deleting'") == 1


# ---------------------------------------------------------------- 신고


def test_report_blocks_photo_and_notifies_teachers(api, world, setup):
    t, class_id, child = setup
    with admin_engine.begin() as conn:  # 같은 반 담임 2명
        conn.execute(text("INSERT INTO identity.class_teachers (class_id, teacher_id, can_lookup_provenance) "
                          "SELECT :c, id, false FROM identity.users WHERE login_id = 'teacher-b'"), {"c": class_id})
    g = guardian_of(api, t, class_id, child)
    photo_id = _published(t, class_id, [child])
    assert g.post(f"/api/photo/photos/{photo_id}/reports", json={"kind": "not_my_child", "child_id": child}).status_code == 201
    assert count("SELECT status || ':' || blocked_reason || ':' || revision FROM photo.photos") == "blocked:report:2"
    assert count("SELECT count(DISTINCT recipient_user_id) FROM audit.notifications WHERE kind = 'photo_reported'") == 2
    assert g.get(f"/api/photo/children/{child}/photos").json() == [
        {"photo_id": photo_id, "scope": "group", "status": "blocked", "created_at": t.get(f"/api/photo/classes/{class_id}/photos").json()[0]["created_at"]}
    ]


def test_not_my_child_requires_own_exposed_child(api, setup):
    t, class_id, child = setup
    sibling = add_child(t, class_id, "바다")
    other_parent = guardian_of(api, t, class_id, sibling)
    photo_id = _published(t, class_id, [child])
    url = f"/api/photo/photos/{photo_id}/reports"
    assert other_parent.post(url, json={"kind": "not_my_child", "child_id": child}).status_code == 404  # 남의 아이
    assert other_parent.post(url, json={"kind": "not_my_child", "child_id": sibling}).status_code == 404  # 미노출
    assert other_parent.post(url, json={"kind": "not_my_child"}).status_code == 422
    assert other_parent.get(f"/api/photo/children/{child}/photos").status_code == 404
    assert count("SELECT status FROM photo.photos") == "active"


def test_not_my_child_rechecks_own_link_under_lock(api, setup, monkeypatch):
    """같은 반 두 아동의 보호자: 요청 시작 후 한 아동 관계가 해제되면 다른 아동 관계로 통과하지 못한다 (R4-F3)."""
    t, class_id, child = setup
    sibling = add_child(t, class_id, "바다")
    g = guardian_of(api, t, class_id, child)
    code = t.post(f"/api/identity/classes/{class_id}/invites", json={"child_id": sibling}).json()["code"]
    assert g.post("/api/identity/invites/redeem", json={"invite_code": code}).status_code == 201
    link = next(x for x in t.get(f"/api/identity/classes/{class_id}/guardian-links").json()
                if x["child_id"] == sibling and x["status"] == "pending")
    t.post(f"/api/identity/guardian-links/{link['link_id']}/decision", json={"decision": "verify"})
    force_consent(child)
    force_consent(sibling)
    photo_id = _published(t, class_id, [child, sibling])
    original_lock = photo_svc.lock_class

    def revoke_then_lock(db, cid):  # 권한 계산 이후·잠금 이전에 관계 해제가 커밋된다
        with admin_engine.begin() as conn:
            conn.execute(text("UPDATE identity.guardian_links SET status = 'revoked' WHERE child_id = :c"),
                         {"c": child})
        original_lock(db, cid)

    monkeypatch.setattr(photo_svc, "lock_class", revoke_then_lock)
    r = g.post(f"/api/photo/photos/{photo_id}/reports", json={"kind": "not_my_child", "child_id": child})
    assert r.status_code == 404
    assert count("SELECT count(*) FROM photo.reports") == 0 and count("SELECT status FROM photo.photos") == "active"
    monkeypatch.setattr(photo_svc, "lock_class", original_lock)
    # 여전히 관계가 있는 아동으로는 신고 가능
    r = g.post(f"/api/photo/photos/{photo_id}/reports", json={"kind": "not_my_child", "child_id": sibling})
    assert r.status_code == 201


def test_expired_photo_hidden_from_lists(api, setup):
    """공유기간이 지나면 정리 작업 전에도 보호자 아동별 목록·교사 목록에서 즉시 사라진다 (§11, R4-F10)."""
    t, class_id, child = setup
    g = guardian_of(api, t, class_id, child)
    photo_id = _published(t, class_id, [child])
    assert [r["photo_id"] for r in g.get(f"/api/photo/children/{child}/photos").json()] == [photo_id]
    with admin_engine.begin() as conn:
        conn.execute(text("UPDATE photo.photos SET share_ends_at = now() - interval '1 second'"))
    assert g.get(f"/api/photo/children/{child}/photos").json() == []
    assert t.get(f"/api/photo/children/{child}/photos").json() == []
    assert t.get(f"/api/photo/classes/{class_id}/photos").json() == []
    assert count("SELECT count(*) FROM photo.photos") == 1  # 물리 삭제는 purge-expired 담당


def test_guardian_of_other_class_cannot_report(api, world, setup):
    t, class_id, child = setup
    photo_id = _published(t, class_id, [child])
    tb = api().login(world["teacher_b"])
    gb = guardian_of(api, tb, world["class_b"], add_child(tb, world["class_b"], "별"))
    assert gb.post(f"/api/photo/photos/{photo_id}/reports", json={"kind": "looks_wrong"}).status_code == 404
    assert t.post(f"/api/photo/photos/{photo_id}/reports", json={"kind": "looks_wrong"}).status_code == 404  # 교사
    assert count("SELECT count(*) FROM photo.reports") == 0


# ---------------------------------------------------------------- 삭제·정리


def _issue_token(photo_id):
    with admin_engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO dist.tokens (id, token, class_id, photo_id, version_id, recipient_user_id, purpose, issued_at) "
            "SELECT gen_random_uuid(), :tok, p.class_id, p.id, p.current_version_id, p.created_by, 'class_share', now() "
            "FROM photo.photos p WHERE p.id = :p"), {"tok": secrets.token_bytes(8), "p": photo_id})


def test_delete_removes_rows_and_files(api, setup):
    t, class_id, child = setup
    g = guardian_of(api, t, class_id, child)
    photo_id = _published(t, class_id, [child])
    assert republish(t, photo_id, 1, [child]).status_code == 201
    _issue_token(photo_id)
    g.post(f"/api/photo/photos/{photo_id}/reports", json={"kind": "looks_wrong"})
    assert t.delete(f"/api/photo/photos/{photo_id}").status_code == 200
    for table in ("photo.photos", "photo.photo_versions", "photo.version_children", "photo.reports",
                  "photo.objects", "dist.tokens"):
        assert count(f"SELECT count(*) FROM {table}") == 0, table  # 시험 전용 고정 테이블명
    assert files() == []
    assert count("SELECT count(*) FROM audit.access_logs WHERE action = 'photo_delete'") == 1
    assert t.delete(f"/api/photo/photos/{photo_id}").status_code == 404


def test_cli_sweep_and_purge_expired(setup):
    from app.cli import main
    from app.core.storage import object_store

    t, class_id, child = setup
    stale = uuid.uuid4()
    with admin_engine.begin() as conn:
        conn.execute(text("INSERT INTO photo.objects (id, class_id, state, created_at) "
                          "VALUES (:o, :c, 'pending', now() - interval '31 minutes')"), {"o": stale, "c": class_id})
    object_store().put(stale, b"orphan")
    keep = _published(t, class_id, [child])
    main(["sweep"])
    assert count("SELECT count(*) FROM photo.objects") == 1 and len(files()) == 1  # 게시된 객체는 유지

    _issue_token(keep)
    with admin_engine.begin() as conn:
        conn.execute(text("UPDATE photo.photos SET share_ends_at = now() - interval '1 second'"))
    main(["purge-expired"])
    assert count("SELECT count(*) FROM photo.photos") == 0 and files() == []
    assert count("SELECT count(*) FROM dist.tokens") == 0


def test_cli_demo_reset_requires_yes(setup):
    from app.cli import main

    t, class_id, child = setup
    _published(t, class_id, [child])
    with pytest.raises(SystemExit):
        main(["demo-reset"])
    assert count("SELECT count(*) FROM photo.photos") == 1
    main(["demo-reset", "--yes"])
    assert count("SELECT count(*) FROM photo.photos") == 0 and files() == []


# ---------------------------------------------------------------- 격리 처리


def test_job_timeout_kills_child_and_frees_slot():
    started = time.monotonic()
    with pytest.raises(InvalidImage):
        jobs._run(time.sleep, (30,), timeout=0.5)
    assert time.monotonic() - started < 5
    assert multiprocessing.active_children() == []
    held = [jobs._slots.acquire(blocking=False) for _ in range(jobs.MAX_JOBS)]
    assert all(held)
    try:
        with pytest.raises(Busy):  # 슬롯이 모두 차면 대기 없이 503
            jobs.normalize_isolated(jpeg(), "image/jpeg")
    finally:
        for _ in held:
            jobs._slots.release()


def test_upload_busy_when_job_slots_full(setup):
    t, class_id, child = setup
    held = [jobs._slots.acquire(blocking=False) for _ in range(jobs.MAX_JOBS)]
    try:
        r = upload(t, class_id, [child])
        assert r.status_code == 503 and r.json()["code"] == "BUSY"
    finally:
        for _ in held:
            jobs._slots.release()
