"""개발기획서 마크다운 → HTML → PDF (Chrome 헤드리스). 사용: python3 build_pdf.py 개발기획서_2라운드_보완본.md 퍼플팀_개발기획서_2라운드.PDF
의존성: npx marked (npm), Google Chrome. mermaid 는 CDN 스크립트로 렌더링한 뒤 인쇄한다."""
import html, pathlib, re, subprocess, sys

src, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
tmp_html = src.with_suffix(".body.html")
subprocess.run(["npx", "--yes", "marked", "--gfm", "-i", str(src), "-o", str(tmp_html)], check=True)
body = tmp_html.read_text(encoding="utf-8"); tmp_html.unlink()
body = re.sub(r'<pre><code class="language-mermaid">(.*?)</code></pre>',
              lambda m: '<pre class="mermaid">' + html.unescape(m.group(1)) + "</pre>", body, flags=re.S)
CSS = """
@page { size: A4; margin: 18mm 16mm 20mm 16mm; }
html { font-family: "Apple SD Gothic Neo", "Noto Sans KR", "Nanum Gothic", sans-serif; font-size: 10.5pt; line-height: 1.55; color: #111; }
body { margin: 0; }
h1 { font-size: 20pt; margin: 0 0 8pt; }
h2 { font-size: 15pt; margin: 22pt 0 8pt; padding-bottom: 4pt; border-bottom: 2px solid #4b4b9b; page-break-before: always; }
h2:first-of-type { page-break-before: auto; }
h3 { font-size: 12.5pt; margin: 16pt 0 6pt; color: #2d2d6e; }
h4 { font-size: 11pt; margin: 12pt 0 4pt; }
p { margin: 5pt 0; text-align: justify; }
table { border-collapse: collapse; width: 100%; margin: 6pt 0 10pt; font-size: 9pt; page-break-inside: auto; }
th, td { border: 1px solid #999; padding: 4pt 5pt; vertical-align: top; }
th { background: #eceef7; }
tr { page-break-inside: avoid; }
img { max-width: 100%; display: block; margin: 6pt auto; page-break-inside: avoid; }
pre { background: #f5f5f5; border: 1px solid #ddd; padding: 6pt; font-size: 8.5pt; white-space: pre-wrap; word-break: break-all; }
code { font-family: Menlo, "D2Coding", monospace; font-size: 0.92em; }
pre.mermaid { background: #fff; border: none; text-align: center; page-break-inside: avoid; }
pre.mermaid svg { max-width: 100%; height: auto; }
a { color: #1a4fa0; text-decoration: none; }
blockquote { border-left: 3px solid #4b4b9b; margin: 6pt 0; padding: 2pt 8pt; color: #333; background: #f7f7fb; }
.toc-skip { }
"""
page = f"""<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>{html.escape(out.stem)}</title><style>{CSS}</style>
<script type="module">
import mermaid from 'https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs';
mermaid.initialize({{ startOnLoad: false, theme: 'neutral', securityLevel: 'loose', flowchart: {{ useMaxWidth: true }}, sequence: {{ useMaxWidth: true }} }});
await mermaid.run({{ querySelector: 'pre.mermaid' }});
document.body.dataset.mermaidDone = '1';
</script>
</head><body>{body}</body></html>"""
html_path = src.with_suffix(".html")
html_path.write_text(page, encoding="utf-8")
chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
subprocess.run([chrome, "--headless=new", "--disable-gpu", "--no-pdf-header-footer", "--virtual-time-budget=20000",
                f"--print-to-pdf={out.resolve()}", html_path.resolve().as_uri()], check=True, capture_output=True)
html_path.unlink()
print("wrote", out, out.stat().st_size, "bytes")
