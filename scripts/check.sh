#!/bin/sh
# 변경마다 실행하는 보안 점검 (계획 v2: 점검은 마지막 단계가 아니라 상시)
#   시험 → bandit(SAST) → semgrep(SAST, OWASP Top 10) → pip-audit(의존성 취약점)
set -eu
cd "$(dirname "$0")/.."
echo "== pytest";    PG_TEST_DB=${PG_TEST_DB:-photoguard_t1} REDIS_TEST_DB=${REDIS_TEST_DB:-2} .venv/bin/pytest -q -W ignore::DeprecationWarning
echo "== bandit";    .venv/bin/bandit -q -r app photoguard
echo "== semgrep";   docker run --rm -v "$PWD:/src" -w /src semgrep/semgrep:1.179.0 \
                       semgrep scan --error --quiet --metrics=off \
                       --config p/python --config p/owasp-top-ten --config p/secrets app photoguard migrations deploy
echo "== pip-audit"; .venv/bin/pip-audit -r requirements.txt --progress-spinner off
echo "all checks passed"
