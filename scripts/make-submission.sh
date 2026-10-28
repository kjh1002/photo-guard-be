#!/usr/bin/env bash
# 제출용 브랜치 생성: origin/main에서 기능 코드·실행 파일만 남기고(문서·인프라·CI·시험·개발 스크립트 제외) 주석을 지워 `submission` 브랜치로 커밋한다.
# 사용: git worktree add --detach /tmp/sub origin/main && (cd /tmp/sub && scripts/make-submission.sh) && git push -f origin submission
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
git switch -C submission origin/main >/dev/null
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
q() { git -c core.quotepath=off "$@"; }
q rm -rq --ignore-unmatch infra .github tests docs CLAUDE.md .gitleaksignore requirements-dev.txt ruff.toml deploy/Caddyfile \
  scripts/check.sh scripts/deploy.sh scripts/demo_host.py scripts/smoke.py scripts/wm_bench.py \
  scripts/make-submission.sh scripts/strip-comments.py scripts/strip-comments.mjs \
  sdk/python/test_photoguard_partner.py sdk/python/README.md
python3 "$here/strip-comments.py" .
python3 - <<'PY'
import pathlib
p = pathlib.Path("README.md"); s = p.read_text()
note = "\n> **제출용 브랜치(`submission`)**: 심사 대상인 기능 코드와 실행 파일만 담았다. 문서·인프라 코드·CI 워크플로·시험 코드·개발 보조 스크립트는 `main` 브랜치에 있다.\n"
if "제출용 브랜치" not in s:
    s = s.replace("# 우리반 사진지킴이 — Backend\n", "# 우리반 사진지킴이 — Backend\n" + note, 1)
s = s.split("\n## 점검")[0].rstrip() + "\n"   # 점검·배포·문서 절은 제외
p.write_text(s)
PY
git add -A
git commit -q -m "제출용 브랜치: 기능 코드·실행 파일만, 주석 제거 (문서·인프라·CI·시험·개발 스크립트 제외) — main $(git rev-parse --short origin/main) 기준"
echo "submission: $(git ls-files | wc -l | tr -d ' ') files, $(git rev-parse --short HEAD)"
