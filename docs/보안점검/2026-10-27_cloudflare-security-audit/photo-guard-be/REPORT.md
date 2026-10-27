# 보안 감사 보고서 — photo-guard-be (run-1)

## 1. 실행 범위와 조건

- **대상**: `2026-KISA-PURPLETEAM/photo-guard-be`, 커밋 `3026e1127c0d04fb11d95ad22da627e16bae44c4`, 워킹트리 깨끗함
- **방법**: Cloudflare `security-audit-skill` 6단계 전체 감사, 프로필 `standard`, 범위 저장소 전체, 예산 미설정
- **에이전트 사용량**
  - 정찰 4 (fe와 공유)
  - 헌터 17 (5 웨이브)
  - 커버리지 비평가 8 (웨이브별 사후 비평 + 최종 확인)
  - 후보 검증 6
  - 기록 재검증 7 (중대 교체 1건에 대한 추가 독립 검증 포함)
- **실행 정책**: `sandboxed-source-and-local-only`
  - 대상 코드는 Docker 안에서만 실행했습니다. Postgres 17, Redis 7, Python 러너가 하나의 `--network none` 네임스페이스를 공유하므로 루프백 통신만 가능합니다.
  - 그 외 조건: 깨끗한 `git archive` 사본 + 더미 무작위 비밀값, 읽기 전용 루트FS, `cap-drop ALL`, 메모리·CPU·PID·파일 크기·시간 제한
  - 기준선 확인: 기존 테스트 119개 중 118개가 샌드박스에서 통과했습니다.
  - 배포 환경, Cloudflare, OCI, GitHub, 레지스트리에는 접속하지 않았습니다.
- **이전 실행**: 없음 (첫 실행)
- **범위 밖(out_of_scope)**
  - db2의 self-hosted runner 호스트 구성: 등록 방식, OS 계정, docker 소켓, SSH 키 보관 위치. 저장소에 없으므로 관련 사실은 CI 후보의 blocker로 넘겼습니다.
  - demo-host compose 프로젝트: 별도 저장소입니다.
- **연관 실행**: 브라우저 측 동작은 `photo-guard-fe/run-1`에서 감사했습니다.

## 2. 보안 상태 요약

애플리케이션 핵심 경계는 견고합니다. 파트너 키와 세션 토큰 인증, 테넌트 격리, 노출 규칙, 상태 머신, 이미지 디코딩 격리, 메타데이터 제거, live 웹훅의 SSRF 방어가 모두 소스 검토와 샌드박스 재현으로 확인됐습니다.

확정된 결함은 2건이고 둘 다 가용성 또는 무결성 성격입니다.
- **medium**: 테넌트 간 업로드 슬롯 고갈
- **low**: 키 없는 워터마크로 인한 유출 추적 위조

나머지 위험 4건은 배포·운영 사실에 달려 있어 `needs_validation`으로 남겼습니다.
- compose 모드의 be_edge 네트워크 신뢰
- 테스트 파트너 웹훅
- CI self-hosted runner

## 3. 확정(confirmed) 취약점

| 심각도 | 제목 | 넘는 경계 | 관찰 결과 (샌드박스) |
|---|---|---|---|
| **medium** | 한 파트너가 프로세스 전역 업로드 슬롯 4개를 지연 업로드로 점유해 다른 테넌트의 완료 요청을 차단 | 테넌트 간 공유 용량 (가용성) | A가 슬롯 4개를 점유한 동안 B의 complete가 `503 BUSY`. A의 요청이 마감 시간으로 끝난 뒤 B가 재시도하면 `200 delivered` |
| **low** | 키 없는 비가시 워터마크: 사진 수신자가 토큰을 읽어 다른 이미지에 이식하거나 제거 가능 | 유출 추적 무결성 | 관계없는 사진과 다른 세션의 진짜 사진에 A의 토큰을 심으면 `/trace`가 세션 A로 판정(confidence 1.0 / 0.998). 무작위 토큰으로 덮어쓰면 `found:false` |

## 4. 확정 취약점 상세

### 4.1 [medium] 프로세스 전역 업로드 슬롯에 테넌트별 할당이 없음

- **위치**
  - `app/core/upload.py:27-29`: `BoundedSemaphore(MAX_UPLOADS=4)`, 30초 수신 마감
  - `app/core/upload.py:73`: 슬롯 획득
  - `app/services/api.py:288`: 본문을 읽기 전에 `UploadSlot` 진입 → `:292` `receive_upload`
  - `app/services/api.py:356`: trace도 같은 풀을 사용
- **권한이 낮은 주체**: 유효한 파트너 API 키를 가진 임의의 테넌트(test 키도 가능). 세션을 직접 만들고 열 수 있습니다.
- **재현** (`agents/v-be-3/artifacts/check-1.txt`, 헌터 재현은 `agents/h-be-upload/artifacts/check-1.txt`)
  1. 테스트 파트너 A, B를 만들고 A의 세션 4개와 B의 세션 1개를 엽니다.
  2. A가 complete 4개를 첫 청크만 보낸 뒤 멈춥니다.
  3. 슬롯이 0개가 된 상태에서 B가 정상 JPEG로 complete를 보냅니다.
- **조건**
  - 같은 API 노드에 동시 연결 4개를 유지할 수 있어야 합니다. 배포된 nginx는 IP당 `limit_conn 4`이고 `proxy_request_buffering off`라서, IP 하나로도 충분합니다.
  - Cloudflare나 OCI LB가 요청을 버퍼링하는지는 소스에서 확인할 수 없습니다. 버퍼링이 있다면 공격이 더 어려워질 뿐 근본 원인은 그대로입니다.
- **결과**: B의 요청이 `503 BUSY`로 거부됩니다. 공격이 멈추면 30초 안에 회복되고 데이터는 노출되지 않습니다.
- **우선순위 근거**: 여러 테넌트가 공유하는 핵심 동작(사진 전달)을 인증된 한 테넌트가 분당 약 8개의 느린 요청만으로, 모든 레이트 리밋 안에서 계속 막을 수 있습니다. 가용성에만 영향이 있어 medium입니다.
- **최소 수정**
  1. 전역 풀보다 작은 파트너별 동시성 상한을 둡니다(Redis 세마포어 + TTL). complete와 trace 모두에 적용합니다.
  2. 본문을 짧은 마감 안에 다 받은 뒤에 전역 슬롯을 잡도록 순서를 바꿉니다.
  3. 회귀 테스트: 한 파트너가 지연 업로드 N개를 잡고 있어도 다른 파트너의 complete가 503을 받지 않아야 합니다.

### 4.2 [low] 키 없는 워터마크로 유출 추적을 위조하거나 제거할 수 있음

- **위치**
  - `photoguard/invisible.py:12-19`: 고정 상수 `PAIR`, `MARGIN`, `GRID`
  - `photoguard/invisible.py:73-75`: 고정 슬롯 `(bx + 8*by) mod 64`
  - `photoguard/invisible.py:135-140`: `extract()`가 평문 토큰을 반환
  - `app/core/sessions.py:74-82`: 정확히 일치하면 그것을 귀속 근거로 사용
  - `app/cli.py:206`: CLI trace는 전체 파트너를 대상으로 같은 판정
- **권한이 낮은 주체**: 배달된 사진을 받은 사람(파트너 직원, 학부모 등). 자격증명은 필요 없습니다.
- **재현** (`agents/v-be-6/artifacts/check-1.txt`)
  1. 배달된 사진에 공개 함수 `extract()`를 쓰면 원장에 기록된 `mark_token`과 같은 값이 나옵니다(agreement 1.0).
  2. 관계없는 사진이나 세션 B의 사진에 `embed()`로 이 토큰을 심어 `/trace`에 넣으면 세션 A로 판정됩니다.
  3. 원본에 무작위 토큰을 다시 심으면 `found:false`가 됩니다.
- **영향**: 특정 교사·반·파트너에게 유출 누명을 씌우거나 진짜 유출의 출처를 숨길 수 있습니다. 개인정보가 새거나 인가가 우회되지는 않습니다.
- **최소 수정**
  - 배포별 비밀키(예: `SECRETS_KEY`에서 HKDF로 파생)로 다음을 적용합니다. 키는 격리 자식 프로세스에 인자로 전달합니다.
    - 슬롯 배치와 계수 쌍을 키 기반 PRF로 결정
    - 토큰에 키 기반 64비트 순열을 적용한 값을 삽입
  - 06 설계 문서에 trace 결과는 증거가 아니라 조사 단서라고 명시합니다.

상세 재현과 코드 수정안은 `FINDINGS-DETAIL.md`(medium 이상)와 `findings.json`을 참조하세요.

## 5. NEEDS VALIDATION (확인 필요, 심각도 미부여)

| 제목 | 소스 경로 | 막힌 사실 | 로컬 다음 단계 | 소유자 확인 사항 |
|---|---|---|---|---|
| compose nginx가 be_edge /24 전체의 X-Forwarded-For를 신뢰 | `compose.yaml:93` → `deploy/nginx.conf:36-37,57` → `compose.yaml:45` → `app/core/security.py:109` → `app/core/auth.py:54,66,74` | be_edge에 실제로 붙은 컨테이너, 운영 모드(compose인지 OCI인지), nginx real_ip 동작 실행 여부, Docker userland-proxy 설정 | (앱 쪽 절반 재현: `agents/v-be-1/artifacts/check-1.txt`) 격리 네트워크에서 고정된 nginx 이미지와 에코 스텁으로 XFF 반영 확인 | `docker network inspect be_edge`. 수정: Caddy에 고정 IP를 주고 `set_real_ip_from`을 /32로 좁히거나 전용 내부망 사용 |
| API가 외부 합류 가능한 be_edge에 노출되고, uvicorn이 그 망의 정적 IP만으로 프록시를 신뢰 | `compose.yaml:93` → `:42,44` (be_edge에서 0.0.0.0:8000) → `:45,64` (`--forwarded-allow-ips 172.30.250.10`) → `app/core/security.py:107` → `app/core/auth.py:66` | 공동 입주 컨테이너 존재 여부, 운영 모드, 공동 입주자가 172.30.250.10을 차지할 수 있는지 | (uvicorn 동작 재현: `agents/v-be-5/artifacts/check-1.txt`) 랩 Docker에서 api:8000 직접 접근과 nginx 중지 중 .10 점유 확인 | `docker network inspect be_edge`. 수정: nginx와 api 사이를 비공개 백엔드 망으로 분리하고 be_edge에는 nginx만 둠 |
| test-env 파트너 콜백에 목적지 제어가 없음 (내부 주소로 POST + 도달 가능 여부 노출) | `app/services/api.py:270,302,327` → `app/core/webhook.py:81,96,126` → `:189` → 상태 노출 `api.py:149` | 운영 환경에 test 파트너가 있는지, 내부에서 접근 가능한 HTTP 서비스 | (재현됨: `agents/v-be-4/artifacts/check-1.txt`) 루프백 리스너로 POST, open과 closed 포트가 서로 다른 상태로 구분됨 | `SELECT env,status,count(*) FROM partners GROUP BY 1,2`. 리뷰 R9에서 합의한 기본 OFF 플래그와 허용 목록 구현 |
| self-hosted 배포 runner(db2)가 PR/브랜치 푸시로 다시 쓸 수 있는 `if:` 하나로만 보호됨 | `.github/workflows/ci.yml:6,42,43` → `infra/oci/runner.tf:4,40` → `infra/oci/scripts/deploy.sh:18,32` | 저장소 공개 여부·포크 정책, runner 등록 범위·runner group, 쓰기 권한자, 노드의 sudo 범위 | 로컬에서 의미 있는 재현 불가 | Settings > Actions > Runners / General, 협업자 목록. 소유자가 무해한 브랜치로 job 픽업 여부 확인. `sudo -l -U ubuntu` |

두 be_edge 단서는 근본 원인이 다릅니다. nginx 서브넷 신뢰와 API 망 배치 및 IP 기반 프록시 신뢰입니다. Phase 5에서 하나로 합쳐졌던 기록을 분리했고, 별도 독립 검증자가 이를 확인했습니다. 다만 전제(be_edge 공동 입주자)와 수정 방향(전용 내부망)은 같습니다. 상세는 `NEEDS-VALIDATION.md`를 참조하세요.

## 6. 하드닝 메모와 긍정적 패턴

### 하드닝 (취약점 아님, 우선순위 순 발췌)

**CI·배포**
- 배포 job을 environment 승인 또는 runner group 'Selected workflows'로 제한하고, ephemeral runner를 사용하세요.
- deploy SSH 계정의 sudo를 `release.sh` 전용으로 제한하세요. 현재는 `sudo sh -c`를 씁니다.
- action은 SHA로 고정하고, checkout에는 `persist-credentials: false`를 설정하세요.
- `release.sh`에서 이미지 ID가 일치하는지 검증하세요.
- runner를 DB 대기 노드(db2)와 분리하세요.

**네트워크·클라우드**
- OCI LB에 Cloudflare Authenticated Origin Pulls(mTLS)가 없습니다(`load-balancer.tf:53`).
- IPv6 클라이언트는 /128 단위로 레이트 리밋이 걸려 /64 대역 안에서 키를 바꿔가며 우회할 수 있습니다.
- 앱 NSG의 169.254.0.0/16 전 프로토콜 이그레스를 좁히고, DOCKER-USER 규칙에서 IMDS를 차단하세요.
- standby 동적 그룹의 `use load-balancers` 권한을 특정 LB로 한정하세요.

**데이터·암호**
- AES-GCM AAD가 행(row) 식별자에 묶여 있지 않습니다.
- 봉인 데이터와 pepper에 key id가 없습니다.
- RLS 없이 앱 수준 `WHERE partner_id`로만 테넌트를 격리합니다.
- purge/migrate에 슈퍼유저 `PG_ADMIN_URL`이 포함된 전체 `.env`가 전달됩니다.
- Redis ACL 대신 단일 비밀번호를 씁니다.

**업로드·이미지**
- 부모 프로세스에서 `assert_no_metadata`를 다시 실행하지 않습니다.
- JFIF APP0 길이와 EOI 이후 바이트를 검사하지 않습니다.
- `/trace`에 nginx 업로드 크기 상한이 따로 없어 기본값 16k가 적용됩니다(기능 불일치).
- trace에 최소 agreement 임계값이 없습니다.

**SDK**
- 기본 리다이렉트 핸들러가 Bearer 키를 다른 호스트로 전달합니다(샌드박스에서 관찰). https를 강제하지 않습니다. `session_id` 경로 인코딩이 없습니다.

**운영**
- 키 revoke 후에도 이미 발급된 세션이 최대 15분 남습니다. 문서에 명시된 동작이고, 전면 차단은 suspend가 맡습니다.
- DB와 API 호스트 사이 시계 차이가 키 교대 기간에 영향을 줍니다.
- reactivate 명령이 없습니다.
- 의존성 CVE는 오프라인이라 확인하지 못했습니다. 소유자 쪽에서 `pip-audit`을 실행하세요.

전체 54건은 ledger의 `_hardening` 필드에 있습니다.

### 긍정적 패턴

- **라우트 인증**: 기본 거부 라우트 가드가 생성 시와 시작 시 두 번 검사합니다. 모든 라우트는 정확히 하나의 인증 의존성을 가져야 합니다.
- **키와 토큰**: 파트너 키와 세션 토큰은 목적별로 분리된 pepper HMAC으로 저장하고 `compare_digest`로 비교합니다. 웹훅 비밀과 idempotent 응답은 AES-256-GCM으로 봉인합니다.
- **노출 규칙과 상태 전이**: 노출 규칙은 서버 측 Redis 스냅샷을 기준으로 적용합니다. 상태 전이는 조건부 UPDATE에 `attempt_id`를 더해 원자적으로 처리합니다.
- **이미지 처리**: 디코딩은 spawn 자식 프로세스에서 환경변수를 비우고 RLIMIT_AS 1GiB, 10초 kill 조건으로 실행합니다. 결과는 pickle 없이 고정 포맷으로 받습니다. 메타데이터 제거는 6가지 적대적 입력으로 확인했습니다.
- **live 웹훅**: https:443만 허용하고, 해석된 모든 주소가 공인 IP인지 검사하며, IP를 고정한 채 TLS 호스트명을 검증합니다. 리다이렉트는 따라가지 않고 시도마다 파트너 정보를 다시 읽습니다.
- **DB 권한**: svc_api와 svc_cli 역할이 최소 권한입니다(샌드박스에서 6가지 금지 동작 모두 `InsufficientPrivilege`). 이미지는 digest로, 의존성은 해시 잠금으로 고정했습니다.

## 7. 커버리지 요약 (ledger 기준)

- **단위 22개**: covered 15, candidate 6(확정 2, 확인 필요 4), blocked 0, deferred 0, out_of_scope 1
- **비평가 루프**
  - 웨이브 1 사후 비평: Redis 단위 추가. 헌터가 보고한 be_edge 프록시 단위와 runner 호스트(범위 밖)도 함께 반영
  - 웨이브 2 사후 비평: 추가 없음 → 최종 확인 비평: 워터마크 단위 추가
  - 웨이브 3 사후 비평: 키 revoke 수명주기 단위 추가
  - 웨이브 4 사후 비평: 추가 없음 → 최종 확인 비평: SDK 클라이언트, 메타데이터 제거 단위 추가
  - 웨이브 5 사후 비평과 최종 확인 비평: 모두 추가 없음 → 커버리지 종료
- **제외한 companion**
  - AI-AND-LLM: 신뢰 결정에 관여하는 모델이 없습니다.
  - MEMORY-SAFETY-AND-BINARY: 순수 Python이고, 네이티브 디코더는 고정 버전의 Pillow입니다.
  - DESKTOP-MOBILE-AND-LOCAL-IPC: 해당 표면이 없습니다.
- **기각(rejected)**: 0건
- 한 번의 실행이 대상을 완전히 소진했다는 뜻은 아닙니다.
