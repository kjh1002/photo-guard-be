"""아동 동의 상태 재계산 — 동의 변경(consent)과 관계 확인·해제(identity)가 공유한다 (상세설계 §4).

반드시 lock_class() 이후에 호출한다. 유효 동의에 영향을 주는 변경마다 아동 동의 버전을 올린다.
"""

import uuid

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models import (
    PURPOSE_CLASS_SHARE,
    ChildConsentState,
    ClassTeacher,
    ConsentEvent,
    GuardianConsent,
    GuardianLink,
    Notification,
    Photo,
    VersionChild,
)
from photoguard.consent import effective_consent


def recompute_child_consent(
    db: Session,
    *,
    class_id: uuid.UUID,
    child_id: uuid.UUID,
    actor_id: uuid.UUID,
    kind: str,
    guardian_link_id: uuid.UUID | None = None,
    text_id: uuid.UUID | None = None,
) -> ChildConsentState:
    state = db.execute(
        select(ChildConsentState).where(
            ChildConsentState.child_id == child_id,
            ChildConsentState.class_id == class_id,
            ChildConsentState.purpose == PURPOSE_CLASS_SHARE,
        )
    ).scalar_one()
    verified = db.execute(
        select(GuardianLink.id).where(
            GuardianLink.child_id == child_id,
            GuardianLink.class_id == class_id,
            GuardianLink.status == "verified",
        )
    ).scalars().all()
    grants = dict(
        db.execute(
            select(GuardianConsent.guardian_link_id, GuardianConsent.granted).where(
                GuardianConsent.child_id == child_id,
                GuardianConsent.class_id == class_id,
                GuardianConsent.purpose == PURPOSE_CLASS_SHARE,
            )
        ).all()
    )
    before = state.effective
    state.effective = effective_consent(verified, grants)
    state.version += 1
    db.add(
        ConsentEvent(
            class_id=class_id,
            child_id=child_id,
            purpose=PURPOSE_CLASS_SHARE,
            actor_id=actor_id,
            guardian_link_id=guardian_link_id,
            kind=kind,
            text_id=text_id,
            before_effective=before,
            after_effective=state.effective,
            child_version=state.version,
        )
    )
    db.flush()
    # 동의 버전이 바뀌면 이 아동이 노출된 현재 버전은 스냅샷 불일치로 이미 배포 불가다 (I2).
    # 동의 변경·관계 확인/해제 모든 경로에서 해당 활성 사진을 blocked로 표시해 상태를 사실과 일치시키고
    # 담임 재검수를 요구한다. 재동의는 차단된 사진을 되살리지 않는다 — 재게시(새 스냅샷)만 가능.
    # 개별(individual) 사진은 그 가족에게만 가므로 학급 공개 동의와 무관하다 (상세설계 §4)
    blocked = db.execute(
        update(Photo)
        .where(
            Photo.class_id == class_id,
            Photo.scope == "group",
            Photo.status == "active",
            Photo.current_version_id.in_(
                select(VersionChild.version_id).where(VersionChild.child_id == child_id, VersionChild.class_id == class_id)
            ),
        )
        .values(status="blocked", blocked_reason="consent", revision=Photo.revision + 1)
        .returning(Photo.id)
        .execution_options(synchronize_session=False)
    ).scalars().all()
    if blocked:
        teachers = db.execute(select(ClassTeacher.teacher_id).where(ClassTeacher.class_id == class_id)).scalars().all()
        note = "consent_withdrawn" if not state.effective else "consent_changed"
        db.add_all([
            Notification(class_id=class_id, recipient_user_id=t, kind=note, photo_id=photo_id, child_id=child_id)
            for t in teachers for photo_id in blocked
        ])
    return state
