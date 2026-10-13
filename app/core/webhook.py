"""결과 전달 웹훅 (외부API설계 §6).

- 본문(payload JSON + photo JPEG multipart)은 한 번만 바이트로 만들고, 재시도는 같은 바이트에 타임스탬프·서명만 갱신한다.
- 서명: `PhotoGuard-Signature: v1=<hex HMAC-SHA256(webhook_secret, "<timestamp>." + payload_bytes)>`.
- 접속 시점 SSRF 검사: 전송 직전 A/AAAA 해석 → live는 전부 공인 주소여야 함 → 검사한 IP로 TCP 연결하되
  TLS SNI·인증서 검증은 원래 호스트명으로 (시큐어코딩가이드 입력데이터검증-서버사이드 요청 위조, 보안기능-인증서 검증).
- stdlib http.client: 리다이렉트를 따르지 않고 프록시 환경변수를 읽지 않는다. 응답은 4KiB까지만 읽는다.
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
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from app.core.config import get_settings
from app.core.security import open_secret
from app.models import Partner

log = logging.getLogger("photoguard")
ACK_MAX_BYTES = 4 * 1024
MAX_ATTEMPTS = 2
_PORTS = {"https": 443, "http": 80}
_HOST = re.compile(r"[a-z0-9.-]{1,253}|[0-9a-f:.]{2,45}")  # 호스트명 또는 IP 리터럴 (urlsplit이 소문자·괄호 제거)


class CallbackUrlError(ValueError):
    """등록할 수 없는 주소 (형식·env 규칙 위반)."""


class CallbackBlocked(CallbackUrlError):
    """live 제휴사의 주소가 공인 주소가 아니다 (사설·루프백·링크로컬·메타데이터 등)."""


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
    parts = urlsplit(url)
    if parts.scheme not in _PORTS or parts.username is not None or parts.fragment:
        raise CallbackUrlError("url")
    if not parts.hostname or _HOST.fullmatch(parts.hostname) is None:
        raise CallbackUrlError("host")
    if env == "live" and (parts.scheme != "https" or parts.port not in (None, 443)):
        raise CallbackUrlError("live requires https on port 443")
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return parts.scheme, parts.hostname, parts.port or _PORTS[parts.scheme], target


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


def check_url(url: str, env: str, *, resolve_host: bool) -> None:
    """등록 시 검사. live 콜백은 DNS까지 확인한다 (등록 때 공인이어도 전송 때 다시 검사한다)."""
    scheme, host, port, _ = parse_url(url, env)
    if resolve_host and env == "live":
        resolve(host, port, env)


# ---------------------------------------------------------------- 전송


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """검사한 IP로 TCP 연결하고, TLS SNI·인증서 호스트명 검증은 원래 호스트명으로 한다 (DNS 재바인딩 차단)."""

    def __init__(self, host: str, ip: str, port: int, timeout: float):
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())  # 검증·호스트명 확인 켜짐
        self._ip = ip

    def connect(self) -> None:
        sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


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
    timeout = max(deadline - time.monotonic(), 0.001)
    if scheme == "https":
        conn = _PinnedHTTPSConnection(host, ip, port, timeout)
    else:  # test 제휴사만 (parse_url이 live의 http를 거절)
        conn = http.client.HTTPConnection(ip, port, timeout=timeout)
        headers["Host"] = host if port == 80 else f"{host}:{port}"
    try:
        conn.request("POST", target, body=body, headers=headers)
        conn.sock.settimeout(max(deadline - time.monotonic(), 0.001))  # 전체 경과 기한: 응답 대기에도 적용
        response = conn.getresponse()
        # ponytail: 4KiB를 한 바이트씩 흘리는 응답은 소켓 타임아웃×바이트까지 늘어질 수 있음 — 필요하면 수신 워치독
        raw = response.read(ACK_MAX_BYTES + 1)
    finally:
        conn.close()
    if len(raw) > ACK_MAX_BYTES:
        return response.status, None
    try:
        return response.status, json.loads(raw)
    except ValueError:
        return response.status, None


def deliver(partner: Partner, session_id: str, payload: dict, photo: bytes) -> Outcome:
    """콜백 전송. 예외를 밖으로 내지 않고 고정 결과만 돌려준다. 정지된 제휴사에는 보내지 않는다."""
    if partner.status != "active":
        return Outcome("failed", 0, "PARTNER_SUSPENDED")
    deadline = time.monotonic() + get_settings().callback_deadline_seconds
    payload_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    boundary = secrets.token_hex(16).encode()
    body = _multipart(boundary, payload_bytes, photo)
    try:
        scheme, host, port, target = parse_url(partner.callback_url, partner.env)
        ip = resolve(host, port, partner.env)
    except CallbackBlocked:
        log.warning("callback blocked session=%s", session_id)
        return Outcome("failed", 0, "CALLBACK_BLOCKED")
    except (CallbackUrlError, OSError):  # 등록값 손상·DNS 실패
        log.warning("callback unresolvable session=%s", session_id)
        return Outcome("delivery_unknown", 0, "CALLBACK_UNREACHABLE")
    secret = open_secret(partner.webhook_secret_enc)  # 요청 범위에서만 복호화
    attempts = 0
    while True:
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
        except (OSError, http.client.HTTPException):  # 연결·시간 초과·TLS 검증 실패·불완전한 응답
            if attempts < MAX_ATTEMPTS and time.monotonic() < deadline:
                continue  # 같은 바이트로 1회 재시도
            log.warning("callback unreachable session=%s attempts=%d", session_id, attempts)
            return Outcome("delivery_unknown", attempts, "CALLBACK_UNREACHABLE")
        if 200 <= status < 300 and ack == {"delivery_id": session_id, "status": "stored"}:
            return Outcome("delivered", attempts, None)
        log.warning("callback not acknowledged session=%s status=%d", session_id, status)
        if 300 <= status < 500:  # 명시적 거절·리다이렉트(미추종): 재시도 없이 실패 확정
            return Outcome("failed", attempts, "CALLBACK_REJECTED")
        return Outcome("delivery_unknown", attempts, "CALLBACK_ERROR")  # 5xx·ACK 불일치: 저장됐을 수 있음
