# 시스템 아키텍처 SVG 생성기 (공식 로고 내장, 글자 폭 맞춤)
import base64, os
W, H = 2000, 1200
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
    lw = tw(label, 12.5) * 1.12 + 30 + (22 if logo else 0); lx = x + 12 if lx is None else lx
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
out.append(f'<text x="28" y="40" font-size="26" font-weight="800" fill="{C["ink"]}">우리반 사진 지킴이 · 시스템 아키텍처 (OCI 운영 구성, 2026-10-27)</text>')
out.append(f'<text x="28" y="64" font-size="13.5" fill="{C["muted"]}">원본 사진은 선생님 기기 안에서만 처리되고, 서버는 세션 원장만 기록한 뒤 가린 사진을 제휴사(알림장)로 서명 콜백으로 전달한다 — 사진·이름은 어느 계층에도 저장하지 않는다.</text>')
out.append(f'<text x="28" y="86" font-size="13.5" font-weight="700" fill="{C["edge"]}">① 기기에서 가림 → ② 제휴사가 세션 생성(CPID·API 키·등록 IP) → ③ Cloudflare(WAF·봇 차단) → ④ LB(443, Cloudflare 대역만) → ⑤ nginx·API 검증 → ⑥ 원장 기록 → ⑦ 서명 콜백 → ⑧ 복귀</text>')

# ---- 왼쪽: 기기 · 제휴사 · 운영자 ----
zone(20, 120, 290, 270, "#eaf5f1", C["edge"], "선생님 기기 · 원본은 여기까지", dash=True)
tile(34, 140, 262, 64, C["edge"], "aws_user.png", "교사 브라우저", "PG 결제창식 팝업 · React 화면", fs=14)
tile(34, 212, 262, 86, C["edge"], "python_logo.svg", "브라우저 라이브러리", "MediaPipe BlazeFace · WASM(자체 호스팅)", sub2="타일 탐지 · 모자이크 · 직접 가리기", fs=14)
tile(34, 306, 262, 70, C["edge"], None, "원본 · 얼굴 좌표 미전송", "가린 JPEG(EXIF 제거)만 서버로", fs=14)
zone(20, 420, 290, 170, "#eef0f8", C["parent"], "제휴사(알림장) 서버 · 다른 OCI 계정")
tile(34, 440, 262, 68, C["parent"], "aws_client.png", "알림장 서버 (demo.ezstudy.kr)", "SDK 1파일 · CPID · API 키 · 등록 IP", sub2="User-Agent 고정 · https만", fs=13.5)
tile(34, 516, 262, 62, C["parent"], None, "콜백 수신 · 검증", "HMAC 서명 · 시간창 · 멱등 · 사진 해시", fs=14)
zone(20, 622, 290, 108, "#fdf0f2", C["sec"], "운영자 (admin_cidrs 에 등록된 IP만)", labelbg=C["sec"])
tile(34, 642, 262, 74, C["sec"], "terraform_logo.svg", "노트북", "Terraform · OCI CLI", sub2="Bastion 세션 → 노드 SSH (키 인증)", fs=14)

# ---- Cloudflare ----
zone(340, 120, 262, 470, "#fff4ea", C["cf"], "Cloudflare (경계)", logo="cloudflare_logo.svg")
cf = [("DNS 프록시", "photo-guard.cloud · 오리진 IP 숨김"), ("TLS Full (strict)", "Origin CA · 최소 TLS 1.2 · HSTS"),
      ("WAF 사용자 규칙", "/api/v1/sessions* 제휴사 IP만", "complete 10회/10초 레이트리밋"),
      ("Bot Fight Mode", "자동화 트래픽 차단 (UA 서명 포함)"), ("캐시 · 색인 금지", "/api 캐시 우회 · index no-store", "X-Robots-Tag · robots.txt")]
y = 140
for item in cf:
    h = 70 if len(item) == 2 else 84
    tile(354, y, 234, h, C["cf"], "cloudflare_logo.svg", item[0], item[1], sub2=(item[2] if len(item) == 3 else ""), fs=13.5)
    y += h + 8

# ---- OCI ----
zone(632, 120, 1348, 820, "#f6f8fb", "#C74634", "OCI ap-osaka-1 · 컴파트먼트 photoguard · A1 4 OCPU/24 GB · 블록 200 GB (PAYG 무료분 안)", labelbg="#C74634", logo="aws_awscloud.png")
zone(648, 160, 940, 760, "#ffffff", C["net"], "VCN 10.42.0.0/16 · NSG 3개(lb / app / data)", labelbg=C["net"], logo="aws_vpc.png")
# public
zone(662, 196, 912, 120, "#f6f2ff", C["net"], "public 10.42.0.0/24 · 인터넷 게이트웨이 경로", dash=True)
tile(678, 218, 300, 84, C["net"], "aws_alb.png", "Flexible LB 10 Mbps", "443 ingress = Cloudflare IPv4 대역만(NSG lb)", sub2="TLS 종단(modern cipher) → nginx:8080 헬스체크", fs=14)
tile(992, 218, 290, 84, C["sec"], "aws_securityhub.png", "Bastion 서비스 (STANDARD)", "클라이언트 IP = admin_cidrs · 세션 ≤ 3시간", sub2="대상: 노드 22 (사설 IP) · 키 인증 · 세션마다 승인", fs=14)
tile(1296, 218, 262, 84, C["net"], "aws_nat.png", "NAT GW · Service GW", "아웃바운드 80/443 (콜백·패키지)", sub2="Service GW = Vault·IMDS·OCI API 사설 경로", fs=14)
# app
zone(662, 340, 912, 180, "#fff7f0", C["comp"], "app 10.42.10.0/24 · private · FD1 / FD2 (동적 그룹 api)", dash=True)
for i, (name, fd) in enumerate([("backend1 · 10.42.10.11", "FD1"), ("backend2 · 10.42.10.12", "FD2")]):
    x = 678 + i * 450
    tile(x, 362, 430, 140, C["comp"], "nginx_logo.svg", f"{name} · A1 1 OCPU / 6 GB · {fd}", "nginx:8080 — 정적 화면 · /api 프록시 · 본문 16 KB(업로드 11 MiB) · 30 r/s · 보안 헤더·CSP",
         sub2="api(FastAPI) 컨테이너 — read_only · cap_drop ALL · 비루트 · IMDS 차단(iptables)", fs=14)
    out.append(f'<text x="{x+62}" y="{y0 if False else 472}" font-size="11.5" fill="{C["muted"]}">세션 원장·노출 규칙·이미지 격리 자식(10초·1 GiB)·웹훅(SSRF 검사·리다이렉트 비추종)</text>')
    for j, lg in enumerate(["python_logo.svg", "fastapi_logo.svg", "docker_logo.svg"]):
        out.append(f'<image href="{data_uri(lg)}" x="{x+360+j*20}" y="478" width="16" height="16"/>')
# data
zone(662, 544, 912, 356, "#fdf2fb", C["db"], "data 10.42.20.0/24 · private · FD1 / FD2 (동적 그룹 primary · standby)", dash=True)
tile(678, 566, 430, 96, C["db"], "postgresql_logo.svg", "db1 · 10.42.20.11 · primary · A1 1/6 · FD1", "PostgreSQL 17 — sessions 원장 · partners(키 해시·허용 IP·암호화된 웹훅 비밀)", sub2="역할 분리 svc_api / svc_cli / 관리자(migrate만) · 비밀번호는 Vault", fs=14)
tile(678, 672, 430, 96, C["db"], "redis_logo.svg", "db1 · Redis 7", "동결 아동 스냅샷(TTL 15분) · 레이트리밋 · 업로드 슬롯 카운터", sub2="RDB/AOF 끔(디스크에 남지 않음) · 원장 보존 90일 삭제 타이머 03:30 UTC", fs=14)
tile(1128, 566, 430, 96, C["db"], "postgresql_logo.svg", "db2 · 10.42.20.12 · standby · A1 1/6 · FD2", "PostgreSQL 스트리밍 복제 · Redis 레플리카 (NSG data↔data 5432/6379)", sub2="자동 failover 없음 — 수동 promote (대회 후 과제)", fs=14)
tile(1128, 672, 430, 96, C["ci"], "githubactions_logo.svg", "db2 · 배포 러너 (GitHub self-hosted)", "아웃바운드만 · Run workflow 승인 뒤 ARM64 이미지 빌드", sub2="db1 migrate → backend LB drain → 교체 → 재등록 (IAM: LB use)", fs=14)
tile(678, 788, 880, 92, "#8a8f98", "aws_guardduty.png", "노드 공통 강화 (bootstrap.sh · cloud-init)", "iptables DOCKER-USER: 컨테이너→169.254.169.254(IMDS) DROP · 외부→컨테이너 직접 유입 차단(VCN·응답만) · SSH는 VCN 안에서만",
     sub2="deploy 계정 = sudoers 허용 명령만 · 비밀은 Vault에서 받은 .env(600)만 · Docker 로그 로컬", fs=14)

# ---- OCI 보안·관리 서비스 (VCN 밖) ----
zone(1604, 160, 362, 760, "#fff5f6", C["sec"], "OCI 보안·관리 서비스 (리전 서비스 · Service GW 경유)", labelbg=C["sec"])
tile(1618, 196, 334, 84, C["sec"], "aws_kms.png", "KMS 마스터 키 (Vault)", "photoguard-vault (DEFAULT) · AES-256 · SOFTWARE 보호", sub2="Secret 암호화 전용 · 키 자료는 노드에 내려가지 않음", fs=14)
tile(1618, 290, 334, 84, C["sec"], "aws_secrets.png", "Vault Secret 3개 (api / primary / standby)", "DB·Redis 암호 · 페퍼 2종 · SECRETS_KEY(AES-GCM·표식 키)", sub2="노드가 기동 시 Instance Principal로 읽어 .env 생성", fs=14)
tile(1618, 384, 334, 84, C["sec"], "aws_users.png", "IAM · 동적 그룹 3 · 정책", "노드를 인스턴스 OCID로 묶고 역할별 권한만 부여", sub2="자기 Secret 1개만 read · standby만 LB use · 자격증명 파일 없음", fs=14)
tile(1618, 478, 334, 84, C["sec"], "aws_securityhub.png", "Bastion 서비스 (관리 플레인)", "세션 생성은 OCI API(운영자 IAM 사용자) · 허용 IP 목록", sub2="SSH 포트 포워딩 세션 → 노드 사설 IP:22 · 자동 만료", fs=14)
tile(1618, 572, 334, 84, C["mgmt"], "aws_cloudwatch.png", "Logging · Monitoring", "LB 오류 로그 30일 · 노드 CPU 알람(토픽 지정 시)", sub2="앱 security_event 로그 — 토큰·사진·이름 미기록", fs=14)
tile(1618, 666, 334, 84, C["mgmt"], "aws_cloudtrail.png", "Audit · IaC 이력", "OCI Audit(테넌시 기본) — 콘솔·API 호출 기록", sub2="Terraform 코드 + deployment.json 으로 구성 변경 추적", fs=14)
tile(1618, 760, 334, 84, "#8a8f98", "aws_s3.png", "미생성 (선택 서비스)", "Object Storage · Queue · Email Delivery 없음", sub2="→ 사진·큐·메일 저장소 자체가 존재하지 않음", fs=14)

# ---- 하단 ----
zone(20, 972, 582, 130, "#f4f6f8", C["edge"], "로컬 개발 · 시연", labelbg=C["edge"], logo="docker_logo.svg")
tile(34, 994, 270, 90, C["edge"], "docker_logo.svg", "docker compose", "운영과 같은 이미지 · nginx · PG · Redis", sub2="시험 전용 DB · ./scripts/check.sh", fs=14)
tile(318, 994, 270, 90, C["edge"], None, "화면 단독 실행", "npm run dev → #/dev 가짜 세션", sub2="알림장 데모는 VITE_MOCK=1", fs=14)
zone(632, 972, 1348, 130, "#f4f6f8", C["ci"], "CI/CD · IaC (배포는 사람이 누르는 Run workflow 로만)", labelbg=C["ci"], logo="github_logo.svg")
ci = [("githubactions_logo.svg", "check (push마다)", "pytest 127 · ruff · bandit · semgrep", "pip-audit · gitleaks · CycloneDX SBOM"),
      ("github_logo.svg", "Run workflow", "workflow_dispatch = 승인 게이트", "self-hosted 러너(db2)가 받음"),
      ("docker_logo.svg", "db2 러너 빌드", "네이티브 ARM64 이미지", "requirements.lock 해시 고정 설치"),
      ("nginx_logo.svg", "롤링 배포", "LB drain(45초) → 교체 → 헬스 확인", "backend1 → backend2 순차"),
      ("terraform_logo.svg", "Terraform", "infra/oci · plan은 mock 시험", "apply는 운영자 노트북에서만")]
for i, (lg, t, s1, s2) in enumerate(ci):
    x = 648 + i * 266
    tile(x, 994, 248, 90, C["ci"], lg, t, s1, sub2=s2, fs=13.5)
    if i < 4: out.append(f'<path d="M{x+248} 1039 L{x+266} 1039" stroke="{C["ci"]}" stroke-width="2" marker-end="url(#arr)"/>')

# ---- 화살표 ----
arrow(296, 172, 354, 172, n=1, color=C["edge"], marker="arrG")             # 교사 → Cloudflare
arrow(296, 474, 354, 474, n=2, color=C["parent"])                          # 제휴사 → Cloudflare
arrow(588, 258, 678, 258, n=3)                                              # Cloudflare → LB
arrow(828, 302, 828, 362, n=4); arrow(828, 302, 1290, 362)                 # LB → backend1/2
arrow(880, 502, 880, 566, n=5); arrow(1160, 502, 1112, 566)                # backend → db1
arrow(1108, 614, 1128, 614, dash=True)                                      # 복제
out.append(f'<text x="905" y="536" font-size="12" fill="{C["muted"]}">⑥ 원장 기록 · 조건부 UPDATE 상태기계 · 스냅샷 TTL</text>')
out.append(f'<path d="M678 440 H616 V560 H302" fill="none" stroke="{C["parent"]}" stroke-width="2" stroke-dasharray="6 5" marker-end="url(#arr)"/>'); badge(616, 500, 7)
out.append(f'<text x="360" y="612" font-size="12" fill="{C["parent"]}">⑦ 서명 콜백(HTTPS·공인 IP만·NAT GW 경유) · ⑧ 복귀 URL</text>')
# 운영자 → Bastion → 노드
out.append(f'<path d="M296 680 H612 V102 H1100 V218" fill="none" stroke="{C["sec"]}" stroke-width="2.2" stroke-dasharray="7 5" marker-end="url(#arr)"/>')
out.append(f'<text x="1010" y="192" font-size="12" font-weight="700" fill="{C["sec"]}">운영자 SSH → Bastion 세션(허용 IP · ≤3h) → 노드 22</text>')
arrow(1137, 302, 1137, 362, color=C["sec"], dash=True)                      # Bastion → backend
# Vault → 노드 (.env)
out.append(f'<path d="M1618 332 H1596 V330 H1574" fill="none" stroke="{C["sec"]}" stroke-width="2.2" stroke-dasharray="7 5" marker-end="url(#arr)"/>')
out.append(f'<text x="1296" y="326" font-size="12" font-weight="700" fill="{C["sec"]}">Vault → Service GW → 노드 .env (Instance Principal)</text>')
out.append(f'<path d="M1618 520 H1600 V206 H1180 V218" fill="none" stroke="{C["sec"]}" stroke-width="1.8" stroke-dasharray="4 5" marker-end="url(#arr)"/>')  # Bastion 서비스 → 엔드포인트
# 러너 → backend
out.append(f'<path d="M1558 720 H1578 V440 H1562" fill="none" stroke="{C["ci"]}" stroke-width="2" stroke-dasharray="6 5" marker-end="url(#arr)"/>')
out.append(f'<text x="1290" y="536" font-size="12" fill="{C["ci"]}">배포 러너 → 노드 ssh(deploy) · LB API</text>')
# 원본 경계
out.append(f'<path d="M322 120 V 600" stroke="{C["edge"]}" stroke-width="2.5" stroke-dasharray="4 6"/>')
out.append(f'<text x="330" y="630" font-size="12.5" font-weight="700" fill="{C["edge"]}">원본 사진 경계</text><text x="330" y="648" font-size="11.5" fill="{C["muted"]}">이 선을 넘는 것은 가린 사진과</text><text x="330" y="664" font-size="11.5" fill="{C["muted"]}">세션·동의 스냅샷뿐 (서버 비저장)</text>')

# ---- 범례 ----
lg = [(C["edge"], "기기 내 처리"), (C["parent"], "제휴사"), (C["cf"], "Cloudflare"), (C["net"], "OCI 네트워크"), (C["comp"], "컴퓨트"), (C["db"], "데이터"), (C["sec"], "보안·접근"), (C["mgmt"], "관리·관측"), (C["ci"], "CI/CD")]
for i, (col, t) in enumerate(lg):
    x = 28 + i * 128
    out.append(f'<rect x="{x}" y="{H-52}" width="13" height="13" rx="3" fill="{col}"/><text x="{x+18}" y="{H-41}" font-size="11.5" fill="{C["muted"]}">{t}</text>')
out.append(f'<text x="28" y="{H-19}" font-size="11" fill="{C["muted"]}">아이콘: OCI 서비스는 공식 로고가 없어 같은 역할의 AWS 아이콘으로 표시(LB·NAT·KMS·Secret·IAM·로그·감사) · 그 외 Simple Icons 브랜드 로고 · 상세: infra/oci/README.md · 근거: 기획서 2.8</text>')
out.append('</svg>')
open("시스템_아키텍처.svg", "w", encoding="utf-8").write("\n".join(out))
print("시스템_아키텍처.svg", sum(len(s) for s in out) // 1024, "KB")
