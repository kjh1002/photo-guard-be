"""관리 CLI (상세설계 §2·§8·§11). 운영 명령은 svc_cli 역할(PG_CLI_URL)로만 동작하며 HTTP로 노출되지 않는다.

    python -m app.cli migrate                                  # 관리자 계정(PG_ADMIN_URL) 전용
    python -m app.cli create-teacher <login_id> <display_name>
    python -m app.cli create-class <name>
    python -m app.cli assign-teacher <class_id> <login_id> [--provenance]
    python -m app.cli close-class <class_id>
    python -m app.cli add-consent-text < body.txt               # 본문은 표준입력으로 받는다
    python -m app.cli sweep             # 오래된 pending·deleting 객체, deleting 사진, 고아 .tmp 정리
    python -m app.cli purge-expired     # 공유 기간 만료·종료 학급 사진, 보존기간 지난 배포 토큰 삭제
    python -m app.cli demo-reset --yes  # 시연 초기화. 모든 서비스를 중지한 상태에서만 실행한다

svc_cli는 NOBYPASSRLS다. 학급 범위 작업은 학급을 하나씩(학급 행은 RLS 미적용) 새 트랜잭션에서
잠금 → 그 학급만 RLS 컨텍스트로 설정 → 처리한다. 정리 명령은 저장소 설정(STORAGE_DIR·STORAGE_KEY 등)도 필요하다.
"""

import argparse
import getpass
import logging
import os
import sys
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from functools import lru_cache
from pathlib import Path

from sqlalchemy import create_engine, delete, func, or_, select, text, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import lock_class
from app.core.lifecycle import Tx, finish_photo_delete, mark_photo_deleting, purge_objects
from app.core.security import hash_password, password_policy_ok
from app.core.storage import object_store
from app.models import (
    PURPOSE_CLASS_SHARE,
    Base,
    ClassTeacher,
    ConsentText,
    DistToken,
    Notification,
    Photo,
    PhotoVersion,
    Report,
    SchoolClass,
    StoredObject,
    User,
    VersionChild,
)

CREATE_SCHEMAS = (
    "CREATE SCHEMA IF NOT EXISTS identity; CREATE SCHEMA IF NOT EXISTS consent; "
    "CREATE SCHEMA IF NOT EXISTS photo; CREATE SCHEMA IF NOT EXISTS dist; CREATE SCHEMA IF NOT EXISTS audit;"
)
SECURITY_SQL = Path(__file__).resolve().parent.parent / "migrations" / "security.sql"
MAX_CONSENT_TEXT = 20_000
# 고정 SQL + 바인딩 (시큐어코딩가이드 입력데이터검증-SQL 삽입)
_SET_CLASSES = text("SELECT set_config('app.class_ids', :cids, true)")

log = logging.getLogger("photoguard.cli")


def _engine(var: str):
    url = os.environ.get(var)
    if not url:
        sys.exit(f"{var} is required")
    return create_engine(url, hide_parameters=True)


def admin_engine():
    """마이그레이션 전용(테이블 소유자). 운영 명령에는 쓰지 않는다 (R3-F2)."""
    return _engine("PG_ADMIN_URL")


@lru_cache
def cli_engine():
    """운영 CLI 전용 역할 svc_cli: 슈퍼유저·RLS 우회·DDL·감사기록 변경 권한 없음, 필요한 테이블만 GRANT (security.sql)."""
    return _engine("PG_CLI_URL")


def _session() -> Session:
    return Session(cli_engine())


def _class_tx(class_ids: Iterable[uuid.UUID]) -> Tx:
    """학급 범위 트랜잭션 팩토리: 학급 잠금(id 오름차순) → 그 학급만 RLS 컨텍스트로 설정 (상세설계 §5·§8).

    컨텍스트에 없는 학급의 행은 svc_cli에게 보이지도 바뀌지도 않는다 (R4-F5).
    """
    ordered = sorted(set(class_ids))

    @contextmanager
    def tx() -> Iterator[Session]:
        with _session() as db, db.begin():
            for class_id in ordered:
                lock_class(db, class_id)
            db.execute(_SET_CLASSES, {"cids": ",".join(str(c) for c in ordered)})
            yield db

    return tx


def _all_class_ids() -> list[uuid.UUID]:
    with _session() as db:
        return list(db.execute(select(SchoolClass.id).order_by(SchoolClass.id)).scalars())


def migrate(_args) -> None:
    engine = admin_engine()
    with engine.begin() as conn:
        conn.exec_driver_sql(CREATE_SCHEMAS)
        Base.metadata.create_all(conn)
        # 여러 문장으로 된 고정 SQL 파일(동적 SQL 없음)을 파라미터 없이 실행
        conn.connection.driver_connection.execute(SECURITY_SQL.read_text(encoding="utf-8"))
    log.info("migrated")


def create_teacher(args) -> None:
    password = getpass.getpass("password: ")
    if not password_policy_ok(password, args.login_id):
        sys.exit("password must be 10-128 chars and must not contain the login id")
    with _session() as db, db.begin():
        db.add(User(role="teacher", login_id=args.login_id, display_name=args.display_name,
                    password_hash=hash_password(password)))
    log.info("created")


def create_class(args) -> None:
    with _session() as db, db.begin():
        cls = SchoolClass(name=args.name)
        db.add(cls)
        db.flush()
        class_id = cls.id
    log.info("%s", class_id)


def _require_class(db: Session, class_id: uuid.UUID) -> None:
    if db.execute(select(SchoolClass.id).where(SchoolClass.id == class_id)).first() is None:
        sys.exit("class not found")


def assign_teacher(args) -> None:
    class_id = args.class_id
    # 권한 변경도 학급 잠금 규약에 참여한다 (상세설계 §5)
    with _class_tx([class_id])() as db:
        _require_class(db, class_id)
        teacher = db.execute(
            select(User.id).where(User.login_id == args.login_id, User.role == "teacher")
        ).scalar_one_or_none()
        if teacher is None:
            sys.exit("teacher not found")
        db.merge(ClassTeacher(class_id=class_id, teacher_id=teacher, can_lookup_provenance=args.provenance))
    log.info("assigned")


def close_class(args) -> None:
    """학급 종료: 잠금 아래 status=closed. 이후 모든 권한 계산·잠금 후 재검사가 이 학급을 거부한다 (상세설계 §5)."""
    class_id = args.class_id
    with _class_tx([class_id])() as db:
        _require_class(db, class_id)
        db.execute(update(SchoolClass).where(SchoolClass.id == class_id).values(status="closed"))
    log.info("closed")


def add_consent_text(_args) -> None:
    # 경로 인자를 받지 않고 표준입력만 읽는다 (시큐어코딩가이드 입력데이터검증-경로 조작 및 자원 삽입)
    body = sys.stdin.read(MAX_CONSENT_TEXT + 1)
    if not body.strip() or len(body) > MAX_CONSENT_TEXT:
        sys.exit(f"consent text must be 1-{MAX_CONSENT_TEXT} chars on stdin")
    with _session() as db, db.begin():
        current = db.execute(
            select(func.max(ConsentText.version)).where(ConsentText.purpose == PURPOSE_CLASS_SHARE)
        ).scalar() or 0
        db.execute(update(ConsentText).where(ConsentText.purpose == PURPOSE_CLASS_SHARE).values(active=False))
        db.add(ConsentText(purpose=PURPOSE_CLASS_SHARE, version=current + 1, body=body, active=True))
    log.info("consent text v%d active", current + 1)


# ---------------------------------------------------------------- 정리 작업 (상세설계 §11)
# svc_cli는 RLS를 우회하지 않는다. 학급마다 _class_tx(잠금 → 컨텍스트)로 그 학급의 행만 다룬다 (R4-F5).

PENDING_TTL = timedelta(minutes=30)
UNAPPROVED_TOKEN_TTL = timedelta(minutes=10)


def _delete_photo(tx: Tx, class_id: uuid.UUID, photo_id: uuid.UUID) -> None:
    with tx() as db:
        if db.execute(select(Photo.id).where(Photo.id == photo_id)).first() is None:
            return
        object_ids = mark_photo_deleting(db, photo_id)
    finish_photo_delete(tx, class_id, photo_id, object_ids)


def sweep(_args) -> None:
    store = object_store()
    # 강제 종료로 남은 오래된 .tmp 후보. 정상 쓰기는 pending 행 커밋 뒤 시작하고 기준 시간 안에 끝난다 (R4-F7)
    orphan_tmp = store.stale_tmp_ids(PENDING_TTL.total_seconds())
    photos = objects = 0
    for class_id in _all_class_ids():
        tx = _class_tx([class_id])
        with tx() as db:
            # 30분 지난 pending만 조건부 선점. 게시 커밋의 pending→active 조건부 전이와 행 잠금으로 직렬화된다
            db.execute(
                update(StoredObject)
                .where(StoredObject.state == "pending", StoredObject.created_at < func.now() - PENDING_TTL)
                .values(state="deleting")
                .execution_options(synchronize_session=False)
            )
            object_ids = db.execute(select(StoredObject.id).where(StoredObject.state == "deleting")).scalars().all()
            photo_ids = db.execute(select(Photo.id).where(Photo.status == "deleting")).scalars().all()
            if orphan_tmp:  # 아직 pending인 객체의 .tmp는 쓰는 중일 수 있으므로 남긴다
                orphan_tmp -= set(db.execute(
                    select(StoredObject.id).where(StoredObject.id.in_(orphan_tmp), StoredObject.state == "pending")
                ).scalars())
        for photo_id in photo_ids:
            _delete_photo(tx, class_id, photo_id)
        purge_objects(tx, object_ids)  # 최종 파일·.tmp 모두 없을 때만 행 삭제
        photos += len(photo_ids)
        objects += len(object_ids)
    for object_id in orphan_tmp:
        store.delete_tmp(object_id)
    log.info("swept photos=%d objects=%d tmp=%d", photos, objects, len(orphan_tmp))


def purge_expired(_args) -> None:
    retention = timedelta(days=get_settings().token_retention_days)
    photos = tokens = 0
    for class_id in _all_class_ids():
        tx = _class_tx([class_id])
        with tx() as db:
            photo_ids = db.execute(
                select(Photo.id)
                .join(SchoolClass, SchoolClass.id == Photo.class_id)
                .where(or_(Photo.share_ends_at < func.now(), SchoolClass.status == "closed"))
            ).scalars().all()
            tokens += db.execute(
                delete(DistToken.__table__).where(
                    or_(
                        DistToken.approved_at.is_(None) & (DistToken.issued_at < func.now() - UNAPPROVED_TOKEN_TTL),
                        DistToken.approved_at < func.now() - retention,
                    )
                )
            ).rowcount
        for photo_id in photo_ids:
            _delete_photo(tx, class_id, photo_id)
        photos += len(photo_ids)
    log.info("purged photos=%d tokens=%d", photos, tokens)


def demo_reset(args) -> None:
    if not args.yes:
        sys.exit("demo-reset deletes every photo. Stop all services first, then rerun with --yes")
    # 모든 학급을 id 오름차순으로 잠그고 그 학급들만 컨텍스트로 설정한 뒤 삭제 (상세설계 §5 잠금 순서)
    tx = _class_tx(_all_class_ids())
    tables = (DistToken, Report, VersionChild, Notification, PhotoVersion, Photo, StoredObject)
    with tx() as db:
        for model in tables:
            db.execute(delete(model.__table__))
    store = object_store()
    for object_id in store.all_ids():  # UUID 형식 이름만 UUID로 되돌려 삭제. 그 밖의 항목은 잔존으로 보고
        store.delete(object_id)
    with tx() as db:
        rows = sum(db.execute(select(func.count()).select_from(m.__table__)).scalar_one() for m in tables)
    leftover = store.entry_count()
    if rows or leftover:
        sys.exit(f"demo-reset incomplete: rows={rows} files={leftover}")
    log.info("demo-reset done: rows=0 files=0")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(required=True)
    sub.add_parser("migrate").set_defaults(fn=migrate)
    p = sub.add_parser("create-teacher")
    p.add_argument("login_id")
    p.add_argument("display_name")
    p.set_defaults(fn=create_teacher)
    p = sub.add_parser("create-class")
    p.add_argument("name")
    p.set_defaults(fn=create_class)
    p = sub.add_parser("assign-teacher")
    p.add_argument("class_id", type=uuid.UUID)
    p.add_argument("login_id")
    p.add_argument("--provenance", action="store_true")
    p.set_defaults(fn=assign_teacher)
    p = sub.add_parser("close-class")
    p.add_argument("class_id", type=uuid.UUID)
    p.set_defaults(fn=close_class)
    sub.add_parser("add-consent-text").set_defaults(fn=add_consent_text)
    sub.add_parser("sweep").set_defaults(fn=sweep)
    sub.add_parser("purge-expired").set_defaults(fn=purge_expired)
    p = sub.add_parser("demo-reset")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=demo_reset)
    args = parser.parse_args(argv)
    logging.basicConfig(format="%(message)s", level=logging.INFO)
    args.fn(args)


if __name__ == "__main__":
    main()
