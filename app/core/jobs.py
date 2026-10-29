"""이미지 정규화 격리 실행 (상세설계 §10-5).

- 작업마다 spawn 자식 프로세스에서 실행: 10초 초과 시 kill, 자식 메모리 상한 RLIMIT_AS 1GiB.
- 동시 작업 프로세스당 2개, 비대기 획득(초과 즉시 503). 슬롯은 자식이 실제로 종료된 뒤에만 반납한다.
  호출자는 스레드풀에서 부르므로 클라이언트가 연결을 끊어도 이 함수는 자식 회수까지 끝까지 실행된다.
- 자식은 디코딩 전에 비밀 환경변수를 지운다(_scrub_environ). 입력·출력은 바이트만 주고받는다.
- 결과는 고정 형식 바이트로만 받는다. 자식이 보낸 데이터를 역직렬화(pickle)하지 않으므로
  디코더 취약점으로 자식이 오염돼도 부모 프로세스에 객체를 주입할 수 없다
  (시큐어코딩가이드 입력데이터검증-신뢰할 수 없는 데이터의 역직렬화).
"""

import logging
import multiprocessing
import os
import resource
import struct
import sys
import threading

from app.core.errors import Busy, InvalidImage
from photoguard.image import ImageRejected, NormalizedImage, normalize, read_marks

log = logging.getLogger("photoguard")

TIMEOUT_SECONDS = 10.0
MEMORY_LIMIT = 1 << 30
MAX_JOBS = 2
TRACE_MIN_AGREEMENT = 0.75  # 64비트 토큰 비트 일치도 하한. 무작위 사진은 ~0.5, 정상 추출은 0.9 이상 (API·CLI 공용)
_RESULT_MAX = 16 * 1024 * 1024
_HEADER = struct.Struct(">IIB32s")  # width, height, input_metadata_found, fingerprint
_MARK = struct.Struct(">II8sf")  # width, height, token, agreement
_MARK_COUNT = struct.Struct(">32sI")
_MARK_MAX = 17 * 65  # 크기 후보(≤17) × (원 격자 1 + 위상 64)
_OK, _REJECTED = b"\x01", b"\x00"
# 자식에 남길 환경변수 (비밀 없음). 그 밖은 SECRETS_KEY·*_PEPPER·DATABASE_URL·REDIS_URL·PG_* 등 모두 삭제
_CHILD_ENV_KEEP = frozenset({"PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ"})

_ctx = multiprocessing.get_context("spawn")  # 부모의 메모리·소켓·DB 연결을 물려받지 않는다
_slots = threading.BoundedSemaphore(MAX_JOBS)
_trace_gate = threading.BoundedSemaphore(1)  # trace는 공유 슬롯(_slots) 예산 안에서 최대 1개만 — complete 가 항상 슬롯 1개를 쓸 수 있다
_spawn_lock = threading.Lock()
_SECRET_ENV = ("DATABASE_URL", "REDIS_URL", "PARTNER_PEPPER", "SESSION_PEPPER", "SECRETS_KEY", "PG_ADMIN_URL", "PG_CLI_URL")


def _scrub_environ() -> None:
    """자식의 환경변수에서 비밀(비밀 암호화 키·페퍼·DB/Redis 접속정보 등)을 지운다. 허용 목록 외 전부 삭제.

    multiprocessing spawn은 부모 환경을 그대로 물려주며(자식별 env 지정 API 없음) 부모 os.environ 변경은
    프로세스 전역이라 스레드 경합이 생긴다. 그래서 자식에서 디코딩 전에 지운다. 이는 디코더 침해 후
    getenv·os.environ 읽기를 막는 완화책이며, 초기 환경 메모리(/proc/self/environ)·파일시스템·네트워크까지
    막지는 않는다. 완전한 격리(비밀·객체 볼륨·네트워크가 없는 별도 작업 컨테이너)는 운영 설계이며 로컬 범위 밖이다.
    """
    for key in list(os.environ):
        if key not in _CHILD_ENV_KEEP:
            del os.environ[key]


def _child_main(conn, fn, args) -> None:
    _scrub_environ()
    if sys.platform != "darwin":  # macOS 개발 환경은 RLIMIT_AS 미지원. 그 외에는 항상 상한을 건다
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT, MEMORY_LIMIT))
    try:
        conn.send_bytes(_OK + fn(*args))
    except ImageRejected:
        conn.send_bytes(_REJECTED)
    finally:
        conn.close()


def _normalize_job(data: bytes, declared_mime: str, token: bytes | None, key: bytes) -> bytes:
    result = normalize(data, declared_mime, token, key)
    return _HEADER.pack(result.width, result.height, result.input_metadata_found, result.fingerprint) + result.jpeg


def _extract_job(data: bytes, declared_mime: str, sizes: list[tuple[int, int]], key: bytes) -> bytes:
    image = normalize(data, declared_mime)
    marks = read_marks(image.jpeg, sizes, key)
    return _MARK_COUNT.pack(image.fingerprint, len(marks)) + b"".join(_MARK.pack(w, h, token, agreement) for w, h, token, agreement in marks)


def _start(proc) -> None:
    with _spawn_lock:
        saved = {k: os.environ.pop(k) for k in _SECRET_ENV if k in os.environ}
        try:
            proc.start()
        finally:
            os.environ.update(saved)


def _run(fn, args: tuple, timeout: float = TIMEOUT_SECONDS, gate: threading.BoundedSemaphore | None = None) -> bytes:
    if gate is not None and not gate.acquire(blocking=False):
        raise Busy()
    try:
        if not _slots.acquire(blocking=False):
            raise Busy()
    except BaseException:
        if gate is not None:
            gate.release()
        raise
    message = None
    try:
        receiver, sender = _ctx.Pipe(duplex=False)
        with receiver:
            with sender:
                proc = _ctx.Process(target=_child_main, args=(sender, fn, args), daemon=True)
                _start(proc)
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
        if gate is not None:
            gate.release()
    if message is None or not message.startswith(_OK):
        raise InvalidImage()
    return message[1:]


def normalize_isolated(data: bytes, declared_mime: str, token: bytes | None = None, key: bytes = b"") -> NormalizedImage:
    """key는 SECRETS_KEY가 아니라 거기서 유도한 표식 전용 키(Settings.invisible_key)만 자식에 넘긴다 (_scrub_environ 참고)."""
    payload = _run(_normalize_job, (data, declared_mime, token, key))
    if len(payload) <= _HEADER.size:
        raise InvalidImage()
    width, height, found, fp = _HEADER.unpack_from(payload)
    return NormalizedImage(payload[_HEADER.size :], width, height, bool(found), fp)


def extract_isolated(data: bytes, declared_mime: str, sizes: list[tuple[int, int]], key: bytes) -> tuple[list[tuple[int, int, bytes, float]], bytes]:
    """격리 프로세스에서 정규화 뒤 표식 후보를 읽는다. 결과는 고정 형식 레코드만 해석한다."""
    payload = _run(_extract_job, (data, declared_mime, sizes, key), gate=_trace_gate)
    if len(payload) < _MARK_COUNT.size:
        raise InvalidImage()
    fp, count = _MARK_COUNT.unpack_from(payload)
    if count > _MARK_MAX or len(payload) != _MARK_COUNT.size + count * _MARK.size:
        raise InvalidImage()
    return [tuple(_MARK.unpack_from(payload, _MARK_COUNT.size + i * _MARK.size)) for i in range(count)], fp
