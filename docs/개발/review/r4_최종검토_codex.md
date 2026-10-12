**판정: 제출 전 수정이 필요합니다.** 배포의 I1~I5 핵심 검사는 구현됐지만, 시험 DB 보호 우회, 일부 권한 재검증 누락, 만료 판정, 자원 제한과 파일 정리에 결함이 남아 있습니다.

`33c7218b9677b289b2eeed77631c7786a40162d0`과 지정 범위 전체를 검토했습니다. 파일은 변경하지 않았습니다. 순수 함수 시험 17개를 메모리에서 실행했고, 아래 일부 결함도 DB 접속 없이 재현했습니다. OWASP 분류는 R3와 동일한 [Top 10:2025](https://top10.owasp.org/2025/)를 적용했습니다.

**F1. 시험 DB 보호 검사를 우회해 개발 PostgreSQL·Redis를 초기화할 수 있음 — 상, R3-F4 수정 불완전**

위치: [tests/conftest.py:29](~/dev/photo-guard-be/tests/conftest.py:29), [tests/conftest.py:35](~/dev/photo-guard-be/tests/conftest.py:35), [tests/conftest.py:82](~/dev/photo-guard-be/tests/conftest.py:82)

두 경로를 재현했습니다.

| 설정값 | 안전 검사 | 드라이버가 해석한 실제 대상 |
|---|---|---|
| `REDIS_TEST_DB=00` | 통과 | Redis DB **0** |
| `PG_TEST_DB=photoguard_t1?dbname=photoguard` | 통과 | PostgreSQL **photoguard** |

Redis는 문자열 `"0"`만 거부하고, PostgreSQL은 접두사 검사 후 값을 접속 URL에 직접 결합합니다. 따라서 잘못된 환경 설정으로 pytest를 실행하면 autouse fixture의 `TRUNCATE ... CASCADE`와 `flushdb()`가 개발 데이터를 삭제할 수 있습니다. 원격 HTTP 공격이 아닌 **시험 실행에 의한 데이터 손실 경로**입니다.

수정: Redis 번호를 정수로 변환한 뒤 허용 범위를 검사하고 정규화한 값만 사용하십시오. PostgreSQL 이름은 `fullmatch(r"photoguard_t[0-9]+")`처럼 제한하고 `URL.create(database=...)`로 구성해야 합니다. 파괴 작업 직전에 실제 `current_database()`도 검증하고, 가능하면 시험용 인스턴스·자격증명을 분리하십시오.

**F2. 인증·레이트리밋 전에 최대 11MiB JSON을 파싱함 — 중**

위치: [app/core/app_factory.py:31](~/dev/photo-guard-be/app/core/app_factory.py:31), [app/core/app_factory.py:125](~/dev/photo-guard-be/app/core/app_factory.py:125), [app/services/identity.py:170](~/dev/photo-guard-be/app/services/identity.py:170)

모든 경로에 업로드용 11MiB 제한을 사용합니다. 설치된 FastAPI의 실행 순서는 `request.body()`·`request.json()` → 의존성 실행입니다. 따라서 `_enforce`의 인증·Origin 검사와 엔드포인트의 `rate_limit()`보다 JSON 파싱이 먼저 실행됩니다.

공격자는 비인증 상태에서 수백만 개의 작은 객체가 들어 있는 JSON을 반복 전송해 메모리와 이벤트 루프 CPU를 소비할 수 있습니다. Origin 없는 잘못된 JSON이 Origin 검사에 도달하기 전에 422가 되는 순서는 재현했습니다. 실제 부하에 따른 장애 임계치는 **추정·미측정**입니다.

수정: JSON 경로는 실제 수신 바이트 기준으로 작은 상한, 예를 들어 16KiB를 적용하고, 업로드 경로만 11MiB를 허용하십시오. 파싱 전 요청 제한도 필요합니다. Pydantic의 개별 문자열 길이 제한은 이 파싱 비용을 막지 못합니다.

**F3. 잠금 이후 재검증이 작업별 권한을 모두 확인하지 않음 — 중**

다음 세 경로는 서로 다른 누락입니다.

| 위치 | 가능한 공격·경합 순서 | 수정 |
|---|---|---|
| [verdict.py:43](~/dev/photo-guard-be/app/services/verdict.py:43), [verdict.py:50](~/dev/photo-guard-be/app/services/verdict.py:50) | 지정 교사로 `Principal` 생성 → CLI가 출처조회 권한 회수·커밋 → 기존 `Principal`로 수령자 이름·아동 별칭 조회 성공. 조회 트랜잭션에는 학급 잠금과 현재 `can_lookup_provenance` 검사가 없음 | 학급 잠금 → `recheck_teacher()` → 현재 지정 권한 확인 → 조회·감사 기록을 같은 트랜잭션에서 수행 |
| [consent.py:128](~/dev/photo-guard-be/app/services/consent.py:128) | 요청 인증 후 계정 비활성화 또는 `auth_version` 변경 → 동의 요청이 잠금 획득 → 관계·학급만 검사하고 동의 변경 | 사용자 행 `FOR SHARE`와 status·auth_version 대조를 추가하고, 기존의 정확한 아동·관계 검사 유지 |
| [photo.py:410](~/dev/photo-guard-be/app/services/photo.py:410), [photo.py:413](~/dev/photo-guard-be/app/services/photo.py:413) | 같은 반 A·B 아동의 보호자가 요청 시작 → A 관계 해제 → B 관계 때문에 `recheck_recipient()` 통과 → A에 대한 `not_my_child` 신고 저장 | 잠금 아래에서 **요청한 child_id의 본인 verified 관계**를 다시 확인 |

`expire_all()`은 Python `Principal`을 갱신하지 않습니다. 또한 `recheck_recipient()`의 “같은 학급 구성원” 판정은 “이 아동의 보호자”나 “출처조회 지정 교사” 판정을 대체하지 못합니다.

기존 identity 쓰기 경로의 `recheck_teacher()` 적용은 확인됐습니다. 위 지적은 새 서비스에서 동일 문제가 남은 경로에 한정합니다.

**F4. 잠금을 기다리는 동안 만료된 사진을 최종 승인할 수 있음 — 중**

위치: [distribution.py:186](~/dev/photo-guard-be/app/services/distribution.py:186), [distribution.py:195](~/dev/photo-guard-be/app/services/distribution.py:195), [distribution.py:203](~/dev/photo-guard-be/app/services/distribution.py:203)

PostgreSQL의 `now()`는 실제 호출 시간이 아니라 **트랜잭션 시작 시간**입니다. READ COMMITTED에서 행을 다시 조회해도 이 시간값은 바뀌지 않습니다. [PostgreSQL 공식 설명](https://www.postgresql.org/docs/17/functions-datetime.html#FUNCTIONS-DATETIME-CURRENT)

예를 들어 만료 직전에 승인 트랜잭션을 시작하고 학급 잠금을 2초 기다리면, 만료 후 잠금을 얻어도 `share_ends_at > now()`가 참일 수 있습니다. `approved_at`도 대기 전 시각으로 기록됩니다. 이는 §11의 만료 즉시 차단 요구를 충족하지 못합니다.

수정: 잠금 획득 후 실제 시각으로 만료를 검사하고, 승인 UPDATE에도 `clock_timestamp()` 기준 만료 조건과 승인 시각을 적용하십시오. 시험은 만료 값을 강제로 바꾸는 대신 **잠금 대기 중 시간이 만료 경계를 넘게** 해야 합니다.

**F5. `svc_cli`에 합의와 다른 `BYPASSRLS`가 부여됨 — 중, R3-F2 부분 반영**

위치: [deploy/db-init.sh:17](~/dev/photo-guard-be/deploy/db-init.sh:17), [migrations/security.sql:81](~/dev/photo-guard-be/migrations/security.sql:81), [app/cli.py:125](~/dev/photo-guard-be/app/cli.py:125)

관리자와 CLI 연결은 분리됐지만, CLI 역할은 `BYPASSRLS`입니다. 설계 §8과 R3 수정안은 `NOBYPASSRLS` 및 학급 컨텍스트 설정을 요구했습니다.

CLI 자격증명 유출이나 잘못된 운영 SQL 실행 시, 컨텍스트가 없어도 GRANT된 모든 학급의 사진·토큰을 조회·삭제할 수 있습니다. 감사 로그 변경과 비밀번호 해시 조회는 현재 GRANT로 차단돼 있습니다.

수정: `NOBYPASSRLS`로 전환하면서 정리 작업이 명시적인 학급 범위를 설정하도록 바꾸십시오. 필요한 `sec` 권한과 CLI용 알림 정리 정책도 함께 조정해야 합니다. 역할 속성만 바꾸면 현재 정리 명령이 실패하거나 0행 처리할 수 있습니다.

**F6. 느린 업로드·다운로드의 자원 점유가 제한되지 않음 — 중**

위치: [photo.py:113](~/dev/photo-guard-be/app/services/photo.py:113), [photo.py:241](~/dev/photo-guard-be/app/services/photo.py:241), [distribution.py:145](~/dev/photo-guard-be/app/services/distribution.py:145), [distribution.py:209](~/dev/photo-guard-be/app/services/distribution.py:209), [deploy/nginx.conf:15](~/dev/photo-guard-be/deploy/nginx.conf:15)

- **업로드:** 교사 한 명이 본문을 천천히 보내는 요청 4개로 프로세스 전체 업로드 슬롯을 점유할 수 있습니다. 이미지 처리의 10초 제한은 본문 수신이 끝난 뒤 적용됩니다. nginx의 `client_body_timeout`은 전체 수신 시간이 아닌 읽기 사이의 무응답 시간입니다. [nginx 공식 설명](https://nginx.org/en/docs/http/ngx_http_core_module.html#client_body_timeout)
- **다운로드:** 렌더 슬롯은 JPEG 생성 직후 반환됩니다. 전송 중인 응답·소켓 버퍼는 슬롯 수에 포함되지 않아, 느린 수신자에게 큰 배포본을 반복 전송하면 메모리가 누적될 수 있습니다. 현재 설정에는 배포 연결의 전역 동시 상한이 없습니다. 실제 메모리 증가량은 **추정·미측정**입니다.

수정: 업로드 전체 수신 deadline과 사용자별 동시 상한을 두십시오. 배포는 전송 연결 수·대기 버퍼까지 포함한 상한, 제한된 크기의 chunk 전송과 전체 전송 deadline이 필요합니다. R2에서 합의한 렌더 스레드풀 방식은 유지할 수 있습니다.

**F7. 강제 종료 시 생긴 암호문 `.tmp` 파일을 sweep이 영구적으로 놓침 — 중**

위치: [storage.py:47](~/dev/photo-guard-be/app/core/storage.py:47), [storage.py:74](~/dev/photo-guard-be/app/core/storage.py:74), [lifecycle.py:54](~/dev/photo-guard-be/app/core/lifecycle.py:54), [cli.py:141](~/dev/photo-guard-be/app/cli.py:141)

객체 저장 도중 SIGKILL·컨테이너 강제 종료가 발생하면 `finally`가 실행되지 않아 `<uuid>.tmp`가 남습니다. 이후 sweep은 `store.delete(uuid)`로 최종 파일만 삭제하고, 최종 파일이 없으면 객체 행도 지웁니다. 그러면 `.tmp`는 DB 연결 정보까지 잃습니다.

잔존물은 **암호문**입니다. 다만 삭제 계약 위반이며, 반복 장애 시 디스크 고갈로 이어질 수 있습니다.

수정: `deleting` 선점이 확정된 객체의 최종 파일과 `.tmp`를 함께 삭제하고 둘 다 없을 때 행을 제거하십시오. 이미 행을 잃은 임시파일도 정리할 수 있어야 합니다. 진행 중인 정상 쓰기와의 경합을 막는 조건도 유지해야 합니다.

**F8. 작은 이미지·세로로 긴 이미지에서 배포번호가 잘림 — 중**

위치: [photoguard/marking.py:73](~/dev/photo-guard-be/photoguard/marking.py:73)

번호 상자의 크기가 이미지보다 큰지 검사하지 않습니다. 좌표만 0으로 보정하므로 오른쪽 문자가 이미지 밖으로 잘립니다.

메모리 내 재현 결과:

| 이미지 크기 | 마지막 숫자만 다른 두 토큰의 배포 이미지 |
|---|---|
| `20×100`, `100×100`, `80×800` | **바이트까지 동일** |
| `320×240` | 서로 다름 |

이 사진들은 업로드 검증을 통과합니다. 결과적으로 정상 배포된 사진에서도 전체 번호를 읽을 수 없어 출처조회가 불가능합니다.

수정: 정규화 또는 배포 시 번호 전체가 들어가는 최소 캔버스·번호 영역을 보장하십시오. 썸네일에도 같은 조건이 필요합니다. 단순히 글꼴을 무한히 줄이면 판독 가능성이 사라집니다.

**F9. multipart 오류에서 임의 필드명이 다시 응답에 노출됨 — 하, R3 입력 에코 수정 불완전**

위치: [photo.py:121](~/dev/photo-guard-be/app/services/photo.py:121), [app_factory.py:165](~/dev/photo-guard-be/app/core/app_factory.py:165)

동일한 임의 필드명을 두 번 보내면 직접 생성하는 `RequestValidationError`에 `extra_forbidden` 타입이 없습니다. 따라서 공통 처리기의 정제를 통과합니다.

재현 응답:

```json
{"fields":["body.SECRET_FIELD_NAME"]}
```

영향은 오류 응답에 사용자 제공 키 이름이 반사되는 범위입니다. 현재 JSON 응답만으로 XSS가 성립한다고 판단하지는 않습니다.

수정: multipart 검사에서 고정된 위치를 사용하고, 공통 오류 처리기도 허용된 필드명·인덱스만 반환하도록 제한하십시오.

**F10. 보호자의 아동별 사진 목록에 만료된 사진이 계속 표시됨 — 하**

위치: [photo.py:355](~/dev/photo-guard-be/app/services/photo.py:355), [photo.py:370](~/dev/photo-guard-be/app/services/photo.py:370)

`/children/{child_id}/photos`에는 `share_ends_at` 조건이 없습니다. 보호자는 공유기간이 지난 뒤에도 정리 작업 전까지 사진 ID·상태·생성일과 해당 아동의 노출 연결을 조회할 수 있습니다. §11의 목록 즉시 만료 조건이 이 경로에서 빠졌습니다.

수정: 공유기간과 학급 활성 조건을 목록 쿼리에 포함하십시오. 배포 이미지와 앨범 목록의 만료 차단은 별도로 구현돼 있습니다.

**별도 조건부 위험: spawn을 디코더 취약점에 대한 보안 격리로 볼 수 없음 — 상, 실제 악용은 추정**

위치: [jobs.py:34](~/dev/photo-guard-be/app/core/jobs.py:34), [jobs.py:57](~/dev/photo-guard-be/app/core/jobs.py:57), [compose.yaml:54](~/dev/photo-guard-be/compose.yaml:54)

현재 자식은 메모리·시간 제한을 받지만 부모와 같은 사용자·컨테이너에서 실행됩니다. 별도 파일시스템·네트워크·자격증명 격리가 없습니다. spawn 실행에서도 환경변수는 전달됩니다. [CPython 구현](https://raw.githubusercontent.com/python/cpython/3.12/Lib/multiprocessing/util.py)

따라서 **디코더 코드 실행 취약점이 존재한다는 조건에서**, 자식은 저장 키·DB·Redis 자격증명과 객체 볼륨에 접근할 수 있습니다. 결과를 `recv_bytes()`로 받는 것은 pickle 객체 주입 방지에 해당하며, 이 권한을 제거하지는 않습니다. 자식이 반환한 JPEG를 배포 서비스에서 다시 디코딩하는 신뢰 경계도 남습니다.

실제 Pillow RCE 존재는 확인하지 않았습니다. 디코더 침해까지 방어 범위에 넣으려면 비밀·객체 볼륨·네트워크가 없는 별도 작업 환경과 엄격한 출력 검증이 필요합니다.

**설계 불변조건과 R3 재검증 결과는 다음과 같습니다.**

| 기준 | 판정 |
|---|---|
| I1 | 배포 최종 승인에서 학급 잠금 후 사진·동의·수령자·학급 상태를 재조회함. F3의 다른 작업별 인가 누락은 별도 |
| I2 | 동의 버전 불일치로 옛 버전을 거부함. 재동의만으로 되살아나는 경로는 발견하지 못함 |
| I3 | 승인 트랜잭션 종료 후에만 `Response` 생성. 커밋 실패 시 전송으로 진행하는 경로는 발견하지 못함 |
| I4 | 렌더에 사용한 version_id와 현재 버전을 최종 승인에서 대조함 |
| I5 | 재게시의 revision 비교와 신고의 revision 증가, deleting 거부가 구현됨 |
| R3-F1 | identity의 아동·초대 생성, 초대 폐기, 관계 결정과 photo의 게시·재게시·삭제에 `recheck_teacher()` 적용 확인. F3 보완 필요 |
| R3-F2·F4 | F5·F1 때문에 완료 판정 불가 |
| R3-F3 로그 | 6개 Uvicorn의 `--no-access-log`, 앱 handler, 예외 타입 중심 기록 확인. 합의된 nginx 설정을 재지적하지 않음 |
| R3-F6 복합 FK | 사진–현재 버전, 토큰–사진–버전, 동의–관계–아동, 신고–아동 제약 확인. 알림의 photo_id·child_id는 여전히 FK가 없어 전체 완료로 보기 어려움. 현재 HTTP 교차학급 삽입 경로는 발견하지 못함 |
| R3-F5·F7·F8·F9 | 초대 확인 후 계정 INSERT, 동기 인증 의존성, 토큰 삭제 조건 열 권한, 이미지의 migrations 포함 확인 |

직접적인 교차학급 사진 조회, 보호자의 타 아동 동의 변경, 미승인 토큰 출처조회, 원본 이미지 직접 반환 경로는 발견하지 못했습니다.

JPEG 뒤에 붙인 스크립트를 넣어 정규화한 결과 원문은 제거됐습니다. 따라서 **폴리글랏 입력을 받아들인다는 사실 자체는 취약점으로 계산하지 않았습니다.** 새 픽셀 생성과 재인코딩이 핵심 방어입니다. 출력 모델 전환 유보, 로컬 HTTP, 배포 렌더 스레드풀, 오프라인 demo-reset도 기존 합의를 유지했습니다.

**행안부 49개·Sparrow류 예상 지적 위치**

검출 가능성은 도구·규칙에 따른 예상입니다. 특히 업무 인가와 경합은 범용 SAST가 놓칠 수 있습니다.

| 49개 항목·예상 경고 | 위치 | 판정 |
|---|---|---|
| 부적절한 인가·TOCTOU | `verdict.py:43`, `consent.py:128`, `photo.py:410` | **진탐 F3**. 자동 검출 가능성은 낮음 |
| 보안기능 결정에 사용되는 부적절한 입력값·자원 삽입 | `conftest.py:31–42` | **진탐 F1**. URL 결합과 검사 불일치 |
| 중요한 자원에 대한 잘못된 권한 | `db-init.sh:17` | **진탐 F5**, 합의된 권한 경계 위반 |
| 부적절한 자원해제·오류상황 대응 부재 | `storage.py:47–57`, `lifecycle.py:54–75` | **진탐 F7**. 단순 `finally` 검사 도구는 놓칠 수 있음 |
| 오류 응답의 정보노출 | `photo.py:122`, `app_factory.py:165` | **제한적 진탐 F9**. XSS라는 분류는 부정확 |
| SQL 삽입 | `db.py:25`, `security.sql:110–115`, `conftest.py:86`, `test_photo.py:268` | **오탐 가능성 높음**. 바인딩 또는 내부 고정 식별자 목록. F1의 접속 대상 문제와 구분 |
| 경로 조작 | `storage.py:38–41`, `cli.py:114,191` | **현재 HTTP 경로 공격은 오탐**. UUID 경로 또는 관리자 CLI 입력 |
| 위험한 형식 파일 업로드 | `photo.py:124`, `image.py:57` | 전체 검증·재인코딩을 추적하지 못한 경고는 **오탐**. 디코더 침해 격리는 위 조건부 위험 |
| 솔트 없는 해시·취약한 암호화 | `security.py:73,154`, `identity.py:109` | **오탐**. 세션 조회키·제한 키·초대 HMAC 용도. 비밀번호는 Argon2 |
| 하드코드 중요정보·짧은 키 | `test_storage.py:9`, `conftest.py:56` | **시험 fixture 오탐** |
| 부적절한 예외처리 | `app_factory.py:81` | **오탐 가능성 높음**. 합의된 최외곽 고정 오류 처리 |
| 신뢰할 수 없는 역직렬화 | `jobs.py:57,61` | `recv_bytes()`를 pickle 수신으로 판단하면 **오탐**. 작업 함수·인수도 서버가 선택 |
| 디버그 코드 잔존 | `cli.py`·`smoke.py`의 `print`, 시험의 `assert` | 운영 CLI 출력·시험 검증 용도. 일괄 취약점 분류는 **오탐** |
| SSRF·신뢰되지 않는 URL 접속 | `smoke.py:22,30` | 현재 서버 API가 아닌 실행자 지정 smoke 대상. **원격 SSRF로는 오탐** |
| 무결성 검사 없는 코드 다운로드 | `Dockerfile:1,5`, `requirements.txt` | 해시·이미지 digest 미고정은 공급망 보완 대상. 특정 패키지 침해·취약점은 확인하지 않음 |

F2·F6의 자원 고갈을 무조건 “종료되지 않는 반복문”으로 분류하면 부정확합니다. OWASP에서는 A06 설계, A02 설정, A10 예외 상황 처리 관점이 더 직접적입니다. F3~F5·F10은 A01 접근통제와 관련됩니다.

**시험이 거짓 안심을 주는 지점**

| 시험·위치 | 통과해도 보장하지 못하는 것 |
|---|---|
| [test_distribution.py:190](~/dev/photo-guard-be/tests/test_distribution.py:190) | 관리자 SQL로 결과 상태를 먼저 커밋함. `lock_class()`를 제거해도 상당수 시험이 통과할 수 있어 실제 직렬화·잠금 순서를 증명하지 못함 |
| [test_distribution.py:173](~/dev/photo-guard-be/tests/test_distribution.py:173) | 만료 시간을 과거로 바꾸므로 F4의 “잠금 대기 중 자연 만료”를 놓침 |
| [test_photo.py:172](~/dev/photo-guard-be/tests/test_photo.py:172) | 정상 업로드 후 임시 디렉터리만 검사. 익명 임시파일의 일시 사용, 실제 nginx, 취소·SIGKILL, 객체 `.tmp` 잔존은 미검증 |
| [test_photo.py:311](~/dev/photo-guard-be/tests/test_photo.py:311), [test_distribution.py:242](~/dev/photo-guard-be/tests/test_distribution.py:242) | `sleep` 자식 종료·수동 슬롯 고갈만 확인. 느린 본문·느린 수신자·실제 메모리 상한은 미검증 |
| [test_marking.py:44](~/dev/photo-guard-be/tests/test_marking.py:44) | 큰 가로 이미지에서 픽셀 변화만 확인. 전체 번호가 캔버스 안에 존재하고 판독되는지 검증하지 않음 |
| [test_rls.py:35](~/dev/photo-guard-be/tests/test_rls.py:35) | `svc_cli`를 BYPASSRLS 금지 검사에서 제외해 F5를 통과시킴 |
| [test_rls.py:73](~/dev/photo-guard-be/tests/test_rls.py:73) | 시험 이름과 달리 다른 child_id 삽입을 실행하지 않음. `raises(DBAPIError)`만으로는 RLS·FK·권한 오류를 구분하지 못함 |
| [test_photo.py:52](~/dev/photo-guard-be/tests/test_photo.py:52), [test_distribution.py:62](~/dev/photo-guard-be/tests/test_distribution.py:62) | 관리자 SQL로 effective 상태를 강제하므로 보호자 동의부터 게시·배포까지의 연결을 증명하지 못함 |
| [test_identity.py:146](~/dev/photo-guard-be/tests/test_identity.py:146) | 공개 경로 검사가 identity router에 한정됨. 새 서비스 전체를 검사하지 않음 |
| [smoke.py:122](~/dev/photo-guard-be/scripts/smoke.py:122) | 무쿠키 시험이 200도 허용하며, `Browser.call()`이 빈 Cookie를 기존 쿠키로 덮어씀. 비인증 차단 증거가 되지 못함 |

추가로 승인 **커밋 실패 시 바이트 0건**, sweep과 게시의 실제 동시 실행, F3 세 경합, PostgreSQL·Redis 연결 대상 안전 검사를 회귀시험으로 고정해야 합니다.

**제출 전 반드시 수정할 Top 10은 다음 순서입니다.**

1. **F1:** 시험 연결 대상 검증·URL 구성 수정. 개발 데이터 삭제 경로 차단.
2. **F2:** JSON의 파싱 전 크기·요청 제한 분리.
3. **F3:** 출처조회·동의 변경·아동 지정 신고의 현재 권한 재검증.
4. **F6:** 느린 수신·전송의 전체 deadline과 동시 점유 상한.
5. **F4:** 최종 승인 시 실제 시각으로 만료 판정.
6. **F5:** CLI의 `NOBYPASSRLS` 및 명시적 학급 컨텍스트 복원.
7. **F7:** 강제 종료 후 `.tmp` 회수와 행 삭제 조건 수정.
8. **F8:** 모든 허용 크기에서 전체 배포번호 표시 보장.
9. **F9:** multipart 임의 필드명 에코 차단.
10. **F10:** 보호자 아동별 사진 목록의 만료 조건 추가.

실제 PostgreSQL·Redis 통합시험, Docker/nginx 부하·강제 종료 시험, Sparrow·Bandit·Semgrep·pip-audit는 실행하지 않았습니다. 따라서 순수 시험 17개 통과를 배포 환경의 보안 완료 판정으로 확대할 수 없습니다.