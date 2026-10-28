"""제출용 브랜치에서 주석·독스트링을 지운다 (코드 동작 불변). 사용: python3 scripts/strip-comments.py <루트>
- .py: 독스트링(ast) + # 주석(tokenize). 린터 지시문(noqa·nosec·type:·pragma)은 남긴다 — 지우면 심사 도구가 경고를 낸다
- .ts/.tsx: node + typescript 프린터(removeComments) — 호출 측 node 스크립트
- .css/.html: 블록 주석 / .conf .sh .sql .yaml .toml Dockerfile: 줄 전체 주석(+따옴표 없는 줄의 꼬리 주석), shebang 유지
"""
import ast, io, pathlib, re, sys, tokenize

KEEP = re.compile(r"#\s*(noqa|nosec|type:|pragma|ruff:|pyright:)", re.I)


def strip_py(src: str) -> str:
    tree = ast.parse(src)
    lines = src.splitlines(keepends=True)
    drop: set[int] = set(); pad: dict[int, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                for ln in range(first.lineno, first.end_lineno + 1): drop.add(ln)
                if len(node.body) == 1 and not isinstance(node, ast.Module):
                    pad[first.lineno] = " " * first.col_offset + "pass\n"
    out = []
    for i, line in enumerate(lines, 1):
        if i in pad: out.append(pad[i])
        if i not in drop: out.append(line)
    src = "".join(out)
    toks = list(tokenize.generate_tokens(io.StringIO(src).readline))
    res = []
    for t in toks:
        if t.type == tokenize.COMMENT and not KEEP.search(t.string):
            continue
        res.append(t)
    src = tokenize.untokenize(res)
    src = re.sub(r"[ \t]+$", "", src, flags=re.M)        # untokenize가 남긴 꼬리 공백
    src = re.sub(r"\n{3,}", "\n\n", src)
    return src.lstrip("\n")


def _cut_hash(line: str) -> str:
    """따옴표 밖의 ' #' 이후를 자른다 (yaml·conf·sh 꼬리 주석)."""
    q = None
    for i, ch in enumerate(line):
        if q:
            if ch == q: q = None
        elif ch in "\"'": q = ch
        elif ch == "#" and (i == 0 or line[i - 1].isspace()):
            return line[:i].rstrip() + ("\n" if line.endswith("\n") else "")
    return line


def strip_line_comments(src: str, marker: str) -> str:
    out = []
    for line in src.splitlines(keepends=True):
        s = line.lstrip()
        if s.startswith("#!"): out.append(line); continue
        if s.startswith(marker): continue
        if marker == "#": line = _cut_hash(line)
        out.append(line)
    src = "".join(out)
    return re.sub(r"\n{3,}", "\n\n", src)


def strip_block(src: str, pat: str) -> str:
    src = re.sub(pat, "", src, flags=re.S)
    return re.sub(r"\n{3,}", "\n\n", src)


def main(root: pathlib.Path) -> None:
    n = 0
    for p in root.rglob("*"):
        if not p.is_file() or ".git" in p.parts or "node_modules" in p.parts: continue
        if p.suffix not in (".py", ".css", ".html", ".conf", ".sh", ".yaml", ".yml", ".toml", ".sql") and p.name not in ("Dockerfile", ".gitignore", ".dockerignore"): continue
        s = p.read_text(encoding="utf-8")
        if p.suffix == ".py": t = strip_py(s)
        elif p.suffix in (".css",): t = strip_block(s, r"/\*.*?\*/")
        elif p.suffix in (".html",): t = strip_block(s, r"<!--.*?-->")
        elif p.suffix in (".conf", ".sh", ".yaml", ".yml", ".toml") or p.name in ("Dockerfile", ".gitignore", ".dockerignore"): t = strip_line_comments(s, "#")
        elif p.suffix == ".sql": t = strip_line_comments(s, "--")
        else: continue
        if t != s: p.write_text(t, encoding="utf-8"); n += 1
    print(f"stripped {n} files")


if __name__ == "__main__":
    main(pathlib.Path(sys.argv[1]).resolve())
