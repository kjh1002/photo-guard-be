"""distribution-service: 학급 앨범 목록, 수령자별 배포번호를 새긴 사진 배포 (기획서 2.3·2.4).

보안 근거: 상세설계 §3(권한), §5(불변조건 I1–I4·잠금 규약·배포 4단계), §6(토큰·배포본), §10-7(렌더 자원 예산).
공통본을 그대로 돌려주는 코드 경로는 없다. 모든 이미지 응답은 render()와 최종 승인 커밋을 거친다.
"""

import threading
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Response
from psycopg.errors import UniqueViolation
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.app_factory import create_app, current_principal
from app.core.authz import Principal, recheck_recipient
from app.core.db import lock_class, transaction
from app.core.errors import AppError, Busy, NotFound
from app.core.security import rate_limit
from app.core.storage import StorageError, object_store
from app.models import (
    PURPOSE_CLASS_SHARE,
    ChildConsentState,
    DistToken,
    Photo,
    PhotoVersion,
    SchoolClass,
    VersionChild,
)
from photoguard.consent import ChildConsent, exposure_allowed
from photoguard.marking import MarkingError, new_token, render

router = APIRouter()
Auth = Annotated[Principal, Depends(current_principal)]

# 렌더 동시 실행 프로세스당 4개, 비대기 획득 → 초과 즉시 503 (상세설계 §10-7, 시큐어코딩가이드 코드오류-자원 고갈).
# 동기 엔드포인트는 스레드풀에서 실행되므로 클라이언트가 끊겨도 렌더가 끝날 때까지 슬롯을 점유한다.
_RENDER_SLOTS = threading.BoundedSemaphore(4)
_TOKEN_ATTEMPTS = 3

# 시험용 훅: ③ 렌더링과 ④ 최종 승인 사이에 경쟁 상태를 강제로 끼워 넣는다 (상세설계 §5 경쟁 시험)
_before_approve: Callable[[], None] | None = None

_IMAGE_HEADERS = {
    "Cache-Control": "no-store, private",
    "Content-Disposition": 'attachment; filename="photo.jpg"',
}


class ImageUnavailable(AppError):
    # 저장소 오류·렌더 실패 원인을 구분해 알리지 않는다 (시큐어코딩가이드 에러처리-오류메시지 정보노출)
    status, code, message = 503, "IMAGE_UNAVAILABLE", "사진을 불러올 수 없어요. 잠시 후 다시 시도해 주세요."


def _allowed_versions(db: Session, class_id: uuid.UUID, version_ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    """노출 아동 전원이 지금도 유효 동의이고 동의 버전이 게시 스냅샷과 같은 버전만 (상세설계 §5 I2)."""
    version_ids = list(version_ids)
    snapshots: dict[uuid.UUID, dict[uuid.UUID, int]] = defaultdict(dict)
    for r in db.execute(
        select(VersionChild.version_id, VersionChild.child_id, VersionChild.consent_version).where(
            VersionChild.class_id == class_id, VersionChild.version_id.in_(version_ids)
        )
    ):
        snapshots[r.version_id][r.child_id] = r.consent_version
    children = {c for snap in snapshots.values() for c in snap}
    current = {
        r.child_id: ChildConsent(r.effective, r.version)
        for r in db.execute(
            select(ChildConsentState.child_id, ChildConsentState.effective, ChildConsentState.version).where(
                ChildConsentState.class_id == class_id,
                ChildConsentState.purpose == PURPOSE_CLASS_SHARE,
                ChildConsentState.child_id.in_(children),
            )
        )
    }
    return {v for v in version_ids if exposure_allowed(snapshots.get(v, {}), current)}


@router.get("/classes/{class_id}/album")
def album(class_id: uuid.UUID, p: Auth) -> list[dict]:
    """앨범 목록. 항목은 {photo_id, status, created_at}만 (상세설계 §3 응답 필드 최소화).

    차단됐거나 동의 스냅샷이 맞지 않는 사진은 "blocked"로 내려 FE가 '잠시 내려간 사진'으로 표시한다.
    만료·삭제 중 사진은 목록에서 뺀다 (상세설계 §11).
    """
    p.require_member(class_id)
    with transaction(p) as db:
        rows = db.execute(
            select(Photo.id, Photo.status, Photo.current_version_id, Photo.created_at)
            .where(
                Photo.class_id == class_id,
                Photo.status.in_(("active", "blocked")),
                Photo.current_version_id.is_not(None),
                Photo.share_ends_at > func.now(),
            )
            .order_by(Photo.created_at.desc())
        ).all()
        allowed = _allowed_versions(db, class_id, (r.current_version_id for r in rows if r.status == "active"))
    return [
        {
            "photo_id": str(r.id),
            "status": "active" if r.status == "active" and r.current_version_id in allowed else "blocked",
            "created_at": r.created_at.isoformat(),
        }
        for r in rows
    ]


def _issue_token(p: Principal, class_id: uuid.UUID, photo_id: uuid.UUID, version_id: uuid.UUID) -> tuple[uuid.UUID, bytes]:
    """② 발급 행 생성. 수령자는 세션 주체로만 정한다. 토큰 유일 제약 위반 시에만 새 트랜잭션으로 재시도."""
    for _ in range(_TOKEN_ATTEMPTS):
        token = new_token()
        row = DistToken(
            token=token,
            class_id=class_id,
            photo_id=photo_id,
            version_id=version_id,
            recipient_user_id=p.user_id,
            purpose=PURPOSE_CLASS_SHARE,
        )
        try:
            with transaction(p) as db:
                db.add(row)
        except IntegrityError as exc:
            if isinstance(exc.orig, UniqueViolation):
                continue
            raise NotFound() from None  # 그 사이 버전이 삭제된 경우 등 (FK 위반)
        return row.id, token
    raise Busy()


def _render_marked(object_id: uuid.UUID, token: bytes, size: Literal["thumb", "full"]) -> bytes:
    """③ DB 잠금 없이 복호화·축소·번호 삽입·인코딩·잔존 검사."""
    if not _RENDER_SLOTS.acquire(blocking=False):
        raise Busy()
    try:
        return render(object_store().get(object_id), token, size)
    except (StorageError, MarkingError):
        raise ImageUnavailable() from None
    finally:
        _RENDER_SLOTS.release()


@router.get("/photos/{photo_id}/image")
def image(photo_id: uuid.UUID, p: Auth, size: Literal["thumb", "full"] = "thumb") -> Response:
    rate_limit("image", str(p.user_id), 300, 600)

    # ① 짧은 읽기 트랜잭션: 학급은 요청이 아니라 사진 행에서 정한다. 버전을 확정한다
    with transaction(p) as db:
        photo = db.execute(
            select(Photo.class_id, Photo.current_version_id)
            .join(SchoolClass, SchoolClass.id == Photo.class_id)
            .where(
                Photo.id == photo_id,
                Photo.status == "active",
                Photo.share_ends_at > func.now(),
                SchoolClass.status == "active",
            )
        ).one_or_none()
        if photo is None or photo.current_version_id is None:
            raise NotFound()
        p.require_member(photo.class_id)
        class_id, version_id = photo.class_id, photo.current_version_id
        object_id = db.execute(
            select(PhotoVersion.object_id).where(
                PhotoVersion.id == version_id, PhotoVersion.photo_id == photo_id, PhotoVersion.class_id == class_id
            )
        ).scalar_one_or_none()
        if object_id is None or version_id not in _allowed_versions(db, class_id, [version_id]):
            raise NotFound()

    # ② 발급 행 (미승인 상태 — 출처 조회 대상 아님)
    token_id, token = _issue_token(p, class_id, photo_id, version_id)

    # ③ 잠금 없이 렌더링
    jpeg = _render_marked(object_id, token, size)

    if _before_approve is not None:
        _before_approve()

    # ④ 새 트랜잭션: 학급 잠금 → 잠금 아래 재조회 → 조건부 승인. 실패 시 버퍼는 버려진다 (I1·I3·I4)
    with transaction(p) as db:
        lock_class(db, class_id)
        recheck_recipient(db, p, class_id)
        still_current = db.execute(
            select(Photo.id).where(
                Photo.id == photo_id,
                Photo.class_id == class_id,
                Photo.status == "active",
                Photo.current_version_id == version_id,
                Photo.share_ends_at > func.now(),
            )
        ).first()
        if still_current is None or version_id not in _allowed_versions(db, class_id, [version_id]):
            raise NotFound()
        approved = db.execute(
            update(DistToken)
            .where(DistToken.id == token_id, DistToken.approved_at.is_(None))
            .values(approved_at=func.now())
        ).rowcount
        if approved != 1:
            raise NotFound()

    # ⑤ 승인 커밋이 끝난 뒤에만 전송 (I3)
    return Response(content=jpeg, media_type="image/jpeg", headers=_IMAGE_HEADERS)


app = create_app("distribution", [router])
