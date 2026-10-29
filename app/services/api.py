"""가림 처리 게이트웨이 API (외부API설계 §4·§5).

- 서버 간: `POST /sessions`(세션 발급), `GET /sessions/{id}`(상태 조회), `POST /trace`(유출 사진 출처 조회) — Bearer API 키.
- 브라우저: `GET /session`, `POST /session/complete`, `POST /session/cancel` — `X-Session-Token` 헤더, Origin 검사.
사진은 완료 요청의 메모리 안에서만 다룬다: 수신 → 정규화 → 콜백 전송 → 폐기. 영속 저장소에 넣지 않는다.
"""

import hashlib
import json
import logging
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, Json, ValidationError, model_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.core import jobs, sessions, webhook
from app.core.app_factory import create_app
from app.core.auth import PartnerDep, SessionDep, require_partner, require_session
from app.core.config import get_settings
from app.core.db import transaction
from app.core.errors import (
    AppError,
    Busy,
    Conflict,
    ConsentRequired,
    IdempotencyConflict,
    InvalidExposure,
    ModeNotAllowed,
    NotFound,
    RateLimited,
    SessionClosed,
    SessionGone,
    SessionProcessing,
)
from app.core.security import (
    check_origin,
    keyed_hash,
    open_secret,
    rate_limit,
    rate_refund,
    seal_secret,
    security_event,
)
from app.core.upload import SESSION_LOCK_SECONDS, PartnerUploadSlot, UploadSlot, receive_upload
from app.models import RULES_VERSION, TERMINAL_STATES, Partner, Session
from photoguard.image import NormalizedImage, fingerprint_matches

log = logging.getLogger("photoguard")
partner_router = APIRouter()
browser_router = APIRouter(dependencies=[Depends(check_origin)])

MAX_ACTIVE_SESSIONS = 200
# 인증 뒤 완료 시도 제한: 세션당 수명 동안 10회, 제휴사당 10분에 300회 (유효 토큰으로 검증 실패를 반복하는 남용 차단)
COMPLETE_PER_SESSION = 10
COMPLETE_PER_PARTNER, COMPLETE_PARTNER_WINDOW = 300, 600
TRACE_PER_PARTNER, TRACE_WINDOW = 10, 60
TRACE_SIZE_CANDIDATES = 16
TRACE_MIN_AGREEMENT = jobs.TRACE_MIN_AGREEMENT
Mode = Literal["group", "individual"]
_IDEMPOTENCY_KEY = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
_IDEM_AAD = b"idem_response"


# ---------------------------------------------------------------- 입력 모델


def _printable(value: str) -> str:
    if not value.isprintable():
        raise ValueError("control characters")
    return value


class ChildIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=32)
    consent: Literal["granted", "denied", "unknown"]

    @model_validator(mode="after")
    def _text(self):
        _printable(self.id)
        _printable(self.name)
        return self


class SessionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    class_name: str = Field(min_length=1, max_length=64)
    modes: list[Mode] = Field(min_length=1, max_length=2)
    state: str | None = Field(default=None, max_length=128)
    children: list[ChildIn] = Field(min_length=1, max_length=60)

    @model_validator(mode="after")
    def _unique(self):
        _printable(self.class_name)
        if self.state is not None:
            _printable(self.state)
        if len(set(self.modes)) != len(self.modes):
            raise ValueError("duplicate mode")
        if len({c.id for c in self.children}) != len(self.children):
            raise ValueError("duplicate child id")
        return self


class CompleteIn(BaseModel):
    """완료 메타 필드. 노출 아동 목록은 JSON 배열 문자열 한 필드로 받는다."""

    model_config = ConfigDict(extra="forbid")
    mode: Mode
    exposed_child_ids: Json[Annotated[list[Annotated[str, Field(min_length=1, max_length=64)]], Field(max_length=60)]]
    full_review_confirmed: bool
    no_exposed_confirmed: bool = False

    @model_validator(mode="after")
    def _confirmations(self):
        if not self.full_review_confirmed:
            raise ValueError("full review required")
        # 빈 목록은 '노출 아동 없음' 확인이 있어야 하고, 목록이 있으면 그 확인과 모순된다
        if self.no_exposed_confirmed == bool(self.exposed_child_ids):
            raise ValueError("no_exposed_confirmed mismatch")
        return self


def check_rules(children: list[dict], modes: list[str], meta: CompleteIn) -> list[str]:
    """노출 규칙 서버 강제 (외부API설계 §5). 통과하면 노출 아동 id 목록을 돌려준다."""
    if meta.mode not in modes:
        raise ModeNotAllowed()
    ids = meta.exposed_child_ids
    consent = {c["id"]: c["consent"] for c in children}
    if len(set(ids)) != len(ids) or any(i not in consent for i in ids):
        raise InvalidExposure()
    if meta.mode == "individual" and len(ids) != 1:
        raise InvalidExposure()
    if meta.mode == "group" and any(consent[i] != "granted" for i in ids):
        raise ConsentRequired()
    return ids


# ---------------------------------------------------------------- 서버 간


def _load_partner(partner_id: str) -> Partner:
    with transaction() as db:
        return db.get(Partner, partner_id)


def _status_view(s: Session) -> dict:
    return {
        "session_id": s.id, "state": s.state, "mode": s.mode, "exposed_count": s.exposed_count,
        "delivery_attempts": s.delivery_attempts, "error_code": s.error_code,
        "created_at": s.created_at.isoformat(), "completed_at": s.completed_at.isoformat() if s.completed_at else None,
    }


@partner_router.post("/sessions", status_code=201)
def create_session(body: SessionIn, request: Request, partner: PartnerDep):
    """세션 발급. 제휴사별 advisory lock 안에서는 DB 작업만(멱등 재조회 → 활성 상한 확인 → 원장 INSERT → 커밋) 한다 (R7 F5).
    Redis 스냅샷은 잠금 밖에서 쓴다 (R8: Redis 지연이 DB 잠금·연결 점유로 번지지 않게). 스냅샷 쓰기에 실패하면 행을
    `failed`(SNAPSHOT_UNAVAILABLE)로 종결하고 503 — 그 뒤 같은 멱등키 재요청도 201이 아니라 409를 받는다.
    멱등 응답은 원장 행에 암호화해 두므로 Redis 유실·재시작 뒤에도 같은 응답을 준다 (F12)."""
    settings = get_settings()
    rate_limit("sessions", partner.id, 60, 60)
    idem_key = request.headers.get("idempotency-key")
    if idem_key is not None and _IDEMPOTENCY_KEY.fullmatch(idem_key) is None:
        raise RequestValidationError([{"loc": ("header", "idempotency_key")}])
    request_hash = keyed_hash("idempotency", body.model_dump_json(), settings.session_pepper.get_secret_value())
    token = "st_" + secrets.token_urlsafe(32)
    session_id = "s_" + secrets.token_hex(8)
    expires_at = datetime.now(UTC) + timedelta(seconds=settings.session_ttl_seconds)
    response = {"session_id": session_id, "session_token": token, "url": f"{settings.allowed_origins[0]}/#/s/{token}",
                "expires_at": expires_at.isoformat()}
    snapshot = {"class_name": body.class_name, "children": [c.model_dump() for c in body.children]}
    sessions.put_snapshot(session_id, snapshot, settings.session_ttl_seconds)  # 커밋 전에: 재생·열기가 스냅샷 없는 세션을 볼 수 없다
    committed = False
    try:
        with transaction() as db:
            # 제휴사별 생성 직렬화: 같은 멱등키 동시 요청·활성 상한 경계의 동시 INSERT를 막는다 (트랜잭션 종료 시 해제).
            # 잠금 안에서는 네트워크(Redis) 호출을 하지 않는다
            db.execute(select(func.pg_advisory_xact_lock(func.hashtext(partner.id))))
            if idem_key is not None:
                replay = _idempotent_replay(db, partner.id, idem_key, request_hash)
                if replay is not None:
                    return replay  # finally가 이 요청이 쓴 스냅샷을 지운다 (재생은 기존 세션의 것을 쓴다)
            active = db.execute(
                select(func.count()).select_from(Session).where(
                    Session.partner_id == partner.id, Session.state.in_(("created", "opened", "processing")),
                    Session.expires_at > func.clock_timestamp(),
                )
            ).scalar_one()
            if active >= MAX_ACTIVE_SESSIONS:
                raise RateLimited()
            db.add(Session(
                id=session_id, token_hash=keyed_hash("session", token, settings.session_pepper.get_secret_value()),
                partner_id=partner.id, idempotency_key=idem_key, request_hash=request_hash, state="created",
                idem_response_enc=seal_secret(json.dumps(response), _IDEM_AAD) if idem_key is not None else None,
                modes=",".join(body.modes), state_param=body.state, expires_at=expires_at,
            ))
        committed = True
    except IntegrityError:  # 잠금으로 막히지만 방어적으로: 같은 키의 행이 이미 있다
        raise IdempotencyConflict() from None
    finally:
        if not committed:  # 재생·활성 상한·DB 오류 등 INSERT가 남지 않은 모든 경우: 스냅샷도 남기지 않는다
            sessions.drop_snapshot(session_id)
    return response


def _idempotent_replay(db, partner_id: str, idem_key: str, request_hash: bytes) -> JSONResponse | None:
    """같은 멱등키의 기존 행: 본문이 같고 아직 살아 있으면(미만료·비종결) 원래 응답을 그대로, 아니면 409.
    행이 없으면 None (새로 만든다). 만료·종결된 세션을 201로 되돌려 주지 않는다 (R8)."""
    row = db.execute(
        select(Session.request_hash, Session.idem_response_enc, Session.state,
               (Session.expires_at > func.clock_timestamp()).label("live"))
        .where(Session.partner_id == partner_id, Session.idempotency_key == idem_key)
    ).one_or_none()
    if row is None:
        return None
    if row.request_hash != request_hash or row.idem_response_enc is None or row.state in TERMINAL_STATES or not row.live:
        raise IdempotencyConflict()
    return JSONResponse(json.loads(open_secret(row.idem_response_enc, _IDEM_AAD)), status_code=201)


@partner_router.get("/sessions/{session_id}")
def session_status(session_id: Annotated[str, Path(pattern=r"^s_[0-9a-f]{16}$")], partner: PartnerDep) -> dict:
    with transaction() as db:
        s = db.execute(select(Session).where(Session.id == session_id, Session.partner_id == partner.id)).scalar_one_or_none()
    if s is None:
        raise NotFound()  # 타 제휴사의 세션도 같은 404 (객체 인가)
    sessions.expire_if_due(s)
    return _status_view(s)


# ---------------------------------------------------------------- 브라우저


def _closed(partner: Partner, s: Session) -> SessionClosed:
    """종료된 세션(또는 정지된 제휴사) 응답: 복귀 주소를 함께 준다."""
    result = s.state if s.state in TERMINAL_STATES else "failed"
    return SessionClosed(sessions.return_url(partner, s, result))


def _not_moved(partner: Partner, s: Session, fallback: AppError) -> AppError:
    """전송 전 전이 실패: 인증 뒤 만료됐으면 expired로 정리하고 410, 아니면 주어진 409 (R7 F4)."""
    sessions.expire_if_due(s)
    return _closed(partner, s) if s.state == "expired" else fallback




@browser_router.get("/session")
def get_session(s: SessionDep) -> dict:
    partner = _load_partner(s.partner_id)
    if s.state == "processing":
        raise SessionProcessing()
    if s.state in TERMINAL_STATES or partner.status != "active":
        raise _closed(partner, s)
    if s.state == "created" and not sessions.move(s.id, ("created",), "opened", opened_at=func.now()):
        raise _not_moved(partner, s, Conflict())  # 그 사이 취소·만료됨
    snapshot = sessions.get_snapshot(s.id)
    if snapshot is None:
        raise SessionGone()
    return {
        "session_id": s.id, "partner_name": partner.name, "class_name": snapshot["class_name"],
        "children": snapshot["children"], "modes": s.modes.split(","), "expires_at": s.expires_at.isoformat(),
        "state": "opened",
    }


@browser_router.post("/session/complete")
async def complete(request: Request, s: SessionDep) -> dict:
    partner = await run_in_threadpool(_load_partner, s.partner_id)
    if s.state == "processing":
        raise SessionProcessing()
    if s.state in TERMINAL_STATES or partner.status != "active":
        raise _closed(partner, s)
    if s.state != "opened":
        raise Conflict()  # 화면을 열지 않은 세션
    attempt = secrets.token_hex(8)
    # 처리 기한: 수신 30초 + 정규화 10초 + 콜백 20초보다 길게. 지나도 processing이면 결과 기록 실패로 보고 수렴시킨다 (F3)
    deadline = datetime.now(UTC) + timedelta(seconds=SESSION_LOCK_SECONDS)
    if not await run_in_threadpool(sessions.move, s.id, ("opened",), "processing", attempt_id=attempt,
                                   processing_deadline=deadline):
        raise await run_in_threadpool(_not_moved, partner, s, SessionProcessing())  # 동시 완료: 선점한 요청 하나만 진행
    reopen = True
    charged = False
    try:
        await run_in_threadpool(rate_limit, "complete_session", s.id, COMPLETE_PER_SESSION,
                                get_settings().session_ttl_seconds)
        charged = True
        await run_in_threadpool(rate_limit, "complete_partner", s.partner_id, COMPLETE_PER_PARTNER,
                                COMPLETE_PARTNER_WINDOW)
        # 제휴사별 상한 안에서 본문을 먼저 다 받고, 프로세스 전역 슬롯은 처리 단계에서만 잡는다 (보안점검 2026-10-27:
        # 한 테넌트의 느린 업로드가 전역 슬롯을 점유해 다른 테넌트를 막지 못하게)
        async with PartnerUploadSlot(s.partner_id):
            data, mime, fields = await receive_upload(request)
            async with UploadSlot(s.id):
                snapshot = await run_in_threadpool(sessions.get_snapshot, s.id)
                if snapshot is None:
                    raise SessionGone()
                try:
                    meta = CompleteIn.model_validate(fields)
                except ValidationError as exc:
                    raise RequestValidationError(exc.errors()) from None  # 처리기가 필드 위치만 응답
                exposed = check_rules(snapshot["children"], s.modes.split(","), meta)
                mark = secrets.token_bytes(8)
                image = await run_in_threadpool(jobs.normalize_isolated, data, mime, mark, get_settings().invisible_key())
                del data
                if not await run_in_threadpool(sessions.move, s.id, ("processing",), "processing", attempt,
                                               mark_token=mark, image_fingerprint=image.fingerprint, image_width=image.width,
                                               image_height=image.height):
                    raise Conflict()  # 처리 중 만료·소유권 변경: 추적 토큰을 못 남기므로 전송하지 않는다 (reopen 유지)
                reopen = False  # 이 뒤는 전송 결과를 원장에 기록한다. 전송 전 확정 실패만 opened로 복귀한다
                result = await run_in_threadpool(_deliver_and_record, partner, s, attempt, meta, exposed, image, mark)
    except (Busy, RateLimited):
        if charged:
            await run_in_threadpool(rate_refund, "complete_session", s.id)
        raise
    finally:
        if reopen:
            await run_in_threadpool(_reopen, s.id, attempt)
    return {"session_id": s.id, "result": result, "return_url": sessions.return_url(partner, s, result)}


def _reopen(session_id: str, attempt: str, error_code: str | None = None) -> None:
    """전송 전 확정 실패의 복귀. 만료됐으면 opened 대신 expired로 정리한다 (같은 attempt_id 조건)."""
    if not sessions.move(session_id, ("processing",), "opened", attempt, error_code=error_code):
        sessions.move(session_id, ("processing",), "expired", attempt)
        sessions.drop_snapshot(session_id)


def _deliver_and_record(partner: Partner, s: Session, attempt: str, meta: CompleteIn, exposed: list[str],
                        image: NormalizedImage, mark: bytes) -> str:
    payload = {
        "version": 1, "delivery_id": s.id, "session_id": s.id, "partner_id": partner.id, "state": s.state_param,
        "mode": meta.mode, "exposed_child_ids": exposed, "full_review_confirmed": True,
        "no_exposed_confirmed": meta.no_exposed_confirmed, "rules_version": RULES_VERSION,
        "image": {"width": image.width, "height": image.height, "sha256": hashlib.sha256(image.jpeg).hexdigest(),
                  "bytes": len(image.jpeg)},
        "completed_at": datetime.now(UTC).isoformat(),
    }
    try:
        outcome = webhook.deliver(partner.id, s.id, payload, image.jpeg)  # 전송 직전 제휴사 상태·비밀을 다시 읽는다 (F2)
    except webhook.SecretUnavailable:  # 전송 전 확정 실패(운영 설정 문제): 다시 시도할 수 있게 복귀하고 503
        log.error("signing key undecryptable session=%s", s.id)
        _reopen(s.id, attempt, "SECRET_UNAVAILABLE")
        raise Busy() from None
    recorded = False
    for _ in range(2):  # 전송 뒤 원장 갱신: 일시 장애면 한 번 더. 그래도 실패하면 processing_deadline 뒤 수렴한다 (F3)
        try:
            recorded = sessions.move(
                s.id, ("processing",), outcome.result, attempt, mode=meta.mode, exposed_count=len(exposed),
                full_review_confirmed=True, no_exposed_confirmed=meta.no_exposed_confirmed, rules_version=RULES_VERSION,
                delivery_attempts=outcome.attempts, error_code=outcome.error_code, completed_at=func.now(),
                mark_token=mark, image_fingerprint=image.fingerprint, image_width=image.width, image_height=image.height,
            )
            break
        except SQLAlchemyError as exc:
            log.warning("ledger update retry session=%s error=%s", s.id, type(exc).__name__)
    sessions.drop_snapshot(s.id)
    if not recorded:  # 전송 뒤 원장 갱신 실패: 결과를 확정할 수 없다 (외부API설계 §3)
        log.error("ledger update failed session=%s result=%s", s.id, outcome.result)
        return "delivery_unknown"
    log.info("session finished session=%s result=%s attempts=%d", s.id, outcome.result, outcome.attempts)
    return outcome.result


@partner_router.post("/trace")
async def trace(request: Request, partner: PartnerDep) -> dict:
    """유출 의심 사진에서 비가시 토큰을 읽어 이 제휴사의 세션을 찾는다. 사진은 저장하지 않는다 (외부API설계 §12)."""
    await run_in_threadpool(rate_limit, "trace", partner.id, TRACE_PER_PARTNER, TRACE_WINDOW)
    async with PartnerUploadSlot(partner.id):  # complete와 같은 제휴사별 상한 → 본문 수신 → 전역 슬롯
        data, mime, fields = await receive_upload(request)
        if fields:
            raise RequestValidationError([{"loc": ("body", "field")}])
        async with UploadSlot(f"trace-{partner.id}"):
            sizes = await run_in_threadpool(sessions.recent_sizes, partner.id, TRACE_SIZE_CANDIDATES)
            marks, fingerprint = await run_in_threadpool(jobs.extract_isolated, data, mime, sizes,
                                                         get_settings().invisible_key())
            del data
    # 일치도가 낮은 후보는 우연 일치로 보고 쓰지 않는다 (보안점검 2026-10-27: trace 결과는 증거가 아니라 조사 단서)
    marks = [m for m in marks if m[3] >= TRACE_MIN_AGREEMENT]
    found = await run_in_threadpool(sessions.find_by_marks, partner.id, [m[2] for m in marks])
    if found is None:
        security_event("trace_not_found", partner=partner.id)
        return {"found": False}
    agreement = next(m[3] for m in marks if m[2] == found.mark_token)
    verified = None if found.image_fingerprint is None else fingerprint_matches(found.image_fingerprint, fingerprint)
    if verified is False:
        security_event("trace_unverified", partner=partner.id)
    log.info("trace matched session=%s verified=%s", found.id, verified)
    return {
        "found": True, "verified": verified, "session_id": found.id, "state": found.state, "mode": found.mode,
        "exposed_count": found.exposed_count, "confidence": round(agreement, 3),
        "completed_at": found.completed_at.isoformat() if found.completed_at else None,
    }


@browser_router.post("/session/cancel")
def cancel(s: SessionDep) -> dict:
    partner = _load_partner(s.partner_id)
    if not sessions.move(s.id, ("created", "opened"), "cancelled", completed_at=func.now()):
        sessions.expire_if_due(s)  # 인증 뒤 만료된 행은 expired로 정리 (응답은 409 유지)
        raise SessionProcessing() if s.state == "processing" else Conflict()
    sessions.drop_snapshot(s.id)
    return {"return_url": sessions.return_url(partner, s, "cancelled")}


app = create_app("api", [partner_router, browser_router], auth=(require_partner, require_session))
