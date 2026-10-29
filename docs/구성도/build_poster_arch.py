# 포스터용 운영 구성도 생성기: 클라이언트·제휴사 → Cloudflare → OCI 인프라 (큰 글씨, 핵심 요소만). 사용: python3 build_poster_arch.py
import base64, os, subprocess, pathlib
W, H = 2400, 1140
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

def icon(kind, x, y, s, color):
    if kind == "person":
        out.append(f'<circle cx="{x+s/2}" cy="{y+s*0.32}" r="{s*0.18}" fill="none" stroke="{color}" stroke-width="{s*0.07}"/>'
                   f'<path d="M{x+s*0.14} {y+s*0.92} a{s*0.36} {s*0.36} 0 0 1 {s*0.72} 0" fill="none" stroke="{color}" stroke-width="{s*0.07}" stroke-linecap="round"/>')
    elif kind == "face":
        k = s * 0.22; w = s * 0.07
        for px, py, dx, dy in ((x, y, 1, 1), (x+s, y, -1, 1), (x, y+s, 1, -1), (x+s, y+s, -1, -1)):
            out.append(f'<path d="M{px} {py+dy*k} V{py} H{px+dx*k}" fill="none" stroke="{color}" stroke-width="{w}" stroke-linecap="round"/>')
        out.append(f'<circle cx="{x+s/2}" cy="{y+s/2}" r="{s*0.2}" fill="none" stroke="{color}" stroke-width="{w}"/>'
                   f'<circle cx="{x+s*0.43}" cy="{y+s*0.46}" r="{s*0.025}" fill="{color}"/><circle cx="{x+s*0.57}" cy="{y+s*0.46}" r="{s*0.025}" fill="{color}"/>')
    elif kind == "monitor":
        out.append(f'<rect x="{x+s*0.08}" y="{y+s*0.16}" width="{s*0.84}" height="{s*0.56}" rx="{s*0.06}" fill="none" stroke="{color}" stroke-width="{s*0.07}"/>'
                   f'<path d="M{x+s*0.35} {y+s*0.88} H{x+s*0.65} M{x+s/2} {y+s*0.72} V{y+s*0.88}" stroke="{color}" stroke-width="{s*0.07}" stroke-linecap="round"/>')
    elif kind == "laptop":
        out.append(f'<rect x="{x+s*0.14}" y="{y+s*0.18}" width="{s*0.72}" height="{s*0.5}" rx="{s*0.05}" fill="none" stroke="{color}" stroke-width="{s*0.07}"/>'
                   f'<path d="M{x+s*0.04} {y+s*0.8} H{x+s*0.96}" stroke="{color}" stroke-width="{s*0.08}" stroke-linecap="round"/>')
    elif kind == "cloud":
        out.append(f'<path d="M{x+s*0.28} {y+s*0.78} h{s*0.46} a{s*0.17} {s*0.17} 0 0 0 0-{s*0.34} a{s*0.24} {s*0.24} 0 0 0-{s*0.46}-{s*0.08} a{s*0.16} {s*0.16} 0 0 0-{s*0.22} {s*0.16} a{s*0.13} {s*0.13} 0 0 0 {s*0.06} {s*0.26} z" fill="none" stroke="{color}" stroke-width="{s*0.07}" stroke-linejoin="round"/>')

def tile(x, y, w, h, color, logo, title, *subs, fs=24, sfs=18):
    pad, lw = 22, (64 if logo else 0)
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="#fff" stroke="{C["line"]}" stroke-width="2"/>'
               f'<rect x="{x}" y="{y}" width="8" height="{h}" rx="4" fill="{color}"/>')
    if logo:
        ix, iy = x + pad, y + (h - lw) / 2
        if isinstance(logo, tuple):
            kind, arg = logo
            if kind == "chip":
                out.append(f'<rect x="{ix}" y="{iy}" width="{lw}" height="{lw}" rx="12" fill="{color}"/>')
                text(ix + lw / 2, iy + lw / 2 + 8, arg, 22, "#fff", 800, "middle")
            else:
                icon(kind, ix, iy, lw, color)
        else:
            out.append(f'<image href="{data_uri(logo)}" x="{ix}" y="{iy}" width="{lw}" height="{lw}" preserveAspectRatio="xMidYMid meet"/>')
    tx = x + pad + lw + (16 if logo else 0)
    block = fs + len(subs) * (sfs + 8)
    y0 = y + (h - block) / 2 + fs * 0.85
    text(tx, y0, title, fs, weight=700)
    for i, s in enumerate(subs):
        text(tx, y0 + 10 + (i + 1) * (sfs + 8), s, sfs, C["muted"])

def zone(x, y, w, h, fill, stroke, label, dash=False, icon_kind=None, lfs=22):
    d = ' stroke-dasharray="10 8"' if dash else ""
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="18" fill="{fill}" stroke="{stroke}" stroke-width="3"{d}/>')
    lw = sum(lfs * (0.96 if ord(c) > 0x2E80 else 0.58) for c in label) + 40 + (36 if icon_kind else 0)
    out.append(f'<rect x="{x+20}" y="{y-21}" width="{lw:.0f}" height="42" rx="6" fill="{stroke}"/>')
    if icon_kind: icon(icon_kind, x + 30, y - 15, 30, "#fff")
    text(x + 40 + (36 if icon_kind else 0) - 8, y + 8, label, lfs, "#fff", 700)

def path(d, color, dash=None, width=5, arrow=True):
    dd = f' stroke-dasharray="{dash}"' if dash else ""
    m = ' marker-end="url(#arr)"' if arrow else ""
    out.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{width}"{dd} stroke-linejoin="round"{m}/>')
def badge(x, y, n, color=None):
    out.append(f'<circle cx="{x}" cy="{y}" r="21" fill="{color or C["edge"]}" stroke="#fff" stroke-width="3"/>')
    text(x, y + 8, str(n), 22, "#fff", 800, "middle")

out += [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" font-family="Pretendard, Nanum Gothic, Noto Sans KR, Apple SD Gothic Neo, sans-serif">',
        '<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse"><path d="M0 0L10 5 0 10z" fill="context-stroke"/></marker></defs>',
        f'<rect width="{W}" height="{H}" fill="#fff"/>']

# ---- 1. 클라이언트 · 제휴사 ----
zone(40, 60, 520, 900, "#f4f8f6", C["edge"], "클라이언트 · 제휴사", lfs=26)
zone(64, 110, 472, 300, "#eaf5f1", C["edge"], "선생님 기기 (원본은 여기까지)", dash=True)
tile(84, 150, 432, 110, C["edge"], ("person", None), "교사 브라우저", fs=30)
tile(84, 280, 432, 110, C["edge"], ("face", None), "얼굴 탐지 · 가림 · 검수", "브라우저 안 처리", fs=30, sfs=20)
zone(64, 470, 472, 300, "#eef0f8", C["parent"], "제휴사 알림장 서버")
tile(84, 510, 432, 110, C["parent"], ("monitor", None), "세션 발급", "API 키 · 등록 IP", fs=30, sfs=20)
tile(84, 640, 432, 110, C["parent"], ("monitor", None), "콜백 수신 · 저장", "HMAC 서명 검증", fs=30, sfs=20)
tile(84, 820, 432, 110, C["sec"], ("laptop", None), "운영자", "Bastion 경유만", fs=30, sfs=20)

# ---- 2. Cloudflare ----
zone(640, 60, 440, 900, "#fff6ee", C["cf"], "Cloudflare", lfs=26)
for i, t in enumerate(["DNS Proxy", "TLS Full (strict)", "WAF Rules", "Rate Limiting", "Bot Fight Mode", "No Cache · No Index"]):
    tile(664, 110 + i * 142, 392, 118, C["cf"], "cloudflare_logo.svg", t, fs=30)

# ---- 3. OCI ----
zone(1160, 60, 1200, 900, "#fdf6f5", C["oci"], "OCI Infrastructure", icon_kind="cloud", lfs=26)
zone(1184, 110, 840, 830, "#ffffff", C["net"], "VCN")
zone(1204, 160, 800, 170, "#f6f2ff", C["net"], "public subnet", dash=True, lfs=20)
tile(1224, 200, 376, 110, C["net"], ("chip", "LB"), "Load Balancer", "Cloudflare IPs only", fs=30, sfs=20)
tile(1616, 200, 368, 110, C["sec"], ("chip", "SSH"), "Bastion", "operator access only", fs=30, sfs=20)
zone(1204, 380, 800, 220, "#fff7f0", C["comp"], "app subnet · private", dash=True, lfs=20)
tile(1224, 420, 376, 160, C["comp"], "nginx_logo.svg", "backend1", "nginx + API container", "FD1", fs=30, sfs=20)
tile(1616, 420, 368, 160, C["comp"], "nginx_logo.svg", "backend2", "nginx + API container", "FD2", fs=30, sfs=20)
zone(1204, 650, 800, 272, "#fdf2fb", C["db"], "data subnet · private", dash=True, lfs=20)
tile(1224, 690, 376, 100, C["db"], "postgresql_logo.svg", "db1 · PostgreSQL", "primary · session ledger", fs=28, sfs=20)
tile(1616, 690, 368, 100, C["db"], "postgresql_logo.svg", "db2 · PostgreSQL", "standby (replica)", fs=28, sfs=20)
tile(1224, 806, 376, 100, C["db"], "redis_logo.svg", "db1 · Redis", "TTL snapshot · no disk", fs=28, sfs=20)
tile(1616, 806, 368, 100, C["ci"], "githubactions_logo.svg", "db2 · Deploy Runner", "self-hosted", fs=28, sfs=20)
zone(2044, 110, 296, 830, "#fff5f6", C["sec"], "Security · Mgmt", lfs=22)
svc = [("KMS", "KMS Key"), ("VLT", "Vault Secret"), ("IAM", "IAM"), ("NAT", "NAT GW"), ("LOG", "Logging"), ("AUD", "Audit · IaC")]
for i, (ab, t) in enumerate(svc):
    tile(2060, 150 + i * 130, 264, 110, C["sec"] if i < 4 else C["mgmt"], ("chip", ab), t, fs=26)

# ---- 사진 흐름 (실선, 번호) ----
path("M516 565 H664", C["parent"]); badge(590, 565, 1, C["parent"])
badge(500, 300, 2)
path("M516 335 H664", C["edge"]); badge(590, 335, 3)
path("M1056 255 H1224", C["cf"])
path("M1412 310 V420", C["net"]); path("M1412 350 H1800 V420", C["net"]); badge(1500, 350, 4, C["net"])
path("M1412 580 V690", C["comp"]); path("M1800 580 V640 H1412", C["comp"], arrow=False)
path("M1600 740 H1616", C["db"], dash="8 7", width=4)
path("M1224 500 H1120 V1030 H620 V695 H516", C["parent"]); badge(860, 1030, 5, C["parent"])
text(895, 1016, "서명 콜백 → 저장 확인 → 알림장 복귀", 24, C["parent"], 700)
# ---- 운영자 접근 (빨간 점선) ----
path("M300 930 V1078 H2014 V255 H1984", C["sec"], dash="12 9", width=4)
path("M1900 310 V420", C["sec"], dash="8 7", width=3)
text(1300, 1064, "운영자 접근 경로: SSH → Bastion → private nodes", 22, C["sec"], 700)
path("M2060 420 H2024", C["sec"], dash="8 7", width=4)

text(40, 1126, "① 세션 발급   ② 교사 검수·가림   ③ 가린 사진 업로드   ④ 서버 검증 · 원장 기록   ⑤ 제휴사 전달 · 저장 확인", 26, C["edge"], 700)
out.append("</svg>")
pathlib.Path("포스터_운영구성.svg").write_text("\n".join(out), encoding="utf-8")

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
html = pathlib.Path("_poster_arch.html")
font = pathlib.Path("../../../photo-guard-fe/node_modules/pretendard/dist/web/variable/woff2/PretendardVariable.woff2").resolve().as_uri()
html.write_text(f'<!doctype html><html><head><meta charset="utf-8"><style>@font-face{{font-family:Pretendard;src:url("{font}") format("woff2");font-weight:100 900}}'
                f'html,body{{margin:0;width:{W}px;height:{H}px;overflow:hidden}}svg{{display:block}}</style></head><body>' + "\n".join(out) + '</body></html>', encoding="utf-8")
subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=2", f"--window-size={W},{H}",
                "--virtual-time-budget=10000", "--screenshot=포스터_운영구성.png", html.resolve().as_uri()], check=True, capture_output=True)
html.unlink()
print("포스터_운영구성.svg/png", W * 2, "x", H * 2)
