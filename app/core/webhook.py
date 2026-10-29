"""결과 전달 웹훅 (외부API설계 §6).

- 본문(payload JSON + photo JPEG multipart)은 한 번만 바이트로 만들고, 재시도는 같은 바이트에 타임스탬프·서명만 갱신한다.
- 서명: `PhotoGuard-Signature: v1=<hex HMAC-SHA256(webhook_secret, "<timestamp>." + payload_bytes)>`.
- 접속 시점 SSRF 검사: 전송 직전 A/AAAA 해석 → live는 전부 공인 주소여야 함 → 검사한 IP로 TCP 연결하되
  TLS SNI·인증서 검증은 원래 호스트명으로 (시큐어코딩가이드 입력데이터검증-서버사이드 요청 위조, 보안기능-인증서 검증).
- 절대 기한: DNS 해석·연결·TLS·전송·응답 수신·재시도를 합쳐 `callback_deadline_seconds`. 소켓 작업마다 남은 시간을
  timeout으로 다시 걸고, 기한이 지나면 소켓을 닫는다. 응답은 상태줄+헤더 8KiB·50개, 본문 4KiB, 그 뒤(chunk·trailer) 2KiB까지만 받는다.
- 전송·재시도 직전마다 제휴사 행을 DB에서 다시 읽는다: 정지면 보내지 않고, 서명 비밀 교체는 즉시 반영된다.
  이미 네트워크로 나간 바이트는 회수할 수 없다 ("정지"는 다음 전송부터).
- stdlib http.client: 리다이렉트를 따르지 않고 프록시 환경변수를 읽지 않는다.
- 로그에는 세션 공개 ID·고정 오류코드·HTTP 상태만 남긴다 (URL·본문·응답 본문 금지).
"""

import hashlib
import hmac
import http.client
import ipaddress
import json
import logging
import re
import secrets
import socket
import ssl
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from app.core.config import get_settings, test_partners_allowed
from app.core.db import transaction
from app.core.security import open_secret
from app.models import Partner

log = logging.getLogger("photoguard")
ACK_MAX_BYTES = 4 * 1024
RESPONSE_HEAD_MAX = 8 * 1024  # 상태줄 + 헤더
RESPONSE_TAIL_MAX = 2 * 1024  # 본문 4KiB 뒤의 chunk 테두리·trailer
RESPONSE_MAX_HEADERS = 50
MAX_ATTEMPTS = 2
MIN_ATTEMPT_SECONDS = 2.0  # 남은 기한이 이보다 짧으면 새 시도를 시작하지 않는다
_PORTS = {"https": 443, "http": 80}
_HOST = re.compile(r"[a-z0-9.-]{1,253}|[0-9a-f:.]{2,45}")  # 호스트명 또는 IP 리터럴 (urlsplit이 소문자·괄호 제거)


class CallbackUrlError(ValueError):
    """등록할 수 없는 주소 (형식·env 규칙 위반)."""


class CallbackBlocked(CallbackUrlError):
    """live 제휴사의 주소가 공인 주소가 아니다 (사설·루프백·링크로컬·메타데이터 등)."""


class SecretUnavailable(RuntimeError):
    """서명 비밀을 복호화할 수 없다 (SECRETS_KEY 불일치). 전송 전이므로 호출자가 세션을 opened로 되돌린다."""


class ResponseTooLarge(http.client.HTTPException):
    """응답 헤더·본문·trailer가 상한을 넘었다. 수신처가 응답한 것이므로 재시도하지 않는다 (저장됐을 수 있음)."""


@dataclass(frozen=True)
class Outcome:
    result: str  # delivered | failed | delivery_unknown
    attempts: int
    error_code: str | None


# ---------------------------------------------------------------- 주소 검사


def parse_url(url: str, env: str) -> tuple[str, str, int, str]:
    """(scheme, host, port, 경로+쿼리). userinfo·fragment·제어문자 거절. live는 https·443만, test는 http·임의 포트 허용."""
    if len(url) > 512 or not url.isprintable():
        raise CallbackUrlError("url")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise CallbackUrlError("url") from None
    if parts.scheme not in _PORTS or parts.username is not None or parts.fragment:
        raise CallbackUrlError("url")
    if not parts.hostname or _HOST.fullmatch(parts.hostname) is None:
        raise CallbackUrlError("host")
    if env == "live" and (parts.scheme != "https" or port not in (None, 443)):
        raise CallbackUrlError("live requires https on port 443")
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return parts.scheme, parts.hostname, port or _PORTS[parts.scheme], target


def _is_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped  # ::ffff:10.0.0.1 같은 우회 표현
    return ip.is_global and not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved)


def resolve(host: str, port: int, env: str) -> str:
    """A/AAAA 해석 결과를 검사하고 연결에 쓸 주소 하나를 돌려준다. live는 모든 주소가 공인이어야 한다."""
    addresses = [ipaddress.ip_address(info[4][0]) for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
    if env == "live" and not all(_is_public(a) for a in addresses):
        raise CallbackBlocked("non-public address")
    return str(addresses[0])


def _resolve_within(host: str, port: int, env: str, deadline: float) -> str:
    """getaddrinfo에는 timeout이 없어 별도 스레드에서 기다린다. 기한을 넘기면 실패로 보고 늦게 온 결과는 읽지 않는다.
    그 스레드는 중단할 수 없지만(시스템 resolver 호출) 데몬 스레드라 프로세스 종료를 막지 않고, resolver 자체의
    timeout(resolv.conf, 보통 수십 초)에 끝나며 요청·세션 상태를 전혀 건드리지 않는다 (R8 F1)."""
    box: list = []

    def run() -> None:
        try:
            box.append(resolve(host, port, env))
        except (CallbackUrlError, OSError) as exc:
            box.append(exc)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(max(deadline - time.monotonic(), 0.0))
    if not box:
        raise TimeoutError("dns deadline")
    if isinstance(box[0], Exception):
        raise box[0]
    return box[0]


def check_url(url: str, env: str, *, resolve_host: bool) -> None:
    """등록 시 검사. live 콜백은 DNS까지 확인한다 (등록 때 공인이어도 전송 때 다시 검사한다)."""
    scheme, host, port, _ = parse_url(url, env)
    if resolve_host and env == "live":
        resolve(host, port, env)


# ---------------------------------------------------------------- 기한·수신량을 강제하는 소켓


class _DeadlineMixin:
    """소켓 작업마다 절대 기한까지 남은 시간을 timeout으로 걸고, 받은 바이트가 예산을 넘으면 끊는다.
    조금씩 흘리는(slow-drip) 응답도 기한에 끝난다."""

    deadline = float("inf")
    budget = float("inf")
    received = 0

    def _arm(self) -> None:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("callback deadline")
        self.settimeout(remaining)

    def recv_into(self, *args, **kwargs):
        self._arm()
        n = super().recv_into(*args, **kwargs)
        self.received += n
        if self.received > self.budget:
            raise ResponseTooLarge()
        return n

    def recv(self, *args, **kwargs):
        self._arm()
        return super().recv(*args, **kwargs)

    def send(self, *args, **kwargs):
        self._arm()
        return super().send(*args, **kwargs)

    def sendall(self, *args, **kwargs):
        self._arm()
        return super().sendall(*args, **kwargs)


class _DeadlineSocket(_DeadlineMixin, socket.socket):
    pass


class _DeadlineSSLSocket(_DeadlineMixin, ssl.SSLSocket):
    pass


class _PinnedConnection(http.client.HTTPConnection):
    """검사한 IP로 TCP 연결하고, TLS SNI·인증서 호스트명 검증은 원래 호스트명으로 한다 (DNS 재바인딩 차단).
    연결·핸드셰이크·전송·수신 모두 절대 기한을 따른다."""

    def __init__(self, host: str, ip: str, port: int, tls: bool, deadline: float):
        super().__init__(host, port)
        self.default_port = 443 if tls else 80  # Host 헤더에 기본 포트를 붙이지 않게
        self._ip, self._tls, self._deadline = ip, tls, deadline

    def connect(self) -> None:
        sock = _DeadlineSocket(socket.AF_INET6 if ":" in self._ip else socket.AF_INET, socket.SOCK_STREAM)
        try:  # 연결·핸드셰이크 실패 시 소켓을 닫고 올린다 (시큐어코딩가이드 자원 해제)
            sock.deadline = self._deadline
            sock._arm()
            sock.connect((self._ip, self.port))
            if self._tls:
                context = ssl.create_default_context()  # 검증·호스트명 확인 켜짐
                context.sslsocket_class = _DeadlineSSLSocket
                sock = context.wrap_socket(sock, server_hostname=self.host, do_handshake_on_connect=False)
                sock.deadline = self._deadline
                sock._arm()  # 연결에 쓴 시간을 뺀 남은 예산으로 핸드셰이크 (R8 F1: TCP만 받고 TLS를 끝내지 않는 서버도 기한에 끊긴다)
                sock.do_handshake()
        except BaseException:
            sock.close()
            raise
        self.sock = sock


# ---------------------------------------------------------------- 전송


def _multipart(boundary: bytes, payload: bytes, photo: bytes) -> bytes:
    return (
        b"--" + boundary + b'\r\nContent-Disposition: form-data; name="payload"\r\nContent-Type: application/json\r\n\r\n'
        + payload
        + b"\r\n--" + boundary
        + b'\r\nContent-Disposition: form-data; name="photo"; filename="photo.jpg"\r\nContent-Type: image/jpeg\r\n\r\n'
        + photo
        + b"\r\n--" + boundary + b"--\r\n"
    )


def sign(secret: str, timestamp: str, payload: bytes) -> str:
    return hmac.new(secret.encode(), f"{timestamp}.".encode() + payload, hashlib.sha256).hexdigest()


def _post(scheme: str, host: str, ip: str, port: int, target: str, body: bytes, headers: dict, deadline: float):
    conn = _PinnedConnection(host, ip, port, scheme == "https", deadline)  # http는 test 제휴사만 (parse_url이 거절)
    try:
        conn.request("POST", target, body=body, headers=headers)
        sock = conn.sock  # Connection: close 응답이면 getresponse 뒤 conn.sock이 None이 된다
        sock.budget = RESPONSE_HEAD_MAX
        response = conn.getresponse()
        if len(response.headers) > RESPONSE_MAX_HEADERS:
            raise ResponseTooLarge()
        sock.budget = sock.received + ACK_MAX_BYTES + 1 + RESPONSE_TAIL_MAX
        raw = response.read(ACK_MAX_BYTES + 1)
    finally:
        conn.close()
    if len(raw) > ACK_MAX_BYTES:
        return response.status, None
    try:
        return response.status, json.loads(raw)
    except ValueError:
        return response.status, None


def _fresh_partner(partner_id: str) -> Partner | None:
    """전송 직전의 제휴사 행. 없거나 정지면 None."""
    with transaction() as db:
        partner = db.get(Partner, partner_id)
    return partner if partner is not None and partner.status == "active" else None


def deliver(partner_id: str, session_id: str, payload: dict, photo: bytes) -> Outcome:
    """콜백 전송. 네트워크·수신처 오류는 밖으로 내지 않고 고정 결과만 돌려준다.
    전송 전 확정 실패 중 서명 비밀 복호화 실패만 SecretUnavailable로 알린다 (호출자가 세션을 되돌린다)."""
    deadline = time.monotonic() + get_settings().callback_deadline_seconds
    partner = _fresh_partner(partner_id)
    if partner is None:
        return Outcome("failed", 0, "PARTNER_SUSPENDED")
    if partner.env == "test" and not test_partners_allowed():
        # 보안점검 2026-10-27: test 콜백은 http·사설 IP를 허용하므로, 운영에 test 행이 남아 있어도 전송 시점에 막는다
        log.warning("test partner callback blocked session=%s", session_id)
        return Outcome("failed", 0, "CALLBACK_BLOCKED")
    try:
        scheme, host, port, target = parse_url(partner.callback_url, partner.env)
        ip = _resolve_within(host, port, partner.env, deadline)
    except CallbackBlocked:
        log.warning("callback blocked session=%s", session_id)
        return Outcome("failed", 0, "CALLBACK_BLOCKED")
    except (CallbackUrlError, OSError):  # 등록값 손상·DNS 실패·DNS 기한 초과
        log.warning("callback unresolvable session=%s", session_id)
        return Outcome("delivery_unknown", 0, "CALLBACK_UNREACHABLE")
    payload_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    boundary = secrets.token_hex(16).encode()
    body = _multipart(boundary, payload_bytes, photo)
    attempts = 0
    while True:
        partner = _fresh_partner(partner_id)  # 매 시도 직전: 정지·서명 비밀 교체 반영. 재시도는 같은 주소·검사한 IP로
        if partner is None:
            return Outcome("failed" if attempts == 0 else "delivery_unknown", attempts, "PARTNER_SUSPENDED")
        try:
            secret = open_secret(partner.webhook_secret_enc)  # 요청 범위에서만 복호화
        except ValueError:
            if attempts == 0:
                raise SecretUnavailable() from None
            return Outcome("delivery_unknown", attempts, "SECRET_UNAVAILABLE")
        attempts += 1
        timestamp = str(int(time.time()))
        headers = {
            "Content-Type": f"multipart/form-data; boundary={boundary.decode()}",
            "PhotoGuard-Delivery-Id": session_id,
            "PhotoGuard-Timestamp": timestamp,
            "PhotoGuard-Signature": f"v1={sign(secret, timestamp, payload_bytes)}",
        }
        try:
            status, ack = _post(scheme, host, ip, port, target, body, headers, deadline)
        except ResponseTooLarge:
            log.warning("callback response too large session=%s", session_id)
            return Outcome("delivery_unknown", attempts, "CALLBACK_ERROR")
        except (OSError, http.client.HTTPException):  # 연결·기한 초과·TLS 검증 실패·불완전한 응답
            if attempts < MAX_ATTEMPTS and deadline - time.monotonic() >= MIN_ATTEMPT_SECONDS:
                continue  # 같은 바이트로 1회 재시도
            log.warning("callback unreachable session=%s attempts=%d", session_id, attempts)
            return Outcome("delivery_unknown", attempts, "CALLBACK_UNREACHABLE")
        if 200 <= status < 300 and ack == {"delivery_id": session_id, "status": "stored"}:
            return Outcome("delivered", attempts, None)
        log.warning("callback not acknowledged session=%s status=%d", session_id, status)
        if 400 <= status < 500:  # 명시적 거절: 재시도 없이 실패 확정
            return Outcome("failed", attempts, "CALLBACK_REJECTED")
        # 3xx(미추종, 저장 여부 모름)·5xx·ACK 불일치: 저장됐을 수 있음
        return Outcome("delivery_unknown", attempts, "CALLBACK_ERROR")
