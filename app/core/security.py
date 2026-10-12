"""세션·CSRF·Origin·레이트리밋·비밀번호 (상세설계 §9). Redis 장애 시 모두 fail-closed."""

import hashlib
import hmac
import json
import logging
import secrets
import time
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import urlsplit

import redis
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Request, Response

from app.core.config import get_settings
from app.core.db import current_service
from app.core.errors import Busy, Forbidden, RateLimited

SESSION_COOKIE = "__Host-pg_session"
CSRF_HEADER = "X-CSRF-Token"
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

_hasher = PasswordHasher()  # argon2id 기본 파라미터 (시큐어코딩가이드 보안기능-솔트 없이 일방향 해시)
# 없는 계정 로그인에도 같은 비용을 쓰기 위한 더미 해시. 기동 시 무작위 생성 (하드코드 없음)
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(32))

log = logging.getLogger("photoguard")
# 처리 중인 요청의 ASGI scope (SecurityMiddleware가 설정). 보안 이벤트 로그에 경로 템플릿을 남기는 데만 쓴다.
request_scope: ContextVar[dict | None] = ContextVar("request_scope", default=None)


def security_event(kind: str, **fields: str) -> None:
    """보안 이벤트 로그 (OWASP A09). 고정 형식, 고정 값·해시만 기록하고 비밀·타인 식별정보는 넣지 않는다."""
    # 요청 로그와 같은 형식의 경로 템플릿 (실제 ID·토큰 미기록)
    route = current_service.get() + getattr((request_scope.get() or {}).get("route"), "path", "-")
    extra = "".join(f" {k}={v}" for k, v in fields.items())
    log.warning("security_event kind=%s route=%s%s", kind, route, extra)


def keyed_hash(purpose: str, value: str, key: str) -> bytes:
    """용도별로 분리한 HMAC-SHA256 (시큐어코딩가이드 보안기능-솔트 없이 일방향 해시 함수 사용)."""
    return hmac.new(key.encode(), f"{purpose}:{value}".encode(), hashlib.sha256).digest()


def _pepper() -> str:
    return get_settings().session_pepper.get_secret_value()


@lru_cache
def redis_client() -> redis.Redis:
    return redis.Redis.from_url(get_settings().redis_url.get_secret_value(), socket_timeout=2)


def _redis_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except redis.RedisError as exc:
        # 인증·레이트리밋을 건너뛰지 않는다 (fail-closed)
        raise Busy() from exc


# 다른 모듈(사진 업로드 잠금 등)이 쓰는 공개 이름 — Redis 장애 시 fail-closed
redis_call = _redis_call


# ---------------------------------------------------------------- 비밀번호


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def password_policy_ok(password: str, login_id: str) -> bool:
    # 길이 10~128, 아이디 미포함, 숫자로만 구성 금지, 서로 다른 문자 4개 이상 (OWASP A07)
    return (
        10 <= len(password) <= 128
        and login_id.lower() not in password.lower()
        and not password.isdigit()
        and len(set(password)) >= 4
    )


# ---------------------------------------------------------------- 세션


@dataclass(frozen=True)
class SessionData:
    key: str
    user_id: str
    auth_version: int
    csrf: str


def _session_key(raw: str) -> str:
    # 고엔트로피 세션 ID의 조회 키. Redis 유출 시 원래 쿠키 값을 재사용할 수 없게 한다.
    return "sess:" + keyed_hash("session", raw, _pepper()).hex()


def create_session(response: Response, user_id: str, auth_version: int) -> SessionData:
    settings = get_settings()
    raw = secrets.token_urlsafe(32)
    data = {
        "user_id": user_id,
        "auth_version": auth_version,
        "csrf": secrets.token_urlsafe(32),
        "created_at": int(time.time()),
    }
    key = _session_key(raw)
    _redis_call(redis_client().set, key, json.dumps(data), ex=settings.session_idle_seconds, nx=True)
    response.set_cookie(
        SESSION_COOKIE, raw, secure=True, httponly=True, samesite="strict", path="/"
    )
    return SessionData(key, user_id, auth_version, data["csrf"])


def load_session(request: Request) -> SessionData | None:
    raw = request.cookies.get(SESSION_COOKIE)
    if not raw or len(raw) > 100:
        return None
    settings = get_settings()
    key = _session_key(raw)
    stored = _redis_call(redis_client().get, key)
    if stored is None:
        security_event("session_rejected")  # 만료·폐기·위조된 세션 쿠키
        return None
    data = json.loads(stored)
    if time.time() - data["created_at"] > settings.session_absolute_seconds:
        _redis_call(redis_client().delete, key)
        security_event("session_rejected")
        return None
    # 존재할 때만 유휴 만료 갱신 → 로그아웃된 세션이 늦은 요청으로 되살아나지 않음
    if not _redis_call(redis_client().set, key, stored, ex=settings.session_idle_seconds, xx=True):
        security_event("session_rejected")
        return None  # 그 사이 로그아웃·만료됨
    return SessionData(key, data["user_id"], data["auth_version"], data["csrf"])


def destroy_session(response: Response, session: SessionData | None) -> None:
    if session is not None:
        _redis_call(redis_client().delete, session.key)
    response.delete_cookie(SESSION_COOKIE, secure=True, httponly=True, samesite="strict", path="/")


# ---------------------------------------------------------------- CSRF·Origin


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
    origin = _request_origin(request)
    if origin is None or origin == "null" or origin not in get_settings().allowed_origins:
        security_event("origin_rejected")
        raise Forbidden()


def check_csrf(request: Request, session: SessionData) -> None:
    sent = request.headers.get(CSRF_HEADER, "")
    if not hmac.compare_digest(sent.encode(), session.csrf.encode()):
        security_event("csrf_rejected")
        raise Forbidden()


# ---------------------------------------------------------------- 레이트리밋


def client_ip(request: Request) -> str:
    # 요청 헤더를 직접 읽지 않는다. uvicorn --proxy-headers가 고정 IP의 nginx에서 온 X-Forwarded-For만
    # 반영한다 (nginx가 $remote_addr로 덮어씀, 서비스 포트는 내부망에만 노출, 상세설계 §9)
    return request.client.host if request.client else "unknown"


def rate_limit(bucket: str, subject: str, limit: int, window_seconds: int) -> None:
    """고정 창 카운터. subject는 키 있는 해시로 키에 넣는다 (로그인 ID 등이 Redis 키에 평문으로 남지 않게)."""
    digest = keyed_hash("ratelimit", subject, _pepper()).hex()[:32]
    key = f"rl:{bucket}:{digest}"
    client = redis_client()

    def _incr() -> int:
        with client.pipeline() as pipe:
            pipe.incr(key)
            pipe.expire(key, window_seconds, nx=True)
            count, _ = pipe.execute()
        return count

    if _redis_call(_incr) > limit:
        security_event("rate_limited", bucket=bucket)
        raise RateLimited()
