#!/bin/sh
# 변경마다 실행하는 보안 점검 (계획 v2: 점검은 마지막 단계가 아니라 상시)
#   시험 → bandit(SAST) → semgrep(SAST, OWASP Top 10) → pip-audit(의존성 취약점)
set -eu
cd "$(dirname "$0")/.."
echo "== pytest";    PG_TEST_DB=${PG_TEST_DB:-photoguard_t1} REDIS_TEST_DB=${REDIS_TEST_DB:-2} .venv/bin/pytest -q -W ignore::DeprecationWarning
# 시험 코드(tests/)는 제외: assert 사용(B101)과 시험용 임의 값이 의도된 것이며 배포 이미지에 포함되지 않는다
echo "== bandit";    .venv/bin/bandit -q -r app photoguard scripts
echo "== semgrep";   docker run --rm -v "$PWD:/src" -w /src semgrep/semgrep:1.179.0 \
                       semgrep scan --error --quiet --metrics=off \
                       --config p/python --config p/owasp-top-ten --config p/secrets app photoguard migrations deploy
# 배포 이미지와 같은 해시 고정 잠금 파일을 점검한다 (Dockerfile)
echo "== pip-audit"; .venv/bin/pip-audit -r requirements.lock --require-hashes --disable-pip --progress-spinner off
echo "all checks passed"
