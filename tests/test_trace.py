"""출처 조회: 전송된 사진의 비가시 토큰으로 세션을 찾는다. 공격 시나리오 이름으로."""

import io

import numpy as np
from PIL import Image

from app.core.security import rate_limit
from tests.conftest import ORIGIN, bearer, browser, client, new_partner, open_session, parse_multipart

TRACE = "/api/v1/trace"


def textured_jpeg(seed: int = 11, size: tuple[int, int] = (800, 600)) -> bytes:
    rng = np.random.default_rng(seed)
    w, h = size
    yy, xx = np.mgrid[0:h, 0:w]
    base = 110 + 45 * np.sin(xx / 41.0) + 40 * np.cos(yy / 29.0) + rng.normal(0, 28, (h, w))
    base += 25 * np.sin(xx / 2.7) * np.cos(yy / 3.1)
    for _ in range(10):
        cx, cy, r = rng.integers(0, w), rng.integers(0, h), rng.integers(30, 100)
        base[(xx - cx) ** 2 + (yy - cy) ** 2 < r * r] += rng.integers(-60, 60)
    rgb = np.stack([base, base * 0.95, base * 0.85 + 15], axis=-1)
    out = io.BytesIO()
    Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8), "RGB").save(out, "JPEG", quality=92)
    return out.getvalue()


def deliver_photo(partner: dict, callback_server) -> tuple[str, bytes]:
    """세션 하나를 끝까지 보내고 (세션 ID, 제휴사가 받은 사진 바이트)를 돌려준다."""
    created = open_session(partner["key"])
    files = {"file": ("p.jpg", textured_jpeg(), "image/jpeg")}
    fields = {"mode": "group", "exposed_child_ids": '["k-1"]', "full_review_confirmed": "true",
              "no_exposed_confirmed": "false"}
    r = browser(created["session_token"]).post("/api/v1/session/complete", files=files, data=fields)
    assert r.status_code == 200 and r.json()["result"] == "delivered", r.text
    received = callback_server.received[-1]
    photo = parse_multipart(received["headers"]["Content-Type"], received["body"])["photo"][1]
    return created["session_id"], photo


def leaked(photo: bytes, quality: int = 75, scale: float = 1.0) -> bytes:
    with Image.open(io.BytesIO(photo)) as im:
        img = im.convert("RGB")
        if scale != 1.0:
            img = img.resize((round(img.width * scale), round(img.height * scale)), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        img.save(out, "JPEG", quality=quality)
        return out.getvalue()


def post_trace(key: str, photo: bytes, **extra):
    return bearer(key).post(TRACE, files={"file": ("x.jpg", photo, "image/jpeg")}, data=extra or None)


def test_delivered_photo_is_traced_even_after_resave_and_downscale(partner, callback_server):
    session_id, photo = deliver_photo(partner, callback_server)
    for variant in (photo, leaked(photo, 75), leaked(photo, 85, scale=0.8)):
        r = post_trace(partner["key"], variant)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["found"] is True and body["session_id"] == session_id and body["state"] == "delivered"
        assert body["mode"] == "group" and body["exposed_count"] == 1 and 0.5 < body["confidence"] <= 1.0
        assert body["verified"] is True
        assert set(body) == {"found", "verified", "session_id", "state", "mode", "exposed_count", "confidence",
                             "completed_at"}


def test_other_partner_cannot_trace_my_photo(partner, callback_server):
    _, photo = deliver_photo(partner, callback_server)
    other = new_partner(callback=callback_server.url, name="다른알림장")
    assert post_trace(other["key"], photo).json() == {"found": False}


def test_unmarked_and_tampered_photos_are_not_found(partner, callback_server, logs):
    assert post_trace(partner["key"], textured_jpeg(seed=5)).json() == {"found": False}
    assert any("security_event kind=trace_not_found" in line for line in logs)
    _, photo = deliver_photo(partner, callback_server)
    assert post_trace(partner["key"], leaked(photo, 85, scale=0.5)).status_code == 200  # 결과와 무관하게 고정 형식


def test_trace_requires_partner_key_and_rejects_session_token(partner):
    created = open_session(partner["key"])
    assert client().post(TRACE, files={"file": ("x.jpg", textured_jpeg(), "image/jpeg")}).status_code == 401
    assert browser(created["session_token"]).post(TRACE, files={"file": ("x.jpg", textured_jpeg(), "image/jpeg")}
                                                  ).status_code == 401


def test_trace_rejects_extra_fields_bad_files_and_oversize(partner):
    assert post_trace(partner["key"], textured_jpeg(), note="x").status_code == 422
    assert post_trace(partner["key"], b"<svg xmlns='http://www.w3.org/2000/svg'/>").status_code == 422
    assert bearer(partner["key"]).post(TRACE, content=b"\x00" * (11 * 1024 * 1024 + 1),
                                       headers={"Content-Type": "multipart/form-data; boundary=x"}).status_code == 413


def test_trace_rate_limited_per_partner(partner):
    for _ in range(10):
        rate_limit("trace", partner["id"], 10, 60)
    assert post_trace(partner["key"], textured_jpeg()).status_code == 429


def test_origin_header_not_required_for_server_to_server_trace(partner):
    r = bearer(partner["key"]).post(TRACE, files={"file": ("x.jpg", textured_jpeg(), "image/jpeg")},
                                    headers={"Origin": "https://elsewhere.example"})
    assert r.status_code == 200 and ORIGIN not in r.text


def test_low_agreement_candidates_are_ignored(partner, callback_server, monkeypatch):
    """보안점검 2026-10-27: 비트 일치도가 하한 아래인 후보(우연 일치)는 세션으로 판정하지 않는다."""
    from app.core import jobs
    from app.services import api as api_module
    from tests.conftest import session_row

    session_id, photo = deliver_photo(partner, callback_server)
    token = bytes(session_row(session_id)["mark_token"])
    monkeypatch.setattr(jobs, "extract_isolated", lambda data, mime, sizes, key: ([(800, 600, token, api_module.TRACE_MIN_AGREEMENT - 0.01)], bytes(32)))
    assert post_trace(partner["key"], photo).json() == {"found": False}
    monkeypatch.setattr(jobs, "extract_isolated", lambda data, mime, sizes, key: ([(800, 600, token, api_module.TRACE_MIN_AGREEMENT)], bytes(32)))
    assert post_trace(partner["key"], photo).json()["found"] is True


def test_mark_copied_into_other_content_is_reported_unverified(partner, callback_server, logs):
    from photoguard import invisible
    from photoguard.image import _luma, normalize

    session_id, photo = deliver_photo(partner, callback_server)
    with Image.open(io.BytesIO(photo)) as im:
        slots = invisible._shares(_luma(im.convert("RGB")).astype(np.float64)) > 0.5
    attacker_key = b"attacker-key-not-the-server-key"
    perm, mask = invisible._keyed(attacker_key)
    forged = np.packbits(slots[perm].astype(np.uint8) ^ mask).tobytes()
    with Image.open(io.BytesIO(textured_jpeg(seed=99))) as im:
        other = io.BytesIO()
        im.transpose(Image.Transpose.FLIP_LEFT_RIGHT).save(other, "JPEG", quality=92)
    fake = normalize(other.getvalue(), "image/jpeg", forged, attacker_key).jpeg
    body = post_trace(partner["key"], fake).json()
    assert body["found"] is True and body["session_id"] == session_id
    assert body["verified"] is False
    assert any("security_event kind=trace_unverified" in line for line in logs)


def test_session_without_stored_fingerprint_reports_verified_unknown(partner, callback_server):
    from tests.conftest import force

    session_id, photo = deliver_photo(partner, callback_server)
    force(session_id, image_fingerprint=None)
    body = post_trace(partner["key"], photo).json()
    assert body["found"] is True and body["verified"] is None

