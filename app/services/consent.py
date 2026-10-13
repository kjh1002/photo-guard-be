"""consent-service: 동의문, 보호자별 동의·철회, 아동 유효 동의 조회, 철회 시 노출 사진 차단 (기획서 2.2·2.5).

보안 근거: 상세설계 §3(권한), §4(동의 모델), §5(철회 흐름·불변조건 I1·I2), §12(감사).
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy import func, select

from app.core.app_factory import create_app, current_principal
from app.core.authz import Principal, recheck_recipient
from app.core.consent_state import recompute_child_consent
from app.core.db import lock_class, transaction
from app.core.errors import Conflict, NotFound
from app.models import (
    PURPOSE_CLASS_SHARE,
    AccessLog,
    Child,
    ChildConsentState,
    ConsentEvent,
    ConsentText,
    GuardianConsent,
    GuardianLink,
    SchoolClass,
)

router = APIRouter()
Auth = Annotated[Principal, Depends(current_principal)]

_HISTORY_LIMIT = 100  # ponytail: 최근 100건만, 더 필요하면 페이지네이션 추가


class ConsentIn(BaseModel):
    # 알 수 없는 필드 거부·엄격한 bool (시큐어코딩가이드 입력데이터검증-부적절한 입력값)
    model_config = ConfigDict(extra="forbid")
    granted: StrictBool
    text_id: uuid.UUID


class StaleText(Conflict):
    code, message = "STALE_CONSENT_TEXT", "동의문이 바뀌었어요. 새로고침 후 다시 확인해 주세요."


def _current_text(db) -> ConsentText | None:
    # 공개 목적은 서버 상수 class_share 하나 (상세설계 §2). 활성 동의문 중 최신 버전이 현재 동의문
    return db.execute(
        select(ConsentText)
        .where(ConsentText.purpose == PURPOSE_CLASS_SHARE, ConsentText.active.is_(True))
        .order_by(ConsentText.version.desc())
        .limit(1)
    ).scalar_one_or_none()


def _state(db, child_id: uuid.UUID) -> ChildConsentState:
    return db.execute(
        select(ChildConsentState).where(
            ChildConsentState.child_id == child_id, ChildConsentState.purpose == PURPOSE_CLASS_SHARE
        )
    ).scalar_one()


@router.get("/texts/current")
def current_text(p: Auth) -> dict:
    with transaction(p) as db:
        t = _current_text(db)
        if t is None:
            raise NotFound()
        return {"text_id": str(t.id), "version": t.version, "body": t.body}


@router.get("/children/{child_id}")
def child_consent(child_id: uuid.UUID, p: Auth) -> dict:
    """담임(학급의 모든 아동) 또는 그 아동의 확인된 보호자만. 그 외(같은 반 타 아동 보호자 포함)는 404 (상세설계 §3)."""
    guardian = p.guardian_children.get(child_id)
    with transaction(p) as db:
        child = db.execute(select(Child.class_id, Child.alias).where(Child.id == child_id)).one_or_none()
        if child is None:
            raise NotFound()
        if guardian is None:
            p.require_teacher(child.class_id)  # 객체의 class_id로 판정 (요청 값 불신)
        state = _state(db, child_id)
        mine = None
        if guardian is not None:
            mine = db.execute(
                select(GuardianConsent.granted, GuardianConsent.text_id, GuardianConsent.updated_at).where(
                    GuardianConsent.guardian_link_id == guardian[1], GuardianConsent.purpose == PURPOSE_CLASS_SHARE
                )
            ).one_or_none()
        events = db.execute(
            select(ConsentEvent.kind, ConsentEvent.actor_id, ConsentEvent.guardian_link_id,
                   ConsentEvent.after_effective, ConsentEvent.child_version, ConsentEvent.created_at)
            .where(ConsentEvent.child_id == child_id, ConsentEvent.purpose == PURPOSE_CLASS_SHARE)
            .order_by(ConsentEvent.child_version.desc())  # 아동 동의 버전은 변경마다 +1 → 최신순 정렬 기준
            .limit(_HISTORY_LIMIT)
        ).all()

    def item(e) -> dict:
        out = {"kind": e.kind, "after_effective": e.after_effective, "version": e.child_version,
               "created_at": e.created_at.isoformat()}
        if guardian is None:
            # 담임은 관계 ID로 보호자 확인 화면(guardian-links)과 대조한다
            out["guardian_link_id"] = str(e.guardian_link_id) if e.guardian_link_id else None
        else:
            # 보호자 응답에는 타 보호자 식별 정보를 넣지 않는다 (상세설계 §3 응답 필드 최소화)
            out["actor"] = "me" if e.actor_id == p.user_id else "other"
        return out

    return {
        "child_id": str(child_id),
        "alias": child.alias,
        "effective": state.effective,
        "version": state.version,
        "my_grant": None if mine is None else {
            "granted": mine.granted, "text_id": str(mine.text_id), "updated_at": mine.updated_at.isoformat()
        },
        "history": [item(e) for e in events],
    }


@router.put("/children/{child_id}")
def set_consent(child_id: uuid.UUID, body: ConsentIn, p: Auth) -> dict:
    """보호자 본인의 동의만 변경한다. 교사·타 아동 보호자·미확인 보호자는 404 (상세설계 §3)."""
    class_id, link_id = p.require_guardian_of(child_id)
    with transaction(p) as db:
        lock_class(db, class_id)
        # 잠금 이후 계정 재확인: 사용자 행 FOR SHARE + status·auth_version 대조 → 계정 비활성화·비밀번호 변경과
        # 직렬화된다 (R4-F3, 상세설계 §5). 아래의 정확한 관계·아동 검사를 대신하지 않는다
        recheck_recipient(db, p, class_id)
        # 잠금 이후 재조회: 관계가 그 사이 해제됐거나 학급이 종료됐으면 거부 (상세설계 §5 잠금 규약)
        still = db.execute(
            select(GuardianLink.id)
            .join(SchoolClass, SchoolClass.id == GuardianLink.class_id)
            .where(GuardianLink.id == link_id, GuardianLink.guardian_id == p.user_id,
                   GuardianLink.child_id == child_id, GuardianLink.status == "verified",
                   SchoolClass.status == "active")
        ).first()
        if still is None:
            raise NotFound()
        text_row = _current_text(db)
        if text_row is None or text_row.id != body.text_id:
            raise StaleText()  # 현재 활성 동의문에만 동의 가능 (상세설계 §2)
        row = db.execute(
            select(GuardianConsent).where(
                GuardianConsent.guardian_link_id == link_id, GuardianConsent.purpose == PURPOSE_CLASS_SHARE
            )
        ).scalar_one_or_none()
        if row is not None and row.granted == body.granted and row.text_id == body.text_id:
            # 같은 값 재전송은 변경 없음 — 버전을 올려 멀쩡한 사진을 차단하지 않는다
            state = _state(db, child_id)
            return {"granted": body.granted, "effective": state.effective, "version": state.version}
        if row is None:
            db.add(GuardianConsent(guardian_link_id=link_id, purpose=PURPOSE_CLASS_SHARE, class_id=class_id,
                                   child_id=child_id, granted=body.granted, text_id=body.text_id))
        else:
            row.granted, row.text_id, row.updated_at = body.granted, body.text_id, func.now()
        db.flush()
        state = recompute_child_consent(
            db, class_id=class_id, child_id=child_id, actor_id=p.user_id,
            kind="grant" if body.granted else "withdraw", guardian_link_id=link_id, text_id=body.text_id,
        )
        # 감사 기록: 동의 변경 (상세설계 §12)
        db.add(AccessLog(actor_id=p.user_id, action="consent_change", class_id=class_id, target_id=child_id))
        return {"granted": body.granted, "effective": state.effective, "version": state.version}


@router.get("/classes/{class_id}")
def class_consents(class_id: uuid.UUID, p: Auth) -> list[dict]:
    """담임 전용 학급 동의 현황 ("보여줄 아이 고르기")."""
    p.require_teacher(class_id)
    with transaction(p) as db:
        # answered: 확인된 보호자 중 한 명이라도 동의 여부를 답했는지 ("아직 답이 없어요" 구분용)
        answered = (
            select(GuardianConsent.guardian_link_id)
            .where(GuardianConsent.child_id == Child.id, GuardianConsent.purpose == PURPOSE_CLASS_SHARE)
            .exists()
        )
        rows = db.execute(
            select(Child.id, Child.alias, ChildConsentState.effective, ChildConsentState.version, answered.label("answered"))
            .join(ChildConsentState, (ChildConsentState.child_id == Child.id)
                  & (ChildConsentState.purpose == PURPOSE_CLASS_SHARE))
            .where(Child.class_id == class_id)
            .order_by(Child.created_at)
        ).all()
    return [
        {"child_id": str(r.id), "alias": r.alias, "effective": r.effective, "version": r.version, "answered": r.answered}
        for r in rows
    ]


app = create_app("consent", [router])
