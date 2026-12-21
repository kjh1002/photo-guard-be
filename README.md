# 우리반 사진지킴이 — Backend

> **공개용 사본입니다.** 원본은 대회 팀의 비공개 레포입니다. 서버 주소·클라우드 식별자는 예시 값으로 바꿨고, 커밋 내역은 메시지 표기를 통일했습니다(커밋 단위·날짜·작성자는 원본 그대로). 화면 예시 사진은 AI로 만든 가상 인물입니다. 외부 기관이 발간한 가이드 PDF와 제출용 PDF는 뺐고, 그 파일만 바꾼 커밋 3개도 함께 빠졌습니다.

구성: [Backend](https://github.com/kjh1002/photo-guard-be) · [Frontend](https://github.com/kjh1002/photo-guard-fe) · [제휴사 데모](https://github.com/kjh1002/photo-guard-demo-host) · 2인 팀(kjh1002 백엔드·인프라·보안, naooung 화면·비가시 표식·얼굴 탐지 개선)

## 맡은 일

- **사진을 저장하지 않는 구조로 만들었습니다.** 제휴사 서버가 세션을 만들면 교사가 우리 화면에서 얼굴을 가리고, 서버는 가린 사진을 제휴사로 바로 넘깁니다. 원본도 결과물도 우리 쪽에 남지 않습니다.
- **결과를 보내는 길이 공격 통로가 되지 않게 했습니다.** 제휴사가 등록한 콜백 주소를 접속하는 순간에 다시 검사해 내부망을 찌르지 못하게 하고, 결과에는 서명을 붙입니다. API 키는 등록한 서버 IP에서만 쓸 수 있습니다.
- **운영 환경을 코드로 만들었습니다.** 로드밸런서, 접속용 Bastion, 백엔드 2대, DB 2대를 Terraform으로 구성했고, 롤링 배포 시간을 7.5분에서 약 2.5분으로 줄였습니다.
- **검토받은 내용을 판단과 함께 남겼습니다.** 설계와 코드를 단계마다 교차 검토하고, 지적마다 수용·부분수용·반박 중 무엇으로 판단했는지를 [docs/개발/리뷰로그.md](docs/개발/리뷰로그.md)에 적었습니다.

---

알림장·학급 사진 속 아이 보호 필터. 2026 제13회 SW 개발보안 경진대회 트랙 A 출품작 (퍼플팀).

**PG 결제창 방식의 가림 처리 게이트웨이**: 제휴사(알림장) 서버가 세션을 만들고 교사를 우리 화면으로 보내면, 교사가 가림·검수한
사진과 노출 아동 목록·검수 기록을 제휴사 서버로 직접 전달한다. 사진은 우리 쪽 어디에도 저장하지 않는다 (설계: `docs/개발/04_외부API_설계.md`).
이전 참조 앱(로그인·앨범·동의 관리)은 태그 `v0-reference-app`에 보존.

- Frontend: [photo-guard-fe](https://github.com/kjh1002/photo-guard-fe)
- 제휴사 연동: **[docs/연동가이드.md](docs/연동가이드.md)**

## 스택
Python 3.12 · FastAPI · SQLAlchemy · PostgreSQL(처리 원장) · Redis(세션 스냅샷, 영속화 없음) · Pillow 13 (MIT-CMU) · numpy 2.5 (BSD-3, 비가시 표식)

```
app/services/api.py     단일 API 앱: 서버 간(Bearer) 3개(세션 생성·상태 조회·출처 조회) + 브라우저(X-Session-Token) 3개 엔드포인트
app/core/auth.py        인증 의존성 2개 (require_partner / require_session) — 모든 라우트가 정확히 하나를 선언
app/core/app_factory.py 보안 헤더·본문 상한·고정 오류 응답·경로 템플릿 로그·기동 시 라우트 인증 검사
app/core/sessions.py    상태 원장(조건부 UPDATE 전이)·Redis 스냅샷·복귀 URL
app/core/upload.py      완료 업로드 수신 방어 (스풀 메모리, 30초 기한, 슬롯)
app/core/webhook.py     결과 전달: 서명, 접속 시점 SSRF 검사, 고정 IP + 원래 호스트명 TLS
app/core/jobs.py        이미지 정규화·표식 추출 격리 프로세스 / photoguard/image.py 검증·정규화 / photoguard/invisible.py 비가시 표식
app/cli.py              migrate · create-partner · rotate/revoke-partner-key · rotate-webhook-secret · suspend-partner · set-partner-ips/urls · purge-sessions · trace
scripts/wm_bench.py     비가시 표식 측정 (기획서 2.7 기준) → docs/개발/워터마크_측정.md
docs/examples/receiver_example.py  제휴사 수신 예제 (연동가이드 §4와 동일, tests/test_guide_receiver.py가 실제 송신기와 왕복 시험)
```

## 실행
Docker가 필요합니다.

```bash
./scripts/gen-env.sh                      # 비밀값을 무작위 생성해 .env 작성 (커밋·제출 금지). COMPOSE_FILE·FE_DIST·시험 제휴사 허용도 여기에
(cd ../photo-guard-fe && npm ci && npm run build)   # 화면 정적 파일 → .env 의 FE_DIST (nginx 가 /srv/fe 로 서빙)
docker compose up -d postgres redis
set -a; . ./.env; set +a
PG_ADMIN_URL="postgresql+psycopg://$POSTGRES_USER:$POSTGRES_PASSWORD@127.0.0.1:5432/$POSTGRES_DB" \
  .venv/bin/python -m app.cli migrate     # 스키마·역할별 권한
docker compose up -d --build              # nginx(:8080, 화면 + /api) + api   ← .env를 source한 셸에서 실행하지 말 것 (따옴표 손실)
```
`compose.yaml`은 운영 노드와 같은 모양(api·nginx 하드닝, 포트 비공개)이고, PostgreSQL·Redis 컨테이너와 localhost 포트는
`compose.dev.yaml`이 덧붙인다(.env 의 `COMPOSE_FILE`). nginx 설정 `deploy/nginx.conf`는 운영과 한 파일이며 환경 차이는
`realip.conf` 조각뿐이다 (로컬 `deploy/realip.conf` = 비어 있음, 운영 `infra/oci/templates/realip.conf`).
제휴사 등록(테스트용 예):
```bash
PG_CLI_URL="postgresql+psycopg://svc_cli:$SVC_CLI_DB_PASSWORD@127.0.0.1:5432/$POSTGRES_DB" \
  .venv/bin/python -m app.cli create-partner --name 테스트알림장 --env test \
  --callback http://host.docker.internal:9000/photoguard/result --return http://localhost:8080/return
```

## 점검
```bash
./scripts/check.sh      # pytest(시험 전용 DB) → bandit → semgrep → pip-audit
PG_CLI_URL=... .venv/bin/python scripts/smoke.py http://localhost:8080   # compose 스택 전체 흐름 (가짜 제휴사 수신처 포함)
```
- 시험은 매번 테이블을 비우므로 `PG_TEST_DB=photoguard_tN`(시험 전용 DB)을 반드시 지정합니다. 모델 변경 뒤에는 시험 DB를 지우고 다시 `migrate`.
- 스모크의 콜백 수신처는 호스트에서 뜨므로 api 컨테이너가 닿을 주소가 필요합니다: Docker Desktop은 기본값 `host.docker.internal`,
  Linux 서버는 `--callback-host 172.17.0.1`(docker0).

## 배포 (CI/CD)
- GitHub Actions `.github/workflows/ci.yml`: push·PR마다 설정 검증(compose 렌더링, nginx -t 로컬·운영 조각)과 `scripts/check.sh`.
  배포는 사람이 실행하는 Run workflow → `infra/oci/scripts/deploy.sh` (이미지 롤링 교체 + `deploy/nginx.conf` 푸시·reload + 화면 파일).
- 운영 구성: Cloudflare → OCI LB → nginx(비루트·읽기 전용) → api 컨테이너, PostgreSQL·Redis는 별도 노드. 상세 `infra/oci/README.md`.
- `migrate`는 스키마 생성(`create_all` + `migrations/sessions_columns.sql`)과 권한 수렴(`migrations/security.sql`)만 한다. 멱등이라 매 배포마다 실행한다.
- 세션 원장 보존 90일: `docker compose run --rm --no-deps -e PG_CLI_URL=... api python -m app.cli purge-sessions`를 cron으로 매일.
- 단일 워커 기준 상한(업로드 슬롯 4·정규화 2·콜백 20초). 워커·복제 수를 늘리면 전체 상한도 그만큼 는다.

## 제출
소스 제출은 `git archive --format=zip HEAD > photo-guard-be.zip` 으로만 만듭니다. (`.env`, `.venv`, `.review` 등 비밀·로컬 파일 제외)

## 문서
- **[외부 API(B2B 게이트웨이) 설계](docs/개발/04_외부API_설계.md)** · [연동 가이드](docs/연동가이드.md)
- 개발 과정: [개발계획](docs/개발/01_백엔드_개발계획.md) · [상세설계(참조 앱, 일부 유효)](docs/개발/02_상세설계.md) · [구현가이드](docs/개발/03_구현가이드.md) · **[교차리뷰 로그](docs/개발/리뷰로그.md)**
- **[대회 평가기준·49개 보안약점 체크리스트](docs/평가기준.md)**
- [기획 정리](docs/기획/아이보호필터_기획정리.md)
- [2라운드 보완본](docs/기획/개발기획서_2라운드_보완본.md) · [개발기획서 초안](docs/기획/개발기획서.md) · [템플릿 형식](docs/기획/개발기획서_템플릿형식.md)
- [발표 Q&A 메모](docs/기획/발표_QA_메모.md)
- 시스템 구성도: [PNG](docs/구성도/시스템_아키텍처.png) · [SVG](docs/구성도/시스템_아키텍처.svg) — `cd docs/구성도 && python3 build_arch.py`로 재생성

![시스템 구성도](docs/구성도/시스템_아키텍처.png)
