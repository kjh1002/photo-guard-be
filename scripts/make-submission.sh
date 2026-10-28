#!/usr/bin/env bash
# 제출용 브랜치 생성: 현재 체크아웃(origin/main 기준)에서 심사 대상 외 파일을 지우고 `submission` 브랜치로 커밋한다.
# 사용: git worktree add --detach /tmp/sub origin/main && (cd /tmp/sub && scripts/make-submission.sh) && git push -f origin submission
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
git switch -C submission origin/main >/dev/null
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
q() { git -c core.quotepath=off "$@"; }
q rm -rq --ignore-unmatch infra .github tests CLAUDE.md .gitleaksignore requirements-dev.txt \
  scripts/check.sh scripts/deploy.sh scripts/demo_host.py scripts/smoke.py scripts/wm_bench.py scripts/make-submission.sh scripts/strip-comments.py scripts/strip-comments.mjs \
  sdk/python/test_photoguard_partner.py \
  docs/참고 docs/평가기준.md docs/기획/build_pdf.py docs/기획/개발기획서.md docs/기획/개발기획서_템플릿형식.md \
  docs/기획/발표_QA_메모.md docs/기획/아이보호필터_기획정리.md docs/기획/알림장_학급서비스_벤치마킹.md \
  docs/기획/알림장_학급서비스_벤치마킹_전체본.md docs/개발/01_백엔드_개발계획.md docs/개발/03_구현가이드.md \
  docs/개발/05_제휴사데모_계획.md docs/개발/06_OCI_이전계획.md docs/개발/review docs/구성도/build_arch.py docs/구성도/logos
for p in docs/기획/img/round2_old ruff.toml; do [ -e "$p" ] && q rm -rq "$p"; done
q ls-files docs/기획/img | grep '/fig' | xargs -r git rm -q
q ls-files docs/보안점검 | grep '/agents/' | xargs -r git rm -q
python3 "$here/strip-comments.py" .
python3 - <<'PY'
import pathlib
p = pathlib.Path("README.md"); s = p.read_text()
note = "\n> **제출용 브랜치(`submission`)**: 심사 대상인 기능 코드와 실행 파일, 제출 문서만 담았다. 인프라 코드(Terraform·CI 워크플로)·시험 코드·개발 보조 스크립트·참고 자료 원문은 `main` 브랜치에 있다.\n"
if "제출용 브랜치" not in s:
    s = s.replace("# 우리반 사진지킴이 — Backend\n", "# 우리반 사진지킴이 — Backend\n" + note, 1)
s = s.split("\n## 점검")[0].rstrip() + "\n"   # 점검·배포·문서 절은 제외
p.write_text(s)
PY
git add -A
git commit -q -m "제출용 브랜치: 기능 코드·실행 파일·제출 문서만 (인프라·CI·시험·개발 보조 스크립트·참고 자료 제외) — main $(git rev-parse --short origin/main) 기준"
echo "submission: $(git ls-files | wc -l | tr -d ' ') files, $(git rev-parse --short HEAD)"
