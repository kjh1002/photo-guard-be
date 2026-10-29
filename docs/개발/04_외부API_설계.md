# 외부 API(B2B 게이트웨이) 설계 v2

> 2026-10-13 결정: 서비스를 **PG 결제창 방식의 가림 처리 게이트웨이**로 전환한다. 제휴사(알림장 서비스)가 "사진 등록"에서
> 우리 화면으로 넘기고, 교사가 가림·검수를 마치면 결과(가린 사진 + 노출 아동 목록 + 검수 기록)를 **제휴사 서버로 직접 전달**한다.
> **우리는 사진을 영속 저장하지 않는다.** 이전 참조 앱은 태그 `v0-reference-app`에 보존하고 코드에서 제거한다.
> v2: Codex R6 반영 — 인증키/서명비밀 분리, 공개 세션ID/비밀 토큰 분리, PostgreSQL 단일 상태 원장, 전달 불명 상태, 접속 시점 SSRF 검사, 고정 복귀 주소, 멱등키, test/live 제휴사.

## 1. 역할과 경계

| 주체 | 하는 일 | 갖는 데이터 |
|---|---|---|
| 제휴사(호스트) 서버 | 세션 생성, 결과 수신·저장, 보호자 배포·앨범·동의 관리 | 사진·아동 정보·동의 — 전부 제휴사 소관 |
| 우리 서버 | 세션 발급, 화면, 업로드 검증·정규화, 노출 규칙 강제, 결과 전달 | 세션 동안만 Redis에 아동 스냅샷(이름 포함, TTL). 영속 저장은 처리 원장(이름·사진 없음) |
| 교사 브라우저 | 원본 열기·얼굴 탐지·가림·검수 | 원본 (정상 흐름에서 기기 밖으로 안 나감) |

"사진을 저장하지 않는다"의 정확한 뜻: **처리·전달 중 제한된 메모리에서만 다루고 우리 영속 저장소(DB·Redis·디스크·로그)에 넣지 않는다.** 콜백 재시도도 같은 요청의 메모리 안에서만 한다. 프로세스가 죽으면 자동 재전송은 없다(제휴사가 상태 조회로 확인).

## 2. 제휴사 등록 (CLI, B2B 계약 후 운영자)

```
python -m app.cli create-partner --name 키즈노트 --env live \
    --callback https://partner.example/photoguard/result --return https://partner.example/photoguard/return
```
출력(1회): `partner_id`, `api_key`, `webhook_secret`. 운영자는 이 출력이 CI·작업 기록에 남지 않게 한다.

| `partners` | |
|---|---|
| id `cp_<8hex>`, name, env (`test`/`live`), status (`active`/`suspended`) | |
| api_key_hash, prev_api_key_hash, prev_key_expires_at | 인증키. `rotate-partner-key`는 새 키 발급 + 이전 키 24시간 중첩. `revoke-partner-key`는 즉시 모두 폐기 |
| webhook_secret_enc | 서명 비밀. `SECRETS_KEY`(env, 32바이트)로 AES-GCM 암호화 저장. `rotate-webhook-secret` 별도 |
| callback_url | 결과 수신 주소. live: https·공인 IP만. test: http·localhost·사설 IP 허용 |
| return_url | 교사 브라우저 복귀 **고정 주소** (세션별 변경 불가) |

API 키 형식 `pk_<env>_<partner_id>_<32바이트 urlsafe>` → 조회는 partner_id, 검증은 `HMAC-SHA256(PARTNER_PEPPER, key)`와 `compare_digest`. 정지된 제휴사는 세션 생성·완료·콜백 전송 모두 거부.

## 3. 세션 상태 원장 (PostgreSQL `sessions`) — 상태의 유일한 기준

| 열 | 설명 |
|---|---|
| id `s_<16hex>` | **공개 세션 ID** (로그·콜백·상태조회·복귀 URL에 사용) |
| token_hash | 비밀 토큰 `st_<32바이트 urlsafe>`의 HMAC(SESSION_PEPPER). 원문은 생성 응답에만 |
| partner_id, idempotency_key (partner 내 유일, nullable), request_hash, idem_response_enc | 멱등 재요청에 돌려줄 원래 응답(토큰 포함)은 SECRETS_KEY로 AES-GCM 암호화해 행에 둔다 (Redis·평문 없음) |
| state | `created → opened → processing → delivered` / `delivery_unknown` / `failed` / `cancelled` / `expired` |
| attempt_id, processing_deadline | processing 선점 소유자와 처리 기한(선점+90초). 늦게 돌아온 옛 작업이 상태를 덮지 못하게. 기한이 지나도 processing이면(프로세스 종료·DB 장애) 다음 조회·인증이 `delivery_unknown`(PROCESSING_INTERRUPTED)으로 수렴 |
| modes, state_param(≤128, 제휴사 복귀용 opaque) | |
| mode, exposed_count, full_review_confirmed, no_exposed_confirmed, rules_version | 완료 시 기록 (아동 id·이름 없음) |
| delivery_attempts, error_code | 고정 코드만 |
| created_at, expires_at(+15분), opened_at, completed_at | |

전이는 전부 `UPDATE … WHERE id=:id AND state=:expected [AND attempt_id=:a] RETURNING` — 1행이어야 진행. 네트워크 호출 중 DB 트랜잭션 미보유.
- `created|opened → cancelled` (브라우저 취소). `processing` 중 취소는 409.
- `opened → processing`(선점, attempt_id 발급) → 검증·정규화·전송.
  - 전송 전 확정 실패(검증 422 등) → `opened`로 복귀 (같은 attempt_id 조건).
  - 콜백 **2xx + ACK 일치** → `delivered`. **4xx(명시적 거절)** → `failed`(error_code) — 재시도 불가, 교사에게 안내.
  - **타임아웃·연결 오류·3xx(미추종)·5xx·ACK 불일치·DB 갱신 실패** → `delivery_unknown`. 다시 열지 않는다. 전송 직전 재조회에서 제휴사가 정지면 보내지 않고 `failed`(PARTNER_SUSPENDED); 서명 비밀 복호화 실패는 전송 전 확정 실패로 `opened` 복귀(503). 교사에게 "전달 확인 불가, 알림장에서 확인" 안내.
- 만료: **전송 전 전이**(열기·선점·복귀·취소)는 `expires_at > clock_timestamp()`(문장 실행 시각) 조건으로 거부하고 `expired`로 전환. **전송 후 기록**(delivered 등)은 만료와 무관하게 선점 소유자(attempt_id)만 확인한다(실제 결과 보존). 재조회·실패가 만료를 연장하지 않음.
- Redis `sess:<id>`: 아동 스냅샷 `{children, class_name}` JSON, TTL = expires_at. 완료·취소·만료·실패 시 즉시 삭제. Redis 유실 시 세션은 진행 불가(410)이며 DB 상태는 그대로. Redis 영속화(RDB/AOF) 꺼진 설정 유지.
  - 생성 시 스냅샷은 원장 커밋 **뒤, advisory lock 밖**에서 쓴다 (Redis 지연이 DB 잠금·연결 점유로 번지지 않게). 쓰기 실패 → 행을 `failed`(SNAPSHOT_UNAVAILABLE)로 종결하고 503(토큰 미응답). 같은 멱등키 재요청은 종결된 행이므로 409.
  - `processing_deadline`이 NULL인 행(기한 도입 전 선점)은 `expires_at + 90초`를 기한으로 본다 (migrate가 백필).
- 보존: 종료 상태 90일 후 `purge-sessions` (cron 문서화). 이름·아동 id·사진은 어떤 열에도 없음.

## 4. API — 서버 간 (Bearer)

`Authorization: Bearer pk_...`. Origin 검사 없음. 레이트리밋: 인증 전 IP 60/분, 인증 후 partner 세션 생성 60/분·활성 세션 200 (생성은 partner별 advisory lock으로 직렬화: 멱등 재조회 → 상한 확인 → INSERT가 원자적).

**`POST /api/v1/sessions`** (선택 헤더 `Idempotency-Key` ≤ 64자)
```json
{"class_name": "무지개반", "modes": ["group","individual"], "state": "opaque-from-partner",
 "children": [{"id": "k-1", "name": "하늘", "consent": "granted"},
              {"id": "k-2", "name": "하늘", "consent": "denied"},
              {"id": "k-3", "name": "서준", "consent": "unknown"}]}
```
검증: children 1~60, id ≤64자 세션 내 유일, name 1~32자, consent ∈ {granted,denied,unknown}, modes ⊂ {group,individual}. 같은 Idempotency-Key + 같은 본문 → 같은 응답(세션이 **미만료·비종결**일 때만), 다른 본문·만료·종결(cancelled/failed 등) → 409 `IDEMPOTENCY_CONFLICT` (만료된 토큰을 201로 되돌려 주지 않는다).
응답 `201 {"session_id": "s_…", "session_token": "st_…", "url": "https://our/#/s/st_…", "expires_at": "…"}`

**`GET /api/v1/sessions/{session_id}`** → `{session_id, state, mode, exposed_count, delivery_attempts, error_code, created_at, completed_at}`. 인증된 partner의 세션만, 아니면 404. 종료 후 보존기간 동안 조회 가능(Redis 무관).

**`POST /api/v1/trace`** (multipart `file` ≤ 11MiB, 다른 필드 없음) → `{found: true, verified, session_id, state, mode, exposed_count, completed_at, confidence}` 또는 `{found: false}`. `verified`는 전달 사진 지각 지문 일치(true/false, 지문 없는 과거 세션은 null). §12 참조. 레이트리밋 제휴사당 10/분, 슬롯 `trace-<partner>`.

## 5. API — 브라우저 (헤더 `X-Session-Token`, 쿠키 없음, Origin 검사 적용)

고정 경로 3개. 비밀 토큰은 헤더로만, 경로·쿼리에 절대 넣지 않는다. 레이트리밋: 인증 전 IP 120/분(DB 조회 전), 인증 후 완료 시도 세션당 10회·제휴사당 300/10분.

- **`GET /api/v1/session`** → `{session_id, partner_name, class_name, children[{id,name,consent}], modes, expires_at, state}`. `created → opened`. `processing/종료 상태` → 409/410 고정 코드.
- **`POST /api/v1/session/complete`** (multipart ≤ 11MiB): `file`, `mode`, `exposed_child_ids`(JSON), `full_review_confirmed`, `no_exposed_confirmed`.
  처리 순서: 토큰 검증 → 선점(`opened→processing`, attempt_id) → 슬롯 확보(세션당 1·프로세스당 4; 슬롯은 콜백 종료까지 보유) → multipart 수신(30초 기한, 기존 `_receive_form`·스풀 11MiB) → 메타 필드 검증(아래) → 정규화(`photoguard/image.py` + `jobs.py`) → 콜백 전송(§6) → 원장 갱신 → Redis 삭제 → 응답 `{session_id, result: delivered|delivery_unknown|failed, return_url}`.
  **노출 규칙(서버 강제)**: `exposed_child_ids ⊂ children.id`·중복 없음·허용 모드 안. `group`: 노출 전원 `granted`. `individual`: 정확히 1명(동의 무관). 빈 목록 ↔ `no_exposed_confirmed=true`. `full_review_confirmed=true`.
- **`POST /api/v1/session/cancel`** → `{return_url}`.

브라우저 복귀 URL = 제휴사 `return_url` + 쿼리 `photoguard_session=<공개ID>&photoguard_result=<delivered|delivery_unknown|failed|cancelled>&photoguard_state=<state_param>` (URL API로 설정, 기존 동일 키 제거). **이 쿼리는 화면 안내용일 뿐이며 제휴사는 콜백 수신 기록·상태 조회로 결과를 확정한다.**

## 6. 결과 전달 (웹훅)

multipart POST → `callback_url`. 파트 2개: `payload`(application/json, 바이트 고정), `photo`(image/jpeg).
```json
{"version": 1, "delivery_id": "s_…", "session_id": "s_…", "partner_id": "cp_…", "state": "opaque-from-partner",
 "mode": "group", "exposed_child_ids": ["k-1"], "full_review_confirmed": true, "no_exposed_confirmed": false,
 "rules_version": 1, "image": {"width": 2048, "height": 1365, "sha256": "…", "bytes": 123456}, "completed_at": "…"}
```
헤더: `PhotoGuard-Delivery-Id`, `PhotoGuard-Timestamp`(unix초), `PhotoGuard-Signature: v1=<hex HMAC-SHA256(webhook_secret, timestamp + "." + payload_bytes)>`. 수신 측은 (1) 타임스탬프 ±5분 (2) 서명 (3) `sha256(photo) == payload.image.sha256` (4) `(partner_id, delivery_id)` 유일 처리 — 같은 ID·같은 내용은 기존 ACK 반환, 다른 내용은 409. ACK: `200 {"delivery_id": "s_…", "status": "stored"}`.
- `delivery_id = session_id` (세션당 결과 1개). 재시도는 **같은 메모리 안의 같은 바이트**로만, 타임스탬프·서명만 갱신. 전체 경과 기한 20초(연결·전송·읽기·재시도 포함), 응답 ≤ 4KiB, 리다이렉트 금지, 프록시 환경변수 무시.
- **접속 시점 SSRF 검사**: 전송 직전 A/AAAA 해석 → live는 전부 공인 주소여야 함(사설·루프백·링크로컬·IPv4-mapped·메타데이터 거부) → **검사한 IP로 연결하되 TLS SNI·인증서 검증은 원래 호스트명**으로 (stdlib `http.client.HTTPSConnection` 서브클래스 ~20줄). 포트는 443(test 제휴사는 등록된 포트), userinfo·fragment 거절.
- 서명 비밀은 복호화 후 요청 범위에서만 사용. 전송 실패 로그에는 세션 공개 ID·고정 오류코드·상태코드만(URL 본문·응답 본문 금지).

## 7. 보안 요약 (행안부·OWASP API Top10 대응)
- 인증 경계 분리: Bearer(서버 간) / 세션 토큰(브라우저). 서로 바꿔 넣으면 모두 401. 토큰·키는 해시 비교(`compare_digest`).
- 비밀 노출 경로 차단: 토큰은 헤더만, fragment는 첫 로딩 후 `history.replaceState`로 제거, nginx·앱 로그는 경로 템플릿·공개 ID만. 새로고침하면 세션 복구 없음("알림장에서 다시 시작").
- 객체 인가: 상태 조회는 (partner_id, session_id) 조건. 타 제휴사 → 404.
- SSRF·오픈리다이렉트: §6 접속 시점 검사, 복귀 주소는 등록 고정값.
- 자원: JSON 16KiB / complete 경로만 11MiB, 슬롯을 콜백 종료까지 보유, partner 활성 세션 상한, Redis fail-closed.
- 브라우저: `credentials: 'omit'`, CSP·`frame-ancestors 'none'` 유지(iframe 미지원 — 최상위 이동/팝업만), 이름은 텍스트로만 렌더.
- 감사 최소화: 원장에 이름·아동 id·교사/반 식별자 없음.
- 출처 조회(§12): 조회 사진은 저장하지 않고, 토큰은 64비트 정확 일치만 매칭, 결과는 요청 제휴사의 세션으로 한정.
- 비밀: `PARTNER_PEPPER`, `SESSION_PEPPER`, `SECRETS_KEY` 환경변수, 기본값 없음.

## 8. 프론트엔드
- 라우트 `#/s/<session_token>`만. 로그인·반·앨범·아이 현황 제거. 토큰은 메모리에만, 로딩 즉시 fragment 제거.
- 흐름: 세션 조회 → (허용 모드 2개면) 단체/개별 선택 → 사진 → 가리기 확인(얼굴 추가·삭제·직접 가리기) → 보여줄 아이 고르기(동의 상태는 세션 값; 동명이인은 id로 구분되므로 목록에 "하늘 (2)"처럼 표시 금지 — 이름만 보이되 선택은 id 기준, 같은 이름이 2명이면 "하늘 · 두 번째" 식 구분 표시) → 올리기 전 확인 → 완료 → 복귀 URL. 취소 → cancel → 복귀.
- 결과별 안내: delivered "알림장으로 보냈어요", delivery_unknown "보냈지만 확인을 받지 못했어요. 알림장에서 사진이 있는지 확인해 주세요", failed "알림장이 사진을 받지 못했어요".
- 만료·종료 세션: "이 창은 끝났어요. 알림장으로 돌아가 주세요" + 복귀 버튼.

## 9. 제휴사(호스트) 쪽 — 팀이 별도 제작
`docs/연동가이드.md` 제공: 세션 생성 curl, 복귀 처리, 콜백 수신·서명 검증·멱등 처리 Python 예제(~30줄), 상태 조회, 오류 코드, test 제휴사 발급.

## 10. 제거·유지
제거: `app/services/*` 6개, `app/core/{authz,consent_state,storage,lifecycle}.py`, `photoguard/{consent,marking}.py`, RLS·역할 6개, 관련 시험·스모크 단계, 로그인·앨범 FE, STORAGE_KEY·objects 볼륨.
유지: `app/core/{app_factory,config,db,errors,security,jobs}.py`(인증 부분 교체), `photoguard/image.py`, `photo.py`의 `_receive_form`·스풀·슬롯 로직(새 모듈로 이동), 점검 스크립트·CI·Caddy·nginx(경로 갱신).
DB 역할: `svc_api`(partners SELECT, sessions SELECT/INSERT/UPDATE), `svc_cli`(partners 전체, sessions DELETE), 관리자(마이그레이션).

## 12. 출처 표식(비가시)과 조회

설계 상세는 `06_비가시표식_설계.md`. 요약:
- `complete`는 선점 뒤 세션별 64비트 토큰(`secrets`)을 만들어 격리 자식에서 정규화 직후 밝기 채널에 넣는다(`photoguard/invisible.py`, Haar DWT 2단 → 4×4 DCT 계수 쌍의 크기 순서, 블록 좌표 기반 비트 배치). 콜백 payload는 그대로. 전송 뒤 원장에 `mark_token`(UNIQUE)·`image_width/height` 기록.
- `POST /api/v1/trace`: `receive_upload` → `jobs.extract_isolated`(정규화 뒤 현재 크기 → 일치율 낮으면 격자 8×8·위상 64 탐색 → 제휴사 최근 크기 ≤16개로 되돌려 재시도) → 후보 토큰(≤1,105개)을 원장과 한 번에 대조(제휴사 한정). 사진은 처리 중 메모리에만.
- 한계: 세션 단위 추적. 회전·강한 합성에는 깨진다. 측정표는 `워터마크_측정.md`.

## 11. 시험 (필수)
인증: 키 위조·타 제휴사·정지·폐기·중첩 교체 / 세션 토큰·API 키 교차 사용 401 / 토큰이 경로·로그에 없음.
세션: 멱등키 동일·상이 / 만료 / 동시 complete 1건만 / processing 중 cancel 409 / 옛 attempt의 늦은 복귀 무시 / Redis 유실 410.
규칙: 미동의 노출 422, individual 2명 422, 세션 밖 id 422, 모드 불허 422.
전달: 서명·타임스탬프 검증 가능(수신 예제로) / 4xx→failed / 타임아웃·5xx·ACK 불일치→delivery_unknown·재개 불가 / 재시도 바이트 동일 / 사설 IP 해석 시 live 거부 / 리다이렉트 미추종.
미저장: 완료·실패·취소·kill 후 Redis 이름 없음·DB 이름 없음·임시파일 없음·로그에 토큰·이름 없음.
