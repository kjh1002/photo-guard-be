# 포스터용 운영 구성도 생성기: 클라이언트·제휴사 → Cloudflare → OCI 인프라 (큰 글씨, 핵심 요소만). 사용: python3 build_poster_arch.py
import base64, os, subprocess, pathlib
W, H = 2400, 1110
L = "logos"
C = dict(cf="#F38020", net="#8C4FFF", comp="#ED7100", db="#C925D1", sec="#DD344C", mgmt="#E7157B", edge="#1B6B5F", ci="#4b5563",
         ink="#1a2422", muted="#5c6a66", line="#c9d3cf", parent="#5b6b9e", oci="#C74634")
out = []

def data_uri(fn):
    b = base64.b64encode(open(os.path.join(L, fn), "rb").read()).decode()
    return ("data:image/svg+xml;base64," if fn.endswith(".svg") else "data:image/png;base64,") + b
def esc(s): return s.replace("&", "&amp;").replace("<", "&lt;")
def text(x, y, s, fs, color=None, weight=None, anchor=None):
    a = f' text-anchor="{anchor}"' if anchor else ""; w = f' font-weight="{weight}"' if weight else ""
    out.append(f'<text x="{x}" y="{y}" font-size="{fs}" fill="{color or C["ink"]}"{w}{a}>{esc(s)}</text>')

def tile(x, y, w, h, color, logo, title, *subs, fs=24, sfs=18):
    pad, lw = 22, (64 if logo else 0)
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="#fff" stroke="{C["line"]}" stroke-width="2"/>'
               f'<rect x="{x}" y="{y}" width="8" height="{h}" rx="4" fill="{color}"/>')
    if logo:
        out.append(f'<image href="{data_uri(logo)}" x="{x+pad}" y="{y+(h-lw)/2}" width="{lw}" height="{lw}" preserveAspectRatio="xMidYMid meet"/>')
    tx = x + pad + lw + (16 if logo else 0)
    block = fs + len(subs) * (sfs + 8)
    y0 = y + (h - block) / 2 + fs * 0.85
    text(tx, y0, title, fs, weight=700)
    for i, s in enumerate(subs):
        text(tx, y0 + 10 + (i + 1) * (sfs + 8), s, sfs, C["muted"])

def zone(x, y, w, h, fill, stroke, label, dash=False, logo=None, lfs=22):
    d = ' stroke-dasharray="10 8"' if dash else ""
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="18" fill="{fill}" stroke="{stroke}" stroke-width="3"{d}/>')
    lw = sum(lfs * (0.96 if ord(c) > 0x2E80 else 0.58) for c in label) + 40 + (36 if logo else 0)
    out.append(f'<rect x="{x+20}" y="{y-21}" width="{lw:.0f}" height="42" rx="6" fill="{stroke}"/>')
    if logo: out.append(f'<image href="{data_uri(logo)}" x="{x+32}" y="{y-14}" width="28" height="28"/>')
    text(x + 40 + (36 if logo else 0) - 8, y + 8, label, lfs, "#fff", 700)

def arrow(x1, y1, x2, y2, color="#3e4b47", dash=False, width=4):
    d = ' stroke-dasharray="12 9"' if dash else ""
    out.append(f'<path d="M{x1} {y1} L{x2} {y2}" fill="none" stroke="{color}" stroke-width="{width}"{d} marker-end="url(#arr)"/>')
def badge(x, y, n, color=None):
    out.append(f'<circle cx="{x}" cy="{y}" r="20" fill="{color or C["edge"]}"/>')
    text(x, y + 8, str(n), 22, "#fff", 800, "middle")

out += [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" font-family="Pretendard, Nanum Gothic, Noto Sans KR, Apple SD Gothic Neo, sans-serif">',
        '<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse"><path d="M0 0L10 5 0 10z" fill="context-stroke"/></marker></defs>',
        f'<rect width="{W}" height="{H}" fill="#fff"/>']

# ---- 1. 클라이언트 · 제휴사 ----
zone(40, 60, 520, 900, "#f4f8f6", C["edge"], "클라이언트 · 제휴사", lfs=26)
zone(64, 110, 472, 300, "#eaf5f1", C["edge"], "선생님 기기 (원본은 여기까지)", dash=True)
tile(84, 150, 432, 110, C["edge"], "aws_user.png", "교사 브라우저", fs=30)
tile(84, 280, 432, 110, C["edge"], "python_logo.svg", "얼굴 탐지 · 가림", "MediaPipe · 기기 안 처리", fs=30, sfs=20)
zone(64, 470, 472, 300, "#eef0f8", C["parent"], "제휴사 알림장 서버")
tile(84, 510, 432, 110, C["parent"], "aws_client.png", "세션 발급", "API 키 · 등록 IP", fs=30, sfs=20)
tile(84, 640, 432, 110, C["parent"], None, "콜백 수신", "HMAC 서명 검증", fs=30, sfs=20)
tile(84, 820, 432, 110, C["sec"], "terraform_logo.svg", "운영자", "Bastion 경유만", fs=30, sfs=20)

# ---- 2. Cloudflare ----
zone(640, 60, 440, 900, "#fff6ee", C["cf"], "Cloudflare", logo="cloudflare_logo.svg", lfs=26)
for i, t in enumerate(["DNS Proxy", "TLS Full (strict)", "WAF Rules", "Rate Limiting", "Bot Fight Mode", "No Cache · No Index"]):
    tile(664, 110 + i * 142, 392, 118, C["cf"], "cloudflare_logo.svg", t, fs=30)

# ---- 3. OCI ----
zone(1160, 60, 1200, 900, "#fdf6f5", C["oci"], "OCI Infrastructure", logo="aws_awscloud.png", lfs=26)
zone(1184, 110, 840, 830, "#ffffff", C["net"], "VCN · 3 Private Subnets", logo="aws_vpc.png")
zone(1204, 160, 800, 170, "#f6f2ff", C["net"], "public", dash=True, lfs=20)
tile(1224, 200, 376, 110, C["net"], "aws_alb.png", "Load Balancer", "Cloudflare IPs only", fs=30, sfs=20)
tile(1616, 200, 368, 110, C["sec"], "aws_securityhub.png", "Bastion", "operator SSH only", fs=30, sfs=20)
zone(1204, 380, 800, 220, "#fff7f0", C["comp"], "app · private", dash=True, lfs=20)
tile(1224, 420, 376, 160, C["comp"], "nginx_logo.svg", "backend1", "nginx + API container", "FD1", fs=30, sfs=20)
tile(1616, 420, 368, 160, C["comp"], "nginx_logo.svg", "backend2", "nginx + API container", "FD2", fs=30, sfs=20)
zone(1204, 650, 800, 272, "#fdf2fb", C["db"], "data · private", dash=True, lfs=20)
tile(1224, 690, 376, 100, C["db"], "postgresql_logo.svg", "db1 · PostgreSQL", "primary", fs=28, sfs=20)
tile(1616, 690, 368, 100, C["db"], "postgresql_logo.svg", "db2 · PostgreSQL", "standby (replica)", fs=28, sfs=20)
tile(1224, 806, 376, 100, C["db"], "redis_logo.svg", "db1 · Redis", "TTL snapshot · no disk", fs=28, sfs=20)
tile(1616, 806, 368, 100, C["ci"], "githubactions_logo.svg", "db2 · Deploy Runner", "self-hosted", fs=28, sfs=20)
zone(2044, 110, 296, 830, "#fff5f6", C["sec"], "Security · Mgmt", lfs=22)
svc = [("aws_kms.png", "KMS Key"), ("aws_secrets.png", "Vault Secret"), ("aws_users.png", "IAM"), ("aws_nat.png", "NAT GW"),
       ("aws_cloudwatch.png", "Logging"), ("aws_cloudtrail.png", "Audit · IaC")]
for i, (lg, t) in enumerate(svc):
    tile(2060, 150 + i * 130, 264, 110, C["sec"] if i < 4 else C["mgmt"], lg, t, fs=26)

# ---- 흐름 ----
arrow(516, 335, 664, 335, C["edge"], width=5); badge(590, 335, 1)                       # 기기 → CF
arrow(516, 565, 664, 565, C["parent"], width=5); badge(590, 565, 2, C["parent"])        # 제휴사 → CF
arrow(1056, 255, 1224, 255, C["cf"], width=5); badge(1140, 255, 3, C["cf"])             # CF → LB
arrow(1412, 310, 1412, 420, C["net"], width=5); arrow(1412, 310, 1800, 420, C["net"], width=5); badge(1700, 360, 4, C["net"])
arrow(1412, 580, 1412, 690, C["comp"], width=5); arrow(1800, 580, 1412, 690, C["comp"], width=5); badge(1700, 640, 5, C["comp"])
arrow(1600, 740, 1616, 740, C["db"], dash=True, width=4)                                # 복제
out.append(f'<path d="M1224 500 H1120 V1000 H600 V695 H516" fill="none" stroke="{C["parent"]}" stroke-width="5" stroke-dasharray="14 10" marker-end="url(#arr)"/>')
badge(860, 1000, 6, C["parent"]); text(895, 988, "서명 콜백", 26, C["parent"], 700)
out.append(f'<path d="M300 930 V1050 H2014 V365 H1800 V310" fill="none" stroke="{C["sec"]}" stroke-width="4" stroke-dasharray="12 9" marker-end="url(#arr)"/>')
text(1300, 1040, "운영자 SSH → Bastion → 사설 노드", 24, C["sec"], 700)
out.append(f'<path d="M2060 420 H2024" fill="none" stroke="{C["sec"]}" stroke-width="4" stroke-dasharray="8 7" marker-end="url(#arr)"/>')
text(40, 1092, "① 가린 사진 업로드  ② 세션 발급  ③ Cloudflare 통과  ④ LB → nginx · API  ⑤ 원장 기록  ⑥ 서명 콜백 → 복귀", 26, C["edge"], 700)
out.append("</svg>")
pathlib.Path("포스터_운영구성.svg").write_text("\n".join(out), encoding="utf-8")

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
html = pathlib.Path("_poster_arch.html")
font = pathlib.Path("../../../photo-guard-fe/node_modules/pretendard/dist/web/variable/woff2/PretendardVariable.woff2").resolve().as_uri()
# <img src=svg> 는 외부 글꼴을 못 쓰므로 SVG 를 문서에 직접 넣는다
html.write_text(f'<!doctype html><html><head><meta charset="utf-8"><style>@font-face{{font-family:Pretendard;src:url("{font}") format("woff2");font-weight:100 900}}'
                f'html,body{{margin:0;width:{W}px;height:{H}px;overflow:hidden}}svg{{display:block}}</style></head><body>' + "\n".join(out) + '</body></html>', encoding="utf-8")
subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=2", f"--window-size={W},{H}",
                "--virtual-time-budget=10000", "--screenshot=포스터_운영구성.png", html.resolve().as_uri()], check=True, capture_output=True)
html.unlink()
print("포스터_운영구성.svg/png", W * 2, "x", H * 2)
