"""이미지 정규화 격리 실행 (상세설계 §10-5).

- 작업마다 spawn 자식 프로세스에서 실행: 10초 초과 시 kill, 자식 메모리 상한 RLIMIT_AS 1GiB.
- 동시 작업 프로세스당 2개, 비대기 획득(초과 즉시 503). 슬롯은 자식이 실제로 종료된 뒤에만 반납한다.
  호출자는 스레드풀에서 부르므로 클라이언트가 연결을 끊어도 이 함수는 자식 회수까지 끝까지 실행된다.
- 결과는 고정 형식 바이트로만 받는다. 자식이 보낸 데이터를 역직렬화(pickle)하지 않으므로
  디코더 취약점으로 자식이 오염돼도 부모 프로세스에 객체를 주입할 수 없다
  (시큐어코딩가이드 입력데이터검증-신뢰할 수 없는 데이터의 역직렬화).
"""

import logging
import multiprocessing
import resource
import struct
import sys
import threading

from app.core.errors import Busy, InvalidImage
from photoguard.image import ImageRejected, NormalizedImage, normalize

log = logging.getLogger("photoguard")

TIMEOUT_SECONDS = 10.0
MEMORY_LIMIT = 1 << 30
MAX_JOBS = 2
_RESULT_MAX = 16 * 1024 * 1024
_HEADER = struct.Struct(">IIB")  # width, height, input_metadata_found
_OK, _REJECTED = b"\x01", b"\x00"

_ctx = multiprocessing.get_context("spawn")  # 부모의 메모리·소켓·DB 연결을 물려받지 않는다
_slots = threading.BoundedSemaphore(MAX_JOBS)


def _child_main(conn, fn, args) -> None:
    try:
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT, MEMORY_LIMIT))
    except ValueError:
        if sys.platform != "darwin":  # macOS 개발 환경만 RLIMIT_AS 미지원. 그 외에는 상한 없이 실행하지 않는다
            raise
    try:
        result: NormalizedImage = fn(*args)
        conn.send_bytes(_OK + _HEADER.pack(result.width, result.height, result.input_metadata_found) + result.jpeg)
    except ImageRejected:
        conn.send_bytes(_REJECTED)
    finally:
        conn.close()


def _run(fn, args: tuple, timeout: float = TIMEOUT_SECONDS) -> NormalizedImage:
    if not _slots.acquire(blocking=False):
        raise Busy()
    message = None
    try:
        receiver, sender = _ctx.Pipe(duplex=False)
        with receiver:
            with sender:
                proc = _ctx.Process(target=_child_main, args=(sender, fn, args), daemon=True)
                proc.start()
            try:
                if receiver.poll(timeout):
                    message = receiver.recv_bytes(_RESULT_MAX)
                else:
                    log.warning("job timeout")
            except (EOFError, OSError):
                log.warning("job crashed")  # 자식 비정상 종료(메모리 초과 등)
            finally:
                if message is None:
                    proc.kill()  # 시간 초과·실패 시 즉시 종료
                proc.join(1)
                if proc.is_alive():
                    proc.kill()
                proc.join()  # 자식 종료를 확인한 뒤에만 슬롯 반납
    finally:
        _slots.release()
    if message is None or not message.startswith(_OK) or len(message) <= 1 + _HEADER.size:
        raise InvalidImage()
    width, height, found = _HEADER.unpack_from(message, 1)
    return NormalizedImage(message[1 + _HEADER.size :], width, height, bool(found))


def normalize_isolated(data: bytes, declared_mime: str) -> NormalizedImage:
    return _run(normalize, (data, declared_mime))
