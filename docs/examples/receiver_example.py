"""사진지킴이 콜백 수신 예제 (FastAPI). 연동가이드 §4의 코드와 같은 파일이며 tests/test_guide_receiver.py가
실제 송신기(app/core/webhook.py)와 왕복 시험한다. 제휴사 서버에 넣을 때는 아래 두 상수와 `stored`를 바꾼다.

송신 형식 불변식: `payload` 파트는 filename 없이 보내는 UTF-8 JSON 바이트이며 정규화하지 않는다. 그래서
프레임워크가 이 파트를 문자열로 디코딩해 주더라도 `.encode("utf-8")`가 서명된 원본 바이트와 같다.
"""

import hashlib
import hmac
import json
import time

from fastapi import FastAPI, HTTPException, Request
from starlette.datastructures import UploadFile  # request.form()이 돌려주는 파일 타입 (fastapi.UploadFile의 부모)

app = FastAPI()
WEBHOOK_SECRET = b"whsec_..."          # 등록 때 받은 값 (비밀 저장소에서 읽기)
EXPECTED_PARTNER_ID = "cp_..."         # 등록 때 받은 partner_id
stored: dict[tuple[str, str], str] = {}  # (partner_id, delivery_id) → 내용 해시. 운영에서는 DB UNIQUE 제약(아래 주석)


async def part_bytes(value) -> bytes:
    """multipart 파트의 원본 바이트. filename이 없는 파트는 프레임워크가 str로 디코딩한다 → UTF-8로 되돌린다."""
    if isinstance(value, UploadFile):
        return await value.read()
    if isinstance(value, str):
        return value.encode("utf-8")
    raise HTTPException(400, "bad request")


@app.post("/photoguard/result")
async def receive(request: Request):
    form = await request.form()
    if "payload" not in form or "photo" not in form:
        raise HTTPException(400, "bad request")
    payload_bytes, photo_bytes = await part_bytes(form["payload"]), await part_bytes(form["photo"])
    timestamp = request.headers.get("PhotoGuard-Timestamp", "")
    if not timestamp.isdigit() or abs(time.time() - int(timestamp)) > 300:            # (1) 시간 창 ±5분
        raise HTTPException(400, "stale")
    expected = "v1=" + hmac.new(WEBHOOK_SECRET, f"{timestamp}.".encode() + payload_bytes, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, request.headers.get("PhotoGuard-Signature", "")):  # (2) 서명 (원본 바이트)
        raise HTTPException(400, "bad signature")
    data = json.loads(payload_bytes)
    if data["partner_id"] != EXPECTED_PARTNER_ID:                                      # (3) 내 partner_id인가
        raise HTTPException(400, "unknown partner")
    if not (request.headers.get("PhotoGuard-Delivery-Id") == data["delivery_id"] == data["session_id"]):
        raise HTTPException(400, "delivery id mismatch")                              # (4) 헤더·서명된 ID 일치
    if hashlib.sha256(photo_bytes).hexdigest() != data["image"]["sha256"] or len(photo_bytes) != data["image"]["bytes"]:
        raise HTTPException(400, "photo mismatch")                                    # (5) 사진 해시·길이
    key = (data["partner_id"], data["delivery_id"])
    digest = hashlib.sha256(payload_bytes + photo_bytes).hexdigest()
    if stored.get(key, digest) != digest:                                             # (6) 같은 ID·다른 내용 → 409
        raise HTTPException(409, "conflict")
    if key not in stored:
        # 운영에서는 유일성 확보와 사진 저장을 한 트랜잭션으로 묶는다 (커밋된 뒤에만 ACK):
        #   BEGIN;
        #   INSERT INTO photoguard_deliveries (partner_id, delivery_id, content_hash) VALUES (...)
        #       ON CONFLICT (partner_id, delivery_id) DO NOTHING RETURNING delivery_id;
        #   -- 행이 돌아오면 사진·노출 아동·검수 기록 저장, 안 돌아오면 저장된 content_hash와 비교(같으면 ACK, 다르면 409)
        #   COMMIT;
        save_album_photo(data, photo_bytes)
        stored[key] = digest
    return {"delivery_id": data["delivery_id"], "status": "stored"}


def save_album_photo(data: dict, photo: bytes) -> None:
    """사진·노출 아동 목록·검수 기록을 제휴사 저장소에 기록한다 (예제에서는 아무것도 하지 않음)."""
