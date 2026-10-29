"""네트워크 없이 콜백 검증 규칙만 확인: python -m pytest sdk/python -q"""

import hashlib
import json

import pytest

from photoguard_partner import CallbackRejected, DuplicateDelivery, PhotoGuard, sign_for_test

PG = PhotoGuard(base_url="https://pg.example", partner_id="cp_01234567", api_key="pk_live_x", webhook_secret="whsec_test")
PHOTO = b"\xff\xd8\xff\xe0" + b"\x01" * 64 + b"\xff\xd9"
NOW = 1_800_000_000


def payload(**over) -> bytes:
    data = {"version": 1, "delivery_id": "s_1", "session_id": "s_1", "partner_id": "cp_01234567", "state": "nonce",
            "mode": "group", "exposed_child_ids": ["7"],
            "image": {"sha256": hashlib.sha256(PHOTO).hexdigest(), "bytes": len(PHOTO)}, **over}
    return json.dumps(data).encode()


def headers(body: bytes, ts: int = NOW, secret: str = "whsec_test", delivery: str = "s_1") -> dict:
    return {"PhotoGuard-Timestamp": str(ts), "PhotoGuard-Signature": sign_for_test(secret, str(ts), body),
            "PhotoGuard-Delivery-Id": delivery}


def test_valid_callback_passes():
    body = payload()
    assert PG.verify_callback(headers(body), body, PHOTO, now=NOW)["state"] == "nonce"


@pytest.mark.parametrize("hdr, body, photo", [
    (lambda b: headers(b, ts=NOW - 301), payload(), PHOTO),                 # 시간 창
    (lambda b: headers(b, secret="whsec_other"), payload(), PHOTO),         # 서명
    (lambda b: headers(b), payload(partner_id="cp_ffffffff"), PHOTO),       # 남의 partner_id
    (lambda b: headers(b, delivery="s_2"), payload(), PHOTO),               # 헤더·본문 ID 불일치
    (lambda b: headers(b), payload(), PHOTO + b"x"),                        # 사진 해시·길이
    (lambda b: headers(b), b"not json", PHOTO),                             # 본문 형식
])
def test_rejections(hdr, body, photo):
    with pytest.raises(CallbackRejected):
        PG.verify_callback(hdr(body), body, photo, now=NOW)


def test_decoded_payload_must_be_reencoded():
    body = payload()
    text = body.decode("utf-8")  # 프레임워크가 str로 준 경우
    assert PG.verify_callback(headers(body), text.encode("utf-8"), PHOTO, now=NOW)


def test_stored_hash_duplicate_and_conflict():
    body = payload()
    same = hashlib.sha256(body + PHOTO).hexdigest()
    assert PG.verify_callback(headers(body), body, PHOTO, now=NOW, stored_hash=lambda _: None)["delivery_id"] == "s_1"
    with pytest.raises(DuplicateDelivery) as dup:
        PG.verify_callback(headers(body), body, PHOTO, now=NOW, stored_hash=lambda _: same)
    assert dup.value.ack == {"delivery_id": "s_1", "status": "stored"}
    with pytest.raises(CallbackRejected):
        PG.verify_callback(headers(body), body, PHOTO, now=NOW, stored_hash=lambda _: "0" * 64)
