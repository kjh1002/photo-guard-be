"""연동가이드 §4 수신 예제(docs/examples/receiver_example.py)가 실제 송신기의 바이트를 받아들이는지 왕복 시험 (R7 F7)."""

import hashlib
import json
import secrets
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient

from app.core import webhook
from docs.examples import receiver_example
from tests.conftest import complete, jpeg, new_partner, open_session

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def receiver():
    """예제 앱을 127.0.0.1의 실제 소켓(uvicorn 스레드)에 올린다 — 송신기는 http.client로 접속하므로 TestClient로는 안 된다."""
    receiver_example.stored.clear()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(receiver_example.app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "receiver did not start"
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/photoguard/result"
    server.should_exit = True
    thread.join(5)


@pytest.fixture
def partner(receiver):
    p = new_partner(callback=receiver)
    receiver_example.WEBHOOK_SECRET = p["secret"].encode()
    receiver_example.EXPECTED_PARTNER_ID = p["id"]
    return p


def test_guide_embeds_the_tested_module():
    code = (ROOT / "docs" / "examples" / "receiver_example.py").read_text(encoding="utf-8")
    assert code in (ROOT / "docs" / "연동가이드.md").read_text(encoding="utf-8")


def test_real_sender_bytes_are_accepted(partner):
    created = open_session(partner["key"])
    r = complete(created["session_token"], ["k-1"])
    assert r.status_code == 200 and r.json()["result"] == "delivered", r.text
    assert list(receiver_example.stored) == [(partner["id"], created["session_id"])]


def _post(client: TestClient, secret: str, payload: dict, photo: bytes, delivery_id: str | None = None):
    payload_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    boundary = secrets.token_hex(16).encode()
    timestamp = str(int(time.time()))
    return client.post("/photoguard/result", content=webhook._multipart(boundary, payload_bytes, photo), headers={
        "Content-Type": f"multipart/form-data; boundary={boundary.decode()}",
        "PhotoGuard-Delivery-Id": delivery_id or payload["delivery_id"],
        "PhotoGuard-Timestamp": timestamp,
        "PhotoGuard-Signature": f"v1={webhook.sign(secret, timestamp, payload_bytes)}",
    })


def test_tampered_or_conflicting_delivery_is_rejected(partner):
    photo = jpeg()
    payload = {"version": 1, "delivery_id": "s_x", "session_id": "s_x", "partner_id": partner["id"], "state": "한글",
               "mode": "group", "exposed_child_ids": ["k-1"], "full_review_confirmed": True, "no_exposed_confirmed": False,
               "rules_version": 1, "image": {"width": 640, "height": 480, "sha256": hashlib.sha256(photo).hexdigest(),
                                             "bytes": len(photo)}, "completed_at": "2026-10-13T00:00:00+00:00"}
    client = TestClient(receiver_example.app)
    assert _post(client, partner["secret"], payload, photo).status_code == 200
    assert _post(client, partner["secret"], payload, photo).status_code == 200          # 같은 내용 재전송 → 같은 ACK
    assert _post(client, partner["secret"], payload, photo + b"\0").status_code == 400  # 사진 변조
    assert _post(client, "whsec_other", payload, photo).status_code == 400              # 다른 비밀로 서명
    assert _post(client, partner["secret"], payload, photo, delivery_id="s_y").status_code == 400  # 헤더·본문 ID 불일치
    assert _post(client, partner["secret"], {**payload, "partner_id": "cp_00000000"}, photo).status_code == 400
    assert _post(client, partner["secret"], {**payload, "mode": "individual"}, photo).status_code == 409  # 같은 ID·다른 내용
    assert len(receiver_example.stored) == 1
