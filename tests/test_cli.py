"""운영 CLI 시험: NOBYPASSRLS 역할의 학급별 컨텍스트, 정리 작업, 강제 종료 잔존 .tmp (상세설계 §8·§11, R4-F5·F7)."""

import io
import os
import time
import uuid

import pytest
from sqlalchemy import create_engine, delete, func, select, text

from app import cli
from app.core.storage import object_store
from app.models import Photo
from tests.conftest import admin_engine
from tests.test_photo import STORAGE, add_child, count, upload

OLD = time.time() - 31 * 60


def _empty():
    for p in STORAGE.iterdir():
        p.unlink()


@pytest.fixture(autouse=True)
def empty_storage():
    _empty()
    yield
    _empty()  # 형식 밖 파일을 남기지 않는다 (다른 모듈의 잔존 검사 보호)


@pytest.fixture
def two_classes(api, world):
    ta, tb = api().login(world["teacher_a"]), api().login(world["teacher_b"])
    ids = {}
    for t, key in ((ta, "class_a"), (tb, "class_b")):
        child = add_child(t, world[key])
        r = upload(t, world[key], [child])
        assert r.status_code == 201, r.text
        ids[key] = r.json()["photo_id"]
    with admin_engine.begin() as conn:  # 양쪽 학급에 알림 행
        conn.execute(text("INSERT INTO audit.notifications (id, class_id, recipient_user_id, kind) "
                          "SELECT gen_random_uuid(), class_id, created_by, 'photo_reported' FROM photo.photos"))
    return world, ids, ta


def _stale_pending(class_id) -> uuid.UUID:
    object_id = uuid.uuid4()
    with admin_engine.begin() as conn:
        conn.execute(text("INSERT INTO photo.objects (id, class_id, state, created_at) "
                          "VALUES (:o, :c, 'pending', now() - interval '31 minutes')"), {"o": object_id, "c": class_id})
    return object_id


def _tmp(object_id: uuid.UUID, age=OLD):
    path = STORAGE / f"{object_id.hex}.tmp"
    path.write_bytes(os.urandom(32))
    os.utime(path, (age, age))
    return path


# ---------------------------------------------------------------- NOBYPASSRLS·학급 컨텍스트


def test_cli_role_sees_only_classes_it_set(two_classes):
    world, photos, _ = two_classes
    with admin_engine.connect() as conn:
        assert conn.execute(text("SELECT rolbypassrls FROM pg_roles WHERE rolname = 'svc_cli'")).scalar() is False
    raw = create_engine(os.environ["PG_CLI_URL"], hide_parameters=True)
    with raw.begin() as conn:  # 컨텍스트 미설정: 학급 테이블 0행, 삭제도 0행
        assert conn.execute(text("SELECT count(*) FROM photo.photos")).scalar() == 0
        assert conn.execute(text("SELECT count(*) FROM audit.notifications")).scalar() == 0
        assert conn.execute(text("DELETE FROM photo.objects")).rowcount == 0
    raw.dispose()
    # A반만 설정한 CLI 트랜잭션에서 전체 삭제를 시도해도 B반 행은 보이지도 지워지지도 않는다
    with cli._class_tx([uuid.UUID(world["class_a"])])() as db:
        assert db.execute(select(func.count()).select_from(Photo)).scalar_one() == 1
        db.execute(delete(Photo.__table__).where(Photo.id == photos["class_b"]))
        db.execute(text("DELETE FROM audit.notifications"))
    assert count("SELECT count(*) FROM photo.photos WHERE id = :p", p=photos["class_b"]) == 1
    assert count("SELECT count(*) FROM audit.notifications WHERE class_id = :c", c=world["class_b"]) == 1
    assert count("SELECT count(*) FROM audit.notifications WHERE class_id = :c", c=world["class_a"]) == 0


def test_sweep_processes_every_class(two_classes):
    world, photos, _ = two_classes
    stale = [_stale_pending(world["class_a"]), _stale_pending(world["class_b"])]
    for object_id in stale:
        object_store().put(object_id, b"orphan")
    with admin_engine.begin() as conn:
        conn.execute(text("UPDATE photo.photos SET status = 'deleting'"))  # 삭제 도중 실패한 상태
    cli.main(["sweep"])
    assert count("SELECT count(*) FROM photo.photos") == 0
    assert count("SELECT count(*) FROM photo.objects") == 0 and list(STORAGE.iterdir()) == []


def test_purge_expired_and_demo_reset_cover_all_classes(two_classes):
    world, photos, _ = two_classes
    with admin_engine.begin() as conn:
        conn.execute(text("UPDATE photo.photos SET share_ends_at = now() - interval '1 second' WHERE id = :p"),
                     {"p": photos["class_a"]})
        conn.execute(text("UPDATE identity.classes SET status = 'closed' WHERE id = :c"), {"c": world["class_b"]})
    cli.main(["purge-expired"])
    assert count("SELECT count(*) FROM photo.photos") == 0 and list(STORAGE.iterdir()) == []
    assert count("SELECT count(*) FROM audit.notifications") == 2
    cli.main(["demo-reset", "--yes"])
    assert count("SELECT count(*) FROM audit.notifications") == 0


def test_close_class_blocks_teacher(two_classes):
    world, _, ta = two_classes
    assert ta.get(f"/api/photo/classes/{world['class_a']}/photos").status_code == 200
    cli.main(["close-class", world["class_a"]])
    assert count("SELECT status FROM identity.classes WHERE id = :c", c=world["class_a"]) == "closed"
    assert ta.get(f"/api/photo/classes/{world['class_a']}/photos").status_code == 404
    with pytest.raises(SystemExit):
        cli.main(["close-class", str(uuid.uuid4())])


def test_add_consent_text_reads_stdin(world, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("새 동의문 본문"))
    cli.main(["add-consent-text"])
    assert count("SELECT body FROM consent.consent_texts WHERE active") == "새 동의문 본문"
    assert count("SELECT count(*) FROM consent.consent_texts WHERE active") == 1
    monkeypatch.setattr("sys.stdin", io.StringIO("  "))
    with pytest.raises(SystemExit):
        cli.main(["add-consent-text"])


# ---------------------------------------------------------------- 강제 종료 잔존 .tmp (R4-F7)


def test_sweep_deletes_final_and_tmp_before_dropping_row(world):
    object_id = _stale_pending(world["class_a"])
    object_store().put(object_id, b"partial")
    _tmp(object_id)  # 같은 객체의 강제 종료 잔존물
    assert object_store().exists(object_id)
    cli.main(["sweep"])
    assert list(STORAGE.iterdir()) == [] and count("SELECT count(*) FROM photo.objects") == 0


def test_sweep_keeps_row_while_tmp_cannot_be_removed(world, monkeypatch):
    object_id = _stale_pending(world["class_a"])
    _tmp(object_id)
    monkeypatch.setattr(type(object_store()), "delete", lambda self, oid: None)  # 삭제 실패 모사
    cli.main(["sweep"])
    assert count("SELECT state FROM photo.objects WHERE id = :o", o=object_id) == "deleting"  # 재시도 대상
    monkeypatch.undo()
    cli.main(["sweep"])
    assert list(STORAGE.iterdir()) == [] and count("SELECT count(*) FROM photo.objects") == 0


def test_sweep_removes_only_old_orphan_tmp(world):
    orphan = _tmp(uuid.uuid4())  # 행을 잃은 오래된 임시파일
    fresh = _tmp(uuid.uuid4(), age=time.time())  # 진행 중일 수 있는 쓰기
    writing = uuid.uuid4()  # 오래돼 보여도 아직 pending 행이 있는 쓰기 (시계 차이 등)
    with admin_engine.begin() as conn:
        conn.execute(text("INSERT INTO photo.objects (id, class_id, state) VALUES (:o, :c, 'pending')"),
                     {"o": writing, "c": world["class_b"]})
    pending_tmp = _tmp(writing)
    foreign = [STORAGE / "notes.tmp", STORAGE / (uuid.uuid4().hex.upper() + ".tmp")]
    for path in foreign:
        path.write_bytes(b"x")
        os.utime(path, (OLD, OLD))
    cli.main(["sweep"])
    assert not orphan.exists()
    assert fresh.exists() and pending_tmp.exists() and all(p.exists() for p in foreign)
