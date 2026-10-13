"""distribution-service: 학급 앨범 목록, 수령자별 배포번호를 새긴 사진 배포 (기획서 2.3·2.4).

보안 근거: 상세설계 §3(권한), §5(불변조건 I1–I4·잠금 규약·배포 4단계), §6(토큰·배포본), §10-7(렌더 자원 예산).
공통본을 그대로 돌려주는 코드 경로는 없다. 모든 이미지 응답은 render()와 최종 승인 커밋을 거친다.
"""

import asyncio
import logging
import threading
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator, Iterable
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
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
log = logging.getLogger("photoguard")

# 렌더 동시 실행 프로세스당 4개, 비대기 획득 → 초과 즉시 503 (상세설계 §10-7, 시큐어코딩가이드 코드오류-자원 고갈).
# 동기 엔드포인트는 스레드풀에서 실행되므로 클라이언트가 끊겨도 렌더가 끝날 때까지 슬롯을 점유한다.
_RENDER_SLOTS = threading.BoundedSemaphore(4)
# 진행 중인 이미지 응답(렌더 전 ~ 본문 전송 완료) 프로세스당 16개, 비대기 획득 → 초과 즉시 503.
# 느린 수신자에게 보내는 중인 배포본 버퍼까지 상한에 포함한다 (R4-F6, 시큐어코딩가이드 코드오류-자원 고갈)
_SEND_SLOTS = threading.BoundedSemaphore(16)
_SEND_CHUNK = 64 * 1024
_SEND_DEADLINE_S = 30.0  # 응답 시작부터 마지막 바이트까지 전체 상한 (느린 수신자 점유 차단)
_TOKEN_ATTEMPTS = 3

_IMAGE_HEADERS = {
    "Cache-Control": "no-store, private",
    "Content-Disposition": 'attachment; filename="photo.jpg"',
}


class ImageUnavailable(AppError):
    # 저장소 오류·렌더 실패 원인을 구분해 알리지 않는다 (시큐어코딩가이드 에러처리-오류메시지 정보노출)
    status, code, message = 503, "IMAGE_UNAVAILABLE", "사진을 불러올 수 없어요. 잠시 후 다시 시도해 주세요."


Snapshots = dict[uuid.UUID, dict[uuid.UUID, int]]  # version_id → {child_id: 게시 시점 동의 버전}


def _snapshots(db: Session, class_id: uuid.UUID, version_ids: Iterable[uuid.UUID]) -> Snapshots:
    snapshots: Snapshots = defaultdict(dict)
    for r in db.execute(
        select(VersionChild.version_id, VersionChild.child_id, VersionChild.consent_version).where(
            VersionChild.class_id == class_id, VersionChild.version_id.in_(list(version_ids))
        )
    ):
        snapshots[r.version_id][r.child_id] = r.consent_version
    return snapshots


def _consented(db: Session, class_id: uuid.UUID, snapshots: Snapshots) -> set[uuid.UUID]:
    """노출 아동 전원이 지금도 유효 동의이고 동의 버전이 게시 스냅샷과 같은 버전만 (상세설계 §5 I2). group 전용 —
    individual 사진은 그 가족에게만 가므로 학급 공개 동의 대상이 아니다 (상세설계 §4)."""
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
    return {v for v, snap in snapshots.items() if exposure_allowed(snap, current)}


@router.get("/classes/{class_id}/album")
def album(class_id: uuid.UUID, p: Auth) -> list[dict]:
    """앨범 목록. 항목은 {photo_id, scope, status, created_at}만 (상세설계 §3 응답 필드 최소화).

    individual 사진은 담임과 노출 아동의 보호자에게만 보인다 (Principal.can_view).
    차단됐거나 동의 스냅샷이 맞지 않는 사진은 "blocked"로 내려 FE가 '잠시 내려간 사진'으로 표시한다.
    만료·삭제 중 사진은 목록에서 뺀다 (상세설계 §11).
    """
    p.require_member(class_id)
    with transaction(p) as db:
        rows = db.execute(
            select(Photo.id, Photo.scope, Photo.status, Photo.current_version_id, Photo.created_at)
            .where(
                Photo.class_id == class_id,
                Photo.status.in_(("active", "blocked")),
                Photo.current_version_id.is_not(None),
                Photo.share_ends_at > func.now(),
            )
            .order_by(Photo.created_at.desc())
        ).all()
        snapshots = _snapshots(db, class_id, (r.current_version_id for r in rows))
        rows = [r for r in rows if p.can_view(class_id, r.scope, snapshots.get(r.current_version_id, {}))]
        allowed = _consented(db, class_id, {
            r.current_version_id: snapshots.get(r.current_version_id, {})
            for r in rows if r.status == "active" and r.scope == "group"
        })
    return [
        {
            "photo_id": str(r.id),
            "scope": r.scope,
            "status": "active" if r.status == "active" and (r.scope == "individual" or r.current_version_id in allowed)
            else "blocked",
            "created_at": r.created_at.isoformat(),
        }
        for r in rows
    ]


class _ImageResponse(StreamingResponse):
    """승인 커밋이 끝난 배포본을 고정 크기 조각으로 보낸다. 전송 슬롯은 전송 완료·끊김·시간 초과 어느 경우든
    이 응답이 끝날 때 반환한다 (R4-F6). 전체 전송 시간은 _SEND_DEADLINE_S로 제한한다."""

    def __init__(self, jpeg: bytes):
        super().__init__(self._chunks(jpeg), media_type="image/jpeg", headers=_IMAGE_HEADERS)

    @staticmethod
    async def _chunks(jpeg: bytes) -> AsyncIterator[memoryview]:
        view = memoryview(jpeg)
        for i in range(0, len(view), _SEND_CHUNK):
            yield view[i : i + _SEND_CHUNK]

    async def __call__(self, scope, receive, send) -> None:
        try:
            async with asyncio.timeout(_SEND_DEADLINE_S):
                await super().__call__(scope, receive, send)
        except TimeoutError:
            # 이미 헤더를 보냈으므로 오류 본문 없이 연결을 끊는다. 승인 기록은 그대로 남는다 (상세설계 §5 보장 범위)
            log.warning("image send deadline exceeded")
        finally:
            _SEND_SLOTS.release()


def _existing_token(db: Session, p: Principal, class_id: uuid.UUID, photo_id: uuid.UUID,
                    version_id: uuid.UUID) -> tuple[uuid.UUID, bytes] | None:
    """같은 (버전, 수령자, 목적)으로 이미 승인된 발급 행이 있으면 재사용한다.
    요청마다 행이 쌓이는 것을 막고(OWASP A04 자원 증가), 같은 수령자에게는 같은 번호가 보인다 (상세설계 §6)."""
    row = db.execute(
        select(DistToken.id, DistToken.token)
        .where(
            DistToken.class_id == class_id,
            DistToken.photo_id == photo_id,
            DistToken.version_id == version_id,
            DistToken.recipient_user_id == p.user_id,
            DistToken.purpose == PURPOSE_CLASS_SHARE,
            DistToken.approved_at.is_not(None),
        )
        .order_by(DistToken.approved_at)
        .limit(1)
    ).one_or_none()
    return None if row is None else (row.id, row.token)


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
def image(photo_id: uuid.UUID, p: Auth, size: Literal["thumb", "full"] = "thumb") -> StreamingResponse:
    rate_limit("image", str(p.user_id), 300, 600)
    if not _SEND_SLOTS.acquire(blocking=False):
        raise Busy()
    response = None
    try:
        # ⑤ 승인 커밋이 끝난 뒤에만 전송 (I3). 이후 슬롯 반환은 _ImageResponse가 전송을 마칠 때 한다
        response = _ImageResponse(_approved_image(photo_id, p, size))
        return response
    finally:
        if response is None:  # 거부·오류: 바이트 없이 슬롯만 반환
            _SEND_SLOTS.release()


def _deliverable(db: Session, class_id: uuid.UUID, scope: str, version_id: uuid.UUID) -> dict[uuid.UUID, int]:
    """버전의 노출 아동 스냅샷. group은 동의 조건(I2)까지 만족해야 한다. 실패 시 NotFound."""
    snapshot = _snapshots(db, class_id, [version_id]).get(version_id, {})  # 노출 아동 없음 = 빈 스냅샷
    if scope == "group" and version_id not in _consented(db, class_id, {version_id: snapshot}):
        raise NotFound()
    return snapshot


def _approved_image(photo_id: uuid.UUID, p: Principal, size: Literal["thumb", "full"]) -> bytes:
    # ① 짧은 읽기 트랜잭션: 학급은 요청이 아니라 사진 행에서 정한다. 버전을 확정한다
    with transaction(p) as db:
        photo = db.execute(
            select(Photo.class_id, Photo.scope, Photo.current_version_id)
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
        class_id, scope, version_id = photo.class_id, photo.scope, photo.current_version_id
        # 열람 자격: individual 사진은 담임 또는 노출 아동의 확인된 보호자만 (상세설계 §3, authz 단일 규칙)
        p.require_viewer(class_id, scope, _deliverable(db, class_id, scope, version_id))
        object_id = db.execute(
            select(PhotoVersion.object_id).where(
                PhotoVersion.id == version_id, PhotoVersion.photo_id == photo_id, PhotoVersion.class_id == class_id
            )
        ).scalar_one_or_none()
        if object_id is None:
            raise NotFound()
        existing = _existing_token(db, p, class_id, photo_id, version_id)

    # ② 발급 행 (미승인 상태 — 출처 조회 대상 아님). 이미 승인된 행이 있으면 재사용
    reused = existing is not None
    token_id, token = existing if reused else _issue_token(p, class_id, photo_id, version_id)

    # ③ 잠금 없이 렌더링
    jpeg = _render_marked(object_id, token, size)

    # ④ 새 트랜잭션: 학급 잠금 → 잠금 아래 재조회 → 조건부 승인. 실패 시 버퍼는 버려진다 (I1·I3·I4)
    # 만료는 트랜잭션 시작 시각(now())이 아니라 잠금을 얻은 뒤의 실제 시각(clock_timestamp())으로 판정한다 (R4-F4)
    not_expired = Photo.share_ends_at > func.clock_timestamp()
    with transaction(p) as db:
        lock_class(db, class_id)
        still_current = db.execute(
            select(Photo.scope).where(
                Photo.id == photo_id,
                Photo.class_id == class_id,
                Photo.status == "active",
                Photo.current_version_id == version_id,
                not_expired,
            )
        ).scalar_one_or_none()
        if still_current is None:
            raise NotFound()
        # 수령자 자격(개별 사진이면 노출 아동의 보호자 관계)을 잠금 아래 DB 기준으로 재확인 (상세설계 §5 잠금 규약)
        recheck_recipient(db, p, class_id, still_current, _deliverable(db, class_id, still_current, version_id))
        still_valid = select(Photo.id).where(Photo.id == photo_id, Photo.class_id == class_id, not_expired).exists()
        if reused:
            # 재사용: 승인 UPDATE는 없지만 위의 재검사를 모두 통과해야 하고, 승인 행이 지금도 있어야 한다
            # 마지막 판정에도 만료를 다시 건다 — 재조회 도중 만료되면 승인하지 않는다 (R5)
            approved = db.execute(
                select(func.count()).select_from(DistToken)
                .where(DistToken.id == token_id, DistToken.approved_at.is_not(None), still_valid)
            ).scalar_one()
        else:
            approved = db.execute(
                update(DistToken)
                .where(DistToken.id == token_id, DistToken.approved_at.is_(None), still_valid)
                .values(approved_at=func.clock_timestamp())
            ).rowcount
        if approved != 1:
            raise NotFound()
    return jpeg


app = create_app("distribution", [router])
