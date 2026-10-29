"""완료 업로드 수신 방어 (외부API설계 §5, 상세설계 §10). 이전 photo 서비스에서 옮겨온 것.

- multipart 파일은 메모리에서만 다룬다: 본문 상한(11MiB)보다 스풀 임계값이 크므로 디스크 임시파일이 생기지 않는다
  (시큐어코딩가이드 보안기능-중요정보 평문저장).
- 본문 전체 수신에 30초 기한. nginx client_body_timeout은 읽기 사이 무응답 시간만 제한한다.
- 슬롯: 프로세스당 4개 + 세션당 1개(Redis SET NX). 모두 비대기 획득, 초과 시 즉시 503. 콜백 종료까지 보유한다.
- 제휴사당 동시 업로드 상한(PER_PARTNER_UPLOADS, Redis 카운터+TTL): 한 테넌트가 느린 업로드로 전역 슬롯을 다 차지해
  다른 테넌트의 완료를 막지 못하게 한다 (보안점검 2026-10-27 medium). 본문은 이 상한 안에서 먼저 다 받고, 전역 슬롯은
  그 뒤 처리(정규화·전송) 단계에서만 잡는다.
"""

import asyncio
import logging
import threading

from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from redis import RedisError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartParser

from app.core.errors import Busy, TooLarge, UploadTimeout
from app.core.security import redis_call, redis_client
from photoguard.image import MAX_BYTES

MultiPartParser.spool_max_size = 11 * 1024 * 1024

log = logging.getLogger("photoguard")
MAX_UPLOADS = 4
_upload_slots = threading.BoundedSemaphore(MAX_UPLOADS)
PER_PARTNER_UPLOADS = 2  # 전역 4보다 작게: 한 제휴사가 전역 슬롯을 독점할 수 없다
UPLOAD_DEADLINE_SECONDS = 30.0
# 세션당 동시 완료 1개(모든 프로세스 공통). 수신 30초 + 정규화 10초 + 콜백 20초보다 길게, 끝나면 즉시 해제
SESSION_LOCK_SECONDS = 90


async def receive_upload(request: Request) -> tuple[bytes, str, dict[str, str]]:
    """multipart에서 파일 1개와 메타 필드를 읽는다. 파일명·확장자는 사용하지 않는다."""
    try:
        async with asyncio.timeout(UPLOAD_DEADLINE_SECONDS):
            data, mime, fields = await _receive_form(request)
    except TimeoutError:
        raise UploadTimeout() from None
    if len(data) > MAX_BYTES:
        raise TooLarge()
    return data, mime, fields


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
                raise RequestValidationError([{"loc": ("body", "field")}])  # 임의 필드명 비반사
            fields[key] = value
        data = await upload.read(MAX_BYTES + 1)
        return data, upload.content_type or "", fields


_RELEASE_LUA = "local v = redis.call('DECR', KEYS[1]) if v <= 0 then redis.call('DEL', KEYS[1]) end return v"


class PartnerUploadSlot:
    """제휴사별 동시 업로드 상한 (모든 프로세스 공통, Redis INCR + TTL). 초과·Redis 장애는 503 (fail-closed)."""

    def __init__(self, partner_id: str):
        self._key = f"upload-partner:{partner_id}"
        self._held = False

    def _acquire(self) -> bool:
        client = redis_client()
        pipe = client.pipeline()
        pipe.incr(self._key)
        pipe.expire(self._key, SESSION_LOCK_SECONDS)  # 해제를 못 해도 상한 시간 뒤 풀린다
        count = int(pipe.execute()[0])
        if count > PER_PARTNER_UPLOADS:
            client.decr(self._key)
            return False
        return True

    def _release(self) -> None:
        try:
            redis_client().eval(_RELEASE_LUA, 1, self._key)  # DECR 과 0일 때 DEL 을 원자적으로 (끼어든 INCR 를 지우지 않는다)
        except RedisError:
            log.warning("partner upload counter release failed")  # TTL로 해제

    async def __aenter__(self):
        if not await run_in_threadpool(redis_call, self._acquire):
            raise Busy()
        self._held = True

    async def __aexit__(self, *exc):
        if self._held:
            await run_in_threadpool(self._release)


class UploadSlot:
    """업로드 동시 처리: 프로세스당 4개 + 세션당 1개. Redis 장애 시 fail-closed 503."""

    def __init__(self, session_id: str):
        # 토큰 비교 후 삭제하는 redis-py Lock: 만료 뒤 다른 요청이 얻은 잠금을 지우지 않는다.
        # 획득·해제가 서로 다른 스레드풀 스레드에서 실행되므로 토큰을 스레드 로컬에 두지 않는다
        self._lock = redis_client().lock(
            f"upload-session:{session_id}", timeout=SESSION_LOCK_SECONDS, blocking=False, thread_local=False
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
            await run_in_threadpool(self._release_session)
        finally:
            _upload_slots.release()

    def _release_session(self) -> None:
        try:
            self._lock.release()
        except RedisError:
            log.warning("upload lock release failed")  # 원래 결과를 가리지 않는다. 키는 만료로 해제
