"""결과 전달·SSRF·인증서·미저장 (외부API설계 §6·§11 전달·미저장)."""

import asyncio
import datetime
import io
import ipaddress
import os
import secrets
import ssl
import tempfile
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi import Request
from PIL import Image
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.core import upload, webhook
from app.core.config import get_settings
from app.core.security import redis_client
from app.services import api
from photoguard.image import assert_no_metadata
from tests.conftest import (
    admin_engine,
    bearer,
    browser,
    complete,
    create_session,
    jpeg,
    new_partner,
    open_session,
    parse_multipart,
    session_row,
    start_callback_server,
    verify_delivery,
)


def _slots_free() -> bool:
    """콜백이 끝난 뒤 프로세스 슬롯·세션 잠금이 모두 반납됐는지."""
    return upload._upload_slots._value == upload.MAX_UPLOADS and not redis_client().keys("upload-session:*")


def _finish(partner, callback_server, mode, exposed=("k-1",), delay=0.0):
    callback_server.mode, callback_server.delay = mode, delay
    created = open_session(partner["key"])
    r = complete(created["session_token"], list(exposed))
    assert r.status_code == 200, r.text
    return created, r.json()


def test_delivered_with_verifiable_signature(partner, callback_server):
    created, body = _finish(partner, callback_server, "ack")
    sid = created["session_id"]
    assert body["session_id"] == sid and body["result"] == "delivered"
    query = parse_qs(urlsplit(body["return_url"]).query)
    assert query["photoguard_result"] == ["delivered"] and query["photoguard_session"] == [sid]
    assert len(callback_server.received) == 1
    received = callback_server.received[0]
    assert received["path"] == "/photoguard/result" and received["headers"]["Host"].startswith("127.0.0.1:")
    payload = verify_delivery(received, partner["secret"])  # 수신 예제와 같은 검증 규칙
    assert payload["version"] == 1 and payload["partner_id"] == partner["id"] and payload["state"] == "opaque-1"
    assert payload["mode"] == "group" and payload["exposed_child_ids"] == ["k-1"] and payload["rules_version"] == 1
    assert payload["full_review_confirmed"] is True and payload["no_exposed_confirmed"] is False
    assert (payload["image"]["width"], payload["image"]["height"]) == (640, 480)
    photo = parse_multipart(received["headers"]["Content-Type"], received["body"])["photo"][1]
    assert_no_metadata(photo)  # 정규화된 JPEG만 나간다
    row = session_row(sid)
    assert (row["state"], row["mode"], row["exposed_count"], row["delivery_attempts"], row["error_code"]) == \
        ("delivered", "group", 1, 1, None)
    assert row["completed_at"] is not None and row["rules_version"] == 1
    status = bearer(partner["key"]).get(f"/api/v1/sessions/{sid}").json()
    assert status["state"] == "delivered" and status["exposed_count"] == 1
    # 종료 뒤: 다시 열기·완료·취소 불가
    assert browser(created["session_token"]).get("/api/v1/session").status_code == 410
    assert complete(created["session_token"], ["k-1"]).status_code == 410
    assert browser(created["session_token"]).post("/api/v1/session/cancel").status_code == 409


def test_signature_formula_is_documented_one():
    secret, ts, payload = "whsec_test", "1700000000", b'{"a":1}'
    import hashlib
    import hmac

    assert webhook.sign(secret, ts, payload) == hmac.new(b"whsec_test", b"1700000000." + payload, hashlib.sha256).hexdigest()


def test_rejected_4xx_is_failed(partner, callback_server):
    created, body = _finish(partner, callback_server, "reject")
    row = session_row(created["session_id"])
    assert body["result"] == "failed" and (row["state"], row["error_code"], row["delivery_attempts"]) == ("failed", "CALLBACK_REJECTED", 1)
    assert parse_qs(urlsplit(body["return_url"]).query)["photoguard_result"] == ["failed"]
    assert browser(created["session_token"]).get("/api/v1/session").status_code == 410
    assert len(callback_server.received) == 1  # 4xx는 재시도하지 않는다


# timeout(1.5초 뒤 응답 없이 끊김): 남은 기한 0.5초 < 최소 2초 → 두 번째 시도를 시작하지 않는다 (R7 F1)
@pytest.mark.parametrize("mode,expected_requests", [("timeout", 1), ("error", 1), ("mismatch", 1), ("big", 1),
                                                    ("bigheaders", 1), ("manyheaders", 1), ("drip", 1)])
def test_uncertain_outcomes_are_delivery_unknown_and_never_reopen(partner, callback_server, monkeypatch, mode, expected_requests):
    monkeypatch.setattr(get_settings(), "callback_deadline_seconds", 2)
    started = time.monotonic()
    created, body = _finish(partner, callback_server, mode, delay=1.5)
    assert time.monotonic() - started < 4  # slow-drip·timeout도 절대 기한(2초) 안에 끝난다
    sid = created["session_id"]
    assert body["result"] == "delivery_unknown"
    row = session_row(sid)
    assert row["state"] == "delivery_unknown" and row["error_code"] in ("CALLBACK_UNREACHABLE", "CALLBACK_ERROR")
    assert len(callback_server.received) == expected_requests and _slots_free()
    token = created["session_token"]
    assert browser(token).get("/api/v1/session").status_code == 410
    assert complete(token, ["k-1"]).status_code == 410
    assert browser(token).post("/api/v1/session/cancel").status_code == 409
    assert bearer(partner["key"]).get(f"/api/v1/sessions/{sid}").json()["state"] == "delivery_unknown"


def test_retry_resends_identical_bytes_with_fresh_signature(partner, callback_server):
    created, body = _finish(partner, callback_server, "drop")
    assert body["result"] == "delivery_unknown" and session_row(created["session_id"])["delivery_attempts"] == 2
    first, second = callback_server.received
    assert first["body"] == second["body"]
    assert first["headers"]["PhotoGuard-Delivery-Id"] == second["headers"]["PhotoGuard-Delivery-Id"] == created["session_id"]
    for received in (first, second):
        verify_delivery(received, partner["secret"])


def test_redirect_is_not_followed(partner, callback_server):
    """3xx: 따라가지 않고, 저장 여부를 모르므로 delivery_unknown (4xx만 명시적 거절)."""
    created, body = _finish(partner, callback_server, "redirect")
    assert body["result"] == "delivery_unknown" and session_row(created["session_id"])["error_code"] == "CALLBACK_ERROR"
    assert [r["path"] for r in callback_server.received] == ["/photoguard/result"]


def test_slow_drip_response_ends_at_deadline_and_releases_slot(partner, callback_server, monkeypatch):
    """R7 F1: 소켓 timeout보다 짧은 간격으로 1바이트씩 흘리는 응답도 절대 기한에 끝나고 업로드 슬롯이 풀린다."""
    monkeypatch.setattr(get_settings(), "callback_deadline_seconds", 2)
    started = time.monotonic()
    created, body = _finish(partner, callback_server, "drip")
    elapsed = time.monotonic() - started
    assert 1.5 < elapsed < 4 and body["result"] == "delivery_unknown"
    row = session_row(created["session_id"])
    assert (row["state"], row["error_code"], row["delivery_attempts"]) == ("delivery_unknown", "CALLBACK_UNREACHABLE", 1)
    assert _slots_free()
    assert complete(open_session(partner["key"])["session_token"], ["k-1"]).status_code == 200  # 슬롯이 남아 다음 완료 가능


def test_oversized_headers_are_rejected_without_retry(partner, callback_server):
    for mode in ("bigheaders", "manyheaders"):
        callback_server.received.clear()
        created, body = _finish(partner, callback_server, mode)
        row = session_row(created["session_id"])
        assert body["result"] == "delivery_unknown" and (row["error_code"], row["delivery_attempts"]) == ("CALLBACK_ERROR", 1)
        assert len(callback_server.received) == 1


def test_dns_resolution_is_bounded_by_deadline(partner, callback_server, monkeypatch):
    monkeypatch.setattr(get_settings(), "callback_deadline_seconds", 1)

    def hanging_resolve(host, port, env):
        time.sleep(5)
        return "127.0.0.1"

    monkeypatch.setattr(webhook, "resolve", hanging_resolve)
    started = time.monotonic()
    created, body = _finish(partner, callback_server, "ack")
    assert time.monotonic() - started < 3 and body["result"] == "delivery_unknown"
    row = session_row(created["session_id"])
    assert (row["error_code"], row["delivery_attempts"]) == ("CALLBACK_UNREACHABLE", 0) and callback_server.received == []


def test_no_new_attempt_when_remaining_budget_is_short(partner, callback_server, monkeypatch):
    """첫 시도가 연결 오류로 끝나도 남은 기한이 최소치(2초)보다 짧으면 재시도하지 않는다."""
    monkeypatch.setattr(get_settings(), "callback_deadline_seconds", 3)
    created, body = _finish(partner, callback_server, "timeout", delay=1.5)  # 1.5초 뒤 끊김 → 남은 1.5초 < 2초
    assert body["result"] == "delivery_unknown" and session_row(created["session_id"])["delivery_attempts"] == 1
    assert len(callback_server.received) == 1
    monkeypatch.setattr(get_settings(), "callback_deadline_seconds", 4)
    created, body = _finish(partner, callback_server, "timeout", delay=1.5)  # 남은 2.5초 ≥ 2초 → 재시도 1회
    assert session_row(created["session_id"])["delivery_attempts"] == 2 and len(callback_server.received) == 3


def test_ledger_failure_after_ack_converges_to_delivery_unknown(partner, callback_server, monkeypatch):
    """R7 F3: ACK 뒤 DB 갱신이 계속 실패해도 다시 열리지 않고, 처리 기한 뒤 조회에서 delivery_unknown으로 수렴한다."""
    original = api.sessions.move
    failures = []

    def failing_move(session_id, expected, new, owner=None, **values):
        if new == "delivered":
            failures.append(new)
            raise OperationalError("UPDATE sessions", {}, Exception("db down"))
        return original(session_id, expected, new, owner, **values)

    monkeypatch.setattr(api.sessions, "move", failing_move)
    created, body = _finish(partner, callback_server, "ack")
    sid, token = created["session_id"], created["session_token"]
    assert body["result"] == "delivery_unknown" and len(callback_server.received) == 1 and len(failures) == 2  # 1회 더 시도
    assert session_row(sid)["state"] == "processing" and session_row(sid)["processing_deadline"] is not None
    assert browser(token).get("/api/v1/session").status_code == 409  # 기한 전: 다시 열리지 않는다
    assert not redis_client().exists(f"sess:{sid}")
    monkeypatch.undo()
    with admin_engine.begin() as conn:
        conn.execute(text("UPDATE sessions SET processing_deadline = clock_timestamp() - interval '1 second' WHERE id = :id"),
                     {"id": sid})
    status = bearer(partner["key"]).get(f"/api/v1/sessions/{sid}").json()
    assert (status["state"], status["error_code"]) == ("delivery_unknown", "PROCESSING_INTERRUPTED")
    assert browser(token).get("/api/v1/session").status_code == 410


def _during_normalize(monkeypatch, hook):
    """업로드·정규화 뒤, 전송 직전에 끼어드는 운영 조작 (정지·비밀 교체·비밀 손상)."""
    original = api.jobs.normalize_isolated

    def hooked(data, mime, *rest):
        hook()
        return original(data, mime, *rest)

    monkeypatch.setattr(api.jobs, "normalize_isolated", hooked)


def test_suspend_between_upload_and_send_blocks_delivery(partner, callback_server, monkeypatch):
    """R7 F2: 완료 처리 중 정지하면 전송 직전 재확인에서 막혀 아무것도 보내지 않는다."""
    from types import SimpleNamespace

    from app import cli

    _during_normalize(monkeypatch, lambda: cli.suspend_partner(SimpleNamespace(partner_id=partner["id"])))
    created, body = _finish(partner, callback_server, "ack")
    row = session_row(created["session_id"])
    assert body["result"] == "failed" and (row["state"], row["error_code"], row["delivery_attempts"]) == ("failed", "PARTNER_SUSPENDED", 0)
    assert callback_server.received == [] and _slots_free()


def test_secret_rotated_between_upload_and_send_signs_with_new_secret(partner, callback_server, monkeypatch):
    from types import SimpleNamespace

    from app import cli

    rotated = []
    _during_normalize(monkeypatch, lambda: rotated.append(cli.rotate_webhook_secret(SimpleNamespace(partner_id=partner["id"]))))
    _finish(partner, callback_server, "ack")
    verify_delivery(callback_server.received[0], rotated[0])


def test_undecryptable_secret_reverts_to_opened_without_sending(partner, callback_server, monkeypatch):
    """R7 F3: 전송 전 확정 실패(비밀 복호화 불가)는 503으로 끝내고 opened로 되돌린다. 복구 뒤 같은 세션으로 완료 가능."""
    with admin_engine.begin() as conn:
        good = conn.execute(text("SELECT webhook_secret_enc FROM partners")).scalar_one()

    def corrupt():
        with admin_engine.begin() as conn:
            conn.execute(text("UPDATE partners SET webhook_secret_enc = :blob"), {"blob": os.urandom(40)})

    _during_normalize(monkeypatch, corrupt)
    created = open_session(partner["key"])
    r = complete(created["session_token"], ["k-1"])
    assert r.status_code == 503 and r.json()["code"] == "BUSY"
    row = session_row(created["session_id"])
    assert (row["state"], row["error_code"]) == ("opened", "SECRET_UNAVAILABLE") and callback_server.received == []
    monkeypatch.undo()
    with admin_engine.begin() as conn:
        conn.execute(text("UPDATE partners SET webhook_secret_enc = :blob"), {"blob": good})
    r = complete(created["session_token"], ["k-1"])
    assert r.status_code == 200 and r.json()["result"] == "delivered"
    assert session_row(created["session_id"])["error_code"] is None


def test_suspended_partner_is_not_called(partner, callback_server):
    from types import SimpleNamespace

    from app import cli

    created = open_session(partner["key"])
    cli.suspend_partner(SimpleNamespace(partner_id=partner["id"]))
    assert complete(created["session_token"], ["k-1"]).status_code == 410
    assert callback_server.received == [] and session_row(created["session_id"])["state"] == "opened"


def test_rotated_webhook_secret_signs_next_delivery(partner, callback_server):
    from types import SimpleNamespace

    from app import cli

    new_secret = cli.rotate_webhook_secret(SimpleNamespace(partner_id=partner["id"]))
    _finish(partner, callback_server, "ack")
    verify_delivery(callback_server.received[0], new_secret)
    with pytest.raises(AssertionError):
        verify_delivery(callback_server.received[0], partner["secret"])


# ---------------------------------------------------------------- SSRF·TLS


def test_live_partner_private_callback_rejected_at_registration(callback_server):
    for url in ("https://10.0.0.1/cb", "https://127.0.0.1/cb", "https://[::ffff:10.0.0.1]/cb", "https://169.254.169.254/latest",
                "https://[fe80::1]/cb", "http://example.com/cb", "https://example.com:8443/cb", "https://u:p@example.com/cb",
                "https://example.com/cb#frag", "ftp://example.com/cb", "https://exa mple.com/"):
        with pytest.raises(SystemExit):
            new_partner(env="live", callback=url)
    with pytest.raises(SystemExit):
        new_partner(env="live", callback="https://example.com/cb", return_url="http://example.com/return")
    assert new_partner(env="test", callback=callback_server.url)["id"].startswith("cp_")  # test: http·사설 허용


def test_public_address_check_covers_bypass_forms():
    for bad in ("10.0.0.1", "127.0.0.1", "169.254.169.254", "::1", "::ffff:10.0.0.1", "fe80::1", "224.0.0.1", "0.0.0.0", "100.64.0.1"):
        assert not webhook._is_public(ipaddress.ip_address(bad)), bad
    assert webhook._is_public(ipaddress.ip_address("93.184.216.34")) and webhook._is_public(ipaddress.ip_address("2606:2800:220:1:248:1893:25c8:1946"))


def test_live_partner_private_address_blocked_at_send_time(partner, callback_server):
    """등록 뒤 DNS가 사설 주소로 바뀐 상황: 전송 직전 해석 결과로 거부하고 아무것도 보내지 않는다."""
    created = open_session(partner["key"])
    with admin_engine.begin() as conn:
        conn.execute(text("UPDATE partners SET env = 'live', callback_url = 'https://127.0.0.1/photoguard/result'"))
    r = complete(created["session_token"], ["k-1"])
    assert r.status_code == 200 and r.json()["result"] == "failed"
    row = session_row(created["session_id"])
    assert (row["state"], row["error_code"], row["delivery_attempts"]) == ("failed", "CALLBACK_BLOCKED", 0)
    assert callback_server.received == []


def _self_signed(tmp_path) -> ssl.SSLContext:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=1))
            .sign(key, hashes.SHA256()))
    (tmp_path / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "key.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                         serialization.NoEncryption()))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(tmp_path / "cert.pem", tmp_path / "key.pem")
    return ctx


def test_https_callback_requires_trusted_certificate(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "callback_deadline_seconds", 3)
    server = start_callback_server(_self_signed(tmp_path))
    try:
        partner = new_partner(callback=server.url)
        created = open_session(partner["key"])
        r = complete(created["session_token"], ["k-1"])
        assert r.status_code == 200 and r.json()["result"] == "delivery_unknown"
        assert session_row(created["session_id"])["error_code"] == "CALLBACK_UNREACHABLE"
        assert server.received == []  # 핸드셰이크에서 끊겨 본문이 전달되지 않았다
    finally:
        server.shutdown()
        server.server_close()


def test_tcp_accepted_but_tls_never_completes_ends_at_deadline(monkeypatch):
    """R8 F1: TCP는 받지만 TLS 핸드셰이크를 끝내지 않는 서버 → 남은 예산으로 핸드셰이크 timeout, 기한 안에 delivery_unknown."""
    import socket

    monkeypatch.setattr(get_settings(), "callback_deadline_seconds", 2)
    listener = socket.create_server(("127.0.0.1", 0))
    accepted = []

    def accept_and_hang():
        try:
            while True:
                conn, _ = listener.accept()
                accepted.append(conn)  # 읽지도 쓰지도 않는다 (ClientHello를 무시)
        except OSError:
            return

    import threading

    threading.Thread(target=accept_and_hang, daemon=True).start()
    try:
        partner = new_partner(callback=f"https://127.0.0.1:{listener.getsockname()[1]}/photoguard/result")
        created = open_session(partner["key"])
        started = time.monotonic()
        r = complete(created["session_token"], ["k-1"])
        elapsed = time.monotonic() - started
        assert r.status_code == 200 and r.json()["result"] == "delivery_unknown" and elapsed < 4
        row = session_row(created["session_id"])
        assert (row["state"], row["error_code"], row["delivery_attempts"]) == ("delivery_unknown", "CALLBACK_UNREACHABLE", 1)
        assert accepted and _slots_free()
    finally:
        listener.close()
        for conn in accepted:
            conn.close()


def test_pinned_connection_keeps_hostname_for_tls():
    conn = webhook._PinnedConnection("partner.example", "93.184.216.34", 443, True, time.monotonic() + 1)
    assert conn.host == "partner.example" and conn._ip == "93.184.216.34" and conn._tls
    assert ssl.create_default_context().verify_mode == ssl.CERT_REQUIRED  # connect()가 쓰는 기본 컨텍스트: 검증·호스트명 확인 켜짐


def test_deadline_socket_refuses_work_after_deadline():
    sock = webhook._DeadlineSocket()
    sock.deadline = time.monotonic() - 1
    with pytest.raises(TimeoutError):
        sock.recv_into(bytearray(1))
    sock.close()


# ---------------------------------------------------------------- 미저장


def test_nothing_persists_after_complete(partner, callback_server, monkeypatch, tmp_path, logs):
    spool = tmp_path / "tmp"
    spool.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(spool))
    noise = Image.frombytes("RGB", (1700, 1700), os.urandom(1700 * 1700 * 3))
    big = io.BytesIO()
    noise.save(big, "PNG", compress_level=0)
    assert 8 * 1024 * 1024 < len(big.getvalue()) <= 10 * 1024 * 1024  # 기본 스풀 임계값(1MiB)보다 큼
    created = create_session(partner["key"], **{"Idempotency-Key": "order-7"}).json()  # 멱등 응답도 평문으로 남지 않아야 한다
    sid, token = created["session_id"], created["session_token"]
    assert browser(token).get("/api/v1/session").status_code == 200
    r = complete(token, ["k-1"], data=big.getvalue(), mime="image/png")
    assert r.status_code == 200 and r.json()["result"] == "delivered"
    assert list(spool.iterdir()) == []
    assert not [k for k in redis_client().keys("*") if not k.startswith(b"rl:")]  # 스냅샷·업로드 잠금 모두 사라짐 (레이트리밋 카운터만 남음)
    with admin_engine.begin() as conn:
        dump = str(conn.execute(text("SELECT * FROM sessions")).mappings().all())
    for secret in ("하늘", "서준", "무지개반", "k-1", token, partner["key"], partner["secret"]):
        assert secret not in dump and all(secret not in line for line in logs), secret
    assert all("127.0.0.1" not in line for line in logs)  # 콜백 URL 미기록
    assert any(f"session finished session={sid} result=delivered" in line for line in logs)


def test_nothing_persists_after_cancel_or_failure(partner, callback_server, logs):
    callback_server.mode = "reject"
    a = open_session(partner["key"])
    assert browser(a["session_token"]).post("/api/v1/session/cancel").status_code == 200
    b = open_session(partner["key"])
    assert complete(b["session_token"], ["k-1"]).json()["result"] == "failed"
    assert not [k for k in redis_client().keys("*") if not k.startswith(b"rl:")]
    for secret in ("하늘", a["session_token"], b["session_token"]):
        assert all(secret not in line for line in logs)


def test_slow_upload_body_hits_total_deadline(monkeypatch):
    """본문을 조금 보내고 멈추는 클라이언트: 전체 수신 상한에서 408로 끝나 슬롯을 계속 잡지 못한다."""
    monkeypatch.setattr(upload, "UPLOAD_DEADLINE_SECONDS", 0.3)
    boundary = secrets.token_hex(8)
    first = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a"\r\n'
             "Content-Type: image/jpeg\r\n\r\n").encode() + jpeg()[:100]
    sent = []

    async def receive():
        if not sent:
            sent.append(1)
            return {"type": "http.request", "body": first, "more_body": True}
        await asyncio.sleep(3600)  # 이후 바이트를 보내지 않는다

    scope = {"type": "http", "method": "POST", "path": "/", "query_string": b"",
             "headers": [(b"content-type", f"multipart/form-data; boundary={boundary}".encode())]}
    started = time.monotonic()
    with pytest.raises(upload.UploadTimeout):
        asyncio.run(upload.receive_upload(Request(scope, receive)))
    assert time.monotonic() - started < 5


def test_upload_slot_busy_when_session_lock_held(partner, callback_server):
    created = open_session(partner["key"])
    held = redis_client().lock(f"upload-session:{created['session_id']}", timeout=60, thread_local=False)
    assert held.acquire(blocking=False)
    try:
        r = complete(created["session_token"], ["k-1"])
        assert r.status_code == 503 and r.json()["code"] == "BUSY"
        assert session_row(created["session_id"])["state"] == "opened"
    finally:
        held.release()
    slots = [upload._upload_slots.acquire(blocking=False) for _ in range(upload.MAX_UPLOADS)]
    for _ in range(sum(slots)):
        upload._upload_slots.release()
    assert all(slots)  # 거부 경로도 프로세스 슬롯을 반납했다
    assert complete(created["session_token"], ["k-1"]).json()["result"] == "delivered"


def test_test_partner_callback_blocked_at_send_time_without_opt_in(partner, callback_server, monkeypatch):
    """보안점검 2026-10-27: 운영(PG_ALLOW_TEST_PARTNERS 없음)에 test 제휴사 행이 남아 있어도 콜백을 보내지 않는다."""
    created = open_session(partner["key"])
    monkeypatch.delenv("PG_ALLOW_TEST_PARTNERS")
    r = complete(created["session_token"], ["k-1"])
    assert r.status_code == 200 and r.json()["result"] == "failed", r.text
    row = session_row(created["session_id"])
    assert (row["state"], row["error_code"], row["delivery_attempts"]) == ("failed", "CALLBACK_BLOCKED", 0)
    assert len(callback_server.received) == 0
