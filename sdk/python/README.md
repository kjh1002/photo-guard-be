# 제휴사 SDK (Python, 파일 하나)

`photoguard_partner.py`를 프로젝트에 복사하면 끝입니다. 의존성 없음(표준 라이브러리), Python 3.10+.

## 준비물 — 등록 때 받은 값 4개를 환경변수로

| 변수 | 값 |
|---|---|
| `PHOTOGUARD_API_BASE` | `https://photo-guard.cloud` |
| `PHOTOGUARD_PARTNER_ID` | `cp_…` (CPID) |
| `PHOTOGUARD_API_KEY` | `pk_live_cp_…` |
| `PHOTOGUARD_WEBHOOK_SECRET` | `whsec_…` |

게이트웨이에는 제휴사 **서버 공인 IP**가 등록돼 있어야 합니다(없으면 401). IP가 바뀌면 운영자에게 알려 주세요.

## 흐름 (PG 결제창과 같은 모양)

```python
from photoguard_partner import PhotoGuard, CallbackRejected, GatewayError, new_state

pg = PhotoGuard.from_env()

# 1) 교사가 "사진 추가"를 누르면: 세션 생성 (서버 → 서버). state는 세션별 nonce — DB에 대상(게시글·칸)과 함께 저장
state = new_state()
created = pg.create_session(class_name="해님반", modes=["group"], state=state,
                            children=[{"id": "7", "name": "하늘", "consent": "granted"},
                                      {"id": "8", "name": "서준", "consent": "unknown"}])
# created["url"] 로 교사 브라우저를 보낸다 (팝업 권장). 처리 후 등록된 return_url 로 돌아온다.

# 2) 결과는 서버로 온다: 등록된 callback_url 에 multipart POST (payload JSON + photo JPEG)
#    프레임워크에서 payload 파트의 **원본 바이트**와 photo 바이트, 요청 헤더를 꺼내 검증
try:
    data = pg.verify_callback(request.headers, payload_bytes, photo_bytes)
except CallbackRejected:
    return 400
# (6) (partner_id, data["delivery_id"]) 를 UNIQUE 로 저장해 중복을 막고, data["state"] 로 대상을 찾아 사진을 붙인 뒤 ACK:
#     {"delivery_id": data["delivery_id"], "status": "stored"}  — 20초 안에 응답

# 3) 팝업이 결과 없이 닫혔을 때 등: 상태 조회
pg.session_state(created["session_id"])   # created|opened|processing|delivered|delivery_unknown|failed|cancelled|expired
```

## 유출 사진 출처 조회 (§7)

게이트웨이가 보낸 사진에는 세션마다 다른 **비가시 표식**이 들어 있습니다. 유출이 의심되는 사진(재저장·캡처·축소본 포함)을 보내면
어느 세션에서 나온 사진인지 돌려줍니다. 사진은 처리 중에만 메모리에 있고 저장되지 않습니다.

```python
result = pg.trace(leaked_bytes)            # JPEG·PNG, 10MiB 이하. 제휴사당 분당 10회
# {"found": True, "verified": True, "session_id": "s_…", "state": "delivered", "mode": "group", "exposed_count": 2,
#  "completed_at": "…", "confidence": 0.97}   또는   {"found": False}
```
`session_id`로 제휴사 DB의 게시글·칸을 찾으면 됩니다. 표식은 세션 단위이므로 "어느 게시물의 사진인지"까지 알 수 있고,
받은 보호자별 추적은 제휴사가 배포할 때 수신자 표식을 더하는 방식으로 확장할 수 있습니다.

FastAPI 전체 예제는 `docs/examples/receiver_example.py`, 제휴사 데모(가상 알림장) 구현은 `photo-guard-demo-host` 레포 `server/app/gateway.py`.
시험: `python -m pytest sdk/python -q` (네트워크 없이 콜백 검증 규칙 확인).
