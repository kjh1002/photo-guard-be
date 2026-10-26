# 시스템 아키텍처 SVG 생성기 (공식 로고 내장, 글자 폭 맞춤)
import base64, os
W, H = 1400, 990
L = "logos"
C = dict(cf="#F38020", net="#8C4FFF", comp="#ED7100", db="#C925D1", store="#3F8624", sec="#DD344C", mgmt="#E7157B",
         edge="#1B6B5F", ci="#4b5563", ink="#1a2422", muted="#5c6a66", line="#c9d3cf", parent="#5b6b9e")

def data_uri(fn):
    p = os.path.join(L, fn); b = base64.b64encode(open(p, "rb").read()).decode()
    return ("data:image/svg+xml;base64," if fn.endswith(".svg") else "data:image/png;base64,") + b

out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" font-family="Nanum Gothic, Noto Sans KR, Apple SD Gothic Neo, sans-serif">',
       '<defs><filter id="sh" x="-5%" y="-5%" width="110%" height="120%"><feDropShadow dx="0" dy="1.5" stdDeviation="1.5" flood-color="#1a2422" flood-opacity=".16"/></filter>'
       '<marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0L10 5 0 10z" fill="#3e4b47"/></marker>'
       '<marker id="arrG" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0L10 5 0 10z" fill="#1B6B5F"/></marker></defs>',
       f'<rect width="{W}" height="{H}" fill="#ffffff"/>']

def esc(s): return s.replace("&", "&amp;").replace("<", "&lt;")
def tw(s, fs):  # 대략적 글자 폭
    return sum(fs * (0.94 if ord(ch) > 0x2E80 else (0.62 if ch.isupper() else 0.56 if ch.isdigit() else 0.3 if ch in ' ·.,-/()' else 0.5)) for ch in s)
def fit(s, fs, maxw, minfs=9.5):
    while tw(s, fs) > maxw and fs > minfs: fs -= 0.5
    while tw(s, fs) > maxw and len(s) > 3: s = s[:-2] + "…"
    return s, fs

def tile(x, y, w, h, color, logo, title, sub="", fs=13.5, sub2=""):
    pad = 12; lw = 40 if logo else 0
    tx = x + pad + lw + (10 if logo else 0); maxw = x + w - tx - 8
    out.append(f'<g filter="url(#sh)"><rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="#fff" stroke="{C["line"]}"/>'
               f'<rect x="{x}" y="{y}" width="5" height="{h}" rx="2.5" fill="{color}"/></g>')
    if logo:
        out.append(f'<image href="{data_uri(logo)}" x="{x+pad}" y="{y + (h - lw) / 2}" width="{lw}" height="{lw}" preserveAspectRatio="xMidYMid meet"/>')
    t, tfs = fit(title, fs, maxw)
    lines = [l for l in [sub, sub2] if l]
    if not lines:
        out.append(f'<text x="{tx}" y="{y+h/2+tfs*0.36}" font-weight="700" font-size="{tfs}" fill="{C["ink"]}">{esc(t)}</text>')
    else:
        n = len(lines); block = tfs + 4 + n * 13.5
        y0 = y + (h - block) / 2 + tfs * 0.9
        out.append(f'<text x="{tx}" y="{y0}" font-weight="700" font-size="{tfs}" fill="{C["ink"]}">{esc(t)}</text>')
        for i, l in enumerate(lines):
            s2, sfs = fit(l, 10.5, maxw, minfs=9)
            out.append(f'<text x="{tx}" y="{y0 + 4 + (i+1)*13.5}" font-size="{sfs}" fill="{C["muted"]}">{esc(s2)}</text>')

def zone(x, y, w, h, fill, stroke, label, dash=False, labelbg=None, lx=None, logo=None):
    d = ' stroke-dasharray="7 5"' if dash else ""
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="{fill}" stroke="{stroke}" stroke-width="1.6"{d}/>')
    lw = tw(label, 12.5) + 24 + (22 if logo else 0); lx = x + 12 if lx is None else lx
    out.append(f'<rect x="{lx}" y="{y-12}" width="{lw}" height="24" rx="12" fill="{labelbg or stroke}"/>')
    if logo: out.append(f'<image href="{data_uri(logo)}" x="{lx+8}" y="{y-8}" width="16" height="16"/>')
    out.append(f'<text x="{lx + (30 if logo else 12)}" y="{y+4.5}" font-size="12.5" font-weight="700" fill="#fff">{esc(label)}</text>')

def arrow(x1, y1, x2, y2, n=None, color="#3e4b47", marker="arr", dash=False):
    d = ' stroke-dasharray="6 5"' if dash else ""
    out.append(f'<path d="M{x1} {y1} L{x2} {y2}" fill="none" stroke="{color}" stroke-width="2"{d} marker-end="url(#{marker})"/>')
    if n is not None: badge((x1 + x2) / 2, (y1 + y2) / 2, n)
def badge(x, y, n):
    out.append(f'<circle cx="{x}" cy="{y}" r="11" fill="{C["edge"]}"/><text x="{x}" y="{y+4.5}" text-anchor="middle" font-size="12" font-weight="700" fill="#fff">{n}</text>')

# ---- 제목 ----
out.append(f'<text x="24" y="36" font-size="22" font-weight="800" fill="{C["ink"]}">우리반 사진 지킴이 · 시스템 아키텍처 (OCI 운영 구성, 2026-10)</text>')
out.append(f'<text x="24" y="58" font-size="12.5" fill="{C["muted"]}">원본 사진은 선생님 기기 안에서만 처리되고, 서버는 세션 원장만 기록한 뒤 가린 사진을 제휴사(알림장)로 바로 전달한다 — 사진·이름은 저장하지 않는다.</text>')
out.append(f'<text x="24" y="78" font-size="12.5" font-weight="700" fill="{C["edge"]}">① 기기에서 가림 → ② 제휴사가 세션 생성(CPID·API 키·등록 IP) → ③ Cloudflare → ④ LB → ⑤ nginx·api 검증 → ⑥ 원장 기록 → ⑦ 서명 콜백으로 제휴사 전달 → ⑧ 복귀</text>')

# ---- 왼쪽: 기기 · 제휴사 · 운영자 ----
zone(20, 108, 250, 258, "#eaf5f1", C["edge"], "선생님 기기 · 원본은 여기까지", dash=True)
tile(34, 128, 222, 60, C["edge"], "aws_user.png", "교사 브라우저", "PG 결제창식 팝업 · React 화면")
tile(34, 198, 222, 82, C["edge"], "python_logo.svg", "브라우저 라이브러리", "MediaPipe BlazeFace · WASM", sub2="타일 탐지 · 모자이크 · 직접 가리기")
tile(34, 290, 222, 60, C["edge"], None, "원본 · 얼굴 좌표 미전송", "가린 JPEG(EXIF 제거)만 전송", fs=13)
zone(20, 392, 250, 160, "#eef0f8", C["parent"], "제휴사(알림장) 서버 · 다른 계정")
tile(34, 412, 222, 64, C["parent"], "aws_client.png", "알림장 서버", "demo.ezstudy.kr · SDK 1파일", sub2="CPID · API 키 · 등록 IP")
tile(34, 484, 222, 56, C["parent"], None, "콜백 수신 · 검증", "HMAC 서명 · 시간창 · 멱등 · 해시", fs=13)
zone(20, 578, 250, 96, "#f4f6f8", C["ci"], "운영자", labelbg=C["ci"])
tile(34, 598, 222, 62, C["ci"], "terraform_logo.svg", "노트북", "Terraform · OCI CLI · Bastion SSH")

# ---- Cloudflare ----
zone(300, 108, 226, 330, "#fff4ea", C["cf"], "Cloudflare", logo="cloudflare_logo.svg")
cf = [("DNS · 프록시", "photo-guard.cloud · 오리진 숨김"), ("TLS Full (strict)", "Origin CA 인증서 · HSTS"),
      ("캐시 규칙", "index no-cache · assets immutable"), ("색인 금지", "X-Robots-Tag · robots.txt")]
for i, (t, s_) in enumerate(cf):
    tile(314, 128 + i * 74, 198, 64, C["cf"], "cloudflare_logo.svg", t, s_, fs=13)

# ---- OCI ----
zone(560, 108, 820, 712, "#f6f8fb", "#C74634", "OCI ap-osaka-1 · PAYG 무료분 안(A1 4 OCPU/24 GB · 200 GB)", labelbg="#C74634")
zone(576, 144, 788, 540, "#ffffff", C["net"], "VCN 10.42.0.0/16 · NSG 3 · IGW/NAT/Service GW", labelbg=C["net"])
zone(590, 178, 760, 96, "#f6f2ff", C["net"], "public 10.42.0.0/24", dash=True)
tile(606, 200, 262, 60, C["net"], None, "Flexible LB 10 Mbps", "443은 Cloudflare 대역만 · TLS 종단", sub2="→ backend nginx:8080 · 헬스체크")
tile(882, 200, 220, 60, C["sec"], None, "Bastion", "허용 IP만 · 세션 3h · 22", fs=13)
tile(1116, 200, 220, 60, C["net"], None, "NAT GW · Service GW", "아웃바운드 · Vault 사설 경로", fs=13)
zone(590, 296, 760, 158, "#fff7f0", C["comp"], "app 10.42.10.0/24 · private · FD1/FD2", dash=True)
for i, name in enumerate(["backend1", "backend2"]):
    x = 606 + i * 380
    tile(x, 318, 360, 118, C["comp"], "nginx_logo.svg", f"{name} · A1 1 OCPU/6 GB", "nginx:8080 — 화면 정적 · /api 프록시 · 본문 상한 · 레이트리밋",
         sub2="api(FastAPI) — 세션 원장 · 노출 규칙 · 웹훅(SSRF 검사)", fs=13)
    for j, lg in enumerate(["python_logo.svg", "fastapi_logo.svg", "docker_logo.svg"]):
        out.append(f'<image href="{data_uri(lg)}" x="{x+300+j*18}" y="410" width="14" height="14"/>')
zone(590, 476, 760, 190, "#fdf2fb", C["db"], "data 10.42.20.0/24 · private · FD1/FD2", dash=True)
tile(606, 498, 360, 72, C["db"], "postgresql_logo.svg", "db1 · primary · A1 1/6", "PostgreSQL 17 — sessions 원장 · partners(키 해시·IP)", sub2="역할 분리 svc_api / svc_cli / 관리자", fs=13)
tile(606, 578, 360, 72, C["db"], "redis_logo.svg", "db1 · Redis 7", "동결 아동 스냅샷(TTL) · 레이트리밋 · RDB/AOF 끔", sub2="보존기간 지난 원장 삭제 타이머(03:30 UTC)", fs=13)
tile(986, 498, 350, 72, C["db"], "postgresql_logo.svg", "db2 · standby · A1 1/6", "PostgreSQL 스트리밍 복제 · Redis 레플리카", sub2="자동 failover 없음(수동 promote)", fs=13)
tile(986, 578, 350, 72, C["ci"], "githubactions_logo.svg", "db2 · 배포 러너", "GitHub self-hosted runner(아웃바운드만)", sub2="ARM64 빌드 → db1 migrate → backend 롤링", fs=13)
tile(576, 700, 250, 64, C["sec"], None, "Vault · AES 키 · Secret 3", "역할별 비밀 → Instance Principal로 .env", fs=13)
tile(840, 700, 250, 64, C["mgmt"], None, "Logging · Monitoring", "LB 오류 로그 30일 · 기본 지표", fs=13)
tile(1104, 700, 260, 64, C["sec"], None, "동적 그룹 3 · IAM 정책", "역할별 Secret 읽기 · 러너 LB use", fs=13)

# ---- 하단 ----
zone(20, 838, 516, 116, "#f4f6f8", C["edge"], "로컬 개발 · 시연", labelbg=C["edge"], logo="docker_logo.svg")
tile(34, 860, 214, 74, C["edge"], "docker_logo.svg", "docker compose", "운영과 같은 이미지·nginx·PG·Redis", sub2="시험 전용 DB · check.sh")
tile(262, 860, 260, 74, C["edge"], None, "화면 단독 실행", "npm run dev → #/dev 가짜 세션", sub2="editor-demo.html 편집기 데모", fs=13)
zone(570, 838, 810, 116, "#f4f6f8", C["ci"], "CI/CD · IaC", labelbg=C["ci"], logo="github_logo.svg")
ci = [("githubactions_logo.svg", "check (push마다)", "pytest·ruff·bandit·semgrep·pip-audit·gitleaks·SBOM"), ("github_logo.svg", "Run workflow", "사람이 누르는 승인 게이트"),
      ("docker_logo.svg", "db2 러너 빌드", "네이티브 ARM64 · 해시 고정 설치"), ("nginx_logo.svg", "롤링 배포", "LB drain → 교체 → 헬스 확인"), ("terraform_logo.svg", "Terraform", "infra/oci · mock 시험")]
for i, (lg, t, s_) in enumerate(ci):
    x = 586 + i * 158
    tile(x, 862, 146, 66, C["ci"], lg, t, s_, fs=12.5)
    if i < 4: out.append(f'<path d="M{x+146} 895 L{x+158} 895" stroke="{C["ci"]}" stroke-width="2" marker-end="url(#arr)"/>')

# ---- 화살표 ----
arrow(256, 158, 314, 158, n=1, color=C["edge"], marker="arrG")
arrow(256, 444, 314, 444, n=2, color=C["parent"])
arrow(512, 230, 606, 230, n=3)
arrow(737, 260, 737, 318, n=4); arrow(737, 260, 1117, 318)
arrow(786, 436, 786, 498, n=5); arrow(1166, 436, 966, 498)
arrow(966, 534, 986, 534, dash=True)                           # 복제
out.append(f'<text x="930" y="470" font-size="11" fill="{C["muted"]}">⑥ 원장 기록 · 조건부 UPDATE 상태기계</text>')
out.append(f'<path d="M606 400 H548 V520 H262" fill="none" stroke="{C["parent"]}" stroke-width="2" stroke-dasharray="6 5" marker-end="url(#arr)"/>'); badge(548, 470, 7)
out.append(f'<text x="330" y="470" font-size="11" fill="{C["parent"]}">⑦ 서명 콜백(HTTPS·공인 IP만) · ⑧ 복귀</text>')
arrow(992, 260, 992, 318, color=C["sec"], dash=True)            # Bastion → 노드
arrow(1160, 578, 1160, 436, color=C["ci"], dash=True)           # 러너 → backend
out.append(f'<path d="M700 700 V682 H584 V380 H606" fill="none" stroke="{C["sec"]}" stroke-width="2" stroke-dasharray="6 5" marker-end="url(#arr)"/>')  # Vault → 노드 .env (VCN 왼쪽 가장자리로)
out.append(f'<path d="M280 108 V 560" stroke="{C["edge"]}" stroke-width="2.5" stroke-dasharray="4 6"/>')
out.append(f'<text x="286" y="590" font-size="12" font-weight="700" fill="{C["edge"]}">원본 사진 경계</text><text x="286" y="607" font-size="11" fill="{C["muted"]}">이 선을 넘는 것은 가린 사진과</text><text x="286" y="622" font-size="11" fill="{C["muted"]}">세션·동의 스냅샷뿐 (서버 비저장)</text>')

# ---- 범례 ----
lg = [(C["edge"], "기기 내 처리"), (C["parent"], "제휴사"), (C["cf"], "Cloudflare"), (C["net"], "OCI 네트워크"), (C["comp"], "컴퓨트"), (C["db"], "데이터"), (C["sec"], "보안·접근"), (C["ci"], "CI/CD")]
for i, (col, t) in enumerate(lg):
    x = 360 + i * 118
    out.append(f'<rect x="{x}" y="{H-24}" width="12" height="12" rx="3" fill="{col}"/><text x="{x+17}" y="{H-13}" font-size="11" fill="{C["muted"]}">{t}</text>')
out.append(f'<text x="24" y="{H-13}" font-size="10.5" fill="{C["muted"]}">아이콘: Simple Icons 브랜드 로고 · 상세: infra/oci/README.md</text>')
out.append('</svg>')
open("시스템_아키텍처.svg", "w", encoding="utf-8").write("\n".join(out))
print("시스템_아키텍처.svg", sum(len(s) for s in out) // 1024, "KB")
