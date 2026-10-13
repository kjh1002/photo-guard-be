"""시연용 데이터 생성 (관리자 DB 계정으로 실행; 운영 CLI 역할에는 아동 생성 권한이 없다).

    PG_ADMIN_URL=... DEMO_PASSWORD=... python scripts/seed_demo.py [반이름] [교사 로그인ID]

교사 1명·반 1개·아동 5명을 만든다. 동의 상태: 2명 동의 / 1명 거절 / 2명 미응답(가족 미연결).
보호자 계정도 같은 비밀번호로 만들어 학부모 화면 시연에 쓴다. 실제 아동 정보는 넣지 않는다.
"""

import logging
import os
import sys
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.security import hash_password, password_policy_ok
from app.models import (
    Child,
    ChildConsentState,
    ClassTeacher,
    ConsentText,
    GuardianConsent,
    GuardianLink,
    Invite,
    SchoolClass,
    User,
)

log = logging.getLogger("photoguard.seed")


def main() -> None:
    logging.basicConfig(format="%(message)s", level=logging.INFO)
    class_name = sys.argv[1] if len(sys.argv) > 1 else "무지개반"
    teacher_id = sys.argv[2] if len(sys.argv) > 2 else "demo-teacher"
    password = os.environ.get("DEMO_PASSWORD", "")
    if not password_policy_ok(password, teacher_id):
        sys.exit("DEMO_PASSWORD must satisfy the password policy (10+ chars, not all digits, 4+ distinct)")
    url = os.environ.get("PG_ADMIN_URL")
    if not url:
        sys.exit("PG_ADMIN_URL is required")
    engine = create_engine(url, hide_parameters=True)

    with Session(engine) as db, db.begin():
        cls = SchoolClass(name=class_name)
        teacher = User(role="teacher", login_id=teacher_id, display_name="김선생", password_hash=hash_password(password))
        db.add_all([cls, teacher])
        db.flush()
        db.add(ClassTeacher(class_id=cls.id, teacher_id=teacher.id, can_lookup_provenance=True))
        text_id = db.execute(
            select(ConsentText.id).where(ConsentText.active.is_(True)).order_by(ConsentText.version.desc()).limit(1)
        ).scalar_one_or_none()
        if text_id is None:
            text = ConsentText(purpose="class_share", version=1, body="반 친구 가족들에게 얼굴 보여주기", active=True)
            db.add(text)
            db.flush()
            text_id = text.id
        children = []
        for alias in ("하늘", "서준", "다은", "지우", "민준"):
            child = Child(class_id=cls.id, alias=alias)
            db.add(child)
            db.flush()
            db.add(ChildConsentState(child_id=child.id, class_id=cls.id, purpose="class_share", version=1, effective=False))
            children.append(child)
        # 하늘·서준: 동의 / 다은: 거절 / 지우·민준: 가족 미연결(미응답)
        for child, granted in ((children[0], True), (children[1], True), (children[2], False)):
            guardian_login = f"demo-{child.alias}-{uuid.uuid4().hex[:4]}"
            guardian = User(role="guardian", login_id=guardian_login, display_name=f"{child.alias} 가족",
                            password_hash=hash_password(password))
            db.add(guardian)
            db.flush()
            invite = Invite(class_id=cls.id, child_id=child.id, code_hash=os.urandom(32), max_uses=1, used_count=1,
                            expires_at=datetime.now(UTC) + timedelta(days=1), created_by=teacher.id)
            db.add(invite)
            db.flush()
            link = GuardianLink(class_id=cls.id, child_id=child.id, guardian_id=guardian.id, invite_id=invite.id,
                                status="verified", decided_by=teacher.id, decided_at=datetime.now(UTC))
            db.add(link)
            db.flush()
            db.add(GuardianConsent(guardian_link_id=link.id, purpose="class_share", class_id=cls.id, child_id=child.id,
                                   granted=granted, text_id=text_id))
            state = db.execute(select(ChildConsentState).where(ChildConsentState.child_id == child.id)).scalar_one()
            state.effective, state.version = granted, 2
            log.info("guardian %s -> %s (%s)", guardian_login, child.alias, "동의" if granted else "거절")
        log.info("class %s (%s) teacher %s", class_name, cls.id, teacher_id)


if __name__ == "__main__":
    main()
