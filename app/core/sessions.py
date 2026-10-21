"""세션 상태 원장(PostgreSQL)과 아동 스냅샷(Redis) (외부API설계 §3).

- 상태의 유일한 기준은 `sessions` 행. 전이는 전부 조건부 `UPDATE … WHERE state=:expected [AND attempt_id=:a]`로
  1행이 갱신될 때만 진행한다 (TOCTOU 방지). 네트워크 호출 중에는 트랜잭션을 열어 두지 않는다.
- Redis `sess:<id>`에는 동결된 스냅샷 `{class_name, children}`만 TTL과 함께 둔다. 종료 전이마다 즉시 지운다.
- 전송 전 전이(열기·선점·복귀·취소)는 `expires_at > clock_timestamp()`(문장 실행 시각, 트랜잭션 시작 시각 아님)를
  조건으로 건다. 선점은 `processing_deadline`을 기록하고, 기한이 지난 processing 행은 다음 요청이
  `delivery_unknown`으로 수렴시킨다 (프로세스 종료·DB 장애 뒤에도 원장이 멈추지 않는다, R7 F3).
"""

import json
import logging
from datetime import timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from redis import RedisError
from sqlalchemy import func, select, update

from app.core.db import transaction
from app.core.security import redis_call, redis_client
from app.models import Partner, Session

log = logging.getLogger("photoguard")
_RESERVED_QUERY = frozenset({"photoguard_session", "photoguard_result", "photoguard_state"})
# 전송 전 전이(열기·선점·복귀·취소)는 만료 뒤 거부한다. 전송 후 기록(delivered 등)은 선점 소유자만 확인한다
_PRE_SEND_TARGETS = frozenset({"opened", "processing", "cancelled"})
PROCESSING_INTERRUPTED = "PROCESSING_INTERRUPTED"
# processing_deadline이 NULL인 행(기한 도입 전 선점된 구버전 행)의 기한: 만료 + 처리 기한(upload.SESSION_LOCK_SECONDS)과 같은 90초
PROCESSING_GRACE = timedelta(seconds=90)


def move(session_id: str, expected: tuple[str, ...], new: str, owner: str | None = None, *, when=None, **values) -> bool:
    """조건부 상태 전이. 정확히 1행이 바뀌었을 때만 참. owner는 processing 선점 소유자(attempt_id) 조건,
    when은 추가 SQL 조건."""
    stmt = (
        update(Session)
        .where(Session.id == session_id, Session.state.in_(expected))
        .values(state=new, **values)
        .execution_options(synchronize_session=False)
    )
    if owner is not None:
        stmt = stmt.where(Session.attempt_id == owner)  # 늦게 돌아온 옛 작업은 상태를 덮지 못한다
    if new in _PRE_SEND_TARGETS:
        stmt = stmt.where(Session.expires_at > func.clock_timestamp())
    elif new == "expired":
        stmt = stmt.where(Session.expires_at <= func.clock_timestamp())
    if when is not None:
        stmt = stmt.where(when)
    with transaction() as db:
        return db.execute(stmt).rowcount == 1


def expire_if_due(session: Session) -> None:
    """요청 시점의 지연 수렴: created/opened가 만료 시각을 지났으면 expired로, processing이 처리 기한을 지났으면
    (프로세스 종료·DB 장애로 결과 기록이 안 됨) delivery_unknown으로 전환한다. 전송 여부를 모르므로 다시 열지 않는다."""
    if session.state in ("created", "opened"):
        if move(session.id, ("created", "opened"), "expired"):
            drop_snapshot(session.id)
            session.state = "expired"
    elif session.state == "processing" and move(
        session.id, ("processing",), "delivery_unknown",
        # NULL 기한도 영구 processing으로 남기지 않는다 (R8 F3): 만료 + 90초를 기한으로 본다
        when=func.coalesce(Session.processing_deadline, Session.expires_at + PROCESSING_GRACE) <= func.clock_timestamp(),
        error_code=PROCESSING_INTERRUPTED, completed_at=func.now(),
    ):
        log.warning("stale processing converged session=%s", session.id)
        drop_snapshot(session.id)
        session.state, session.error_code = "delivery_unknown", PROCESSING_INTERRUPTED


# ---------------------------------------------------------------- 출처 조회


def find_by_marks(partner_id: str, tokens: list[bytes]) -> Session | None:
    """후보 토큰 중 하나와 정확히 일치하는, 이 제휴사의 세션 (후보는 호출자가 상한을 둔다)."""
    if not tokens:
        return None
    with transaction() as db:
        return db.execute(
            select(Session).where(Session.partner_id == partner_id, Session.mark_token.in_(tokens))
            .order_by(Session.completed_at.desc())
        ).scalars().first()


def recent_sizes(partner_id: str, limit: int) -> list[tuple[int, int]]:
    """이 제휴사가 받은 사진 크기들(최근 완료순, 중복 제거). 축소된 유출본을 되돌려 읽을 후보."""
    with transaction() as db:
        rows = db.execute(
            select(Session.image_width, Session.image_height)
            .where(Session.partner_id == partner_id, Session.image_width.is_not(None))
            .group_by(Session.image_width, Session.image_height)
            .order_by(func.max(Session.completed_at).desc())
            .limit(limit)
        ).all()
    return [(int(w), int(h)) for w, h in rows]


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
