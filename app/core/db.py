"""DB 접근 단일 진입점.

서비스 코드는 `transaction(principal)`으로만 DB에 접근한다. 트랜잭션 시작마다 RLS 컨텍스트
(app.user_id, app.class_ids)를 트랜잭션 범위로 설정하므로 커넥션 풀을 통해 다른 요청으로 새지 않는다.
(상세설계 §8, OWASP A01)
"""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from typing import TYPE_CHECKING

from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings

if TYPE_CHECKING:
    from app.core.authz import Principal

# 고정 SQL + 바인딩만 사용 (시큐어코딩가이드 입력데이터검증-SQL 삽입)
_SET_CONTEXT = text(
    "SELECT set_config('app.user_id', :uid, true), set_config('app.class_ids', :cids, true)"
)


# 요청을 처리 중인 서비스 이름. 운영에서는 컨테이너마다 자기 역할의 DATABASE_URL 하나만 갖는다.
# 시험에서는 DATABASE_URL_<서비스>로 서비스별 DB 역할을 지정해 GRANT·RLS를 실제 역할로 검증한다.
current_service: ContextVar[str] = ContextVar("current_service", default="")


@lru_cache
def engine(service: str = "") -> Engine:
    url = os.environ.get(f"DATABASE_URL_{service.upper()}") if service else None
    return create_engine(
        url or get_settings().database_url.get_secret_value(),
        pool_pre_ping=True,
        pool_timeout=5,
        # 잠금·문장 대기 상한: 지연이 전체 장애로 번지지 않게 한다
        connect_args={"connect_timeout": 5, "options": "-c statement_timeout=10000 -c lock_timeout=5000"},
        isolation_level="READ COMMITTED",
        # SQL·파라미터 로그 금지 (상세설계 §12)
        echo=False,
        hide_parameters=True,
    )


@lru_cache
def _sessions(service: str) -> sessionmaker[Session]:
    return sessionmaker(engine(service), expire_on_commit=False, autoflush=False)


@contextmanager
def transaction(principal: "Principal | None" = None, *, user_id: str = "", class_ids: str = "") -> Iterator[Session]:
    """새 트랜잭션을 열고 RLS 컨텍스트를 설정한다. 예외 시 롤백, 정상 종료 시 커밋."""
    if principal is not None:
        user_id = str(principal.user_id)
        class_ids = ",".join(sorted(str(c) for c in principal.class_ids))
    with _sessions(current_service.get()).begin() as db:
        db.execute(_SET_CONTEXT, {"uid": user_id, "cids": class_ids})
        yield db


def lock_class(db: Session, class_id) -> None:
    """학급 행 잠금 — 철회·신고·게시·삭제·관계 결정·배포 승인이 모두 이 함수로 직렬화된다 (상세설계 §5).

    잠금 이전에 읽은 ORM 객체는 버리고 이후 쿼리로 다시 읽는다 (READ COMMITTED 문장별 스냅샷).
    """
    from app.models import SchoolClass

    db.execute(select(SchoolClass.id).where(SchoolClass.id == class_id).with_for_update())
    db.expire_all()
