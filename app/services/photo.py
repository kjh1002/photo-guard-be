"""photo-service: 사진 게시·재게시·목록·삭제·신고 (기획서 2.4).

보안 근거: 상세설계 §3(권한), §5(잠금·revision·상태 전이), §10(업로드 자원 예산), §11(저장소·삭제 수명주기).
"""

import asyncio
import logging
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, Json, ValidationError, model_validator
from redis import RedisError
from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartParser

from app.core import jobs
from app.core.app_factory import create_app, current_principal
from app.core.authz import Principal, recheck_recipient, recheck_teacher
from app.core.db import lock_class, transaction
from app.core.errors import AppError, Busy, Conflict, NotFound, TooLarge
from app.core.lifecycle import finish_photo_delete, mark_objects_deleting, mark_photo_deleting, purge_objects
from app.core.security import rate_limit, redis_call, redis_client
from app.core.storage import object_store
from app.models import (
    PURPOSE_CLASS_SHARE,
    AccessLog,
    Child,
    ChildConsentState,
    ClassTeacher,
    GuardianLink,
    Notification,
    Photo,
    PhotoVersion,
    Report,
    SchoolClass,
    StoredObject,
    VersionChild,
)
from photoguard.image import MAX_BYTES, NormalizedImage

# multipart 파일을 메모리에서만 다룬다: 본문 상한(11MiB)보다 스풀 임계값이 크므로 디스크 임시파일이 생기지 않는다
# (상세설계 §10-3, 시큐어코딩가이드 보안기능-중요정보 평문저장)
MultiPartParser.spool_max_size = 11 * 1024 * 1024

log = logging.getLogger("photoguard")
router = APIRouter()
Auth = Annotated[Principal, Depends(current_principal)]

MAX_UPLOADS = 4
_upload_slots = threading.BoundedSemaphore(MAX_UPLOADS)
# 본문 전체 수신 상한. nginx client_body_timeout은 읽기 사이 무응답 시간만 제한한다 (R4-F6)
UPLOAD_DEADLINE_SECONDS = 30.0
# 사용자별 동시 업로드 1개(모든 프로세스 공통, Redis). 수신·정규화·저장 상한 합보다 길게 잡고 끝나면 즉시 해제
USER_UPLOAD_LOCK_SECONDS = 60
_ChildIds = Annotated[list[uuid.UUID], Field(max_length=40)]


class ReviewIn(BaseModel):
    """업로드 메타 필드 (상세설계 §10-8). 노출 아동 목록은 JSON 배열 문자열 한 필드로 받는다."""

    model_config = ConfigDict(extra="forbid")
    exposed_child_ids: Json[_ChildIds]
    full_review_confirmed: bool
    no_exposed_confirmed: bool = False

    @model_validator(mode="after")
    def _confirmations(self):
        ids = self.exposed_child_ids
        if not self.full_review_confirmed:
            raise ValueError("full review required")
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate child")
        # 빈 목록은 '노출 아동 없음' 확인이 있어야 하고, 목록이 있으면 그 확인과 모순된다
        if self.no_exposed_confirmed == bool(ids):
            raise ValueError("no_exposed_confirmed mismatch")
        return self


class PublishIn(ReviewIn):
    # scope는 게시 때만 정한다. 재게시(RepublishIn)는 사진 행의 scope를 따르고 요청 필드는 거부된다(extra="forbid")
    scope: Literal["group", "individual"] = "group"
    share_days: int | None = Field(default=None, ge=1, le=3650)

    @model_validator(mode="after")
    def _scope_rule(self):
        if self.scope == "individual" and len(self.exposed_child_ids) != 1:
            raise ValueError("individual photo exposes exactly one child")
        return self


class RepublishIn(ReviewIn):
    expected_revision: int = Field(ge=1)


class ReportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["looks_wrong", "not_my_child"]
    child_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _child_rule(self):
        if (self.kind == "not_my_child") != (self.child_id is not None):
            raise ValueError("child_id required only for not_my_child")
        return self


class ConsentRequired(AppError):
    # 어떤 아동이 미동의인지는 응답에 넣지 않는다
    status, code, message = 409, "CONSENT_REQUIRED", "동의가 확인되지 않은 아이가 있어요."


class ScopeMismatch(AppError):
    status, code, message = 422, "SCOPE_MISMATCH", "개별 사진은 처음 고른 아이 한 명만 보여줄 수 있어요."


class InvalidShareDays(AppError):
    status, code, message = 422, "INVALID_SHARE_DAYS", "공유 기간을 확인해 주세요."


class UploadTimeout(AppError):
    status, code, message = 408, "UPLOAD_TIMEOUT", "업로드 시간이 초과됐어요. 다시 시도해 주세요."


# ---------------------------------------------------------------- 업로드 공통


async def _read_upload[M: ReviewIn](request: Request, model: type[M]) -> tuple[M, bytes, str]:
    """multipart에서 파일 1개와 메타 필드를 읽는다. 파일명·확장자는 사용하지 않는다.

    수신·파싱 전체에 시간 상한을 둔다: 느리게 보내는 본문이 업로드 슬롯을 계속 점유하지 못한다 (R4-F6).
    """
    try:
        async with asyncio.timeout(UPLOAD_DEADLINE_SECONDS):
            data, mime, fields = await _receive_form(request)
    except TimeoutError:
        raise UploadTimeout() from None
    if len(data) > MAX_BYTES:
        raise TooLarge()
    try:
        meta = model.model_validate(fields)
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from None  # 처리기가 필드 위치만 응답
    return meta, data, mime


async def _receive_form(request: Request) -> tuple[bytes, str, dict[str, str]]:
    async with request.form(max_files=1, max_fields=10, max_part_size=4096) as form:
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise RequestValidationError([{"loc": ("body", "file")}])
        fields: dict[str, str] = {}
        for key, value in form.multi_items():
            if key == "file":
                continue
            if not isinstance(value, str) or key in fields:  # 필드 중복·파일 위장 거부
                raise RequestValidationError([{"loc": ("body", "field")}])  # 임의 필드명 비반사 (R4-F9)
            fields[key] = value
        data = await upload.read(MAX_BYTES + 1)
        return data, upload.content_type or "", fields


class _UploadSlot:
    """업로드 동시 처리: 프로세스당 4개 + 사용자당 1개(Redis SET NX EX, 다중 프로세스 공통).

    모두 비대기 획득 — 초과 시 즉시 503 (상세설계 §10-2, R4-F6). Redis 장애 시 fail-closed 503.
    """

    def __init__(self, user_id: uuid.UUID):
        # 토큰 비교 후 삭제하는 redis-py Lock: 만료 뒤 다른 요청이 얻은 잠금을 지우지 않는다.
        # 획득·해제가 서로 다른 스레드풀 스레드에서 실행되므로 토큰을 스레드 로컬에 두지 않는다
        self._lock = redis_client().lock(
            f"upload-user:{user_id}", timeout=USER_UPLOAD_LOCK_SECONDS, blocking=False, thread_local=False
        )

    async def __aenter__(self):
        if not _upload_slots.acquire(blocking=False):
            raise Busy()
        acquired = False
        try:
            acquired = await run_in_threadpool(redis_call, self._lock.acquire)
        finally:
            if not acquired:
                _upload_slots.release()
        if not acquired:
            raise Busy()

    async def __aexit__(self, *exc):
        try:
            await run_in_threadpool(self._release_user)
        finally:
            _upload_slots.release()

    def _release_user(self) -> None:
        try:
            self._lock.release()
        except RedisError:
            log.warning("upload lock release failed")  # 원래 결과를 가리지 않는다. 키는 만료로 해제


def _store_pending(p: Principal, class_id: uuid.UUID, image: NormalizedImage) -> uuid.UUID:
    """객체 행을 pending으로 예약·커밋한 뒤 암호화 저장 (상세설계 §11)."""
    object_id = uuid.uuid4()
    with transaction(p) as db:
        db.add(StoredObject(id=object_id, class_id=class_id, state="pending"))
    try:
        object_store().put(object_id, image.jpeg)
    except OSError:
        _discard_pending(p, object_id)
        raise
    return object_id


def _discard_pending(p: Principal, object_id: uuid.UUID) -> None:
    """게시 트랜잭션이 확실히 롤백된 경우에만 호출. 실패하면 pending으로 남아 sweep이 정리한다."""
    try:
        object_store().delete(object_id)
        with transaction(p) as db:
            db.execute(
                StoredObject.__table__.delete().where(StoredObject.id == object_id, StoredObject.state == "pending")
            )
    except (OSError, SQLAlchemyError):
        log.warning("pending object cleanup failed")  # 원래 오류를 가리지 않는다. sweep이 정리


def _consent_snapshot(db, class_id: uuid.UUID, child_ids: list[uuid.UUID], scope: str) -> dict[uuid.UUID, int]:
    """잠금 아래: 노출 아동이 모두 이 학급 소속이고 (group이면) 유효 동의 상태인지 확인하고 동의 버전을 스냅샷한다.

    individual 사진은 그 아동의 가족에게만 가므로 학급 공개 동의를 요구하지 않는다 (상세설계 §4).
    """
    if not child_ids:
        return {}
    known = set(db.execute(select(Child.id).where(Child.id.in_(child_ids), Child.class_id == class_id)).scalars())
    if known != set(child_ids):
        raise NotFound()  # 다른 학급·존재하지 않는 아동
    states = db.execute(
        select(ChildConsentState.child_id, ChildConsentState.version, ChildConsentState.effective).where(
            ChildConsentState.child_id.in_(child_ids),
            ChildConsentState.class_id == class_id,
            ChildConsentState.purpose == PURPOSE_CLASS_SHARE,
        )
    ).all()
    if len(states) != len(child_ids) or (scope == "group" and not all(s.effective for s in states)):
        raise ConsentRequired()
    return {s.child_id: s.version for s in states}


def _add_version(db, p: Principal, photo_id, class_id, version_no, object_id, image, meta, snapshot) -> PhotoVersion:
    activated = db.execute(
        update(StoredObject)
        .where(StoredObject.id == object_id, StoredObject.state == "pending")
        .values(state="active")
        .execution_options(synchronize_session=False)
    ).rowcount
    if activated != 1:
        raise Conflict()  # 정리 작업이 이미 선점한 객체는 게시하지 않는다
    version = PhotoVersion(
        photo_id=photo_id, class_id=class_id, version_no=version_no, object_id=object_id,
        width=image.width, height=image.height, reviewer_id=p.user_id,  # 검수 시각은 DB 서버 시각
        full_review_confirmed=True, no_exposed_confirmed=meta.no_exposed_confirmed,
        input_metadata_found=image.input_metadata_found, status="active",
    )
    db.add(version)
    db.flush()
    db.add_all(
        VersionChild(version_id=version.id, class_id=class_id, child_id=c, consent_version=v)
        for c, v in snapshot.items()
    )
    return version


def _publish_tx(p: Principal, class_id: uuid.UUID, image: NormalizedImage, write) -> dict:
    """정규화 이후 공통: 객체 저장 → 잠금 트랜잭션에서 write 실행.

    잠금 트랜잭션 본문(flush 포함)에서 예외가 나면 롤백이 확실하므로 객체를 지운다. 커밋 단계 오류는
    결과가 불명확하므로 pending으로 남겨 sweep이 판단한다 (상세설계 §5 게시 흐름).
    """
    object_id = _store_pending(p, class_id, image)
    body_done = False
    try:
        with transaction(p) as db:
            lock_class(db, class_id)
            recheck_teacher(db, p, class_id)  # 담임 해제·학급 종료를 잠금 아래에서 재확인
            result = write(db, object_id)
            db.flush()
            body_done = True
    finally:
        if not body_done:
            _discard_pending(p, object_id)
    return result


# ---------------------------------------------------------------- 게시·재게시


@router.post("/classes/{class_id}/photos", status_code=201)
async def publish(class_id: uuid.UUID, request: Request, p: Auth) -> dict:
    p.require_teacher(class_id)
    async with _UploadSlot(p.user_id):
        await run_in_threadpool(rate_limit, "upload", str(p.user_id), 30, 600)
        meta, data, mime = await _read_upload(request, PublishIn)
        return await run_in_threadpool(_publish, p, class_id, meta, data, mime)


def _publish(p: Principal, class_id: uuid.UUID, meta: PublishIn, data: bytes, mime: str) -> dict:
    image = jobs.normalize_isolated(data, mime)

    def write(db, object_id):
        default_days = db.execute(select(SchoolClass.share_days_default).where(SchoolClass.id == class_id)).scalar_one()
        days = meta.share_days or default_days
        if days > default_days:
            raise InvalidShareDays()
        snapshot = _consent_snapshot(db, class_id, meta.exposed_child_ids, meta.scope)
        photo = Photo(class_id=class_id, scope=meta.scope, status="active", revision=1, created_by=p.user_id,
                      share_ends_at=datetime.now(UTC) + timedelta(days=days))
        db.add(photo)
        db.flush()
        version = _add_version(db, p, photo.id, class_id, 1, object_id, image, meta, snapshot)
        photo.current_version_id = version.id
        return {"photo_id": str(photo.id), "version_no": 1, "revision": 1}

    return _publish_tx(p, class_id, image, write)


@router.post("/photos/{photo_id}/versions", status_code=201)
async def republish(photo_id: uuid.UUID, request: Request, p: Auth) -> dict:
    class_id = await run_in_threadpool(_teacher_photo_class, p, photo_id)
    async with _UploadSlot(p.user_id):
        await run_in_threadpool(rate_limit, "upload", str(p.user_id), 30, 600)
        meta, data, mime = await _read_upload(request, RepublishIn)
        return await run_in_threadpool(_republish, p, class_id, photo_id, meta, data, mime)


def _republish(p: Principal, class_id, photo_id, meta: RepublishIn, data: bytes, mime: str) -> dict:
    image = jobs.normalize_isolated(data, mime)
    old_objects: list[uuid.UUID] = []

    def write(db, object_id):
        photo = db.execute(select(Photo).where(Photo.id == photo_id, Photo.class_id == class_id)).scalar_one_or_none()
        if photo is None or photo.status == "deleting":
            raise NotFound()
        # 오래된 검수에 기반한 재게시가 신고·삭제를 덮어쓰지 못한다 (상세설계 §5 I5)
        if photo.revision != meta.expected_revision:
            raise Conflict()
        if photo.scope == "individual":
            # 개별 사진의 새 버전은 처음과 같은 아동 1명만 노출한다 (수령 대상이 바뀌지 않는다)
            previous = set(_exposed(db, photo.current_version_id))
            if set(meta.exposed_child_ids) != previous:
                raise ScopeMismatch()
        snapshot = _consent_snapshot(db, class_id, meta.exposed_child_ids, photo.scope)
        version_no = (db.execute(
            select(func.max(PhotoVersion.version_no)).where(PhotoVersion.photo_id == photo_id)
        ).scalar_one() or 0) + 1
        active_old = db.execute(
            select(PhotoVersion.object_id).where(PhotoVersion.photo_id == photo_id, PhotoVersion.status == "active")
        ).scalars().all()
        db.execute(
            update(PhotoVersion)
            .where(PhotoVersion.photo_id == photo_id, PhotoVersion.status == "active")
            .values(status="superseded")
            .execution_options(synchronize_session=False)
        )
        # 이전 버전 객체는 커밋 후 파일 삭제. 버전 행(발급 이력)이 참조하는 동안 객체 행은 deleting으로 남는다
        mark_objects_deleting(db, active_old)
        old_objects.extend(active_old)
        version = _add_version(db, p, photo_id, class_id, version_no, object_id, image, meta, snapshot)
        photo.status, photo.blocked_reason = "active", None
        photo.revision += 1
        photo.current_version_id = version.id
        return {"photo_id": str(photo_id), "version_no": version_no, "revision": photo.revision}

    result = _publish_tx(p, class_id, image, write)
    purge_objects(lambda: transaction(p), old_objects)
    return result


def _exposed(db, version_id: uuid.UUID | None) -> list[uuid.UUID]:
    """버전의 노출 아동 ID 목록."""
    return list(db.execute(select(VersionChild.child_id).where(VersionChild.version_id == version_id)).scalars())


def _teacher_photo_class(p: Principal, photo_id: uuid.UUID) -> uuid.UUID:
    with transaction(p) as db:
        class_id = db.execute(select(Photo.class_id).where(Photo.id == photo_id)).scalar_one_or_none()
    if class_id is None:
        raise NotFound()
    p.require_teacher(class_id)
    return class_id


# ---------------------------------------------------------------- 목록


def _visible():
    """목록 공통 조건: 삭제 중 아님·공유기간 안·학급 활성. 정리 작업 전에도 만료 즉시 숨긴다 (상세설계 §11, R4-F10).

    now()는 트랜잭션 시작 시각이므로 실제 시각(clock_timestamp)으로 비교한다. SchoolClass 조인이 필요하다.
    """
    return (Photo.status != "deleting", Photo.share_ends_at > func.clock_timestamp(), SchoolClass.status == "active")


@router.get("/classes/{class_id}/photos")
def list_photos(class_id: uuid.UUID, p: Auth) -> list[dict]:
    p.require_teacher(class_id)
    with transaction(p) as db:
        photos = db.execute(
            select(Photo.id, Photo.scope, Photo.status, Photo.blocked_reason, Photo.revision, Photo.share_ends_at,
                   Photo.created_at, Photo.current_version_id, PhotoVersion.version_no)
            .outerjoin(PhotoVersion, PhotoVersion.id == Photo.current_version_id)
            .join(SchoolClass, SchoolClass.id == Photo.class_id)
            .where(Photo.class_id == class_id, *_visible())
            .order_by(Photo.created_at.desc())
        ).all()
        exposed: dict[uuid.UUID, list[dict]] = {}
        rows = db.execute(
            select(VersionChild.version_id, VersionChild.child_id, Child.alias)
            .join(Child, Child.id == VersionChild.child_id)
            .where(VersionChild.version_id.in_([r.current_version_id for r in photos]))
        )
        for r in rows:
            exposed.setdefault(r.version_id, []).append({"child_id": str(r.child_id), "alias": r.alias})
    return [
        {
            "photo_id": str(r.id), "scope": r.scope, "status": r.status, "blocked_reason": r.blocked_reason,
            "revision": r.revision, "version_no": r.version_no, "exposed": exposed.get(r.current_version_id, []),
            "share_ends_at": r.share_ends_at.isoformat(), "created_at": r.created_at.isoformat(),
        }
        for r in photos
    ]


@router.get("/children/{child_id}/photos")
def child_photos(child_id: uuid.UUID, p: Auth) -> list[dict]:
    """자기 아동 노출 사진 목록: 그 아동의 확인된 보호자 또는 담임. 항목은 최소 필드만 (상세설계 §3)."""
    if p.role == "teacher":
        with transaction(p) as db:
            class_id = db.execute(select(Child.class_id).where(Child.id == child_id)).scalar_one_or_none()
        if class_id is None:
            raise NotFound()
        p.require_teacher(class_id)
    else:
        class_id, _ = p.require_guardian_of(child_id)
    with transaction(p) as db:
        rows = db.execute(
            select(Photo.id, Photo.scope, Photo.status, Photo.created_at)
            .join(VersionChild, VersionChild.version_id == Photo.current_version_id)
            .join(SchoolClass, SchoolClass.id == Photo.class_id)
            .where(Photo.class_id == class_id, VersionChild.child_id == child_id, *_visible())
            .order_by(Photo.created_at.desc())
        ).all()
    return [{"photo_id": str(r.id), "scope": r.scope, "status": r.status, "created_at": r.created_at.isoformat()}
            for r in rows]


# ---------------------------------------------------------------- 삭제


@router.delete("/photos/{photo_id}")
def delete_photo(photo_id: uuid.UUID, p: Auth) -> dict[str, bool]:
    with transaction(p) as db:
        class_id = db.execute(select(Photo.class_id).where(Photo.id == photo_id)).scalar_one_or_none()
        if class_id is None:
            raise NotFound()
        p.require_teacher(class_id)
        lock_class(db, class_id)
        recheck_teacher(db, p, class_id)
        if db.execute(select(Photo.id).where(Photo.id == photo_id)).first() is None:
            raise NotFound()
        object_ids = mark_photo_deleting(db, photo_id)
        db.add(AccessLog(actor_id=p.user_id, action="photo_delete", class_id=class_id, target_id=photo_id))
    # 커밋 이후 파일·행 정리. 실패분은 deleting으로 남아 sweep이 재시도한다 (상세설계 §11)
    finish_photo_delete(lambda: transaction(p), class_id, photo_id, object_ids)
    return {"ok": True}


# ---------------------------------------------------------------- 신고


@router.post("/photos/{photo_id}/reports", status_code=201)
def report_photo(photo_id: uuid.UUID, body: ReportIn, p: Auth) -> dict[str, bool]:
    if p.role != "guardian":
        raise NotFound()
    rate_limit("report", str(p.user_id), 20, 600)
    with transaction(p) as db:
        class_id = db.execute(select(Photo.class_id).where(Photo.id == photo_id)).scalar_one_or_none()
        if class_id is None:
            raise NotFound()
        p.require_member(class_id)
        if body.child_id is not None and p.guardian_children.get(body.child_id, (None,))[0] != class_id:
            raise NotFound()  # 자기 아동이 아닌 아동으로 '우리 아이가 아니에요' 신고 불가
        lock_class(db, class_id)
        photo = db.execute(select(Photo).where(Photo.id == photo_id)).scalar_one_or_none()
        if photo is None or photo.status == "deleting" or photo.share_ends_at <= datetime.now(UTC):
            raise NotFound()
        exposed = _exposed(db, photo.current_version_id)
        # 열람할 수 있는 사진만 신고할 수 있다: 개별 사진은 노출 아동의 보호자만 (상세설계 §3, authz와 같은 규칙)
        recheck_recipient(db, p, class_id, photo.scope, exposed)
        if body.child_id is not None:
            # 학급 구성원 여부가 아니라 '이 아동'의 본인 verified 관계를 잠금 아래에서 다시 확인 (R4-F3)
            linked = db.execute(
                select(GuardianLink.id).where(
                    GuardianLink.guardian_id == p.user_id,
                    GuardianLink.child_id == body.child_id,
                    GuardianLink.class_id == class_id,
                    GuardianLink.status == "verified",
                )
            ).first()
            if linked is None or body.child_id not in exposed:
                raise NotFound()
        db.add(Report(photo_id=photo_id, class_id=class_id, reporter_id=p.user_id, kind=body.kind,
                      child_id=body.child_id))
        # 차단은 알림 전달과 무관하게 같은 트랜잭션에서 확정된다 (상세설계 §5 신고 흐름)
        photo.status, photo.blocked_reason = "blocked", "report"
        photo.revision += 1
        teachers = db.execute(select(ClassTeacher.teacher_id).where(ClassTeacher.class_id == class_id)).scalars()
        db.add_all(
            Notification(class_id=class_id, recipient_user_id=t, kind="photo_reported", photo_id=photo_id,
                         child_id=body.child_id)
            for t in teachers
        )
    return {"ok": True}


app = create_app("photo", [router])
