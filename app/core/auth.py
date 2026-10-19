"""인증 의존성 2개 — 서버 간(Bearer API 키)과 브라우저(세션 토큰 헤더)를 분리한다 (외부API설계 §4·§5·§7).

서로 바꿔 넣으면 형식 검사에서 401. 모든 라우트는 둘 중 정확히 하나를 선언해야 한다 (app_factory가 callable 동일성으로 확인).
인증 전 레이트리밋은 둘 다 신뢰된 접속 IP 기준 (보안-16 반복 인증시도 제한).
"""

import hmac
import ipaddress
import re
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import select

from app.core.db import transaction
from app.core.errors import Unauthenticated
from app.core.security import client_ip, partner_key_hash, rate_limit, security_event, session_token_hash
from app.core.sessions import expire_if_due
from app.models import Partner, Session

# pk_<env>_<partner_id>_<32바이트 urlsafe> / st_<32바이트 urlsafe>. 고정 형식 밖은 조회 없이 거부
_API_KEY = re.compile(r"pk_(test|live)_(cp_[0-9a-f]{8})_[A-Za-z0-9_-]{43}")
_SESSION_TOKEN = re.compile(r"st_[A-Za-z0-9_-]{43}")
PARTNER_AUTH_PER_MINUTE = 60
SESSION_AUTH_PER_MINUTE = 120  # 교사 화면의 정상 호출(조회·완료·취소 수 회)보다 넉넉하고, 토큰 추측 시도는 막는다


def _key_matches(partner: Partner, digest: bytes) -> bool:
    if partner.api_key_hash is not None and hmac.compare_digest(digest, partner.api_key_hash):
        return True
    # 정상 교체 중첩 기간의 이전 키. 폐기(revoke)는 둘 다 NULL이므로 여기서 통과하지 못한다
    return (
        partner.prev_api_key_hash is not None
        and partner.prev_key_expires_at is not None
        and partner.prev_key_expires_at > datetime.now(UTC)
        and hmac.compare_digest(digest, partner.prev_api_key_hash)
    )


def ip_allowed(ip: str, cidrs: str | None) -> bool:
    """제휴사 허용목록(쉼표 구분 CIDR) 검사. 목록이 비면 제한 없음. 접속 주소가 IP가 아니면 거부."""
    if not cidrs:
        return True
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in ipaddress.ip_network(c.strip(), strict=False) for c in cidrs.split(",") if c.strip())


def require_partner(request: Request) -> Partner:
    """`Authorization: Bearer pk_…` → partner_id로 조회, HMAC 비교, 활성 상태, 서버 IP 허용목록 확인."""
    rate_limit("auth", client_ip(request), PARTNER_AUTH_PER_MINUTE, 60)
    header = request.headers.get("authorization", "")
    match = _API_KEY.fullmatch(header.removeprefix("Bearer ")) if header.startswith("Bearer ") else None
    if match is None:
        security_event("partner_rejected")
        raise Unauthenticated()
    digest = partner_key_hash(match.group(0))
    with transaction() as db:
        partner = db.get(Partner, match.group(2))
    if partner is None or partner.env != match.group(1) or partner.status != "active" or not _key_matches(partner, digest):
        security_event("partner_rejected")
        raise Unauthenticated()
    if not ip_allowed(client_ip(request), partner.allowed_cidrs):  # 키가 새어도 등록된 서버 밖에서는 못 쓴다
        security_event("partner_ip_rejected", partner=partner.id)
        raise Unauthenticated()
    return partner


def require_session(request: Request) -> Session:
    """`X-Session-Token: st_…` → 토큰 HMAC으로 조회. 만료·처리 기한이 지난 세션은 여기서 수렴시킨다 (expire_if_due)."""
    rate_limit("session_auth", client_ip(request), SESSION_AUTH_PER_MINUTE, 60)  # DB 조회 전, 접속 IP 기준
    token = request.headers.get("x-session-token", "")
    if _SESSION_TOKEN.fullmatch(token) is None:
        security_event("session_rejected")
        raise Unauthenticated()
    with transaction() as db:
        session = db.execute(select(Session).where(Session.token_hash == session_token_hash(token))).scalar_one_or_none()
    if session is None:
        security_event("session_rejected")
        raise Unauthenticated()
    expire_if_due(session)
    return session


PartnerDep = Annotated[Partner, Depends(require_partner)]
SessionDep = Annotated[Session, Depends(require_session)]
