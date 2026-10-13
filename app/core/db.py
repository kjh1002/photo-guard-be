"""DB 접근 단일 진입점. 서비스 코드는 `transaction()`으로만 DB에 접근한다 (외부API설계 §3).

API 프로세스는 svc_api 역할 하나로만 접속한다 (partners SELECT, sessions SELECT/INSERT/UPDATE — security.sql).
"""

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.core.config import get_settings


@lru_cache
def engine() -> Engine:
    return create_engine(
        get_settings().database_url.get_secret_value(),
        pool_pre_ping=True,
        pool_timeout=5,
        # 잠금·문장 대기 상한: 지연이 전체 장애로 번지지 않게 한다
        connect_args={"connect_timeout": 5, "options": "-c statement_timeout=10000 -c lock_timeout=5000"},
        isolation_level="READ COMMITTED",
        # SQL·파라미터 로그 금지 (상세설계 §12)
        echo=False,
        hide_parameters=True,
    )


@contextmanager
def transaction() -> Iterator[Session]:
    """새 트랜잭션. 예외 시 롤백, 정상 종료 시 커밋. 네트워크 호출(콜백) 중에는 열어 두지 않는다."""
    with Session(engine(), expire_on_commit=False, autoflush=False) as db, db.begin():
        yield db
