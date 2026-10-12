검토 결과, **공통 기반을 보안 완료로 판정하기에는 수정이 필요합니다.** 특히 잠금 후 인가 재검증, 운영 CLI 권한 분리, 로그 설정, 시험 DB 격리가 우선입니다.

대상 커밋은 `cafd5ab`입니다. 지정 파일과 설계·리뷰로그를 읽었으며, 다른 서비스의 미구현 자체는 결함으로 계산하지 않았습니다. 아래의 **확정**은 소스로 확인했다는 뜻이며, DB·테스트·SAST를 실행하여 재현했다는 뜻은 아닙니다. OWASP 분류는 [Top 10:2025](https://top10.owasp.org/2025/0x00_2025-Introduction/)를 사용했습니다.

**1. 설계 v2.1과의 대조**

| 기준 | 판정 |
|---|---|
| §5 잠금 | `READ COMMITTED`, 학급 잠금, `expire_all()`은 구현. 그러나 관계 결정·초대 폐기는 **잠금 전 `Principal`로 인가**하고 잠금 후 교사 자격을 재조회하지 않음. CLI에는 별도 잠금 코드도 존재 |
| §8 RLS·GRANT | 서비스별 역할, FORCE RLS, 본인 SELECT, 외부 행을 명시한 초대 INSERT 정책은 반영. **`pg_cli` 분리 미구현**, 일부 GRANT 부족, 일부 복합 FK 누락 |
| §9 인증·초대 | Argon2, 쿠키 속성, CSRF, Origin, 조건부 초대 차감, `auth_version` 재확인은 구현. 그러나 **가입 API로 계정 존재 열거 가능**. 세션 갱신 결과도 무시 |
| §11 저장소 | UUID 경로, AES-GCM, 객체 ID AAD, `O_NOFOLLOW`, 암호문 임시파일 구현. **키 검증은 기동 시 강제되지 않으며**, 기존 저장 디렉터리 권한도 검사하지 않음 |
| §12 로그·오류 | 앱 오류 메시지 정제는 대체로 구현. **Uvicorn 기본 로그가 별도로 쿼리를 기록**, nginx 자체 오류에는 앱 보안 헤더 미적용 |
| §3 출력 모델 | `dict`, `list[dict]` 반환으로 구현. 합의된 **필드가 고정된 Pydantic 출력 모델**은 미적용 |

다음은 재지적하지 않습니다.

- `lock_seq` 열에만 UPDATE를 허용한 것은 행 잠금에 필요한 권한을 제한적으로 부여한 것입니다. PostgreSQL은 `FOR UPDATE/SHARE`에 해당 테이블의 최소 한 열 UPDATE 권한을 요구합니다. [PostgreSQL 문서](https://www.postgresql.org/docs/17/sql-select.html)
- 사용자 정의 GUC의 `class_ids`를 SQL 실행자가 바꿀 수 있다는 사실만으로 RLS 설계 결함이라고 하지 않습니다. 기존 합의는 **앱이 정확히 계산한 학급 목록 밖 접근 차단**입니다.
- 동일 학급 내부의 보호자별 인가를 일반 학급 RLS가 처리하지 않는 것도 기존 합의에 포함됩니다.
- 초대 차감·계정·관계 생성은 실제로 같은 트랜잭션입니다. 현재 순서가 설계와 다르지만 롤백 원자성 자체가 빠진 것은 아닙니다.

**2. 실제 취약점·버그**

**F1. 잠금 후에도 오래된 교사 권한으로 관계를 승인할 수 있음 — 상**

위치: [identity.py:303](~/dev/photo-guard-be/app/services/identity.py:303), [identity.py:337](~/dev/photo-guard-be/app/services/identity.py:337), [authz.py:36](~/dev/photo-guard-be/app/core/authz.py:36), [db.py:71](~/dev/photo-guard-be/app/core/db.py:71)

`p.require_teacher()`는 요청 앞부분에서 만들어진 Python 객체를 검사합니다. `db.expire_all()`은 이 객체나 이미 설정된 `app.class_ids`를 갱신하지 않습니다.

가능한 순서는 다음과 같습니다.

1. 교사 T의 요청이 기존 권한으로 `Principal`을 얻음.
2. 관리 작업이 학급 잠금 아래 T의 담임 배정을 제거하거나 학급을 종료하고 커밋.
3. T의 요청이 학급 잠금을 얻음.
4. 현재 배정·학급 상태를 확인하지 않고 pending 관계를 verified로 변경.

이는 §5와 R2-2의 핵심 요구를 충족하지 못합니다. 관리 변경과의 경합을 전제로 하는 코드상 결함이며, 해당 관리 기능의 HTTP 구현 여부는 이번 범위에서 확인하지 않았습니다.

수정은 `authz.py`에 **현재 트랜잭션으로 검사하는 교사용 함수**를 추가하는 것입니다.

```python
lock_class(db, class_id)
recheck_teacher(db, p, class_id)
# 이후 관계·초대 재조회 및 변경
```

`recheck_teacher()`는 학급 활성 상태, 현재 `ClassTeacher` 행, 사용자 활성 상태·`auth_version`을 확인해야 합니다. 사용자 변경과 직렬화하려면 사용자 행도 `FOR SHARE`로 읽습니다. 기존 `recheck_recipient()`는 보호자도 허용하므로 그대로 대체하면 안 됩니다.

아동·초대 생성도 잠금 없이 기존 `Principal`에 의존하므로 학급 종료와의 경합을 함께 정리해야 합니다.

**F2. 운영 CLI가 마이그레이션 관리자 권한을 그대로 사용 — 상, 운영 자격증명 침해 조건**

위치: [cli.py:37](~/dev/photo-guard-be/app/cli.py:37), [cli.py:54](~/dev/photo-guard-be/app/cli.py:54), [db-init.sh:5](~/dev/photo-guard-be/deploy/db-init.sh:5), [gen-env.sh:9](~/dev/photo-guard-be/scripts/gen-env.sh:9)

`migrate`, 교사 생성, 학급 생성, 담임 배정이 모두 `PG_ADMIN_URL`을 사용합니다. `pg_cli` 역할은 생성하지 않습니다. 제공된 구성의 `POSTGRES_USER`는 공식 PostgreSQL 이미지에서 superuser로 생성됩니다. [공식 이미지 문서](https://hub.docker.com/_/postgres)

따라서 운영 CLI용 자격증명이 유출되거나 운영 코드가 잘못 실행되면 RLS뿐 아니라 감사 로그 수정·삭제 제한까지 우회할 수 있습니다. **현재 HTTP 서비스가 superuser로 접속한다는 뜻은 아닙니다.**

수정:

- 마이그레이션 연결과 `PG_CLI_URL`을 분리.
- `pg_cli`는 `NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE`, 비소유자로 생성.
- 운영 명령에 필요한 테이블·열만 GRANT하고, 학급 작업에는 RLS 컨텍스트 설정.
- CLI의 별도 잠금 SQL도 공통 `lock_class()`로 통일.

**F3. 안전한 앱 로그와 별개로 Uvicorn이 쿼리스트링 기록 — 중**

위치: [compose.yaml:41](~/dev/photo-guard-be/compose.yaml:41), [app_factory.py:23](~/dev/photo-guard-be/app/core/app_factory.py:23), [app_factory.py:80](~/dev/photo-guard-be/app/core/app_factory.py:80), [nginx.conf:9](~/dev/photo-guard-be/deploy/nginx.conf:9)

서비스 실행 옵션에 `--no-access-log`가 없습니다. 로컬에 설치된 Uvicorn 소스에서도 access logger가 `get_path_with_query_string()`을 사용하는 것을 확인했습니다.

예를 들어 `/api/identity/health?token=민감값`을 호출하면 앱이 쿼리를 사용하지 않아도 기본 access log에 남습니다. nginx에서 쿼리를 제거해도 이 로그는 별개입니다.

반대로 `photoguard` logger에는 INFO 출력 설정이 없습니다. 제공된 기본 실행 구성에서는 의도한 요청 ID·사용자 ID 로그가 출력되지 않고, 기본 Uvicorn 로그만 남을 수 있습니다.

수정:

- 모든 Uvicorn 실행에 `--no-access-log`.
- `photoguard` 전용 INFO handler를 명시적으로 설정.
- nginx access log도 실제 `$uri` 대신 서비스·정적 경로 분류를 기록.
- nginx error log의 원래 요청 URI 노출도 별도로 점검. `access_log` 포맷만 바꾸어서는 error log가 정제되지 않습니다.

Uvicorn은 access log 비활성화와 별도 logging config를 공식 지원합니다. [Uvicorn 설정](https://www.uvicorn.org/settings/)

**F4. 시험 실행의 기본값이 개발 DB 전체 삭제 — 상, 운영 실수형**

위치: [conftest.py:29](~/dev/photo-guard-be/tests/conftest.py:29), [conftest.py:75](~/dev/photo-guard-be/tests/conftest.py:75)

`PG_TEST_DB`가 없으면 `.env`의 `POSTGRES_DB`에 연결합니다. 이후 autouse fixture가 관리자 권한으로 모든 모델 테이블에 `TRUNCATE ... CASCADE`를 실행합니다.

따라서 시연 데이터를 넣은 상태에서 평소처럼 pytest를 실행하면 데이터가 삭제됩니다. 원격 공격은 아니지만, 이번 대상 코드의 명백한 데이터 손실 버그입니다.

수정:

- `PG_TEST_DB`를 필수로 하고 누락 시 실행 중단.
- 개발 DB와 이름이 같으면 거부.
- 시험 전용 DB와 자격증명을 분리.
- Redis도 명시한 시험 DB만 허용하고 운영 DB 번호를 거부.

DB 이름 접미사 검사만으로 끝내지 말고, **운영 DB에 접근할 수 없는 시험 자격증명**으로 격리하는 편이 확실합니다.

**F5. 유효한 초대 없이 가입 API로 로그인 ID 열거 가능 — 중**

위치: [identity.py:99](~/dev/photo-guard-be/app/services/identity.py:99), [identity.py:220](~/dev/photo-guard-be/app/services/identity.py:220)

가입은 초대 확인 전에 사용자를 INSERT·flush합니다.

- 존재하는 ID + 무효 초대 → `409 LOGIN_ID_TAKEN`
- 존재하지 않는 ID + 동일한 무효 초대 → `400 INVALID_INVITE`

공격자는 초대코드 없이 계정 존재를 구별할 수 있습니다. 로그인 실패 응답을 통일한 보호가 가입 경로에서 깨집니다. IP 제한은 열거 속도를 줄일 뿐 제거하지 않습니다.

수정은 설계 §9의 순서대로 분리하는 것입니다.

```text
초대 조회 → 학급 잠금 → 유효성 확인·조건부 차감
→ 사용자 INSERT → pending 관계 INSERT → commit
```

중복 ID가 발생하면 같은 트랜잭션 전체를 롤백합니다. 또한 모든 `IntegrityError`를 ID 중복으로 바꾸지 말고 `sqlstate == "23505"`와 실제 로그인 ID 유일 제약명을 확인해야 합니다.

**F6. 모델이 주장하는 참조 일관성을 DB가 충분히 강제하지 않음 — 중, HTTP 악용은 추정**

위치:

- [models.py:244](~/dev/photo-guard-be/app/models.py:244): `Photo.current_version_id`에 FK 없음.
- [models.py:314](~/dev/photo-guard-be/app/models.py:314): 토큰의 version·class만 연결하고 `photo_id` 결속 없음.
- [models.py:166](~/dev/photo-guard-be/app/models.py:166): 동의의 관계와 아동이 동일 학급인지만 검사.
- [models.py:303](~/dev/photo-guard-be/app/models.py:303), [models.py:338](~/dev/photo-guard-be/app/models.py:338): 신고·알림의 일부 객체 ID에 FK 없음.

예를 들어 A반 컨텍스트에서 A반 토큰을 만들면서, A반 버전과 무관한 사진 ID를 함께 저장할 수 있습니다. `Photo.current_version_id`도 다른 학급 버전을 가리키는 값 자체는 저장 가능합니다.

**불일치 행을 DB가 허용한다는 것은 확정**입니다. 이것이 사진 유출로 연결되는지는 구현 중인 서비스의 조회 방식에 달려 있으므로 추정이며, 현재 HTTP 취약점으로 단정하지 않습니다.

수정:

- `PhotoVersion`에 `(id, photo_id, class_id)` 유일 제약.
- 토큰의 `(version_id, photo_id, class_id)`를 해당 키에 FK 연결.
- 사진의 `(current_version_id, id, class_id)`도 같은 키에 연결. 순환 참조는 별도 ALTER 또는 적절한 deferred 제약으로 처리.
- `GuardianLink`의 `(id, child_id, class_id)`를 동의에서 참조.
- 신고·알림의 사진·아동에도 학급을 포함한 FK 추가.

**F7. 비동기 인증 의존성이 동기 Redis·DB 호출로 이벤트 루프 차단 — 중**

위치: [app_factory.py:117](~/dev/photo-guard-be/app/core/app_factory.py:117), [security.py:99](~/dev/photo-guard-be/app/core/security.py:99), [authz.py:63](~/dev/photo-guard-be/app/core/authz.py:63)

`async def _enforce()` 안에서 동기 Redis와 SQLAlchemy를 직접 호출합니다. Redis 지연이나 DB 연결 대기가 발생하면 해당 요청뿐 아니라 같은 프로세스의 다른 요청 처리도 정지합니다.

임의 세션 쿠키를 붙인 요청도 Redis 조회까지 도달하므로, 백엔드 지연 상황에서 인증되지 않은 요청들이 가용성 저하를 증폭시킬 수 있습니다. 정상 부하에서의 임계치는 미측정입니다.

가장 작은 수정은 `_enforce`를 일반 `def`로 바꾸어 FastAPI의 threadpool에서 실행하는 것입니다. DB 연결·문장 timeout도 별도로 설정해야 합니다. [FastAPI의 동기 의존성 실행 방식](https://fastapi.tiangolo.com/async/#dependencies)

**F8. 사진 삭제에 필요한 토큰 조회 권한 누락 — 중, 공통 GRANT 계약 결함**

위치: [security.sql:61](~/dev/photo-guard-be/migrations/security.sql:61)

`svc_photo`에는 `dist.tokens` DELETE만 있습니다. 설계 §11의 사진별 삭제를 다음처럼 수행하면 조건에서 읽는 `photo_id`의 SELECT 권한도 필요합니다.

```sql
DELETE FROM dist.tokens WHERE photo_id = :photo_id;
```

따라서 정상 삭제 SQL이 권한 오류로 롤백됩니다. 사진 서비스 구현을 추측한 지적이 아니라, **설계가 요구하는 SQL을 현재 GRANT로 수행할 수 없다는 지적**입니다. [PostgreSQL 권한 설명](https://www.postgresql.org/docs/17/ddl-priv.html)

수정은 실제 조건·RETURNING에 사용하는 열만 허용하는 것입니다.

```sql
GRANT SELECT (photo_id, class_id) ON dist.tokens TO svc_photo;
```

`RETURNING id`를 사용한다면 `id`도 포함합니다. 전체 SELECT를 줄 필요는 없습니다.

**F9. 배포 이미지에서 제공된 migrate 명령이 실행되지 않음 — 중, 기능 버그**

위치: [Dockerfile:6](~/dev/photo-guard-be/Dockerfile:6), [cli.py:34](~/dev/photo-guard-be/app/cli.py:34), [cli.py:50](~/dev/photo-guard-be/app/cli.py:50)

이미지는 `app`, `photoguard`만 복사합니다. `migrate`가 읽는 `/srv/migrations/security.sql`이 없습니다.

이미지 안에서 문서화된 CLI를 실행하면 파일 읽기 실패로 마이그레이션이 실패합니다. 트랜잭션으로 감싸져 있으므로 이를 “RLS 없이 일부만 성공한다”고 판정하지는 않습니다.

수정은 `COPY migrations ./migrations`를 추가하거나, SQL을 포함한 별도 마이그레이션 이미지를 제공하는 것입니다.

**추가 불일치·보완 사항**

| 항목 | 심각도·판정 | 수정안 |
|---|---|---|
| [config.py:18](~/dev/photo-guard-be/app/core/config.py:18), [storage.py:76](~/dev/photo-guard-be/app/core/storage.py:76): 빈 저장 키 기본값, 지연 검증 | 하. §11·§13 불일치. 평문 저장으로 우회되는 것은 아님 | 저장소를 사용하는 서비스의 startup에서 `storage_key_bytes()`를 반드시 호출하고 실패 시 기동 중단 |
| [storage.py:31](~/dev/photo-guard-be/app/core/storage.py:31): 기존 디렉터리에 `mkdir(mode=0o700)`는 권한을 교정하지 않음 | 중, 잘못된 기존 볼륨 조건. 타 로컬 사용자의 삭제·변조 가능성은 추정 | `lstat`으로 디렉터리·소유자·권한·심볼릭 링크 여부를 검사하고 안전하지 않으면 실패 |
| [security.py:107](~/dev/photo-guard-be/app/core/security.py:107): `SET XX` 실패 결과 무시 | 하. GET 후 로그아웃/만료된 요청이 인증을 계속할 수 있음. **Redis 키 부활은 아님** | 갱신 결과가 false면 `None` 반환. 이것만으로 이미 진행 중인 모든 요청의 취소까지 보장하지는 않음 |
| [app_factory.py:61](~/dev/photo-guard-be/app/core/app_factory.py:61): `TooLarge`가 HTTPException이 아님 | 하. 설치된 FastAPI는 본문 파싱 중 일반 예외를 400으로 변환 | 수신 제한에는 `HTTPException(413)`을 사용하고 고정 `TOO_LARGE` 응답으로 매핑 |
| [app_factory.py:135](~/dev/photo-guard-be/app/core/app_factory.py:135): debug의 OpenAPI 경로 | 하, `APP_DEBUG=true` 조건. 자동 문서 라우트는 전역 Depends를 거치지 않음 | 공개 목록에 대한 정책을 명시하고 실제 앱의 전체 라우트 검사. 필요하면 문서 라우트에 별도 인증 |
| [nginx.conf:13](~/dev/photo-guard-be/deploy/nginx.conf:13), [nginx.conf:42](~/dev/photo-guard-be/deploy/nginx.conf:42): nginx 자체 413·404·502 | 하. 앱 미들웨어 밖이므로 보안 헤더·고정 JSON 계약 미적용 | nginx에 `add_header ... always`, 고정 오류 처리 적용 |
| [identity.py:193](~/dev/photo-guard-be/app/services/identity.py:193) 등 출력 모델 미고정 | 하, 방어 장치 미구현. 현재 반환 필드에서 비밀번호 유출은 발견하지 않음 | `MeOut`, `GuardianLinkOut` 등 명시적 출력 모델 사용 |

`close-class`는 대상 CLI에 없습니다. `sweep`·`purge-expired`·`demo-reset`도 없지만, 사진 서비스가 구현 중이라는 조건을 고려해 현재 취약점 수에는 포함하지 않았습니다.

**3. Sparrow류·행안부 49개 관점의 예상 지적**

실제 진단 도구와 규칙이 공개되지 않았으므로 **검출 여부는 예상**입니다. 아래의 진탐·오탐은 경고가 발생했을 때의 판정입니다. 회피는 경고 숨기기가 아니라 원인 수정 또는 근거 있는 오탐 처리로 해석했습니다.

| 위치·예상 규칙 | 판정 | 조치 |
|---|---|---|
| `identity.py:343–345` — 부적절한 인가, TOCTOU | **진탐**: F1. 다만 범용 SAST가 잠금 의미까지 이해하지 못해 놓칠 수 있음 | 잠금 후 DB 기반 인가 |
| `cli.py:37`, `security.sql` — 중요한 자원의 잘못된 권한 | **진탐**: F2·F8 | 역할 분리와 SQL별 권한 검증 |
| `identity.py:228` — 부적절한 예외처리 | **진탐**: 모든 무결성 오류를 ID 중복으로 오분류 | SQLSTATE·제약명으로 좁게 처리 |
| `app_factory.py:156` — 오류 응답 입력 에코 | **조건부 진탐**: `extra="forbid"`의 미등록 JSON 키도 `loc`에 포함될 수 있음 | 허용된 필드명·숫자 인덱스만 반환. 임의 키는 `body` 등으로 대체 |
| `gen-env.sh:4,16` — TOCTOU·심볼릭 링크 | **조건부 진탐**: 검사와 생성 사이 경합. 공유 작업 디렉터리가 공격 전제 | `O_CREAT\|O_EXCL\|O_NOFOLLOW`로 원자적 생성 |
| `storage.py:31` — 파일 권한 설정 | **조건부 진탐**: 기존 디렉터리 모드 미검사 | 기존 경로 보안 속성 검증 |
| `config.py:18` — 비밀 기본값 | **설계 진탐**, 하드코드 암호키라는 분류는 부정확 | 저장소 서비스별 필수 검증 |
| `app_factory.py:74` — 포괄적 예외 처리 | **대체로 오탐**: 최외곽 고정 오류 처리라는 합의된 용도 | 해당 경계에만 한정. 예외 원문을 출력하는 수정은 금지 |
| `db.py:25`, `security.sql:91–96`, `conftest.py:79` — SQL 삽입 | **현재 오탐**: 바인딩 또는 코드 내부 고정 식별자 목록 | 입력 출처 증빙. SQL을 실행하는 동적 명령 자체와 데이터 손실 F4는 별개 |
| `db-init.sh:10–11` — SQL/명령어 삽입 | **현재 오탐**: 고정 역할 목록, shell 인용, psql의 식별자·문자열 인용 사용 | `:"role"`, `:'pw'` 유지 |
| `security.py:73,153` — 솔트 없는 해시 | **오탐**: 비밀번호 해시가 아닌 세션 조회키·rate-limit 키 | 용도를 분리해 증빙 |
| `test_storage.py:9`, `conftest.py:49` — 하드코드 비밀 | **시험 fixture 오탐** | 운영 경로에 사용되지 않음을 증빙 |
| `storage.py:36,56` — 경로 조작 | **현재 외부 문자열 경로 공격은 오탐**: UUID 타입 검사·hex 사용 | 기존 루트 검증 문제와 구분 |

현재 범위에서 실행 가능한 `eval`/`pickle`, 사용자 입력 SQL 결합, shell 명령 삽입 경로는 발견하지 않았습니다. 업로드·SSRF 등 미구현 서비스 항목까지 “49개 전부 통과”로 확대하면 안 됩니다.

**4. 시험이 보장하지 못하는 것**

| 시험 | 통과해도 남는 문제 |
|---|---|
| `test_failed_registration_does_not_consume_invite` — `test_identity.py:101` | 중복 ID 오류가 **차감 전에** 발생합니다. 차감 후 관계 INSERT·commit 실패의 롤백을 시험하지 않음 |
| `test_invite_policy_binds_link_to_invited_child` — `test_rls.py:61` | 이름과 달리 **다른 child_id를 전달하는 실행이 없음**. 자기 비교 회귀를 직접 검출하지 못함 |
| `test_cross_class_teacher_gets_404` — `test_identity.py:78` | 처음부터 권한 없는 사용자만 검사. 권한 검사 후 담임 해제·학급 종료가 커밋되는 F1은 통과 가능 |
| `test_auth_version_change_invalidates_sessions` — `test_identity.py:139` | 변경 후 시작한 요청만 검사. 로그인 비밀번호 검증 중 변경, 잠금 대기 중 변경은 미검증 |
| `test_login_failure_is_uniform` — `test_identity.py:35` | 로그인 응답만 비교. 가입 API를 통한 F5의 계정 열거는 성공 가능 |
| `test_access_logs_are_insert_only` — `test_rls.py:85` | 일부 역할의 SELECT·DELETE 실패만 검사. 모든 역할의 UPDATE 금지, INSERT 성공, CLI 권한은 미검증 |
| `pytest.raises(DBAPIError)` 방식 | 기대한 RLS 오류 대신 다른 권한·FK 오류가 나도 통과 가능. SQLSTATE 및 제약명 확인 필요 |
| `test_no_context_sees_nothing` — `test_rls.py:43` | 한 역할·한 테이블, 명시적으로 빈 컨텍스트만 검사. 실제 미설정 및 풀 재사용 후 누수는 미검증 |
| `test_only_allowlisted_routes_are_public` — `test_identity.py:146` | `router.routes`만 순회. 앱 생성기가 추가한 문서·OpenAPI 경로는 검사하지 않음 |
| `test_error_responses_have_security_headers_and_no_echo` — `test_identity.py:164` | 앱의 422 한 종류만 검사. Uvicorn 로그, nginx 오류, 임의 JSON 키 에코는 미검증 |
| `test_storage.py` 전체 | 암호화 왕복·변조·AAD는 검사. 권한, 심볼릭 링크, 파일 쓰기 실패, 프로세스 kill, 키 누락 기동 실패는 미검증 |
| `gateway()`·TestClient | 실제 nginx·Uvicorn·Docker를 통과하지 않음. 로그·프록시 헤더·이미지 패키징 문제를 발견하지 못함 |

CSRF 시험도 `Api`가 토큰을 자동 추가하므로, **잘못된 토큰**과 **아예 없는 토큰**을 별도 요청으로 확인해야 합니다. Origin 누락·Referer fallback·Redis 장애·세션 절대/유휴 만료 시험도 지정된 시험 파일에서는 확인되지 않았습니다.

**5. 우선순위 Top 8 수정 목록**

1. **F1:** 학급 잠금 후 현재 교사 권한·학급 상태·사용자 상태 재검증. 강제 순서 경합시험 추가.
2. **F4:** 시험 DB 기본값 제거 및 시험 전용 자격증명 분리. 실수로 실행해도 개발 데이터가 삭제되지 않게 변경.
3. **F2:** 마이그레이션과 운영 CLI DB 역할·연결 분리.
4. **F3:** Uvicorn 원문 access log 제거, 안전한 앱 로그 실제 활성화, nginx 로그까지 확인.
5. **F5:** 초대 확인·차감을 사용자 INSERT보다 먼저 수행하고 무결성 오류를 정확히 분류.
6. **F6:** 사진–버전–토큰 및 관계–아동의 복합 FK 완성.
7. **F7:** 동기 인증 I/O를 이벤트 루프 밖으로 이동하고 timeout 설정.
8. **F8:** 서비스별 실제 SQL에 필요한 GRANT 검증. 우선 사진별 토큰 DELETE의 조회 열 권한 보완.

F9의 마이그레이션 파일 누락은 위 보안 수정과 별개로 **배포 이미지 사용 전 반드시 고쳐야 하는 실행 차단 버그**입니다.

파일은 수정하지 않았습니다. DB 접속·테스트·SAST·공격 재현은 수행하지 않았으며, 다른 서비스에서의 실제 사진 유출 가능성은 이번 결과로 확정하지 않습니다.