"""경쟁 시험 도구: 다른 연결이 실제로 학급 행 잠금을 쥔 동안 요청을 시작해, 요청이 lock_class에서 기다리는 것을
확인한 뒤 같은 트랜잭션에서 경쟁 변경을 커밋한다 (상세설계 §5 잠금 규약 — 결과 상태 선커밋이 아닌 직렬화 증명).
"""

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Connection

from tests.conftest import admin_engine

_LOCK_CLASS = text("SELECT id FROM identity.classes WHERE id = :c FOR UPDATE")
_LOCK_WAITERS = text(
    "SELECT count(*) FROM pg_stat_activity "
    "WHERE datname = current_database() AND usename = :role AND wait_event_type = 'Lock'"
)


@contextmanager
def class_locked(class_id) -> Iterator[Connection]:
    """관리자 연결로 학급 행을 FOR UPDATE로 잠근다. 블록 안의 변경은 블록 종료 시 커밋되고 잠금이 풀린다."""
    with admin_engine.begin() as conn:
        conn.execute(_LOCK_CLASS, {"c": class_id})
        yield conn


def in_thread(fn: Callable[[], object]) -> Callable[[], object]:
    """fn을 다른 스레드에서 시작한다. 반환된 함수는 끝날 때까지 기다려 결과를 돌려준다."""
    out: dict = {}
    th = threading.Thread(target=lambda: out.update(result=fn()), daemon=True)
    th.start()

    def join():
        th.join(15)
        assert "result" in out, "request did not finish"
        return out["result"]

    return join


def wait_for_lock_waiter(role: str, timeout: float = 4.0) -> None:
    """서비스 역할의 연결이 잠금 대기 상태가 될 때까지 기다린다 (pg_stat_activity는 트랜잭션마다 새로 읽는다)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with admin_engine.connect() as conn:
            if conn.execute(_LOCK_WAITERS, {"role": role}).scalar():
                return
        time.sleep(0.02)
    pytest.fail(f"{role} never waited for the class lock")
