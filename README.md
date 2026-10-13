# 우리반 사진지킴이 — Backend

알림장·학급 사진 속 아이 보호 필터. 2026 제13회 SW 개발보안 경진대회 트랙 A 출품작 (퍼플팀).

- Frontend: [photo-guard-fe](https://github.com/newsbigdata-adient/photo-guard-fe)

## 스택
Python 3.12 · FastAPI · SQLAlchemy · PostgreSQL · Redis · Pillow

## 실행
Docker가 필요합니다.

```bash
./scripts/gen-env.sh                      # 비밀값을 무작위 생성해 .env 작성 (커밋·제출 금지)
docker compose up -d postgres redis
set -a; . ./.env; set +a
PG_ADMIN_URL="postgresql+psycopg://$POSTGRES_USER:$POSTGRES_PASSWORD@127.0.0.1:5432/$POSTGRES_DB" \
  .venv/bin/python -m app.cli migrate     # 스키마·서비스별 권한·RLS
docker compose up -d --build              # nginx(:8080) + 서비스 6개
```

## 점검
```bash
./scripts/check.sh      # pytest(시험 전용 DB) → bandit → semgrep → pip-audit
```
시험은 매번 테이블을 비우므로 `PG_TEST_DB=photoguard_tN`(시험 전용 DB)을 반드시 지정합니다.

## 배포 (CI/CD)
- GitHub Actions `.github/workflows/ci.yml`: push·PR마다 `scripts/check.sh`(pytest·bandit·semgrep·pip-audit). `main` push면 서버(`/opt/photoguard/be`)로 rsync 후 `scripts/deploy.sh` 실행.
- 서버 구성: `docker compose --profile prod` = Caddy(TLS 자동 발급, 프론트 정적 파일, `/api` 프록시) + nginx + 서비스 6개 + PostgreSQL + Redis.
- 서버 `.env`는 최초 배포 때 `gen-env.sh`로 생성되고 이후 보존된다. 레포 Secrets/Variables: `DEPLOY_SSH_KEY`, `DEPLOY_HOST`, `DEPLOY_USER`, `DEPLOY_SITE`, `DEPLOY_KNOWN_HOSTS`.
- 로컬에서 운영 구성 확인: `SITE_ADDRESS=localhost FE_DIST=../photo-guard-fe/dist docker compose --profile prod up -d` → https://localhost (내부 CA).

## 제출
소스 제출은 `git archive --format=zip HEAD > photo-guard-be.zip` 으로만 만듭니다. (`.env`, `.venv`, `.review` 등 비밀·로컬 파일 제외)

## 문서
- 개발 과정: [개발계획](docs/개발/01_백엔드_개발계획.md) · [상세설계](docs/개발/02_상세설계.md) · [구현가이드](docs/개발/03_구현가이드.md) · **[교차리뷰 로그](docs/개발/리뷰로그.md)**
- **[대회 평가기준·49개 보안약점 체크리스트](docs/평가기준.md)**
- [기획 정리](docs/기획/아이보호필터_기획정리.md)
- **[개발기획서 제출본 PDF](docs/기획/퍼플팀_개발기획서.PDF)** (기준) · [개발기획서 초안](docs/기획/개발기획서.md) · [템플릿 형식](docs/기획/개발기획서_템플릿형식.md)
- [발표 Q&A 메모](docs/기획/발표_QA_메모.md)
- 공식 참고 문서 (개발보안·보안약점 진단·시큐어코딩·SW 공급망 보안): [docs/참고](docs/참고)
- 시스템 구성도: [PNG](docs/구성도/시스템_아키텍처.png) · [SVG](docs/구성도/시스템_아키텍처.svg) — `cd docs/구성도 && python3 build_arch.py`로 재생성

![시스템 구성도](docs/구성도/시스템_아키텍처.png)
