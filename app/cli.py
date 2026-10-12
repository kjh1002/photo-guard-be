"""관리 CLI (상세설계 §2·§11). 관리자 DB 계정(PG_ADMIN_URL)으로만 동작하며 HTTP로 노출되지 않는다.

    python -m app.cli migrate
    python -m app.cli create-teacher <login_id> <display_name>
    python -m app.cli create-class <name>
    python -m app.cli assign-teacher <class_id> <login_id> [--provenance]
    python -m app.cli add-consent-text <body_file>
"""

import argparse
import getpass
import os
import sys
import uuid
from pathlib import Path

from sqlalchemy import create_engine, func, select, update
from sqlalchemy.orm import Session

from app.core.security import hash_password, password_policy_ok
from app.models import (
    PURPOSE_CLASS_SHARE,
    Base,
    ClassTeacher,
    ConsentText,
    SchoolClass,
    User,
)

CREATE_SCHEMAS = (
    "CREATE SCHEMA IF NOT EXISTS identity; CREATE SCHEMA IF NOT EXISTS consent; "
    "CREATE SCHEMA IF NOT EXISTS photo; CREATE SCHEMA IF NOT EXISTS dist; CREATE SCHEMA IF NOT EXISTS audit;"
)
SECURITY_SQL = Path(__file__).resolve().parent.parent / "migrations" / "security.sql"


def admin_engine():
    url = os.environ.get("PG_ADMIN_URL")
    if not url:
        sys.exit("PG_ADMIN_URL is required")
    return create_engine(url, hide_parameters=True)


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
    with Session(admin_engine()) as db, db.begin():
        db.add(User(role="teacher", login_id=args.login_id, display_name=args.display_name,
                    password_hash=hash_password(password)))
    print("created")


def create_class(args) -> None:
    with Session(admin_engine()) as db, db.begin():
        cls = SchoolClass(name=args.name)
        db.add(cls)
        db.flush()
        print(cls.id)


def assign_teacher(args) -> None:
    with Session(admin_engine()) as db, db.begin():
        teacher = db.execute(
            select(User.id).where(User.login_id == args.login_id, User.role == "teacher")
        ).scalar_one_or_none()
        if teacher is None:
            sys.exit("teacher not found")
        class_id = uuid.UUID(args.class_id)
        # 권한 변경도 학급 잠금 규약에 참여한다 (상세설계 §5)
        db.execute(select(SchoolClass.id).where(SchoolClass.id == class_id).with_for_update())
        db.merge(ClassTeacher(class_id=class_id, teacher_id=teacher, can_lookup_provenance=args.provenance))
    print("assigned")


def add_consent_text(args) -> None:
    body = Path(args.body_file).read_text(encoding="utf-8")
    with Session(admin_engine()) as db, db.begin():
        current = db.execute(
            select(func.max(ConsentText.version)).where(ConsentText.purpose == PURPOSE_CLASS_SHARE)
        ).scalar() or 0
        db.execute(update(ConsentText).where(ConsentText.purpose == PURPOSE_CLASS_SHARE).values(active=False))
        db.add(ConsentText(purpose=PURPOSE_CLASS_SHARE, version=current + 1, body=body, active=True))
    print(f"consent text v{current + 1} active")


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
    args = parser.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
