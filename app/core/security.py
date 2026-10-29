"""해시·비밀 암호화·Origin·레이트리밋·Redis (외부API설계 §2·§7). Redis 장애 시 모두 fail-closed."""

import hashlib
import hmac
import logging
import os
from contextvars import ContextVar
from functools import lru_cache
from urllib.parse import urlsplit

import redis
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import Request

from app.core.config import get_settings
from app.core.errors import Busy, Forbidden, RateLimited

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_NONCE_LEN = 12
_SECRET_AAD = b"webhook_secret"

log = logging.getLogger("photoguard")
# 처리 중인 요청의 ASGI scope (SecurityMiddleware가 설정). 보안 이벤트 로그에 경로 템플릿을 남기는 데만 쓴다.
request_scope: ContextVar[dict | None] = ContextVar("request_scope", default=None)


def security_event(kind: str, **fields: str) -> None:
    """보안 이벤트 로그 (OWASP A09). 고정 형식, 고정 값·공개 ID만 기록하고 비밀·이름은 넣지 않는다."""
    route = getattr((request_scope.get() or {}).get("route"), "path", "-")  # 경로 템플릿만 (토큰 미기록)
    extra = "".join(f" {k}={v}" for k, v in fields.items())
    log.warning("security_event kind=%s route=%s%s", kind, route, extra)


def keyed_hash(purpose: str, value: str, key: str) -> bytes:
    """용도별로 분리한 HMAC-SHA256 (시큐어코딩가이드 보안기능-솔트 없이 일방향 해시 함수 사용)."""
    return hmac.new(key.encode(), f"{purpose}:{value}".encode(), hashlib.sha256).digest()


def partner_key_hash(api_key: str) -> bytes:
    return keyed_hash("partner", api_key, get_settings().partner_pepper.get_secret_value())


def session_token_hash(token: str) -> bytes:
    return keyed_hash("session", token, get_settings().session_pepper.get_secret_value())


# ---------------------------------------------------------------- 비밀 저장 암호화


def seal_secret(plain: str, aad: bytes = _SECRET_AAD) -> bytes:
    """비밀(웹훅 서명 비밀, 멱등 응답)을 SECRETS_KEY로 AES-256-GCM 암호화한다. 형식: nonce(12) | 암호문+태그.
    aad는 용도 구분(다른 용도의 암호문을 바꿔 넣지 못하게)."""
    nonce = os.urandom(_NONCE_LEN)
    return nonce + AESGCM(get_settings().secrets_key_bytes()).encrypt(nonce, plain.encode(), aad)


def open_secret(blob: bytes, aad: bytes = _SECRET_AAD) -> str:
    """복호화는 쓰는 곳(요청 범위)에서만 호출한다. 인증 실패는 비밀을 돌려주지 않고 끝낸다."""
    try:
        return AESGCM(get_settings().secrets_key_bytes()).decrypt(blob[:_NONCE_LEN], blob[_NONCE_LEN:], aad).decode()
    except (InvalidTag, ValueError) as exc:  # ValueError: 길이가 짧은 손상 blob
        raise ValueError("sealed value corrupt") from exc


# ---------------------------------------------------------------- Redis


@lru_cache
def redis_client() -> redis.Redis:
    return redis.Redis.from_url(get_settings().redis_url.get_secret_value(), socket_timeout=2)


def redis_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except redis.RedisError as exc:
        # 인증·레이트리밋·세션 스냅샷을 건너뛰지 않는다 (fail-closed)
        raise Busy() from exc


# ---------------------------------------------------------------- Origin·레이트리밋


def _request_origin(request: Request) -> str | None:
    origin = request.headers.get("origin")
    if origin is None:
        referer = request.headers.get("referer")
        if referer is None:
            return None
        parts = urlsplit(referer)
        origin = f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else None
    return origin


def check_origin(request: Request) -> None:
    """브라우저 라우트의 상태 변경 요청만: 등록된 교사 화면 출처에서 온 요청만 허용한다 (외부API설계 §5)."""
    if request.method not in UNSAFE_METHODS:
        return
    origin = _request_origin(request)
    if origin is None or origin == "null" or origin not in get_settings().allowed_origins:
        security_event("origin_rejected")
        raise Forbidden()


def client_ip(request: Request) -> str:
    # 요청 헤더를 직접 읽지 않는다. uvicorn --proxy-headers가 고정 IP의 nginx에서 온 X-Forwarded-For만
    # 반영한다 (nginx가 $remote_addr로 덮어씀, 서비스 포트는 내부망에만 노출)
    return request.client.host if request.client else "unknown"


_REFUND_LUA = "local v = tonumber(redis.call('GET', KEYS[1]) or '0') if v > 0 then return redis.call('DECR', KEYS[1]) end return 0"


def _rate_key(bucket: str, subject: str) -> str:
    digest = keyed_hash("ratelimit", subject, get_settings().session_pepper.get_secret_value()).hex()[:32]
    return f"rl:{bucket}:{digest}"


def rate_refund(bucket: str, subject: str) -> None:
    redis_call(redis_client().eval, _REFUND_LUA, 1, _rate_key(bucket, subject))


def rate_limit(bucket: str, subject: str, limit: int, window_seconds: int) -> None:
    """고정 창 카운터. subject는 키 있는 해시로 키에 넣는다 (접속 IP 등이 Redis 키에 평문으로 남지 않게)."""
    key = _rate_key(bucket, subject)
    client = redis_client()

    def _incr() -> int:
        with client.pipeline() as pipe:
            pipe.incr(key)
            pipe.expire(key, window_seconds, nx=True)
            count, _ = pipe.execute()
        return count

    if redis_call(_incr) > limit:
        security_event("rate_limited", bucket=bucket)
        raise RateLimited()
