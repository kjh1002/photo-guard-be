# PhotoGuard OCI IaC

현재 저장소의 **단일 API·사진 비저장** 구현에 맞춘 운영형 인프라다. 고객에게 Docker 모듈만 전달하는 설치형 배포와는 별개다.

## 이 프로젝트 적용 메모 (2026-10-14, `docs/개발/06_OCI_이전계획.md`)

- 도메인 **`photo-guard.cloud`**(가비아 등록, Cloudflare DNS). 사진지킴이 화면 + API = `https://photo-guard.cloud` (같은 오리진이어야 한다 — 세션 URL이 `ALLOWED_ORIGINS[0]/#/s/…`, 화면은 `/api`를 상대경로로 호출). 제휴사 데모(가상 알림장)는 **기존 VM에 그대로** 두고 `demo.photo-guard.cloud`(DNS only)로 연결한다 — 이야기상으로도 "다른 회사 서버"다.
- 화면 정적 파일은 api 노드의 nginx가 `/opt/photoguard/fe`(→ `/srv/fe`)에서 서빙한다. `deploy.sh`에 `FE_DIST=<photo-guard-fe/dist>`를 주면 이미지와 함께 올린다. 캐시·CSP·X-Robots-Tag는 기존 Caddyfile과 같은 값.
- **규모는 4대 고정**(backend×2 + db primary/standby, 각 1 OCPU/6 GB·부트 50 GB) = A1 4 OCPU/24 GB·블록 200 GB. **유료(PAYG) 테넌시의 A1 무료분(월 3,000 OCPU·h/18,000 GB·h = 상시 4/24)과 무료 블록 200 GB에 정확히 맞는다**(2026-10-18 공식 가격표·문서 확인, R10; Free Tier 미전환 테넌시는 1,500 OCPU·h = 2/12뿐). 기존 VM(2/12·45 GB)은 이전 뒤 삭제해야 한도 안에 든다(겹치는 동안 초과분 시간 과금, 하루 약 $1). 볼륨 여유가 0이라 노드 교체 시 남는 보존 볼륨(`preserve_boot_volume`)은 바로 지운다.
- 가상 알림장(제휴사 데모)은 **다른 OCI 계정**의 별도 인스턴스에서 운영한다 — 이 스택에 포함하지 않는다.
- 비밀(pepper·`SECRETS_KEY`)이 Vault에서 새로 나므로 **기존 `pk_…` 제휴사 키는 전부 무효** → 배포 후 db1에서 `create-partner`로 재발급하고 알림장 서버 `.env`를 바꾼다. 세션 원장은 보존기간 있는 임시 데이터라 이전하지 않는다.
- 배포는 당분간 노트북에서 수동(Bastion이 `admin_cidrs` 고정 IP만 허용). GitHub Actions의 기존 서버 배포 job은 전환 시점에 끈다.

OCI 인증정보 + 아래 필수 설정을 준비하면 `terraform apply`로 인프라/DB를 만들고, 배포 스크립트로 API를 올린다. OCI API Key는 클라우드 제어 권한이며, 서비스 이용자에게 발급하는 `pk_…` API 키와 다르다.

## 생성되는 구성

```mermaid
flowchart LR
  CF[기존 Cloudflare] -->|HTTPS 443| LB[OCI Flexible LB · 10 Mbps]
  LB --> B1[backend1 · API + nginx]
  LB --> B2[backend2 · API + nginx]
  B1 & B2 --> D1[db1 · PostgreSQL primary + Redis primary]
  D1 -->|비동기 복제| D2[db2 · PostgreSQL standby + Redis replica]
  V[Vault · 역할별 Secret] -.Instance Principal.-> B1 & B2 & D1 & D2
  A[운영자] --> BA[Bastion · 만료되는 SSH 세션]
  BA --> B1 & B2 & D1 & D2
```

- A1 1 OCPU / 6 GB × 4대, boot volume 50 GB씩. 한 AD의 FD1/FD2에 분산.
- VM은 모두 private. LB만 public, 443은 Cloudflare IPv4 대역만 허용한다.
- VCN, public/app/data subnet, NSG, IGW/NAT/Service Gateway, Bastion.
- LB TLS 종료 → 내부 nginx:8080 → API:8000. DB/Redis는 VCN 내부 인증 연결이며 이 구간의 TLS는 별도 구성하지 않았다.
- Vault DEFAULT + SOFTWARE AES key, 역할별 Secret 3개, Instance Principal 권한 분리. 백엔드에는 migration 관리자 비밀번호를 주지 않는다.
- PostgreSQL streaming replication, Redis 메모리 복제. Redis RDB/AOF 비활성화.
- LB 오류 로그 30일. `alarm_topic_ocid` 지정 시 노드 CPU 알람. 앱 로그는 로컬 Docker 로그다. OCI Audit는 기존 서비스 정책을 따르며, Cloud Guard 테넌시 전역 설정은 건드리지 않는다.
- Object Storage / Queue(DLQ 포함) / Email Delivery는 기본 미생성. 활성화해도 현재 앱에 저장·큐·메일 기능이 자동으로 추가되는 것은 아니다.

**4 OCPU / 24 GB, 200 GB, 10 Mbps는 이 구성의 자원 총량이다 — PAYG 테넌시 무료분과 같다.** 기존 자원까지 포함한 테넌시 한도, 홈 리전, 무료 적용 여부와 선택 서비스 비용은 본인 OCI 콘솔에서 확인한다. A1 재고 부족 시 생성이 실패할 수 있다. 이 코드는 무료 과금 상한을 보장하지 않는다.

## 1. 인증·입력 준비

필요 도구: Terraform >= 1.9, OCI CLI, Docker+Buildx, Bash, jq, OpenSSH. Provider 버전은 `.terraform.lock.hcl`로 고정했다. SSH는 Bastion port forwarding을 사용해 Oracle Cloud Agent의 SSH plugin을 요구하지 않는다.

`oci setup config`로 로컬 `~/.oci/config`를 생성한다. OCI 콘솔 사용자 API Keys에 공개키가 등록되어 있어야 한다.

```ini
[DEFAULT]
user=ocid1.user.oc1..YOUR_USER
fingerprint=YOUR_API_KEY_FINGERPRINT
key_file=/absolute/path/to/oci_api_key.pem
tenancy=ocid1.tenancy.oc1..YOUR_TENANCY
region=ap-osaka-1
```

Terraform 실행 주체에는 대상 compartment의 Compute/Network/LB/Vault/Bastion/Logging 관리와 테넌시 dynamic-group·IAM policy 생성 권한이 필요하다. IAM은 홈 리전을 자동 조회해 생성한다. 선택 서비스를 켜면 해당 관리 권한도 필요하다. 제한된 CI 계정에는 인프라 생성 권한 대신 Bastion 세션 관리, LB backend 수정/health 조회 권한만 부여하고 별도로 보호한 state 접근을 설정한다.

```bash
ssh-keygen -t ed25519 -f ~/.ssh/photoguard
cd infra/oci
cp terraform.tfvars.example terraform.tfvars
chmod 600 terraform.tfvars
```

`terraform.tfvars`에서 바꿀 값:

| 입력 | 용도 |
|---|---|
| `tenancy_ocid`, `compartment_ocid` | 기존 테넌시/compartment |
| `oci_profile`, `region` | OCI 인증 profile / 배포 리전 |
| `ssh_public_key_path` | 위 SSH 키의 `.pub` 파일 |
| `admin_cidrs` | 운영자 또는 CI runner의 **공인 egress IP/32** |
| `api_hostname` | API 도메인 |
| `allowed_origins` | 기존 프론트엔드 HTTPS 주소. 첫 항목으로 세션 URL 생성 |
| `tls_certificate_path`, `tls_private_key_path` | API 도메인의 Cloudflare Origin 인증서 또는 공인 인증서 PEM |

Cloudflare SSL/TLS → Origin Server에서 인증서를 발급받아 로컬 파일로 저장한다. 인증서 SAN에 `api_hostname`이 포함돼야 한다. PEM/개인키 파일은 저장소 밖에 둔다. 인증서 체인이 필요하면 `tls_ca_certificate_path`도 지정한다. API 키만으로 도메인 소유권·기존 인증서를 추론할 수는 없다.

VCN은 `10.42.0.0/16` 고정이다. 기존 VCN과 피어링할 계획이면 겹치지 않는지 먼저 확인한다. Docker 내부는 `172.30.250.0/24`다.

## 2. 인프라 생성

```bash
terraform init
terraform fmt -check -recursive
terraform validate
terraform test                 # 모두 mock: 실제 OCI API 호출/리소스 생성 없음
terraform plan -out=deploy.tfplan
terraform apply deploy.tfplan
terraform output cloudflare_dns
```

기존 리소스를 자동으로 인수하거나 기존 인스턴스를 재활용하지 않는다. 이 구성은 새 VCN/VM 4대를 만든다. 이미 4 OCPU/24 GB를 사용 중이면 이를 그대로 추가 생성하면 총량이 늘어난다. 기존 노드에 적용하려면 import만으로 끝내지 말고 private subnet·cloud-init·데이터 이전 계획을 별도 검토한다.

**state/plan에는 생성된 비밀번호와 TLS 개인키가 들어간다.** `sensitive` 표시는 암호화가 아니다. `.tfvars`, state, plan, `.terraform`, 이미지 tar는 Git에서 제외했다. 로컬 state는 암호화된 디스크와 제한된 파일 권한으로 보관한다. 팀/CI 적용 전에는 잠금·암호화·권한 통제를 갖춘 remote backend(예: HCP Terraform)를 먼저 구성한다. state를 CI artifact로 업로드하지 않는다.

`apply` 성공은 cloud-init/앱 배포 완료를 뜻하지 않는다. IAM 전파가 지연되면 bootstrap 서비스가 30초 간격으로 재시도한다.

```bash
export SSH_KEY="$HOME/.ssh/photoguard"
./scripts/connect.sh db1 sudo cloud-init status --wait
./scripts/connect.sh db1 sudo systemctl status photoguard-bootstrap --no-pager
./scripts/connect.sh db2 sudo systemctl status photoguard-bootstrap --no-pager
./scripts/connect.sh backend1 sudo test -f /opt/photoguard/.bootstrap-ready
./scripts/connect.sh backend2 sudo test -f /opt/photoguard/.bootstrap-ready
```

문제가 있으면 `connect.sh NODE sudo journalctl -u photoguard-bootstrap -n 50 --no-pager`로 확인한다. SSH 첫 접속은 TOFU로 키를 기록하며 이후 변경은 거부한다. 엄격한 환경에서는 `.sessions/known_hosts`를 사전에 검증한 키로 채운다. 최초 Ubuntu 패키지 설치 실패는 cloud-init 로그를 확인해야 한다.

## 3. 같은 이미지로 API 배포

저장소 루트에서 기존 CI 검사를 통과한 커밋을 빌드한다. OCI A1은 ARM64이므로 x86 전용 이미지는 실행되지 않는다.

```bash
# repository root
TAG=$(git rev-parse --short=12 HEAD)
./infra/oci/scripts/build-image.sh "$TAG"
export SSH_KEY="$HOME/.ssh/photoguard"
FE_DIST=../photo-guard-fe/dist ./infra/oci/scripts/deploy.sh \
  "infra/oci/artifacts/photoguard-$TAG.tar" "photoguard:$TAG"   # FE_DIST 생략 시 화면 파일은 그대로
```

배포 순서: db1에서 일회성 migration → backend1 drain/180초 대기/이미지 로드/DB·Redis 검사/기동/LB 정상 확인 → backend2 동일 절차. backend 실패 시 다음 노드를 배포하지 않으며 실패 노드는 drain 상태로 남긴다. 컨테이너 기동 실패 시 이전 태그 복구를 시도하지만, DB 스키마 migration은 자동 롤백하지 않는다. 운영 migration은 이전 앱과 호환되게 작성한다.

OCIR은 사용하지 않는다.

**자동 배포(2026-10-21 가동):** db2(standby)에 GitHub self-hosted runner 2개(`db2-be`, `db2-fe`, 라벨 `oci-deploy`)가 systemd로 돈다.
밖에서 들어오는 길 없이 러너가 GitHub로 나가는 연결만 맺어 작업을 받고, `ci.yml`의 `deploy` job이 **수동 실행(workflow_dispatch)** 때만
러너 안에서 네이티브 ARM64 빌드 → `DEPLOY_FROM_RUNNER=1 deploy.sh`(노드 직접 ssh, Instance Principal로 LB drain, `deployment.json`)를 실행한다.
Free 플랜이라 환경 보호 규칙(승인자)은 못 쓰고 "Run workflow" 버튼이 승인 게이트다. 러너 권한은 `runner.tf`(db2→노드 22, standby 동적 그룹 →
LB `use`)뿐이고 러너 SSH 키는 db2에서만 생성·보관한다(`/home/runner/.ssh`, 노드 `authorized_keys`에 공개키). `oci` CLI는 `/home/runner/oci` venv(`/usr/local/bin/oci` 링크).
FE는 photo-guard-fe 레포의 `deploy` job이 dist를 backend 노드 `/opt/photoguard/fe`에 제자리로 푼다. 아래 노트북 절차는 폴백이다. runner에는 동일 Terraform state 접근, OCI profile, SSH 키가 필요하다. **Bastion 허용 IP를 고정할 수 있는 runner**를 사용하고 배포 concurrency를 1로 설정한다. 현재 `.github/workflows/ci.yml`의 기존 서버 배포는 수정하지 않았으므로, OCI로 전환할 때 기존 배포 job을 함께 실행하지 않도록 전환한다. OCI 인증·state를 등록하지 않은 채 새 서버에 자동 배포하도록 만들지는 않았다.

## 4. 기존 Cloudflare 연결

`terraform output cloudflare_dns`의 A 레코드 값으로 **`photo-guard.cloud` A 레코드의 origin만 변경**한다(지금은 기존 VM `203.0.113.38`을 가리킨다). `demo.photo-guard.cloud`는 기존 VM 그대로(DNS only). proxy를 켜고 SSL/TLS를 **Full (strict)**로 설정한다. 기존 Cloudflare Load Balancer를 사용하는 경우 A 레코드 대신 해당 pool origin을 OCI LB IP로 바꾼다. WAF/Turnstile/Access/R2 정책은 이 Terraform에서 수정하지 않는다. 캐시는 API 경로를 제외하고, Access 정책이 있다면 파트너 서버 호출/헬스체크 허용을 맞춘다.

```bash
curl --fail https://api.example.com/api/v1/health
```

`/health`는 liveness 검사다. DB/Redis 전체 가용성을 보증하지 않는다. 실제 제휴사 등록 → 세션 생성 → 사진 처리 흐름까지 시연 계정으로 확인한다. 파트너 등록은 db1에서 `docker run --rm --network host --env-file /opt/photoguard/.env IMAGE python -m app.cli create-partner ...`로 수행하며, 반환 키를 CI 로그에 남기지 않는다. 현재 프론트엔드·Turnstile 통합 방식은 기존 배포를 유지한다.

## 운영·변경 주의점

- **보안점검 2026-10-21 수동 적용(기존 노드 4대, cloud-init은 최초 부팅에만 돌기 때문)** — Bastion으로 각 노드에서 `sudo`로:
  1. 컨테이너→IMDS 차단: `iptables -C DOCKER-USER -d 169.254.169.254 -j DROP 2>/dev/null || iptables -I DOCKER-USER 1 -d 169.254.169.254 -j DROP; netfilter-persistent save`
     검증(backend): `docker compose -f /opt/photoguard/compose.yaml exec api python -c "import urllib.request as u;print(u.urlopen(u.Request('http://169.254.169.254/opc/v2/instance/',headers={'Authorization':'Bearer Oracle'}),timeout=3).status)"` → 타임아웃이어야 한다(전엔 200).
  2. 배포 전용 계정: `useradd -m -s /bin/bash deploy; install -d -m 700 -o deploy -g deploy /home/deploy/.ssh; echo '<db2 runner 공개키>' > /home/deploy/.ssh/authorized_keys; chown deploy:deploy /home/deploy/.ssh/authorized_keys; chmod 600 /home/deploy/.ssh/authorized_keys`
     sudoers: `install -m 0440 templates/sudoers-deploy /etc/sudoers.d/deploy && visudo -cf /etc/sudoers.d/deploy`, 스크립트: `install -D -m 0755 templates/push-fe.sh /opt/photoguard/bin/push-fe.sh`
     (backend 노드만 push-fe.sh 가 쓰이지만 네 노드 모두 같은 파일을 둔다.) 적용 후 러너(db2)에서 `ssh deploy@<ip> sudo /opt/photoguard/release.sh x` 가 "image tag required"가 아니라 정상 인자 검사로 끝나는지, `sudo ls` 는 거부되는지 확인한다.
  3. nginx 템플릿 변경(absolute_redirect·COOP·CSP map·`= /api`)은 `nginx.conf` 를 backend 두 대의 `/opt/photoguard/nginx.conf` 에 복사하고 `docker exec photoguard-nginx-1 nginx -c /etc/photoguard/nginx.conf -s reload`.

- **DB 두 대는 읽기·쓰기 서버 두 대가 아니다.** 앱은 db1에 쓰며 db2는 비동기 standby다. 자동 failover/Sentinel/Patroni는 없다. 복제는 백업도 아니다.
- 장애 전환은 트래픽 중지 → 기존 primary fencing(완전 중지) → standby 복제 상태/데이터 손실 범위 확인 → PostgreSQL promote / Redis `REPLICAOF NO ONE` → API Vault secret의 DB/Redis endpoint 변경 → 백엔드 secret 재수신·재기동 순으로 운영자가 수행한다. 기존 primary를 동시에 writable로 재시작하지 않는다. 기존 primary 재가입은 새 primary 기준으로 재동기화한다. IaC에는 원래 db1 endpoint가 남으므로 코드도 수정한 후 plan을 검토해야 한다.
- WAL 256 MB 보존, replication slot 없음. 장기 단절로 WAL이 사라지면 standby를 재시드해야 한다. 무제한 WAL 증가를 막는 시연용 설정이다.
- PostgreSQL 데이터는 boot volume의 Docker volume에 저장한다. VM에는 `prevent_destroy`, `preserve_boot_volume=true`를 적용했다. 삭제/교체는 백업·복구 검증 후 보호를 명시적으로 변경해야 한다. 남겨진 boot volume은 계속 용량/비용을 차지할 수 있다. `docker compose down -v`를 운영에서 실행하지 않는다.
- Secret 회전은 `.env` 자동 갱신이나 DB 비밀번호 변경을 대신하지 않는다. DB 실제 비밀번호 변경과 Vault/백엔드 업데이트를 함께 계획한다. Pepper/암호화 키를 임의로 재생성하면 기존 API 키·암호화 데이터가 사용할 수 없게 된다.
- cloud-init은 최초 부팅용이다. Terraform의 metadata 변경만으로 이미 실행된 컨테이너/파일이 갱신되지는 않는다. 템플릿 수정 배포는 Bastion으로 파일을 반영하고 서비스를 재시작하거나 새 노드로 교체한다. 무심코 DB를 재생성하지 않는다.
- 보존기간 지난 session 삭제(`app.cli purge-sessions`)는 db1의 `photoguard-purge.timer`로 매일 UTC 03:30 이후 실행한다. 첫 이미지 배포 후 활성 작업이 가능하며, failover 시 새 primary로 timer도 옮긴다. 백업/PITR·외부 모니터링·인증서 만료 알림·자동 장애복구는 이 시연 기본 구성에 포함하지 않는다.
- `enable_email=true`는 domain/DKIM/sender만 만든다. 출력된 DKIM CNAME을 Cloudflare DNS-only로 등록하고 SPF/DMARC와 발송 한도를 확인해야 한다. SMTP 자격증명·메일 발송 앱 코드는 별도다.
- optional bucket/queue는 OCI 기본 관리형 암호화를 사용한다. 앱의 instance group에는 이들 리소스 접근 권한을 기본으로 주지 않았다. 앱 기능을 추가할 때 해당 리소스로 한정한 권한도 추가한다.

## 검증

```bash
terraform -chdir=infra/oci validate
terraform -chdir=infra/oci test
./infra/oci/tests/runtime.sh
```

runtime 시험은 별도 Docker 프로젝트/네트워크(`10.231.253.0/24`, 로컬에서 미사용이어야 함)/임시 볼륨에서 primary·standby를 띄워 PostgreSQL 쓰기 복제와 standby 상태, Redis 복제, nginx 문법을 확인하고 종료 시 정리한다. 실제 OCI 재고·서비스 한도·IAM 전파·Cloudflare 도메인·실클라우드 연결은 본인 계정에서 첫 apply 후 검증해야 한다.

참고: [OCI Terraform Provider](https://docs.oracle.com/en-us/iaas/tools/terraform-provider-oci/latest/), [Bastion CLI](https://docs.oracle.com/en-us/iaas/tools/oci-cli/latest/oci_cli_docs/cmdref/bastion/session/create-port-forwarding.html), [Cloudflare IP 목록](https://www.cloudflare.com/ips-v4/), [Origin CA](https://developers.cloudflare.com/ssl/origin-configuration/origin-ca/).


### nginx 설정 단일화 (2026-10-29) — 기존 노드 1회 수동 반영
nginx 설정은 레포 `deploy/nginx.conf` 한 파일이고 운영 차이는 `templates/realip.conf` 조각뿐이다. 새 노드는 cloud-init이
`/opt/photoguard/nginx/{nginx.conf,realip.conf}`로 받고, 이후 변경은 `deploy.sh`가 `push-nginx.sh`(nginx -t 통과 시 교체·reload)로 반영한다.
cloud-init 메타데이터는 `ignore_changes`라 **이미 떠 있는 api 노드(backend1·backend2)는 Bastion으로 한 번 손으로 맞춘다**:
`templates/api.compose.yaml`을 `/opt/photoguard/compose.yaml`(0600)에, `templates/push-nginx.sh`를 `/opt/photoguard/bin/`(0755)에,
`templates/sudoers-deploy`를 `/etc/sudoers.d/deploy`(0440, `visudo -c`)에 복사하고 `mkdir /opt/photoguard/nginx` 뒤
`deploy/nginx.conf`·`templates/realip.conf`를 넣은 다음 `docker compose --env-file .env --env-file release.env up -d`
(nginx 컨테이너가 디렉터리 마운트·비루트로 재생성된다). 그 전까지는 `deploy.sh`의 push-nginx 단계가 sudoers에 막혀 실패한다.
