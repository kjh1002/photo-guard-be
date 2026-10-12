"""verdict-service: 지정 교사의 가시 배포번호 출처 조회 (기획서 2.2 그림 9·10, 2.3).

보안 근거: 상세설계 §3(지정 교사만), §6(토큰은 식별자, 권한 아님), §9(레이트리밋), §12(감사 기록).
승인된 발급 행과 (번호, 사진, 학급)이 정확히 일치할 때만 결과를 내고, 부분 일치·유사 후보는 알려주지 않는다.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.core.app_factory import create_app, current_principal
from app.core.authz import Principal, recheck_teacher
from app.core.db import lock_class, transaction
from app.core.errors import AppError, NotFound
from app.core.security import rate_limit
from app.models import (
    AccessLog,
    Child,
    ClassTeacher,
    DistToken,
    GuardianLink,
    PhotoVersion,
    User,
)
from photoguard.marking import parse_token

router = APIRouter()
Auth = Annotated[Principal, Depends(current_principal)]

NOTICE = "누가 퍼뜨렸는지를 알려주는 것은 아니에요"


class LookupIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    class_id: uuid.UUID
    photo_id: uuid.UUID
    token: str = Field(min_length=16, max_length=19)
    reason: str = Field(min_length=5, max_length=200)


class InvalidToken(AppError):
    status, code, message = 422, "INVALID_TOKEN", "사진 번호를 확인해 주세요."


@router.post("/lookup")
def lookup(body: LookupIn, p: Auth) -> dict:
    # 담임 역할만으로는 부족하다. 출처 조회 권한을 받은 지정 교사만 (상세설계 §3)
    p.require_provenance(body.class_id)
    rate_limit("provenance", str(p.user_id), 30, 3600)
    try:
        token = parse_token(body.token)
    except ValueError:
        raise InvalidToken() from None

    with transaction(p) as db:
        # 요청 시작 시점의 Principal을 믿지 않는다: 학급 잠금 → 계정·담임 재확인 → 지금도 지정 교사인지 확인 →
        # 조회·감사 기록을 한 트랜잭션에서 (R4-F3, 상세설계 §5 잠금 규약). 권한 회수와 조회가 직렬화된다
        lock_class(db, body.class_id)
        recheck_teacher(db, p, body.class_id)
        designated = db.execute(
            select(ClassTeacher.can_lookup_provenance).where(
                ClassTeacher.class_id == body.class_id, ClassTeacher.teacher_id == p.user_id
            )
        ).scalar_one_or_none()
        if designated is not True:
            raise NotFound()
        hit = db.execute(
            select(DistToken.recipient_user_id, DistToken.issued_at, DistToken.approved_at, PhotoVersion.version_no)
            .join(
                PhotoVersion,
                (PhotoVersion.id == DistToken.version_id) & (PhotoVersion.class_id == DistToken.class_id),
            )
            .where(
                DistToken.token == token,
                DistToken.photo_id == body.photo_id,
                DistToken.class_id == body.class_id,
                DistToken.approved_at.is_not(None),  # 미승인 발급(전송되지 않은 배포본)은 조회 대상 아님
            )
        ).one_or_none()
        # 일치 여부와 무관하게 조회 사실과 사유를 남긴다 (상세설계 §12)
        db.add(AccessLog(actor_id=p.user_id, action="provenance_lookup", class_id=body.class_id,
                         target_id=body.photo_id, reason=body.reason))
        if hit is None:
            return {"result": "unknown", "notice": NOTICE}
        name = db.execute(select(User.display_name).where(User.id == hit.recipient_user_id)).scalar_one()
        aliases = db.execute(
            select(Child.alias)
            .join(GuardianLink, (GuardianLink.child_id == Child.id) & (GuardianLink.class_id == Child.class_id))
            .where(
                GuardianLink.guardian_id == hit.recipient_user_id,
                GuardianLink.class_id == body.class_id,
                GuardianLink.status == "verified",
            )
            .order_by(Child.alias)
        ).scalars().all()
    return {
        "result": "match",
        "notice": NOTICE,
        "photo_id": str(body.photo_id),
        "version_no": hit.version_no,
        "recipient": {"display_name": name, "child_aliases": list(aliases)},
        "issued_at": hit.issued_at.isoformat(),
        "approved_at": hit.approved_at.isoformat(),
    }


app = create_app("verdict", [router])
