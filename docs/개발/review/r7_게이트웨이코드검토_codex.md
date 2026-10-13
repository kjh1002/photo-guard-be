**판정: 제출 전 수정이 필요합니다.** 인증·업로드 방어의 기본 구조는 구현됐지만, 콜백의 전체 기한, 정지 직후 전송, 장애 후 상태 복구, 멱등 생성에서 실제 문제가 남아 있습니다. 연동 가이드의 수신 예제는 현재 송신 형식으로 호출하면 **422가 발생하는 것을 재현했습니다.**

최종 확인 기준은 `04684f2`입니다. 검토 시작 시 미커밋 변경을 포함해 읽었고, 검토 중 해당 변경이 커밋됐습니다. 파일은 수정하지 않았습니다. 유지하기로 합의한 이미지 격리 한계·기존 로그 정책은 신규 결함으로 재지적하지 않았습니다.

**1. R6 Top 7 반영 판정**

| R6 항목 | 판정 | 구현 근거와 잔여 문제 |
|---|---|---|
| ① 인증키·서명키 분리 및 수명주기 | **부분** | API 키 HMAC과 AES-GCM 서명 비밀이 분리됐고 교체·폐기도 구현됐습니다. [security.py:40](~/dev/photo-guard-be/app/core/security.py:40), [cli.py:115](~/dev/photo-guard-be/app/cli.py:115). 다만 콜백은 요청 초기에 읽은 제휴사 객체를 사용해 **업로드 도중 정지·서명키 교체가 반영되지 않습니다.** |
| ② 공개 ID·비밀 토큰 분리 | **부분** | 고정 브라우저 경로와 `X-Session-Token`, API 키와 다른 형식 검사가 구현됐습니다. [auth.py:21](~/dev/photo-guard-be/app/core/auth.py:21), [api.py:218](~/dev/photo-guard-be/app/services/api.py:218). 다만 멱등 응답 캐시에 원문 토큰이 남습니다. FE의 fragment 제거·메모리 보관은 이번 대상만으로 확인할 수 없습니다. |
| ③ 원자적 상태 전이·attempt_id | **부분** | 조건부 UPDATE와 소유자 조건으로 동시 complete·cancel 및 옛 작업의 **DB 상태 덮어쓰기**를 막습니다. [sessions.py:26](~/dev/photo-guard-be/app/core/sessions.py:26). 만료 조건 누락·`now()` 사용·영구 `processing` 문제가 남습니다. |
| ④ 불확실한 전달·동일 바이트 재시도 | **부분** | 고정 delivery ID, 동일 multipart 바이트, 서명 갱신, ACK 일치 검사가 있습니다. [webhook.py:143](~/dev/photo-guard-be/app/core/webhook.py:143). 전체 20초가 강제되지 않고, DB 기록 실패는 원장에 `delivery_unknown`으로 수렴하지 않습니다. |
| ⑤ 접속 시점 SSRF·고정 복귀 주소 | **해소** | 해석 결과 전체 검사→검사한 IP 연결→원래 호스트명으로 SNI·인증서 검증을 구현했습니다. 재시도도 같은 검증 IP를 사용합니다. [webhook.py:75](~/dev/photo-guard-be/app/core/webhook.py:75), [webhook.py:93](~/dev/photo-guard-be/app/core/webhook.py:93). 복귀 URL의 예약 쿼리 교체도 정상입니다. [sessions.py:78](~/dev/photo-guard-be/app/core/sessions.py:78). |
| ⑥ 업로드 방어 이전·콜백까지 자원 제한 | **부분** | 11MiB 스풀·본문 상한, 파일/필드 개수, 30초 수신 기한, 슬롯, 정규화가 이전됐습니다. [upload.py:24](~/dev/photo-guard-be/app/core/upload.py:24), [api.py:247](~/dev/photo-guard-be/app/services/api.py:247). 슬롯은 콜백까지 유지되지만 콜백 기한 우회로 장기 점유할 수 있고 활성 세션 상한은 경쟁조건이 있습니다. |
| ⑦ 제휴사별 조회 인가·최소 원장 | **해소** | 조회 조건에 인증된 partner ID가 포함되고, 타 제휴사는 404입니다. [api.py:199](~/dev/photo-guard-be/app/services/api.py:199). 전용 아동 이름·ID·사진 열은 없으며 필요한 SELECT 권한도 있습니다. [models.py:46](~/dev/photo-guard-be/app/models.py:46), [security.sql:9](~/dev/photo-guard-be/migrations/security.sql:9). 단, 자유 입력 필드의 개인정보 유입은 아래 별도 설명합니다. |

**2. 실제 취약점·버그와 수정안**

**F1. 콜백의 전체 20초 제한이 강제되지 않음 — 상**

근거: [webhook.py:120](~/dev/photo-guard-be/app/core/webhook.py:120), [webhook.py:147](~/dev/photo-guard-be/app/core/webhook.py:147).

- **공격 순서:** 악성·침해된 제휴사가 네 세션을 완료시킨 뒤, 콜백 응답을 소켓 timeout보다 짧은 간격으로 조금씩 보냅니다. `response.read()`가 계속 살아 있어 업로드 슬롯 네 개를 장기 점유합니다.
- `getaddrinfo()`에는 이 기한이 적용되지 않습니다. TCP·TLS·전송 단계도 같은 상대 timeout을 재사용합니다. 이미 deadline이 지나도 `max(…, 0.001)`로 **새 요청을 시작합니다.** 이 동작은 메모리 대역으로 재현했습니다.
- 4KiB는 **응답 body 상한**입니다. HTTP 헤더·chunk trailer까지 포함하지 않습니다. 메모리 시험에서 body 2바이트를 읽으면서 약 28KB의 응답을 소비했습니다. trailer 개수에도 별도 상한이 없습니다.
- **수정:** DNS부터 응답 종료까지 절대 기한을 강제하고, 기한 도달 시 실제 소켓·작업이 종료되게 해야 합니다. async 대기에 timeout만 붙이고 백그라운드 스레드를 남기면 슬롯 문제가 해결되지 않습니다. 헤더·trailer 예산도 함께 제한하십시오.

코드의 `ponytail` 주석은 이 한계를 인정하지만, R6에서 명시적으로 요구한 전체 기한을 충족하지 못하므로 제출 차단 항목입니다.

**F2. 완료 요청 중 제휴사를 정지해도 사진이 전송됨 — 상**

근거: [api.py:239](~/dev/photo-guard-be/app/services/api.py:239), [api.py:264](~/dev/photo-guard-be/app/services/api.py:264), [webhook.py:145](~/dev/photo-guard-be/app/core/webhook.py:145).

- **공격 순서:** active 상태에서 complete 시작→본문을 천천히 업로드→운영자가 `suspend-partner` 실행→업로드 종료. 콜백은 이전 `Partner.status == active` 객체를 보고 전송합니다.
- 서명 비밀도 같은 객체에 있으므로, 그 사이 교체했다면 이전 비밀로 서명합니다.
- **수정:** 전송 직전에 DB에서 상태·서명 비밀을 다시 읽고, 각 재시도 전에도 정지를 확인하십시오. 정지와 전송 시작의 경계는 명시적으로 정의해야 합니다. 이미 네트워크로 나간 데이터를 회수할 수 있다는 의미의 “즉시 정지”를 약속해서는 안 됩니다.

**F3. 장애 후 `processing`이 끝나지 않아 상태 조회 계약이 깨짐 — 중**

근거: [api.py:263](~/dev/photo-guard-be/app/services/api.py:263), [api.py:281](~/dev/photo-guard-be/app/services/api.py:281), [sessions.py:44](~/dev/photo-guard-be/app/core/sessions.py:44), [cli.py:151](~/dev/photo-guard-be/app/cli.py:151).

- **발생 순서:** 제휴사 ACK 수신→DB UPDATE 실패. 응답만 `delivery_unknown`이고 DB에는 `processing`이 남습니다. 이후 조회도 계속 `processing`입니다.
- 선점 직후 프로세스 종료, `open_secret()` 복호화 예외도 같은 고착을 만듭니다. `expire_if_due()`는 processing을 처리하지 않으며, 사실상 90일 후 purge까지 남을 수 있습니다.
- **수정:** 처리 시작/기한을 원장에 기록하고, 기한 지난 processing을 소유자 조건으로 `delivery_unknown`에 수렴시키십시오. 전송 여부를 모르면 `opened`로 재개하면 안 됩니다. 복호화처럼 전송 전 확정 실패도 별도로 종료·복구 처리해야 합니다.

**F4. 만료 검사에 누락과 시각 경합이 있음 — 중**

근거: [sessions.py:21](~/dev/photo-guard-be/app/core/sessions.py:21), [sessions.py:36](~/dev/photo-guard-be/app/core/sessions.py:36), [api.py:225](~/dev/photo-guard-be/app/services/api.py:225).

- **발생 순서:** 인증 단계에서는 미만료→처리 지연으로 만료→`created → opened` 실행. 이 전이는 만료 조건이 없어 성공할 수 있습니다. 실패 후 `processing → opened`도 만료 여부 없이 수행합니다.
- processing/cancel에는 조건이 있지만 `func.now()`는 트랜잭션 시작 시각입니다. 행 잠금을 기다리는 동안 만료돼도 이전 시각으로 통과할 수 있습니다. 이전 리뷰에서 고친 원칙이 새 상태 전이 코드에서 다시 빠졌습니다.
- **수정:** 전송 전 전이에는 `clock_timestamp()` 기준 만료 조건을 적용하고, 만료 후 복귀는 expired로 정리하십시오. 전송 시작 뒤에는 실제 결과 기록을 보존해야 하므로, 설계의 “어느 전이든 만료 후 거부” 문구도 전송 전·후로 구체화해야 합니다.

**F5. 세션 생성의 DB·Redis 분리와 활성 상한 경쟁조건 — 중**

근거: [api.py:157](~/dev/photo-guard-be/app/services/api.py:157), [api.py:174](~/dev/photo-guard-be/app/services/api.py:174), [api.py:187](~/dev/photo-guard-be/app/services/api.py:187).

- **멱등 실패 순서:** 첫 요청이 DB 행을 커밋→Redis 응답 캐시 작성 전에 같은 키 재요청→UNIQUE 충돌→캐시 없음→409. 첫 요청이 그 구간에서 죽거나 Redis 쓰기가 실패하면, 같은 요청으로 복구하지 못하는 세션이 남습니다.
- **상한 우회 순서:** 활성 세션 199개에서 여러 요청이 동시에 COUNT=199 확인→각각 INSERT→200개 초과. 또한 이미 200개라면 기존 멱등 응답 재조회도 UNIQUE 확인 전에 429로 차단됩니다.
- **수정:** partner별 생성 직렬화 또는 원자적 할당량 관리가 필요합니다. 멱등 재조회는 신규 할당량 검사보다 먼저 처리하고, 생성 중 상태와 완료 응답의 준비 여부를 구분하십시오. Redis 실패 시 재시도 가능한 복구·보상 규약을 마련해야 합니다.

**F6. 브라우저 세션 인증에는 인증 시도 제한이 없음 — 중**

근거: [auth.py:41](~/dev/photo-guard-be/app/core/auth.py:41), [auth.py:57](~/dev/photo-guard-be/app/core/auth.py:57).

- **공격 순서:** 형식이 맞는 임의 `st_…`를 반복 전송합니다. 모든 요청이 DB 토큰 해시 조회에 도달합니다. 유효한 토큰으로 complete 검증 실패를 반복하는 횟수 제한도 없습니다.
- nginx의 IP당 30r/s 제한은 존재하지만, 설계의 인증 전 60/분과 다르며 분산 요청·유효 세션 남용을 대체하지 못합니다.
- **수정:** `require_session` 앞에도 신뢰된 접속 IP 기준 제한을 적용하고, 인증 후 완료 시도는 DB에서 확인한 partner/session 기준으로 제한하십시오. 현재 partner 레이트리밋 키는 인증 성공 후 결정돼 타 제휴사 ID를 임의 입력해서 소진시키는 문제는 없습니다.

**F7. 연동 가이드의 수신 예제가 정상 콜백을 422로 거절 — 중, 연동 차단**

근거: [webhook.py:105](~/dev/photo-guard-be/app/core/webhook.py:105), [연동가이드.md:104](~/dev/photo-guard-be/docs/연동가이드.md:104).

- **발생 순서:** 가이드 예제를 그대로 배포→현재 송신기의 multipart 수신→filename 없는 `payload`가 문자열로 파싱됨→`UploadFile` 검증 실패→422→송신기는 세션을 failed로 확정합니다.
- **재현 결과:** `Expected UploadFile, received: <class 'str'>`.
- **수정:** 두 구현의 파트 형식을 맞추십시오. 예를 들어 payload에도 고정 filename을 부여해 `UploadFile`로 받거나, 수신기가 원본 필드 바이트를 보존해 검증해야 합니다.
- 예제에는 `partner_id`의 기대값, 헤더 delivery ID와 서명된 delivery/session ID의 일치 검사도 추가해야 합니다. `(partner_id, delivery_id)` UNIQUE와 사진 저장을 실제 DB 트랜잭션으로 묶어야 예제의 메모리 dict를 운영 코드로 오용하지 않습니다.

**F8. 설정 검증 오류가 비밀 입력값을 출력 — 중**

근거: [config.py:13](~/dev/photo-guard-be/app/core/config.py:13), [config.py:37](~/dev/photo-guard-be/app/core/config.py:37), [app_factory.py:164](~/dev/photo-guard-be/app/core/app_factory.py:164).

- **발생 순서:** `SECRETS_KEY`를 잘못 입력→앱 import 중 Settings 검증 실패→기동 traceback에 `input_value='…'` 출력→컨테이너 로그 수집.
- 합성 비밀값으로 원문 반사를 재현했습니다. `SecretStr`만으로 validator 실패의 입력값까지 숨겨지지 않습니다. 요청용 예외 미들웨어가 생성되기 전이라 기존 로그 방어도 적용되지 않습니다.
- **수정:** `hide_input_in_errors=True`를 설정하고 기동·CLI 설정 오류는 입력값 없는 고정 오류로 종료하십시오. 누락 필드 오류에서도 환경 입력 사전이 노출되지 않는지 검증해야 합니다.

**F9. `deploy.sh`의 `.env` 보강이 비밀 보호·복구를 보장하지 않음 — 중**

근거: [deploy.sh:13](~/dev/photo-guard-be/scripts/deploy.sh:13), [deploy.sh:23](~/dev/photo-guard-be/scripts/deploy.sh:23), [deploy.sh:28](~/dev/photo-guard-be/scripts/deploy.sh:28).

- **발생 순서 1:** 최초 배포에서 기본 umask가 022→비밀이 포함된 `.env.tmp`를 0644로 생성→mv→나중에 chmod. 이 구간에는 같은 호스트의 다른 계정이 읽을 수 있습니다. 고정 임시파일 이름도 안전하지 않습니다.
- **발생 순서 2:** 기존 DB가 있는데 `.env`에서 `SECRETS_KEY` 행만 유실→새 키 자동 생성→기존 서명 비밀 복호화 불가. `KEY=`처럼 빈 값은 반대로 “있음”으로 간주해 보강하지 않습니다.
- 앱을 먼저 올리고 역할·마이그레이션을 뒤에 적용하므로 신규 DB에서는 준비되지 않은 API가 노출되는 구간도 있습니다.
- **수정:** 시작부터 `umask 077`, 안전한 임시파일·원자 교체·값 검증을 적용하십시오. 최초 전환과 기존 비밀 복구를 구분하고, 기존 암호문이 있으면 누락된 암호화 키를 자동 재생성하지 마십시오. DB 준비 후 API를 전환해야 합니다.

**F10. 일반 마이그레이션이 구 데이터와 역할 소유 객체를 파괴 — 상, 기존 DB에서 조건부**

근거: [security.sql:18](~/dev/photo-guard-be/migrations/security.sql:18), [security.sql:25](~/dev/photo-guard-be/migrations/security.sql:25), [cli.py:85](~/dev/photo-guard-be/app/cli.py:85).

- **발생 순서:** 기존 참조 앱 DB에 일반 `migrate` 실행→여섯 스키마를 CASCADE 삭제→구 사진·동의·감사 데이터 삭제. `DROP OWNED`는 명시한 여섯 스키마 밖의 해당 역할 소유 객체와 권한에도 영향을 줄 수 있습니다.
- 구 구조 제거라는 합의 자체를 문제 삼는 것은 아닙니다. **매 배포에서 실행하는 권한 SQL과 일회성 파괴적 전환을 묶은 것**이 운영상 위험입니다. Git 태그는 DB 백업이 아닙니다.
- **수정:** 구 스키마 제거를 별도의 일회성 전환으로 분리하고, 대상 DB·마이그레이션 버전·백업/폐기 조건을 검증하십시오. 일반 security.sql은 권한 수렴만 수행하게 하는 편이 안전합니다.

**F11. `_assert_guarded`는 구조적 기본 거부를 완전히 보장하지 않음 — 중, 잠재 결함**

근거: [app_factory.py:137](~/dev/photo-guard-be/app/core/app_factory.py:137), [app_factory.py:149](~/dev/photo-guard-be/app/core/app_factory.py:149), [app_factory.py:181](~/dev/photo-guard-be/app/core/app_factory.py:181).

다음 세 경우를 메모리에서 만들었고, 모두 검사를 통과한 뒤 인증 없이 200을 반환했습니다.

- `dependant` 없는 Starlette `Route`. `Mount` 내부도 검사하지 않습니다.
- 실제 인증 없이 `@auth_dependency` 표시만 붙인 의존성.
- `/health`가 아닌 업무 endpoint에 붙인 `@public`.

검사 이후 추가된 라우트도 자동 검사되지 않습니다. **현재 업무 라우트 5개에서 원격 인증 우회를 발견했다는 뜻은 아닙니다.**

**수정:** 공개 예외를 정확한 경로·메서드·endpoint로 제한하고, 허용된 인증 callable의 identity를 확인하십시오. 최종 라우트 트리를 검사하고, 지원하지 않는 Route/Mount는 거부하거나 내부까지 검증해야 합니다.

**F12. 멱등 캐시에 원문 세션 토큰이 남음 — 중, Redis 읽기 유출 전제**

근거: [api.py:176](~/dev/photo-guard-be/app/services/api.py:176), [api.py:193](~/dev/photo-guard-be/app/services/api.py:193), [sessions.py:67](~/dev/photo-guard-be/app/core/sessions.py:67).

- **공격 순서:** Redis 읽기 접근 획득→`idem:*`에서 `session_token` 또는 fragment URL 취득→미종료 세션을 교사 권한으로 조회·완료·취소.
- 종료 정리는 `sess:*`만 삭제합니다. 멱등 응답은 TTL까지 남습니다. 종료된 토큰으로 세션을 재개하는 우회는 확인되지 않았습니다.
- **수정:** 같은 토큰을 재반환해야 한다면 캐시 응답을 암호화하고 수명·종료 후 재생 정책을 명시하십시오. “원문은 응답에만 존재”라는 설명은 현재 구현과 맞지 않습니다.

**F13. 데모 호스트는 LAN에서 사진 조회·세션 생성이 가능 — 중, 데모 실행 시**

근거: [demo_host.py:114](~/dev/photo-guard-be/scripts/demo_host.py:114), [demo_host.py:125](~/dev/photo-guard-be/scripts/demo_host.py:125), [demo_host.py:158](~/dev/photo-guard-be/scripts/demo_host.py:158).

- **공격 순서:** 데모 PC의 9000번 포트 접근→인증 없이 `/photos/0` 조회 또는 `/start` 반복 호출. 실사진을 시연에 넣으면 다른 LAN 사용자가 조회할 수 있습니다.
- 같은 delivery ID의 다른 내용도 409 대신 기존 성공 ACK를 반환합니다. 서로 다른 서명된 내용 두 건으로 `200, 200`을 재현했습니다.
- **수정:** UI·사진 조회는 loopback 또는 인증으로 보호하고, 컨테이너용 콜백 노출을 분리하십시오. delivery별 내용 해시를 비교해야 합니다. 배포 이미지에 포함되지 않는다는 점은 운영 API의 위험도와 구분했습니다.

추가로 [webhook.py:181](~/dev/photo-guard-be/app/core/webhook.py:181)은 3xx도 failed로 확정합니다. **리다이렉트 미추종은 맞지만**, v2의 “4xx만 명시적 거절”과 다릅니다. 저장 후 302를 반환한 수신처까지 미저장으로 단정하지 않도록 상태 계약을 맞추십시오.

**3. “사진·이름을 저장하지 않는다”의 성립 범위**

**“정상 처리에서 사진을 우리 영속 저장소에 쓰지 않는다”는 구현 근거가 있습니다. “사진·이름이 어디에도 남지 않는다”는 표현은 성립하지 않습니다.**

| 위치 | 확인 결과 |
|---|---|
| 사진 임시파일 | 11MiB 본문 상한과 같은 크기의 메모리 스풀, nginx 버퍼링 해제가 유지됐습니다. 정상 파이프라인에서 디스크 사진 저장 경로는 발견하지 못했습니다. [upload.py:24](~/dev/photo-guard-be/app/core/upload.py:24), [nginx.conf:18](~/dev/photo-guard-be/deploy/nginx.conf:18). |
| 메모리 | 업로드 bytes·정규화 JPEG·multipart 복사본이 존재합니다. F1 때문에 보관 시간이 의도보다 길어질 수 있습니다. 참조 해제는 즉시 메모리 덮어쓰기 보장이 아닙니다. |
| Redis 이름 | 이름·반 이름·아동 ID를 평문 JSON으로 실제 저장합니다. TTL 기반 임시 저장입니다. 삭제 실패·프로세스 kill 후에는 즉시 삭제되지 않고 TTL까지 남습니다. [sessions.py:58](~/dev/photo-guard-be/app/core/sessions.py:58). |
| Redis 영속화 | compose의 `--save "" --appendonly no`는 올바릅니다. 실제 운영 설정이나 호스트 메모리 덤프·swap까지 검증한 것은 아닙니다. [compose.yaml:30](~/dev/photo-guard-be/compose.yaml:30). |
| 멱등 캐시 | 원문 토큰과 launch URL이 TTL까지 남습니다. 사진·이름 캐시는 아니지만 자격증명 저장입니다. |
| PostgreSQL | 전용 아동 이름·사진 열은 없습니다. 다만 `state="하늘"`처럼 자유 입력에 이름을 넣으면 `state_param`에 그대로 영속 저장됩니다. `idempotency_key`도 외부 입력입니다. [api.py:81](~/dev/photo-guard-be/app/services/api.py:81), [models.py:58](~/dev/photo-guard-be/app/models.py:58). 자유 필드는 무작위 참조값만 받는 계약이 필요합니다. |
| 로그·오류 | 정상 앱 요청 로그는 경로 템플릿, 오류는 고정 문구·타입만 사용합니다. 헤더 토큰을 자동 기록하는 경로는 발견하지 못했습니다. 기동 설정 오류는 F8의 예외입니다. nginx는 기존 합의대로 실제 `$uri`를 기록하므로 “임의 요청 경로까지 비밀이 절대 기록되지 않는다”는 시험 근거는 없습니다. |
| CLI·스크립트 | CLI는 의도적으로 원문 키를 stdout에 출력합니다. smoke/demo도 `create_partner()`를 호출하므로 키가 stdout에 나옵니다. [cli.py:79](~/dev/photo-guard-be/app/cli.py:79). demo의 “메모리에만” 주석은 부정확합니다. |
| 데모 앨범 | 받은 사진을 `Host.photos`에 종료까지 보관합니다. 게이트웨이 영속 저장과는 별개지만 제출물 설명에서 구분해야 합니다. |

권장 문구는 다음 정도입니다.

> 사진은 처리·전달 중 메모리에서만 취급하며 게이트웨이의 영속 저장소에 보관하지 않습니다. 아동 이름은 세션용 Redis에 최대 세션 수명 동안 임시 보관합니다. 장애 시 삭제는 TTL까지 지연될 수 있습니다.

**4. 행안부 49개 정적분석: 진탐·오탐과 대응**

`app`, `photoguard`, `scripts`에 **Bandit을 실행했고 보고 항목은 0건**이었습니다. 아래 상태·설정·연동 결함은 이 결과와 별개입니다. 분류는 [OWASP API Security Top 10 2023 공식 목록](https://api-security.owasp.org/editions/2023/en/0x11-t10/)의 API2·4·5·8·10과 주로 연결됩니다.

| 예상 패턴 | 판정 | 대응 |
|---|---|---|
| 인증 없는 중요 기능 | 현재 API 라우트 누락은 없음. guard의 사각지대·데모 사진 조회는 실제 문제 | F11·F13 수정. 인증 없는 추가 라우트를 넣는 음성 시험 필요 |
| 경쟁조건 TOCTOU | **진탐** | 정지 재검증, 활성 상한, 만료, 멱등 응답 준비를 원자성 기준으로 수정 |
| 오류 메시지 중요정보 노출 | **진탐** | Settings 기동 오류의 입력값 비노출 처리 |
| 중요정보 평문 저장·출력 | 멱등 토큰·CLI stdout은 **실제 민감정보 경로** | 캐시 암호화, 출력 수집 제외 및 수명 명시 |
| 서버사이드 요청위조·DNS lookup 보안결정 | live 콜백은 **단순 패턴 탐지라면 오탐** | 검사한 IP로 실제 접속하고 SNI는 원래 호스트를 쓰는 증거·시험으로 소명. test의 사설망 허용은 운영 등록 권한으로 통제 |
| 인증서 검증 누락 | **오탐** | `create_default_context()`의 검증·hostname check 유지. 신뢰된 CA지만 hostname이 틀린 경우도 시험 |
| 솔트 없는 SHA-256 | 이미지 무결성 해시·멱등키 캐시 주소는 **비밀번호 해시 취약점이 아님** | 용도 구분. 토큰·API 키는 이미 HMAC. 도구 회피 목적으로 이미지 해시에 임의 salt를 넣지 말 것 |
| nonce 난수·암호 강도 | 확인한 구현은 적절 | AES-256-GCM, 매번 새 12바이트 `os.urandom`, 기본키 없음. nonce 재사용 근거 없음 |
| 동적 SQL | `format('%I', r)`와 고정 역할 목록은 **SQL 삽입 오탐** | 삭제 범위 문제 F10과 분리. 시험용 `force()`는 외부 입력이 없는 테스트 helper임을 소명 |
| 광역 예외 처리 | 기존 최외곽 처리기는 **합의된 소명 대상** | 삭제하지 말 것. 미처리 traceback 비노출 시험 유지 |
| 무한 반복·자원 미해제 | 이미지 파서의 증가 인덱스 반복은 오탐 가능. 콜백 장기 읽기는 실제 문제 | F1 수정. `while True`를 모양만 바꾸는 것으로 해결되지 않음 |
| `assert`·테스트 키·자체 서명 인증서 | 시험 범위라면 대부분 오탐 | 배포 이미지 제외 근거와 진단 범위 확인. pytest assert를 운영 보안검증으로 사용하지 않음 |

`svc_api`의 partners SELECT, sessions SELECT/INSERT/UPDATE 및 `svc_cli`의 partners DML, sessions SELECT/DELETE는 실제 사용과 맞습니다. **CLI purge의 SELECT 누락 문제는 없습니다.** 다만 security.sql은 기존 역할에 남은 추가 권한을 철회하지 않고 GRANT만 합니다. 신규 클러스터의 최소 권한과 기존 클러스터의 권한 수렴은 별도로 검증해야 합니다.

**5. 시험이 거짓 안심을 주는 곳**

| 시험 | 놓치는 문제 |
|---|---|
| [test_auth.py:27](~/dev/photo-guard-be/tests/test_auth.py:27) | `dependant`가 있는 라우트만 수집합니다. guard와 같은 사각지대를 공유해 Route/Mount 누락을 못 잡습니다. |
| [test_delivery.py:129](~/dev/photo-guard-be/tests/test_delivery.py:129) | DB 실패 후 **processing이 남는 것을 정답으로 assert**합니다. 설계의 상태 조회 복구 계약을 검증하지 않습니다. |
| [test_delivery.py:97](~/dev/photo-guard-be/tests/test_delivery.py:97) | 서버의 `sleep`/연결 종료 시험입니다. slow-drip, 지연 DNS, 헤더·trailer, 여러 단계 누적 시간이 없습니다. |
| [test_delivery.py:145](~/dev/photo-guard-be/tests/test_delivery.py:145) | complete 전에 정지합니다. 업로드·정규화·재시도 사이의 정지를 검사하지 않습니다. |
| [test_sessions.py:74](~/dev/photo-guard-be/tests/test_sessions.py:74) | 멱등키는 순차 호출만 합니다. DB 커밋과 Redis 캐시 사이 경합·장애가 없습니다. |
| [test_sessions.py:89](~/dev/photo-guard-be/tests/test_sessions.py:89) | 활성 상한도 순차 시험입니다. COUNT 이후 동시 INSERT를 잡지 못합니다. |
| [test_sessions.py:99](~/dev/photo-guard-be/tests/test_sessions.py:99) | 요청 전에 이미 만료시킵니다. 인증 이후 만료·행 잠금 대기 중 만료를 검증하지 않습니다. |
| [test_sessions.py:150](~/dev/photo-guard-be/tests/test_sessions.py:150) | 옛 attempt의 UPDATE 거부는 유효한 시험입니다. kill·복구·후속 Redis 정리까지 보장하지는 않습니다. |
| [test_delivery.py:239](~/dev/photo-guard-be/tests/test_delivery.py:239) | 멱등키 없이 생성하므로 토큰 캐시 잔존을 놓칩니다. 임시 디렉터리의 **종료 후 공백**은 실행 중 임시파일 미생성을 증명하지 못합니다. kill 시험도 없습니다. |
| [test_delivery.py:230](~/dev/photo-guard-be/tests/test_delivery.py:230) | IP·host 속성만 검사합니다. 실제 연결 대상과 TLS SNI가 사용되는 경로를 호출하지 않습니다. |
| [conftest.py:232](~/dev/photo-guard-be/tests/conftest.py:232) | 자체 multipart 파서로 검증하므로 실제 FastAPI 가이드의 422를 놓칩니다. |
| 전체 하네스 | Redis 키 삭제는 Redis 장애 시험이 아닙니다. 인증·카운터·잠금·스냅샷 단계별 연결 실패 및 fail-closed 검증이 없습니다. |

현재 Redis 예외 wrapper는 필요한 작업을 503으로 막고, 슬롯 실패도 원래 작업으로 진행시키지 않습니다. 종료 후 삭제 실패를 TTL로 처리하는 것은 이미 보낸 결과를 되돌리지 않는 방향으로 타당합니다. 다만 이를 “모든 경로가 Redis 장애 시 거부된다”로 설명하면 cancel 같은 정리 경로와 맞지 않습니다.

**6. 제출 전 반드시 수정 Top 10**

| 우선순위 | 수정 |
|---|---|
| 1 | **F1:** DNS·TLS·쓰기·읽기 전체 절대 기한 및 실제 작업 종료, 응답 헤더·trailer 상한 |
| 2 | **F2:** 콜백 시작·재시도 직전 제휴사 상태와 서명 비밀 재검증 |
| 3 | **F3:** kill·DB 장애·복호화 실패 후 processing 복구와 상태 조회 수렴 |
| 4 | **F7:** 실제 송신 바이트를 받는 연동 예제 수정 및 왕복 시험 |
| 5 | **F5:** 멱등 생성 준비 상태·장애 복구·활성 세션 상한 원자화 |
| 6 | **F4:** 전송 전 만료 조건과 `clock_timestamp()` 적용 |
| 7 | **F6:** 세션 인증 전 IP 제한·인증 후 완료 시도 제한 |
| 8 | **F8·F12:** 설정 오류 비밀 비노출·멱등 응답 캐시 보호 및 수명 명시 |
| 9 | **F9·F10:** 안전한 `.env` 보강과 DB 준비 순서, 파괴적 구 스키마 제거 분리 |
| 10 | **F11:** guard의 정확한 공개 예외·인증 callable·전체 라우트 검사 |

검증은 정적 검토, 메모리 재현, 이미지 순수 시험 **12개 통과**, Bandit **0건**까지 수행했습니다. DB·Redis를 변경하는 통합시험, 실제 TLS/프록시 네트워크 시험, Semgrep·pip-audit·FE 검증은 실행하지 않았습니다.