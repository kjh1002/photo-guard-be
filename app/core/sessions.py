"""세션 상태 원장(PostgreSQL)과 아동 스냅샷(Redis) (외부API설계 §3).

- 상태의 유일한 기준은 `sessions` 행. 전이는 전부 조건부 `UPDATE … WHERE state=:expected [AND attempt_id=:a]`로
  1행이 갱신될 때만 진행한다 (TOCTOU 방지). 네트워크 호출 중에는 트랜잭션을 열어 두지 않는다.
- Redis `sess:<id>`에는 동결된 스냅샷 `{class_name, children}`만 TTL과 함께 둔다. 종료 전이마다 즉시 지운다.
"""

import json
import logging
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from redis import RedisError
from sqlalchemy import func, update

from app.core.db import transaction
from app.core.security import redis_call, redis_client
from app.models import Partner, Session

log = logging.getLogger("photoguard")
_RESERVED_QUERY = frozenset({"photoguard_session", "photoguard_result", "photoguard_state"})
# 교사 행위로 시작하는 전이(선점·취소)는 만료 뒤 거부한다. 전송 후 기록(delivered 등)은 선점 소유자만 확인하고,
# 전송 전 실패의 opened 복귀는 조건 없이 돌려놓는다 (만료됐다면 다음 요청의 expire_if_due가 expired로 전환)
_LIVE_TARGETS = frozenset({"processing", "cancelled"})


def move(session_id: str, expected: tuple[str, ...], new: str, owner: str | None = None, **values) -> bool:
    """조건부 상태 전이. 정확히 1행이 바뀌었을 때만 참. owner는 processing 선점 소유자(attempt_id) 조건."""
    stmt = (
        update(Session)
        .where(Session.id == session_id, Session.state.in_(expected))
        .values(state=new, **values)
        .execution_options(synchronize_session=False)
    )
    if owner is not None:
        stmt = stmt.where(Session.attempt_id == owner)  # 늦게 돌아온 옛 작업은 상태를 덮지 못한다
    if new in _LIVE_TARGETS:
        stmt = stmt.where(Session.expires_at > func.now())
    elif new == "expired":
        stmt = stmt.where(Session.expires_at <= func.now())
    with transaction() as db:
        return db.execute(stmt).rowcount == 1


def expire_if_due(session: Session) -> None:
    """교사 요청 시점의 지연 만료: created/opened 상태가 만료 시각을 지났으면 expired로 전환한다."""
    if session.state in ("created", "opened") and move(session.id, ("created", "opened"), "expired"):
        drop_snapshot(session.id)
        session.state = "expired"


# ---------------------------------------------------------------- Redis 스냅샷


def _key(session_id: str) -> str:
    return f"sess:{session_id}"


def put_snapshot(session_id: str, snapshot: dict, ttl_seconds: int) -> None:
    redis_call(redis_client().set, _key(session_id), json.dumps(snapshot, ensure_ascii=False), ex=ttl_seconds, nx=True)


def get_snapshot(session_id: str) -> dict | None:
    stored = redis_call(redis_client().get, _key(session_id))
    return None if stored is None else json.loads(stored)


def drop_snapshot(session_id: str) -> None:
    """종료 전이 뒤 즉시 삭제. 실패해도 원래 결과를 가리지 않는다 (TTL로 만료)."""
    try:
        redis_client().delete(_key(session_id))
    except RedisError:
        log.warning("snapshot delete failed session=%s", session_id)


# ---------------------------------------------------------------- 복귀 URL


def return_url(partner: Partner, session: Session, result: str) -> str:
    """등록된 고정 복귀 주소에 예약 쿼리만 설정한다. 같은 이름의 기존 값은 제거 (오픈 리다이렉트 없음)."""
    parts = urlsplit(partner.return_url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in _RESERVED_QUERY]
    query += [("photoguard_session", session.id), ("photoguard_result", result)]
    if session.state_param is not None:
        query.append(("photoguard_state", session.state_param))
    return urlunsplit(parts._replace(query=urlencode(query)))
