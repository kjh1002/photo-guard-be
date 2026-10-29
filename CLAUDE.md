# 우리반 사진지킴이 — Backend

2026 SW 개발보안 경진대회(소개딩) 트랙 A 출품작. Python 3.12 · FastAPI.

## 기준 문서 (우선순위 순)
1. **기획서: `docs/기획/퍼플팀_개발기획서.PDF`** (제출본, 기능·구조의 기준). 검색은 같은 내용의 `docs/기획/개발기획서_템플릿형식.md`로.
2. **평가기준: `docs/평가기준.md`** — 대회 공식 사전교육 자료 요약 + 행안부 보안약점 49개 대응표
3. 공식 참고 문서 `docs/참고/` (텍스트 추출본 `docs/참고/text/*.txt`, `<!-- page N -->`로 쪽 구분 — grep 해서 확인)

| 문서 | 적용 |
|---|---|
| [CM] 2026_소개딩 2라운드 사전교육 자료_vF | 대회 공식 진행·평가기준 |
| Python_시큐어코딩_가이드(2023) | **구현 시 1순위 기준** (Python 예제) |
| 소프트웨어_개발보안_가이드(2021.12.29) | 설계·구현 보안 기준 |
| 소프트웨어_보안약점_진단가이드(2021) | 진단 기준. 기능 완료 시 해당 항목 점검 |
| SW 공급망 보안 가이드라인(요약본·전체본), 강화 로드맵 | 의존성 관리, SBOM, 오픈소스 라이선스 |

## 평가 핵심
- 보안 40%는 **빌드라인 당 보안약점 수**(1순위) > 조치율 > 구조적 설계. 코드는 적게, 약점은 0으로.
- 3라운드 가점: 사후 패치가 아니라 **설계 단계에서 구조적으로 예방** — 인증·인가·입력검증·예외처리는 공통 의존성/미들웨어 한 곳에서.
- 마감 10/30(금) 18시.

## 작업 규칙
- **구조(2026-10-13 전환, `docs/개발/04_외부API_설계.md` v2가 기준)**: 단일 API 앱 `app/services/api.py` = `create_app("api", [partner_router, browser_router])`.
  서버 간 라우트는 `require_partner`(Bearer `pk_…`), 브라우저 라우트는 `require_session`(`X-Session-Token: st_…`) — 모든 라우트가
  둘 중 정확히 하나를 선언한다 (`app_factory._assert_guarded`가 기동 시 검사, `tests/test_auth.py`가 시험). 쿠키·CSRF 토큰 없음.
- 상태의 유일한 기준은 PostgreSQL `sessions` 원장. 전이는 `app/core/sessions.move()`(조건부 UPDATE, attempt_id)로만.
  Redis에는 동결된 아동 스냅샷만(TTL, 종료 시 삭제). 사진·이름은 DB·디스크·로그에 넣지 않는다.
- 외부로 나가는 HTTP는 `app/core/webhook.py`뿐 (접속 시점 SSRF 검사, 검사한 IP + 원래 호스트명 TLS). 다른 곳에서 URL을 열지 않는다.
- DB 역할: API는 `svc_api`(partners SELECT, sessions SELECT/INSERT/UPDATE), CLI는 `svc_cli`, 마이그레이션은 관리자 (`migrations/security.sql`).
- 보안 관련 구현에는 근거 항목을 주석으로 남긴다. 예: `# 시큐어코딩가이드 입력데이터검증-SQL 삽입`
- 새 의존성은 `requirements*.txt`에 버전 고정(`==`), 라이선스 확인 (공급망 가이드라인). `requirements.lock`을 재생성하면 `check.sh`가 `sbom/backend.cdx.json`(CycloneDX)도 다시 만드니 함께 커밋한다.
- 금지: `print`, `random`, `pickle`, `eval`, `subprocess`, `xml.*`, f-string/문자열 결합 SQL, 비밀 기본값, `except Exception`(최외곽 1곳만).
- 커밋 전: `./scripts/check.sh` = pytest → ruff(`ruff.toml`: F·B·S) → bandit → semgrep → pip-audit → gitleaks → SBOM (시험 전용 DB 필수: `PG_TEST_DB=photoguard_tN REDIS_TEST_DB=N`; 모델 변경 시 시험 DB 재생성 후 `migrate`).
  의존성 변경 시 `requirements.lock` 재생성(Dockerfile 주석). `.env`를 source한 셸에서 `docker compose up`을 실행하지 않는다.
- 시스템 구성도: `docs/구성도/`
