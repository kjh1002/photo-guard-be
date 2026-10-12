"""관리 CLI (상세설계 §2·§11). 관리자 DB 계정(PG_ADMIN_URL)으로만 동작하며 HTTP로 노출되지 않는다.

    python -m app.cli migrate
    python -m app.cli create-teacher <login_id> <display_name>
    python -m app.cli create-class <name>
    python -m app.cli assign-teacher <class_id> <login_id> [--provenance]
    python -m app.cli add-consent-text <body_file>
    python -m app.cli sweep             # 오래된 pending·deleting 객체와 deleting 사진 정리
    python -m app.cli purge-expired     # 공유 기간 만료·종료 학급 사진, 보존기간 지난 배포 토큰 삭제
    python -m app.cli demo-reset --yes  # 시연 초기화. 모든 서비스를 중지한 상태에서만 실행한다

정리 명령은 저장소 설정(STORAGE_DIR·STORAGE_KEY 등 서비스와 같은 환경변수)도 필요하다.
"""

import argparse
import getpass
import os
import sys
import uuid
from pathlib import Path

from datetime import timedelta

from sqlalchemy import create_engine, delete, func, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.db import lock_class
from app.core.lifecycle import finish_photo_delete, mark_photo_deleting, purge_objects
from app.core.security import hash_password, password_policy_ok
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


def _engine(var: str):
    url = os.environ.get(var)
    if not url:
        sys.exit(f"{var} is required")
    return create_engine(url, hide_parameters=True)


def admin_engine():
    """마이그레이션 전용(테이블 소유자). 운영 명령에는 쓰지 않는다 (R3-F2)."""
    return _engine("PG_ADMIN_URL")


def cli_engine():
    """운영 CLI 전용 역할 svc_cli: 슈퍼유저·DDL·감사기록 변경 권한 없음, 필요한 테이블만 GRANT (security.sql)."""
    return _engine("PG_CLI_URL")


def migrate(_args) -> None:
    engine = admin_engine()
    with engine.begin() as conn:
        conn.exec_driver_sql(CREATE_SCHEMAS)
        Base.metadata.create_all(conn)
        # 파라미터 없이 실행해야 SQL 파일 안의 format('%s')가 자리표시자로 해석되지 않는다
        conn.connection.driver_connection.execute(SECURITY_SQL.read_text(encoding="utf-8"))
    print("migrated")


def create_teacher(args) -> None:
    password = getpass.getpass("password: ")
    if not password_policy_ok(password, args.login_id):
        sys.exit("password must be 10-128 chars and must not contain the login id")
    with Session(cli_engine()) as db, db.begin():
        db.add(User(role="teacher", login_id=args.login_id, display_name=args.display_name,
                    password_hash=hash_password(password)))
    print("created")


def create_class(args) -> None:
    with Session(cli_engine()) as db, db.begin():
        cls = SchoolClass(name=args.name)
        db.add(cls)
        db.flush()
        print(cls.id)


def assign_teacher(args) -> None:
    with Session(cli_engine()) as db, db.begin():
        teacher = db.execute(
            select(User.id).where(User.login_id == args.login_id, User.role == "teacher")
        ).scalar_one_or_none()
        if teacher is None:
            sys.exit("teacher not found")
        class_id = uuid.UUID(args.class_id)
        # 권한 변경도 학급 잠금 규약에 참여한다 (상세설계 §5)
        lock_class(db, class_id)
        db.merge(ClassTeacher(class_id=class_id, teacher_id=teacher, can_lookup_provenance=args.provenance))
    print("assigned")


def add_consent_text(args) -> None:
    body = Path(args.body_file).read_text(encoding="utf-8")
    with Session(cli_engine()) as db, db.begin():
        current = db.execute(
            select(func.max(ConsentText.version)).where(ConsentText.purpose == PURPOSE_CLASS_SHARE)
        ).scalar() or 0
        db.execute(update(ConsentText).where(ConsentText.purpose == PURPOSE_CLASS_SHARE).values(active=False))
        db.add(ConsentText(purpose=PURPOSE_CLASS_SHARE, version=current + 1, body=body, active=True))
    print(f"consent text v{current + 1} active")


# ---------------------------------------------------------------- 정리 작업 (상세설계 §11)
# 운영 CLI 역할은 학급 경계 밖 정리 작업을 위해 RLS를 우회하므로 사진을 바꾸기 전에 반드시 학급 행을 잠가 서비스 쓰기와 직렬화한다.

PENDING_TTL = timedelta(minutes=30)
UNAPPROVED_TOKEN_TTL = timedelta(minutes=10)


def _delete_photo(tx, photo_id: uuid.UUID) -> None:
    with tx() as db:
        class_id = db.execute(select(Photo.class_id).where(Photo.id == photo_id)).scalar_one_or_none()
        if class_id is None:
            return
        lock_class(db, class_id)
        object_ids = mark_photo_deleting(db, photo_id)
    finish_photo_delete(tx, class_id, photo_id, object_ids)


def sweep(_args) -> None:
    tx = sessionmaker(cli_engine()).begin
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
    for photo_id in photo_ids:
        _delete_photo(tx, photo_id)
    purge_objects(tx, object_ids)
    print(f"swept photos={len(photo_ids)} objects={len(object_ids)}")


def purge_expired(_args) -> None:
    tx = sessionmaker(cli_engine()).begin
    retention = timedelta(days=get_settings().token_retention_days)
    with tx() as db:
        photo_ids = db.execute(
            select(Photo.id)
            .join(SchoolClass, SchoolClass.id == Photo.class_id)
            .where(or_(Photo.share_ends_at < func.now(), SchoolClass.status == "closed"))
        ).scalars().all()
        tokens = db.execute(
            delete(DistToken.__table__).where(
                or_(
                    DistToken.approved_at.is_(None) & (DistToken.issued_at < func.now() - UNAPPROVED_TOKEN_TTL),
                    DistToken.approved_at < func.now() - retention,
                )
            )
        ).rowcount
    for photo_id in photo_ids:
        _delete_photo(tx, photo_id)
    print(f"purged photos={len(photo_ids)} tokens={tokens}")


def demo_reset(args) -> None:
    if not args.yes:
        sys.exit("demo-reset deletes every photo. Stop all services first, then rerun with --yes")
    tx = sessionmaker(cli_engine()).begin
    tables = (DistToken, Report, VersionChild, Notification, PhotoVersion, Photo, StoredObject)
    with tx() as db:
        # 모든 학급을 id 오름차순으로 잠근 뒤 삭제 (상세설계 §5 잠금 순서)
        db.execute(select(SchoolClass.id).order_by(SchoolClass.id).with_for_update()).all()
        for model in tables:
            db.execute(delete(model.__table__))
    root = Path(get_settings().storage_dir)  # 설정의 고정 경로. 사용자 입력 경로 없음
    for entry in root.iterdir():
        if not entry.is_dir():
            entry.unlink()
    with tx() as db:
        rows = sum(db.execute(select(func.count()).select_from(m.__table__)).scalar_one() for m in tables)
    leftover = len(list(root.iterdir()))
    if rows or leftover:
        sys.exit(f"demo-reset incomplete: rows={rows} files={leftover}")
    print("demo-reset done: rows=0 files=0")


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
    p.add_argument("class_id")
    p.add_argument("login_id")
    p.add_argument("--provenance", action="store_true")
    p.set_defaults(fn=assign_teacher)
    p = sub.add_parser("add-consent-text")
    p.add_argument("body_file")
    p.set_defaults(fn=add_consent_text)
    sub.add_parser("sweep").set_defaults(fn=sweep)
    sub.add_parser("purge-expired").set_defaults(fn=purge_expired)
    p = sub.add_parser("demo-reset")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=demo_reset)
    args = parser.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
