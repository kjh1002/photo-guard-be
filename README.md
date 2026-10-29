# 우리반 사진지킴이 — Backend

알림장·학급 사진 속 아이 보호 필터. 2026 제13회 SW 개발보안 경진대회 트랙 A 출품작 (퍼플팀).

**PG 결제창 방식의 가림 처리 게이트웨이**: 제휴사(알림장) 서버가 세션을 만들고 교사를 우리 화면으로 보내면, 교사가 가림·검수한
사진과 노출 아동 목록·검수 기록을 제휴사 서버로 직접 전달한다. 사진은 우리 쪽 어디에도 저장하지 않는다 (설계: `docs/개발/04_외부API_설계.md`).
이전 참조 앱(로그인·앨범·동의 관리)은 태그 `v0-reference-app`에 보존.

- Frontend: [photo-guard-fe](https://github.com/newsbigdata-adient/photo-guard-fe)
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
- **[개발기획서 제출본 PDF](docs/기획/퍼플팀_개발기획서.PDF)** (기준) · [개발기획서 초안](docs/기획/개발기획서.md) · [템플릿 형식](docs/기획/개발기획서_템플릿형식.md)
- [발표 Q&A 메모](docs/기획/발표_QA_메모.md)
- 공식 참고 문서 (개발보안·보안약점 진단·시큐어코딩·SW 공급망 보안): [docs/참고](docs/참고)
- 시스템 구성도: [PNG](docs/구성도/시스템_아키텍처.png) · [SVG](docs/구성도/시스템_아키텍처.svg) — `cd docs/구성도 && python3 build_arch.py`로 재생성

![시스템 구성도](docs/구성도/시스템_아키텍처.png)
