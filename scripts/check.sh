#!/bin/sh
# 변경마다 실행하는 보안 점검 (계획 v2: 점검은 마지막 단계가 아니라 상시)
#   시험 → ruff(S·B·F) → bandit(SAST) → semgrep(SAST, OWASP Top 10) → pip-audit(의존성 취약점) → gitleaks(비밀) → SBOM
set -eu
cd "$(dirname "$0")/.."
echo "== pytest";    PG_TEST_DB=${PG_TEST_DB:-photoguard_t1} REDIS_TEST_DB=${REDIS_TEST_DB:-2} .venv/bin/pytest -q -W ignore::DeprecationWarning
echo "== ruff";      .venv/bin/ruff check app photoguard scripts sdk tests
# 시험 코드(tests/, sdk 시험)는 제외: assert 사용(B101)과 시험용 임의 값이 의도된 것이며 배포 이미지에 포함되지 않는다
echo "== bandit";    .venv/bin/bandit -q -r app photoguard scripts sdk -x sdk/python/test_photoguard_partner.py
echo "== semgrep";   docker run --rm -v "$PWD:/src" -w /src semgrep/semgrep:1.179.0 \
                       semgrep scan --error --quiet --metrics=off \
                       --config p/python --config p/owasp-top-ten --config p/secrets app photoguard migrations deploy sdk scripts
# 배포 이미지와 같은 해시 고정 잠금 파일을 점검한다 (Dockerfile)
echo "== pip-audit"; .venv/bin/pip-audit -r requirements.lock --require-hashes --disable-pip --progress-spinner off
# 커밋 이력 전체의 비밀 유출 (시큐어코딩가이드 보안기능-하드코드된 중요정보). 가이드 예제 오탐은 .gitleaksignore
echo "== gitleaks";  docker run --rm -v "$PWD:/repo" ghcr.io/gitleaks/gitleaks:v8.24.3 git /repo --no-banner --redact
# SBOM(CycloneDX)을 잠금 파일에서 재생성한다 (Python 시큐어코딩 가이드 API오용-취약한 API 사용 "다. 사후 관리", 공급망 가이드라인).
# 바뀌면 커밋에 포함한다
echo "== sbom";      .venv/bin/cyclonedx-py requirements --output-reproducible --of JSON --mc-type application \
                       -o sbom/backend.cdx.json requirements.lock
echo "all checks passed"
