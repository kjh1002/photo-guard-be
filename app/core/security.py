"""세션·CSRF·Origin·레이트리밋·비밀번호 (상세설계 §9). Redis 장애 시 모두 fail-closed."""

import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import urlsplit

import redis
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Request, Response

from app.core.config import get_settings
from app.core.errors import Busy, Forbidden, RateLimited

SESSION_COOKIE = "__Host-pg_session"
CSRF_HEADER = "X-CSRF-Token"
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

_hasher = PasswordHasher()  # argon2id 기본 파라미터 (시큐어코딩가이드 보안기능-솔트 없이 일방향 해시)
# 없는 계정 로그인에도 같은 비용을 쓰기 위한 더미 해시. 기동 시 무작위 생성 (하드코드 없음)
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(32))


@lru_cache
def redis_client() -> redis.Redis:
    return redis.Redis.from_url(get_settings().redis_url.get_secret_value(), socket_timeout=2)


def _redis_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except redis.RedisError as exc:
        # 인증·레이트리밋을 건너뛰지 않는다 (fail-closed)
        raise Busy() from exc


# ---------------------------------------------------------------- 비밀번호


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def password_policy_ok(password: str, login_id: str) -> bool:
    return 10 <= len(password) <= 128 and login_id.lower() not in password.lower()


# ---------------------------------------------------------------- 세션


@dataclass(frozen=True)
class SessionData:
    key: str
    user_id: str
    auth_version: int
    csrf: str


def _session_key(raw: str) -> str:
    # 고엔트로피 세션 ID의 조회 키. Redis 유출 시 원래 쿠키 값을 재사용할 수 없게 한다.
    return "sess:" + hashlib.sha256(raw.encode()).hexdigest()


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
        return None
    data = json.loads(stored)
    if time.time() - data["created_at"] > settings.session_absolute_seconds:
        _redis_call(redis_client().delete, key)
        return None
    # 존재할 때만 유휴 만료 갱신 → 로그아웃된 세션이 늦은 요청으로 되살아나지 않음
    if not _redis_call(redis_client().set, key, stored, ex=settings.session_idle_seconds, xx=True):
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
        raise Forbidden()


def check_csrf(request: Request, session: SessionData) -> None:
    sent = request.headers.get(CSRF_HEADER, "")
    if not hmac.compare_digest(sent.encode(), session.csrf.encode()):
        raise Forbidden()


# ---------------------------------------------------------------- 레이트리밋


def client_ip(request: Request) -> str:
    # nginx가 X-Real-IP를 $remote_addr로 덮어쓴다. 서비스 포트는 내부망에만 노출된다 (상세설계 §9)
    return request.headers.get("x-real-ip") or (request.client.host if request.client else "unknown")


def rate_limit(bucket: str, subject: str, limit: int, window_seconds: int) -> None:
    """고정 창 카운터. subject는 해시해서 키에 넣는다 (로그인 ID 등이 Redis 키에 평문으로 남지 않게)."""
    digest = hashlib.sha256(subject.encode()).hexdigest()[:32]
    key = f"rl:{bucket}:{digest}"
    client = redis_client()

    def _incr() -> int:
        with client.pipeline() as pipe:
            pipe.incr(key)
            pipe.expire(key, window_seconds, nx=True)
            count, _ = pipe.execute()
        return count

    if _redis_call(_incr) > limit:
        raise RateLimited()
