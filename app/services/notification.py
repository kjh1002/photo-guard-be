"""notification-service: 교사 본인 수신 알림 조회·읽음 처리 (기획서 2.4).

보안 근거: 상세설계 §3(교사 본인 수신분만), §8(RLS own_read·own_update로 DB에서도 수신자 본인만).
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import func, select, update

from app.core.app_factory import create_app, current_principal
from app.core.authz import Principal
from app.core.db import transaction
from app.core.errors import NotFound
from app.models import Notification

router = APIRouter()
Auth = Annotated[Principal, Depends(current_principal)]


def _require_teacher(p: Principal) -> None:
    if p.role != "teacher":
        raise NotFound()


@router.get("/notifications")
def list_notifications(p: Auth) -> list[dict]:
    _require_teacher(p)
    with transaction(p) as db:
        rows = db.execute(
            select(Notification.id, Notification.kind, Notification.photo_id, Notification.child_id,
                   Notification.created_at, Notification.read_at)
            # 수신자 본인 + 지금 담임인 학급만 (담임 해제 후에는 그 학급 알림을 보지 않는다)
            .where(Notification.recipient_user_id == p.user_id, Notification.class_id.in_(p.teacher_classes))
            .order_by(Notification.created_at.desc())
            .limit(50)
        ).all()
    return [
        {
            "id": str(r.id),
            "kind": r.kind,
            "photo_id": str(r.photo_id) if r.photo_id else None,
            "child_id": str(r.child_id) if r.child_id else None,
            "created_at": r.created_at.isoformat(),
            "read_at": r.read_at.isoformat() if r.read_at else None,
        }
        for r in rows
    ]


@router.post("/notifications/{notification_id}/read")
def mark_read(notification_id: uuid.UUID, p: Auth) -> dict[str, bool]:
    _require_teacher(p)
    with transaction(p) as db:
        updated = db.execute(
            update(Notification)
            .where(
                Notification.id == notification_id,
                Notification.recipient_user_id == p.user_id,
                Notification.class_id.in_(p.teacher_classes),
            )
            .values(read_at=func.coalesce(Notification.read_at, func.now()))  # 이미 읽었으면 시각 유지
        ).rowcount
    if updated != 1:
        raise NotFound()  # 타인 알림·없는 알림 구분 없음
    return {"ok": True}


app = create_app("notification", [router])
