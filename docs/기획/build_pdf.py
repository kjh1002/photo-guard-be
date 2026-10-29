"""대회 제출 양식의 개발기획서 PDF 생성. npx marked와 Google Chrome이 필요하다."""
import html
from pathlib import Path
import re
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
src = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else HERE / '개발기획서_2라운드_보완본.md'
out = Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else HERE / '퍼플팀_개발기획서_2라운드.PDF'
with tempfile.NamedTemporaryFile(suffix='.html') as tmp:
    subprocess.run(['npx', '--yes', 'marked', '--gfm', '-i', str(src), '-o', tmp.name], check=True)
    body = Path(tmp.name).read_text(encoding='utf-8')
body = re.sub(r'<pre><code class="language-mermaid">(.*?)</code></pre>',
              lambda m: '<pre class="mermaid">' + m.group(1) + '</pre>', body, flags=re.S)

body = re.sub(r'<table>(\s*<thead>\s*<tr>\s*<th>OWASP 항목</th>)', r'<table class="owasp"><colgroup><col style="width:18%"><col style="width:50%"><col style="width:32%"></colgroup>\1', body)

# 사용자 흐름 표의 단계 이름이 한 줄에 들어가도록 첫 열을 확보한다.
body = re.sub(r'<table>(\s*<thead>\s*<tr>\s*<th>단계</th>\s*<th>현재 구현</th>)', r'<table class="flow"><colgroup><col style="width:15%"><col style="width:42.5%"><col style="width:42.5%"></colgroup>\1', body)

# 제휴 후보 표는 등급·서비스 이름이 한 줄에 보이도록 열 너비를 배분한다.
body = re.sub(r'<table>(\s*<thead>\s*<tr>\s*<th>등급</th>)', r'<table class="partners"><colgroup><col style="width:8%"><col style="width:16%"><col style="width:59%"><col style="width:17%"></colgroup>\1', body)

# 향후 확장 계획의 우선순위가 한 줄에 보이도록 열 너비를 배분한다.
body = re.sub(r'<table>(\s*<thead>\s*<tr>\s*<th>우선순위</th>)', r'<table class="roadmap"><colgroup><col style="width:13%"><col style="width:44%"><col style="width:43%"></colgroup>\1', body)

# 기대효과 표에서 대상 이름을 읽기 쉽게 표시한다.
body = re.sub(r'<table>(\s*<thead>\s*<tr>\s*<th>대상</th>\s*<th>기대효과</th>)', r'<table class="benefits"><colgroup><col style="width:15%"><col style="width:43%"><col style="width:42%"></colgroup>\1', body)

# 보안점검 결과의 항목 이름이 과도하게 끊기지 않도록 열을 배분한다.
body = re.sub(r'<table>(\s*<thead>\s*<tr>\s*<th>점검 항목</th>\s*<th>확인한 문제</th>)', r'<table class="security-results"><colgroup><col style="width:22%"><col style="width:36%"><col style="width:42%"></colgroup>\1', body)

# 문제 유형과 원칙 이름을 알아보기 쉽게 열 너비를 배분한다.
body = re.sub(r'<table>(\s*<thead>\s*<tr>\s*<th>문제 유형</th>)', r'<table class="security-method"><colgroup><col style="width:23%"><col style="width:23%"><col style="width:54%"></colgroup>\1', body)

# 위협 모델의 데이터 경계를 읽기 쉽게 열 너비를 배분한다.
body = re.sub(r'<table>(\s*<thead>\s*<tr>\s*<th>데이터 흐름·경계</th>)', r'<table class="threat-model"><colgroup><col style="width:23%"><col style="width:37%"><col style="width:40%"></colgroup>\1', body)

# 시나리오의 상황과 단계별 흐름을 구분해 열 너비를 배분한다.
body = re.sub(r'<table>(\s*<thead>\s*<tr>\s*<th>활용 상황</th>)', r'<table class="scenarios"><colgroup><col style="width:19%"><col style="width:26%"><col style="width:29%"><col style="width:26%"></colgroup>\1', body)

# 원고의 표지 정보를 사용하되, 대회 원본의 표지 표를 PDF에만 적용한다.
m = re.search(r'<h1[^>]*>.*?</h1>\s*<h2[^>]*>(.*?)</h2>\s*<p>.*?</p>\s*(<table>.*?</table>)(.*?)(?=<h2[^>]*>목차</h2>)', body, re.S)
if not m:
    raise SystemExit('원고의 표지 또는 목차 구조를 찾을 수 없습니다.')
project, metadata, _ = m.groups()
items = dict(re.findall(r'<tr>\s*<td>(.*?)</td>\s*<td>(.*?)</td>\s*</tr>', metadata, re.S))
required = ['팀명', '개발언어', '프로젝트 소개', '팀원별 역할']
if not all(key in items for key in required):
    raise SystemExit('원고의 표지 정보가 누락되었습니다.')
TEAM_LINES = [
    '퍼플팀은 보안을 설계 단계부터 고려하며 서비스 기획, 보안 정책 수립, 프론트엔드·백엔드 개발, 보안 검증 및 인프라 구축까지 전 과정을 협업하여 진행했습니다. '
    '각자의 전문 영역을 바탕으로 기능을 구현하는 동시에, 서비스 전반의 보안 위협을 함께 분석하고 검증했습니다.',
    '· 공동: 서비스 기획 및 요구사항 정의, 개발·보안 아키텍처 설계, 위협 모델링, 보안 정책 수립, 서비스 간 연동 및 통합 테스트',
    '· 팀원 A (프론트엔드·UI/UX·사진 보호): 화면 및 UI/UX 설계·구현(사진 검수 4단계, 디자인 토큰·브랜드 설계), '
    '제휴사 참조 웹 서비스 구현 및 별도 서버 배포(도담도담, Caddy·TLS), '
    '사진 비가시표식 설계·구현 및 성능 측정(2단 Haar + DCT, 변형 조건 100회 중 100회 조회 성공, PSNR 41.8dB), '
    '얼굴 탐지 성능 개선(2단계 재검증으로 오탐 18건에서 0건으로 개선, 측정 하네스 구현)',
    '· 팀원 B (백엔드·인프라·보안): FastAPI 기반 보안 게이트웨이 개발(세션·동의 규칙 재검증, 업로드 검증, 서명 콜백), '
    '제휴사 연동 SDK 구현(API 키 관리 및 서버 IP 검증, 연동 가이드 작성), '
    'OCI 기반 클라우드 인프라 구축 및 배포(Terraform, Bastion·Vault, Cloudflare, 셀프 호스티드 러너), CI 파이프라인 구성, '
    '편집기·얼굴 탐지 초기 기능 구현, 자동화 테스트 110건 작성, 외부 보안 점검 결과에 따른 취약점 조치 및 SBOM 관리',
]
cover = f'''<section class="cover"><div class="cover-title">소프트웨어개발보안경진대회 개발기획서</div>
<table class="cover-table"><colgroup><col style="width:19%"><col style="width:30%"><col style="width:19%"><col style="width:32%"></colgroup>
<tr><th>지원트랙</th><td colspan="3"><b>☑ 트랙A : 자유주제 부문</b>　　　 ☐ 트랙B : 기술혁신 부문<br>☐ 트랙C : 공공활용 부문</td></tr>
<tr><th>팀명</th><td>{items['팀명']}</td><th>개발언어</th><td>{items['개발언어']}</td></tr>
<tr><th>프로젝트명</th><td colspan="3">{project}</td></tr>
<tr><th>프로젝트 소개</th><td colspan="3">{items['프로젝트 소개']}</td></tr>
<tr><th>팀 소개 및<br>팀원별 역할</th><td colspan="3">{"<br><br>".join(TEAM_LINES)}</td></tr></table>
<p class="cover-note">※ 본문 화면의 사진 속 인물은 AI로 생성한 가상 인물이며 실제 아동이 아닙니다.</p>
</section>'''
body = cover + body[m.end():]
# 원본 표지 다음의 목차는 요청에 따라 별도 페이지로 구성한다.
body = re.sub(r'(<h2[^>]*>목차</h2>)(.*?)(?=<h2[^>]*>1\. 추진)',
              r'<section class="toc">\1\2</section>', body, count=1, flags=re.S)
weights = {'1': '20%', '2': '50%', '3': '30%'}
def chapter(match):
    number, name = match.groups()
    return f'<h2 class="chapter-title"><span class="number">{number}</span> {name} (작성비중 : {weights[number]})</h2>'
body = re.sub(r'<h2[^>]*>([123])\. ([^<]+)</h2>', chapter, body)
if body.count('class="chapter-title"') != 3 or 'class="toc"' not in body:
    raise SystemExit('장 제목 또는 목차를 찾을 수 없습니다.')
# 2.9의 제목·도입문과 첫 다이어그램을 같은 쪽에서 시작한다.
body = re.sub(r'<h3([^>]*)>2\.9 제휴사 연동 과정과 도입 가이드</h3>', r'<h3 class="partner-start"\1>2.9 제휴사 연동 과정과 도입 가이드</h3>', body, count=1)

# 본문 외부 자료는 번호로 표시하고 부록 B에 출처와 원문 주소를 모은다.
references = []
reference_numbers = {}
def cite(match):
    url = html.unescape(match.group(1))
    if url not in reference_numbers:
        label = html.unescape(re.sub(r'<[^>]+>', '', match.group(2))).strip()
        row_start = body.rfind('<tr>', 0, match.start())
        row_end = body.rfind('</tr>', 0, match.start())
        if row_start > row_end:
            cell = re.search(r'<td>(.*?)</td>', body[row_start:match.start()], re.S)
            if cell:
                context = html.unescape(re.sub(r'<[^>]+>', '', cell.group(1))).strip()
                label = f'{context} — {label}'
        references.append((label, url))
        reference_numbers[url] = len(references)
    number = reference_numbers[url]
    return f'<sup class="citation"><a href="#source-{number}">{number}</a></sup>'

body = re.sub(r'<a href="(https?://[^"]+)"[^>]*>(.*?)</a>', cite, body, flags=re.S)
notes = '<h4>외부 참고자료 (미주)</h4><ol class="endnotes">' + ''.join(
    f'<li id="source-{i}"><a href="{html.escape(url, quote=True)}">{html.escape(label)}</a><br><span>{html.escape(url)}</span></li>'
    for i, (label, url) in enumerate(references, 1)
) + '</ol>'
body, note_count = re.subn(r'(<h2[^>]*>부록 B\..*?</h2>)', lambda m: m.group(1) + notes, body, count=1, flags=re.S)
if not references or note_count != 1:
    raise SystemExit('외부 참고자료 또는 부록 위치를 찾을 수 없습니다.')

# SVG 그림은 글자가 벡터로 남도록 본문에 직접 넣는다.
def inline_svg(m):
    svg = (src.parent / html.unescape(m.group(1))).read_text(encoding='utf-8')
    return '<div class="svgfig">' + svg + '</div>'
body = re.sub(r'<img src="(img/[^"]+\.svg)"[^>]*>', inline_svg, body)

# 2.3 구현 화면은 높이를 제한해 한 쪽에 두 장이 들어가게 한다.
body = re.sub(r'<img src="img/round2/([^"]+\.jpg)"', r'<img class="shot" src="img/round2/\1"', body)

body = re.sub(r'<h2([^>]*)>부록 A\.', r'<h2 class="appendix-start"\1>부록 A.', body, count=1)

# 원본의 본문 양쪽 테두리: 장 제목은 테두리 밖에 둔다.
parts = re.split(r'(<h2 class="chapter-title">.*?</h2>|<h2[^>]*>부록 [AB]\..*?</h2>)', body, flags=re.S)
if len(parts) < 7:
    raise SystemExit('본문 구간을 나눌 수 없습니다.')
body = parts[0] + ''.join(parts[i] + '<div class="section-body">' + parts[i+1] + '</div>' for i in range(1, len(parts), 2))
CSS = r'''
@page { size:A4; margin:20mm; }
html { color:#111; font-family:"Nanum Myeongjo", "AppleMyungjo", serif; font-size:12pt; line-height:1.55; }
body { margin:0; }
.cover { font-family:"Nanum Gothic", "Apple SD Gothic Neo", sans-serif; break-after:page; font-size:11pt; }
.cover-title { background:#2b5943; color:white; text-align:center; font-size:20pt; padding:12pt 4pt; margin-bottom:8pt; }
.cover-table { width:100%; border-collapse:collapse; table-layout:fixed; font-size:11pt; line-height:1.55; }
.cover-table th,.cover-table td { border:0.7pt solid #333; padding:7pt; vertical-align:middle; }
.cover-table th { background:#e9e9e9; text-align:center; font-weight:bold; }
.cover-table tr:first-child td { font-weight:bold; }
.cover-note { font-size:9pt; color:#555; line-height:1.45; margin:10pt 0; }
.toc { break-after:page; font-family:"Nanum Gothic", "Apple SD Gothic Neo", sans-serif; font-size:11pt; }
.toc h2 { background:#2b5943; color:white; text-align:center; font-weight:normal; font-size:20pt; padding:12pt; margin:0 0 18pt; }
.toc ol { padding-left:20pt; } .toc li { margin:5pt 0; } .toc ul { margin:3pt 0 9pt; padding-left:17pt; }
.toc p { margin:7pt 0; }
.chapter-title, body > h2 { font-family:"Nanum Gothic", "Apple SD Gothic Neo", sans-serif; font-size:17pt; font-weight:normal; margin:18pt 0 8pt; break-after:avoid; }
h2.appendix-start { break-before:page; }
.number { display:inline-block; font-size:11pt; line-height:14pt; width:14pt; text-align:center; border:0.7pt solid #333; vertical-align:2pt; }
.section-body { border-left:0.6pt solid #777; border-right:0.6pt solid #777; padding:0 9pt; box-decoration-break:clone; -webkit-box-decoration-break:clone; }
.section-body::before { content:""; display:block; border-top:0.6pt solid #777; margin:0 -9pt; }
.section-body::after { content:""; display:block; border-bottom:0.6pt solid #777; margin:0 -9pt; }
h3,h4 { font-family:"Nanum Gothic", "Apple SD Gothic Neo", sans-serif; break-after:avoid; }
h3.partner-start { break-before:page; }
h3 { font-size:13.5pt; margin:14pt 0 6pt; padding-bottom:5pt; border-bottom:0.5pt solid #aaa; }
h4 { font-size:12pt; margin:12pt 0 5pt; } h5 { font-family:"Nanum Gothic", "Apple SD Gothic Neo", sans-serif; font-size:10.5pt; margin:10pt 0 4pt; break-after:avoid; }
p { margin:5pt 0 9pt; text-align:left; }
table:not(.cover-table) { border-collapse:collapse; width:100%; font-family:"Nanum Gothic", "Apple SD Gothic Neo", sans-serif; font-size:9.5pt; line-height:1.45; margin:7pt 0 10pt; }
table:not(.cover-table) th, table:not(.cover-table) td { border:0.6pt solid #777; padding:4pt; vertical-align:top; overflow-wrap:anywhere; }
table:not(.cover-table) th { background:#e9e9e9; text-align:left; }
table.partners, table.owasp, table.flow, table.scenarios, table.roadmap, table.benefits, table.threat-model, table.security-method, table.security-results { table-layout:fixed; }
thead { display:table-header-group; } tr { break-inside:avoid; }
img { max-width:100%; max-height:185mm; display:block; margin:8pt auto; break-inside:avoid; } img.shot { max-height:95mm; } .pair { display:flex; gap:6pt; break-inside:avoid; margin:8pt 0; } .pair img.shot { width:49%; height:auto; max-height:none; margin:0; } .svgfig { break-inside:avoid; margin:8pt auto; } .svgfig svg { width:100%; height:auto; display:block; }
pre { font-family:Menlo,monospace; font-size:8.5pt; background:#f6f6f6; padding:6pt; white-space:pre-wrap; overflow-wrap:anywhere; break-inside:avoid; }
code { font-family:Menlo,monospace; font-size:0.9em; overflow-wrap:anywhere; }
pre.mermaid { background:white; text-align:center; break-inside:avoid; } pre.mermaid svg { max-width:100%; max-height:180mm; height:auto; }
a { color:#234f82; text-decoration:none; }
.citation { font-family:"Nanum Gothic", "Apple SD Gothic Neo", sans-serif; font-size:8pt; margin-left:1pt; }
.endnotes { font-family:"Nanum Gothic", "Apple SD Gothic Neo", sans-serif; font-size:9pt; line-height:1.45; padding-left:20pt; }
.endnotes li { margin:5pt 0; break-inside:avoid; } .endnotes span { color:#555; overflow-wrap:anywhere; } blockquote { border-left:2pt solid #999; padding-left:8pt; margin-left:0; }
'''
page = f'''<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>{html.escape(out.stem)}</title><style>{CSS}</style>
<script type="module">
import mermaid from 'https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs';
mermaid.initialize({{startOnLoad:false, theme:'neutral', securityLevel:'strict', flowchart:{{useMaxWidth:true}}, sequence:{{useMaxWidth:true}}}});
for (const [i, node] of [...document.querySelectorAll('pre.mermaid')].entries()) {{
  const result = await mermaid.render('diagram-' + i, node.textContent); node.innerHTML = result.svg;
}}
document.body.dataset.mermaidDone='1';
</script></head><body>{body}</body></html>'''
# 이미지의 상대경로가 원고를 기준으로 유지되도록 같은 디렉터리에 임시 HTML을 둔다.
with tempfile.NamedTemporaryFile(mode='w', suffix='.html', dir=src.parent, encoding='utf-8', delete=False) as tmp:
    tmp.write(page)
    html_path = Path(tmp.name)
try:
    chrome = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
    expected_diagrams = body.count('<pre class="mermaid">')
    rendered = subprocess.run([chrome, '--headless=new', '--disable-gpu', '--virtual-time-budget=20000',
                               '--dump-dom', html_path.as_uri()], check=True, capture_output=True, text=True).stdout
    diagrams = re.findall(r'<pre class="mermaid"[^>]*>\s*<svg\b[^>]*id="(diagram-\d+)"', rendered)
    if 'data-mermaid-done="1"' not in rendered or len(diagrams) != expected_diagrams or len(set(diagrams)) != expected_diagrams:
        raise SystemExit('Mermaid 다이어그램 렌더링에 실패했습니다. CDN 접근을 확인하세요.')
    # SVG를 고정해 인쇄 시 CDN 재실행과 중복 ID에 따른 겹침을 막는다.
    rendered = re.sub(r'<script type="module">.*?</script>', '', rendered, flags=re.S)
    html_path.write_text(rendered, encoding='utf-8')
    subprocess.run([chrome, '--headless=new', '--disable-gpu', '--no-pdf-header-footer',
                    f'--print-to-pdf={out}', html_path.as_uri()], check=True, capture_output=True)
finally:
    html_path.unlink(missing_ok=True)
print('wrote', out, out.stat().st_size, 'bytes')
