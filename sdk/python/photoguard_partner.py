"""우리반 사진지킴이 제휴사 SDK (표준 라이브러리만 사용, 파일 하나).

등록 때 받은 네 값만 있으면 된다 — 환경변수 PHOTOGUARD_API_BASE, PHOTOGUARD_PARTNER_ID, PHOTOGUARD_API_KEY, PHOTOGUARD_WEBHOOK_SECRET.

    pg = PhotoGuard.from_env()
    created = pg.create_session(class_name="해님반", modes=["group"], state=my_nonce,
                                children=[{"id": "7", "name": "하늘", "consent": "granted"}])
    # → {"session_id": "s_…", "url": "https://photo-guard.cloud/#/s/st_…"}  (교사 브라우저를 url로 보낸다: 팝업 권장)
    payload = pg.verify_callback(request_headers, payload_bytes, photo_bytes)   # 콜백 수신 시 (연동가이드 §4 (1)~(5))
    state = pg.session_state(session_id)                                          # 상태 조회 (§5)
    result = pg.trace(leaked_jpeg_bytes)                                           # 유출 사진 출처 조회 (§7)

세션마다 고유한 state(nonce)를 만들어 보관하고, 콜백의 payload["state"]와 대조하는 것은 제휴사 몫이다.
"""

from __future__ import annotations

import hashlib
import http.client
import hmac
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass

TIMESTAMP_WINDOW = 300  # 콜백 타임스탬프 허용 오차(초)
TIMEOUT = 10.0
USER_AGENT = "photoguard-partner-sdk/1.0"
_SESSION_ID = re.compile(r"^s_[0-9a-f]{16}$")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """3xx를 따라가지 않는다 — Bearer 키가 다른 호스트로 흘러가지 않게 (보안점검 2026-10-27)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


class GatewayError(Exception):
    """게이트웨이 호출 실패 (연결 불가, 비정상 응답). status는 HTTP 상태, 없으면 0."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class CallbackRejected(Exception):
    """콜백 검증 실패. 400으로 응답하고 본문은 저장하지 않는다."""


class DuplicateDelivery(Exception):
    def __init__(self, delivery_id: str):
        super().__init__(delivery_id)
        self.ack = {"delivery_id": delivery_id, "status": "stored"}


def new_state() -> str:
    """세션별 nonce. Idempotency-Key 허용 문자(A-Za-z0-9_-)와 state 길이(≤128) 모두 만족."""
    return secrets.token_urlsafe(24)


@dataclass(frozen=True)
class PhotoGuard:
    base_url: str
    partner_id: str
    api_key: str
    webhook_secret: str

    def __post_init__(self) -> None:
        # 키가 평문으로 나가지 않게 https만. 로컬 개발(루프백)만 http 허용
        u = urllib.parse.urlsplit(self.base_url)  # 접두사 비교는 http://localhost.evil 같은 호스트를 통과시킨다 → 호스트명으로 검사
        loopback = u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost", "::1") and u.username is None
        if not (u.scheme == "https" or loopback):
            raise GatewayError("base_url must be https")

    @classmethod
    def from_env(cls) -> PhotoGuard:
        try:
            return cls(
                base_url=os.environ["PHOTOGUARD_API_BASE"].rstrip("/"),
                partner_id=os.environ["PHOTOGUARD_PARTNER_ID"],
                api_key=os.environ["PHOTOGUARD_API_KEY"],
                webhook_secret=os.environ["PHOTOGUARD_WEBHOOK_SECRET"],
            )
        except KeyError as exc:
            raise GatewayError(f"missing env {exc.args[0]}") from None

    # ---------------------------------------------------------------- 서버 → 서버
    def create_session(self, class_name: str, modes: list[str], state: str, children: list[dict]) -> dict:
        """POST /api/v1/sessions (§2). state를 Idempotency-Key로 써서 재시도해도 세션이 두 개 생기지 않는다."""
        body = {"class_name": class_name, "modes": modes, "state": state, "children": children}
        data = self._call("POST", "/api/v1/sessions", body, {"Idempotency-Key": state})
        if not isinstance(data.get("session_id"), str) or not isinstance(data.get("url"), str):
            raise GatewayError("unexpected create response")
        return {"session_id": data["session_id"], "url": data["url"]}

    def session_state(self, session_id: str) -> str:
        """GET /api/v1/sessions/{id} (§5) → created|opened|processing|delivered|delivery_unknown|failed|cancelled|expired.
        보관 기간이 지나 지워진 세션(404)은 expired로 돌려준다."""
        if not _SESSION_ID.fullmatch(session_id):
            raise GatewayError("invalid session_id")
        try:
            data = self._call("GET", f"/api/v1/sessions/{session_id}")
        except GatewayError as exc:
            if exc.status == 404:
                return "expired"
            raise
        if not isinstance(data.get("state"), str):
            raise GatewayError("unexpected status response")
        return data["state"]

    def trace(self, photo: bytes, mime: str = "image/jpeg") -> dict:
        """POST /api/v1/trace (§7): 유출 의심 사진(JPEG·PNG ≤10MiB)에서 비가시 토큰을 읽어 내 세션을 찾는다.
        → {"found": True, "session_id", "state", "mode", "exposed_count", "completed_at", "confidence"} 또는 {"found": False}."""
        boundary = secrets.token_hex(16)
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"photo\"\r\n"
                f"Content-Type: {mime}\r\n\r\n").encode() + photo + f"\r\n--{boundary}--\r\n".encode()
        data = self._call("POST", "/api/v1/trace", raw=body,
                          extra={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        if not isinstance(data.get("found"), bool):
            raise GatewayError("unexpected trace response")
        return data

    def _call(self, method: str, path: str, body: dict | None = None, extra: dict | None = None,
              raw: bytes | None = None) -> dict:
        payload = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        req = urllib.request.Request(  # noqa: S310 — base_url은 __post_init__에서 https(또는 루프백 http)만 허용
            self.base_url + path, method=method, data=payload,
            # urllib 기본 UA(Python-urllib/x.y)는 Cloudflare 브라우저 무결성 검사(error 1010)에 막힌다 → SDK 이름으로 식별
            headers={"Authorization": f"Bearer {self.api_key}", "Accept": "application/json", "User-Agent": USER_AGENT,
                     **({"Content-Type": "application/json"} if body is not None else {}), **(extra or {})},
        )
        try:
            with _opener.open(req, timeout=TIMEOUT) as res:  # noqa: S310  # nosec B310
                data = json.loads(res.read())
        except urllib.error.HTTPError as exc:
            raise GatewayError(f"gateway returned {exc.code}", exc.code) from None
        except (OSError, http.client.HTTPException, ValueError) as exc:  # URLError·소켓·불완전 응답 모두 GatewayError 로
            raise GatewayError(f"gateway unreachable: {type(exc).__name__}") from None
        if not isinstance(data, dict):
            raise GatewayError("unexpected response")
        return data

    # ---------------------------------------------------------------- 게이트웨이 → 제휴사 (콜백)
    def verify_callback(self, headers: Mapping[str, str], payload: bytes, photo: bytes, now: float | None = None,
                        stored_hash: Callable[[str], str | None] | None = None) -> dict:
        """연동가이드 §4 검사 (1) 시간 창 (2) 서명 (3) partner_id (4) delivery_id 일치 (5) 사진 해시·길이.
        headers는 대소문자 무관 조회가 되는 매핑(대부분의 프레임워크 request.headers). payload는 **원본 바이트**여야 한다
        (프레임워크가 str로 디코딩했다면 .encode("utf-8")). 통과하면 payload dict를 돌려준다.
        (6) stored_hash(delivery_id)가 이미 받은 콜백의 sha256(payload+photo)를 돌려주면 같은 내용은 DuplicateDelivery,
        다른 내용은 CallbackRejected("conflict"). 저장할 때 같은 해시를 (partner_id, delivery_id) UNIQUE와 함께 기록한다."""
        h = {k.lower(): v for k, v in headers.items()}
        ts = h.get("photoguard-timestamp", "")
        if not (ts.isascii() and ts.isdigit() and len(ts) <= 12) or abs((now if now is not None else time.time()) - int(ts)) > TIMESTAMP_WINDOW:
            raise CallbackRejected("timestamp")
        expected = "v1=" + hmac.new(self.webhook_secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
        given = h.get("photoguard-signature", "")
        if not given.isascii() or not hmac.compare_digest(expected, given):  # compare_digest 는 비ASCII str 에 TypeError
            raise CallbackRejected("signature")
        try:
            data = json.loads(payload)
            ok = (data["partner_id"] == self.partner_id
                  and h.get("photoguard-delivery-id") == data["delivery_id"] == data["session_id"]
                  and hashlib.sha256(photo).hexdigest() == data["image"]["sha256"] and len(photo) == data["image"]["bytes"]
                  and isinstance(data["state"], (str, type(None))) and isinstance(data["exposed_child_ids"], list)
                  and isinstance(data["mode"], str))
        except (ValueError, KeyError, TypeError):
            raise CallbackRejected("payload") from None
        if not ok:
            raise CallbackRejected("payload")
        if stored_hash is not None:
            previous = stored_hash(data["delivery_id"])
            if previous is not None:
                if not hmac.compare_digest(previous, hashlib.sha256(payload + photo).hexdigest()):
                    raise CallbackRejected("conflict")
                raise DuplicateDelivery(data["delivery_id"])
        return data


def sign_for_test(secret: str, timestamp: str, payload: bytes) -> str:
    """시험용: 게이트웨이와 같은 서명 (운영 코드에서 쓰지 않는다)."""
    return "v1=" + hmac.new(secret.encode(), f"{timestamp}.".encode() + payload, hashlib.sha256).hexdigest()
