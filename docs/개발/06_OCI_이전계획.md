# OCI 운영형 아키텍처로 올리기 — 이전 계획 v1 (2026-10-14, 구상 단계)

> 대상: `infra/oci/README.md`의 구성(LB → backend×2 → db primary/standby, Vault, Bastion). `terraform validate`·`terraform test`(mock 4건)는 통과 상태.
> 결론 먼저: **코드(IaC·템플릿)는 지금 앱과 맞물리게 작성돼 있다.** 환경변수 이름(`DATABASE_URL`·`PG_ADMIN_URL`·`PG_CLI_URL`·pepper·`SECRETS_KEY`), 역할 분리(svc_api/svc_cli), migrate→기동 순서, purge 타이머까지 현재 `app/cli.py`·`config.py`와 일치한다. 막히는 것은 코드가 아니라 **전제 4가지**(아래 §1)이고, 그걸 결정하면 반나절 작업으로 올릴 수 있다.

## 0. 지금 상태 vs 목표

| | 현재 (`203-0-113-38.sslip.io`) | IaC 목표 |
|---|---|---|
| VM | A1 **2 OCPU / 12 GB** 1대 (public) | A1 1 OCPU / 6 GB × 4대 (모두 private) |
| TLS·진입 | Caddy(Let's Encrypt, sslip.io) → nginx → api | Cloudflare → OCI LB(인증서 수동 등록) → nginx:8080 → api |
| 프론트(사진지킴이) | Caddy가 `/srv/fe` 정적 서빙, 같은 오리진 | **없음** — nginx `location / { return 404 }` |
| 가상 알림장(제휴사 데모) | 같은 VM, 별 호스트명, `be_edge` 망 합류 | **없음** |
| DB·Redis | 같은 VM compose | db1 primary, db2 비동기 standby |
| 비밀 | `/opt/photoguard/be/.env` (deploy.sh가 생성) | Vault 역할별 Secret 3개 → Instance Principal로 `.env` 생성 |
| 배포 | GitHub Actions → rsync → `scripts/deploy.sh` | 로컬/러너에서 ARM64 tar 빌드 → Bastion 포트포워딩 → `release.sh` (drain·180초·롤링) |

## 1. 먼저 결정할 것 (이게 전부다)

1. **도메인·Cloudflare.** IaC는 Cloudflare가 앞에 있다고 가정한다(443은 Cloudflare IP 대역만, `CF-Connecting-IP`로 실제 IP, Origin CA 인증서). sslip.io로는 못 간다 — LB에 올릴 인증서를 sslip.io 이름으로 받을 수 없다(Let's Encrypt가 sslip.io를 발급 차단).
   - **권장:** 회사 도메인 서브도메인 1개 (예 `photoguard.node-corp.com`)를 Cloudflare 무료 플랜에 올린다. 사진지킴이 화면+API가 같은 호스트, 가상 알림장은 `demo.photoguard.node-corp.com`.
   - 대안(Cloudflare 없이): `origin_ingress_cidrs=["0.0.0.0/0"]`, nginx `real_ip_header X-Forwarded-For`, 인증서는 certbot DNS-01로 받아 LB에 수동 등록(90일마다). 가능하지만 운영 부담이 늘어 비권장.
2. **무료 한도.** (2026-10-18 재정정: 사용자가 PAYG 전환 → 유료 테넌시 무료분 **월 3,000 OCPU·h/18,000 GB·h = 상시 4 OCPU/24 GB** 적용, 공식 가격표 확인. 결정: **4대 그대로(`ha`, backend×2 + db primary/standby) = 4/24·200 GB로 무료분과 일치**. 가상 알림장은 다른 OCI 계정의 별도 인스턴스. 기존 VM은 이전 뒤 삭제. 토폴로지 변수·데모 호스트 옵션은 제거.) 이전 판단(Free Tier 기준): A1 Always Free는 테넌시당 **월 1,500 OCPU·h / 9,000 GB·h = 상시 2 OCPU / 12 GB**(공식 문서: "All tenancies get the first 1,500 OCPU hours and 9,000 GB hours per month"). 현재 VM(2/12)이 **이미 한도 전부**를 쓰고 있어 어떤 노드를 추가해도 Free Tier 계정이면 생성 거부, PAYG면 과금(체험 크레딧이 남은 동안만 0원). 0원을 유지하려면 **새 2대(backend1+db1)가 기존 VM을 대체**해야 하고, 가상 알림장은 A1 밖(Always Free AMD `VM.Standard.E2.1.Micro` 2대 중 1대)으로 옮긴다. 아래 선택지는 정정 전 기준:
   - **A. 2대 토폴로지(권장, 대회용):** backend1 + db1만(2/12) + 현재 VM(2/12)에 가상 알림장만 남김 = 4/24. standby·2번째 backend는 포기(README의 HA 서술은 "확장 시"로 고침). IaC에 `topology = "demo"|"ha"` 변수 추가(compute.tf `local.nodes` 필터, test 1건 보강).
   - B. 4대 그대로 + 현재 VM 삭제: 가상 알림장이 갈 곳이 없어져 LB 호스트 라우팅·demo 전용 compose를 IaC에 추가해야 함(작업 큼).
   - C. 유료 허용: 그대로 apply. 한도 상향 신청 필요할 수 있음.
3. **프론트 서빙.** 세션 URL이 `ALLOWED_ORIGINS[0]/#/s/<token>`이고 FE는 `/api/...`를 상대경로로 부르므로 **FE와 API는 같은 오리진**이어야 한다. nginx 템플릿에 `location / { root /srv/fe; try_files $uri /index.html; }` + `/index.html no-cache` + CSP 헤더(현재 Caddyfile 값 그대로)를 넣고, FE dist는 `deploy.sh`가 이미지 tar와 함께 `connect.sh backend1 'tar -x -C /opt/photoguard/fe'`로 밀어 넣는다. (Cloudflare Pages 분리는 오리진이 갈라져 세션 URL·CORS·CSP를 다 바꿔야 하므로 제외.)
4. **배포 주체.** Bastion은 허용 IP(`admin_cidrs`)가 고정이어야 한다. GitHub 호스티드 러너는 IP가 바뀌므로 **당분간 노트북에서 수동 배포**(명령 2줄, 약 10분). 자동화하려면 현재 VM에 self-hosted runner를 두는 것이 가장 싸다.

## 2. 단계별 작업 (결정 후 기준, 합계 약 1.5일)

| 단계 | 할 일 | 산출·검증 |
|---|---|---|
| 0. 준비 (0.5h) | OCI 콘솔 사용자 API Key → `oci setup config`; `brew install oci-cli`; Cloudflare에 도메인 등록, Origin CA 인증서 PEM 발급(저장소 밖) ; `ssh-keygen -f ~/.ssh/photoguard`; `terraform.tfvars` 작성(`admin_cidrs`=내 공인 IP/32, `api_hostname`, `allowed_origins=["https://photoguard.…"]`) | `terraform plan`에서 리소스 수·OCPU 합계 확인 |
| 1. IaC 손질 (3h) | ① `topology` 변수(2대/4대) ② nginx 템플릿에 FE 정적 서빙 + CSP ③ `deploy.sh`에 FE dist 전송 ④ `templates/__pycache__` 제거·`.gitignore`에 추가 ⑤ README의 "기존 Cloudflare·프론트 유지" 문구를 실제 구성으로 수정 | `terraform fmt/validate/test`, `tests/runtime.sh` |
| 2. 이미지 (0.5h) | 이 Mac이 arm64라 네이티브 빌드: `./infra/oci/scripts/build-image.sh $(git rev-parse --short=12 HEAD)`. `requirements.lock`은 해시 992개(arm64 휠 포함)라 `--require-hashes` 통과 예상 — 첫 빌드로 확인 | tar 생성, `docker run … python -m app.cli --help` |
| 3. apply (1h + IAM 전파 대기) | `terraform apply` → `connect.sh db1 sudo cloud-init status --wait` → bootstrap-ready 확인 | 4(또는 2)대 private, LB public IP 출력 |
| 4. 첫 배포 (0.5h) | `deploy.sh photoguard-<tag>.tar photoguard:<tag>` (db1 migrate → backend 롤링) → Cloudflare A 레코드를 LB IP로, SSL **Full (strict)** | `curl https://<host>/api/v1/health`, 브라우저로 FE 로드 |
| 5. 제휴사 재등록 (0.5h) | pepper·`SECRETS_KEY`가 Vault에서 새로 나므로 **기존 `pk_…` 키는 전부 무효** → db1에서 `create-partner --env live --callback https://demo…/api/photoguard/callback --return https://demo…/photoguard/return`. 세션 원장은 보존기간 90일짜리 임시 데이터라 **이전 안 함** | 알림장 서버 `.env`의 `PHOTOGUARD_API_BASE`·키·웹훅 비밀 교체 후 E2E(앨범 단체 + 알림장 1:1) |
| 6. 현재 VM 정리 (0.5h) | `be` compose 중지, Caddy는 가상 알림장 사이트만 남김(`/api`→demo-host). 토폴로지 A면 VM 유지, B/C면 삭제 | smoke.py 실서버 1회, 구성도·README·`docs/평가기준.md` 갱신 |

**끊김 최소화 순서:** 새 환경을 먼저 완전히 띄우고 E2E까지 확인한 뒤, 알림장 `.env`만 새 API로 바꾼다. 되돌리려면 그 `.env`만 원복하면 된다(구 환경은 6단계 전까지 그대로 둔다).

## 3. 앱·레포 쪽 바꿀 것 (작음)

- `infra/oci/templates/nginx.conf`: FE 정적 서빙 블록, `/index.html` no-cache, CSP·X-Robots-Tag(현재 Caddyfile과 동일 값). 현재 nginx는 `/`를 404로 막고 있어 그대로면 세션 URL이 열리지 않는다.
- `infra/oci/scripts/deploy.sh`: FE dist tar 전송 1줄 + `photo-guard-fe` 빌드 산출물 경로 인자.
- `.github/workflows/ci.yml` `deploy` job: OCI 전환 시점에 **비활성**(README 지침). CI의 검사(pytest/bandit/semgrep/pip-audit)는 그대로.
- `docs/구성도/build_arch.py`: LB·Vault·Bastion·private subnet 반영한 구성도 재생성(발표·제출용).
- 코드 변경 없음. (`--forwarded-allow-ips 172.30.250.10`, `ALLOWED_ORIGINS` 첫 항목 = FE 오리진, 모두 현재 설계대로.)

## 4. 리스크·주의

- **A1 재고:** 오사카 리전 A1 생성 실패("Out of capacity")가 잦다. `availability_domain` 지정·재시도, 안 되면 토폴로지 A로 대수 축소.
- **Vault·Bastion 비용:** Vault(DEFAULT 타입)·Bastion·Flexible LB 10 Mbps는 Always Free 범위지만 Secret 버전 수·LB 1개 제한을 넘기지 않게 한다. 콘솔 Cost Analysis로 첫 주 확인.
- **state에 비밀 포함:** `terraform.tfstate`에 DB 비밀번호·TLS 키가 평문. 노트북 로컬·암호화 디스크에만 두고 공유·CI 업로드 금지(README 동일). 제출 `git archive`에는 들어가지 않음(`.gitignore` 반영됨 — 아직 커밋 전).
- **키 무효화:** 5단계대로 제휴사 키 재발급 필수. `smoke.py`가 만드는 시험 제휴사도 새 환경에서 다시 만든다.
- **standby는 백업이 아님:** 토폴로지 A/B 어느 쪽이든 PITR·스냅샷 없음. 원장이 임시 데이터라 대회 범위에선 수용.
- **시점:** 기능 동결 10/19·제출 10/30·진단 11/2–4. 인프라 이전은 기능 코드를 안 건드리지만 **배포 URL이 바뀌는 작업**이라 제출 직전엔 피한다. 권장 창: ① 결정이 이번 주에 나면 10/15–16에 올리고 남은 2주를 새 URL로 검증, ② 아니면 진단 뒤 11/5–11/14(현장 발표 11/18 전)에 올린다. 두 창 사이(10/19–11/4)엔 손대지 않는다.

## 5. 지금 바로 할 수 있는 것 (결정과 무관)

1. `infra/`·`.gitignore` 변경을 커밋(현재 untracked). `templates/__pycache__`는 지우고 ignore.
2. `build-image.sh`로 ARM64 이미지 1회 빌드해 `--require-hashes`·기동 확인.
3. 토폴로지 변수·nginx FE 블록·deploy.sh FE 전송을 미리 구현(apply 없이 `terraform test`·`runtime.sh`로 검증 가능).
