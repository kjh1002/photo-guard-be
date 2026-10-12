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
out.append(f'<text x="24" y="36" font-size="22" font-weight="800" fill="{C["ink"]}">우리반 사진 지킴이 · 시스템 아키텍처</text>')
out.append(f'<text x="24" y="58" font-size="12.5" fill="{C["muted"]}">원본 사진은 선생님 기기 안에서만 처리되고, 서버는 가림이 끝난 사진과 동의·권한·배포 기록만 다룬다.</text>')
out.append(f'<text x="24" y="78" font-size="12.5" font-weight="700" fill="{C["edge"]}">① 기기에서 가림 → ② 엣지 보안 → ③ ALB → ④ nginx 라우팅 → ⑤ 검증·기록 → ⑥ 배포본 생성 큐 → ⑦ 처리본 저장 → ⑧ 판정은 메모리 처리 후 폐기</text>')

# ---- 왼쪽: 기기 ----
zone(20, 108, 250, 268, "#eaf5f1", C["edge"], "선생님 기기 · 원본은 여기까지", dash=True)
tile(34, 128, 222, 62, C["edge"], "aws_user.png", "교사 브라우저", "PC · 태블릿 · 웹 컴포넌트")
tile(34, 200, 222, 80, C["edge"], "python_logo.svg", "브라우저 라이브러리", "얼굴 탐지 · WASM · WebGPU", sub2="가림 · 재인코딩 · Web Worker")
tile(34, 290, 222, 62, C["edge"], None, "원본 · 얼굴 좌표 미전송", "가림이 끝난 처리본만 업로드", fs=13)
tile(34, 396, 222, 62, C["parent"], "aws_client.png", "보호자 휴대폰", "모바일 웹 · 동의 · 앨범 · 신고")
tile(34, 468, 222, 62, C["parent"], "aws_users.png", "운영자 콘솔", "Zero Trust Access 뒤")

# ---- Cloudflare ----
zone(300, 108, 236, 520, "#fff4ea", C["cf"], "Cloudflare 엣지", logo="cloudflare_logo.svg")
cf = [("DNS · Anycast", "TLS 1.3 · HSTS"), ("WAF · DDoS 방어", "관리형 규칙 + OWASP"), ("Bot 관리 · Turnstile", "초대코드 · 로그인 보호"),
      ("Rate Limiting", "판정 · 초대코드 시도 제한"), ("CDN 캐시 + R2", "SPA · 라이브러리 · 모델 파일"), ("Load Balancer", "오리진 헬스체크 · 페일오버"),
      ("Zero Trust Access", "관리 콘솔 접근 통제")]
for i, (t, s_) in enumerate(cf):
    tile(314, 128 + i * 70, 208, 60, C["cf"], "cloudflare_logo.svg", t, s_, fs=13)

# ---- AWS ----
zone(570, 108, 810, 700, "#f6f8fb", "#232F3E", "AWS 서울 리전 · 가용영역 2개", labelbg="#232F3E", logo="aws_awscloud.png")
zone(586, 144, 778, 546, "#ffffff", C["net"], "VPC", labelbg=C["net"], logo="aws_vpc.png")
zone(600, 176, 750, 100, "#f6f2ff", C["net"], "Public Subnet", dash=True)
tile(616, 198, 236, 62, C["net"], "aws_alb.png", "ALB + AWS WAF v2", "HTTPS · 대상그룹 헬스체크")
tile(866, 198, 220, 62, C["net"], "aws_nat.png", "NAT Gateway", "아웃바운드 전용")
tile(1100, 198, 236, 62, C["net"], "aws_vpce.png", "VPC Endpoints", "S3 · ECR · SQS · Secrets 사설 접근")
zone(600, 300, 750, 232, "#fff7f0", C["comp"], "Private Subnet · ECS Fargate", dash=True, lx=1090, logo="aws_fargate.png")
# nginx 타일 (제목 위, 목록 아래)
out.append(f'<g filter="url(#sh)"><rect x="616" y="322" width="176" height="192" rx="8" fill="#fff" stroke="{C["line"]}"/><rect x="616" y="322" width="5" height="192" rx="2.5" fill="#009639"/></g>')
out.append(f'<image href="{data_uri("nginx_logo.svg")}" x="630" y="332" width="34" height="34"/><text x="674" y="355" font-weight="700" font-size="13.5" fill="{C["ink"]}">nginx 인그레스</text>')
for j, t in enumerate(["본문 10MiB 제한", "경로 기반 라우팅", "헤더 정규화 · 접근 로그", "업로드 임시파일 없음", "Docker 컨테이너"]):
    out.append(f'<text x="632" y="{390 + j*22}" font-size="11.5" fill="{C["muted"]}">· {t}</text>')
svc = [("identity-service", "인증 · 세션 · 초대코드 · 관계"), ("consent-service", "목적별 동의 · 이력 · 철회 이벤트"), ("photo-service", "업로드 검증 · 재생성 · S3 저장"),
       ("distribution-service", "수령자별 배포본 · 토큰 삽입"), ("verdict-service", "표식 추출 · 발급표 완전일치"), ("notification-service", "철회 · 신고 알림 · SES")]
for i, (t, s_) in enumerate(svc):
    x = 810 + (i % 2) * 274; y = 322 + (i // 2) * 62
    tile(x, y, 252, 54, C["comp"], "aws_ecs.png", t, s_, fs=12.5)
out.append(f'<image href="{data_uri("python_logo.svg")}" x="812" y="504" width="14" height="14"/><image href="{data_uri("fastapi_logo.svg")}" x="832" y="504" width="14" height="14"/><image href="{data_uri("docker_logo.svg")}" x="852" y="504" width="14" height="14"/>')
out.append(f'<text x="874" y="516" font-size="11" fill="{C["muted"]}">Python · FastAPI · Docker 이미지</text><text x="1086" y="516" font-size="11" fill="{C["muted"]}">서비스별 오토스케일링 · 블루/그린 배포</text>')
zone(600, 556, 750, 116, "#fdf2fb", C["db"], "Private Subnet · Data", dash=True)
tile(616, 580, 176, 70, C["db"], "aws_aurora.png", "Aurora PostgreSQL", "Serverless v2 · 2 AZ", fs=12.5)
tile(802, 580, 176, 70, C["db"], "aws_elasticache.png", "ElastiCache Redis", "세션 · 레이트리밋 · 상태", fs=12.5)
tile(988, 580, 176, 70, C["mgmt"], "aws_sqs.png", "SQS · EventBridge", "배포 작업 · DLQ · 철회", fs=12.5)
tile(1174, 580, 162, 70, C["sec"], "aws_kms.png", "KMS · Secrets", "고객관리키 · 비밀 주입", fs=12.5)
tile(586, 716, 182, 64, C["store"], "aws_s3.png", "S3 비공개 버킷", "처리본만 · SSE-KMS")
tile(780, 716, 182, 64, C["mgmt"], "aws_cloudwatch.png", "CloudWatch · X-Ray", "로그 마스킹 · 알람 · 추적", fs=13)
tile(974, 716, 196, 64, C["sec"], "aws_guardduty.png", "GuardDuty · Security Hub", "CloudTrail · WAF 로그", fs=12.5)
tile(1182, 716, 154, 64, C["comp"], "aws_ecr.png", "ECR", "이미지 취약점 스캔")
out.append(f'<text x="760" y="702" font-size="11" fill="{C["muted"]}">⑧ 판정 요청 이미지는 verdict-service 메모리에서 처리 후 즉시 폐기</text>')

# ---- 하단 ----
zone(20, 838, 516, 116, "#f4f6f8", C["edge"], "시연 · 개발 · KISA 진단 환경", labelbg=C["edge"], logo="docker_logo.svg")
tile(34, 860, 214, 74, C["edge"], "docker_logo.svg", "docker compose", "노트북 1대에서 동일 구성", sub2="운영과 같은 컨테이너 이미지")
for i, (lg, t) in enumerate([("nginx_logo.svg", "nginx"), ("python_logo.svg", "서비스 6개"), ("postgresql_logo.svg", "PostgreSQL"), ("redis_logo.svg", "Redis"), ("minio_logo.svg", "MinIO (S3 호환)")]):
    x = 262 + (i % 3) * 90; y = 866 + (i // 3) * 34
    out.append(f'<image href="{data_uri(lg)}" x="{x}" y="{y}" width="18" height="18"/><text x="{x+24}" y="{y+13}" font-size="11.5" fill="{C["ink"]}">{esc(t)}</text>')
zone(570, 838, 810, 116, "#f4f6f8", C["ci"], "CI/CD · IaC", labelbg=C["ci"], logo="github_logo.svg")
ci = [("githubactions_logo.svg", "GitHub Actions", "PR마다 자동 실행"), ("aws_guardduty.png", "테스트 · SAST", "bandit · semgrep"),
      ("docker_logo.svg", "Docker → ECR", "이미지 취약점 스캔"), ("aws_codedeploy.png", "ECS 블루/그린", "CodeDeploy"), ("terraform_logo.svg", "Terraform", "VPC · ECS · RDS")]
for i, (lg, t, s_) in enumerate(ci):
    x = 586 + i * 158
    tile(x, 862, 146, 66, C["ci"], lg, t, s_, fs=12.5)
    if i < 4: out.append(f'<path d="M{x+146} 895 L{x+158} 895" stroke="{C["ci"]}" stroke-width="2" marker-end="url(#arr)"/>')

# ---- 화살표 ----
arrow(256, 159, 314, 159, n=1, color=C["edge"], marker="arrG")
arrow(256, 427, 314, 427, color=C["parent"])
arrow(256, 499, 314, 548, color=C["parent"], dash=True)
arrow(522, 229, 616, 229, n=2)
arrow(734, 260, 704, 322, n=3)
arrow(792, 349, 810, 349, n=4)
arrow(792, 411, 810, 411); arrow(792, 473, 810, 473)
arrow(937, 500, 704, 580, n=5); arrow(937, 500, 890, 580)
arrow(1205, 500, 1076, 580, n=6); arrow(1205, 500, 1255, 580)
out.append(f'<path d="M1064 420 H1071 V540 H700 V716" fill="none" stroke="#3e4b47" stroke-width="2" marker-end="url(#arr)"/>'); badge(700, 690, 7)
arrow(1076, 650, 1072, 716, dash=True); arrow(1255, 650, 1259, 716, dash=True)
out.append(f'<path d="M280 108 V 600" stroke="{C["edge"]}" stroke-width="2.5" stroke-dasharray="4 6"/>')
out.append(f'<text x="286" y="640" font-size="12" font-weight="700" fill="{C["edge"]}">원본 사진 경계</text><text x="286" y="657" font-size="11" fill="{C["muted"]}">이 선을 넘는 것은 가림이 끝난</text><text x="286" y="672" font-size="11" fill="{C["muted"]}">처리본과 동의·권한 정보뿐</text>')

# ---- 범례 ----
lg = [(C["edge"], "기기 내 처리"), (C["cf"], "Cloudflare"), (C["net"], "AWS 네트워크"), (C["comp"], "컴퓨트·컨테이너"), (C["db"], "데이터"), (C["store"], "스토리지"), (C["sec"], "보안"), (C["mgmt"], "연계·관측")]
for i, (col, t) in enumerate(lg):
    x = 360 + i * 118
    out.append(f'<rect x="{x}" y="{H-24}" width="12" height="12" rx="3" fill="{col}"/><text x="{x+17}" y="{H-13}" font-size="11" fill="{C["muted"]}">{t}</text>')
out.append(f'<text x="24" y="{H-13}" font-size="10.5" fill="{C["muted"]}">아이콘: AWS Architecture Icons(공식), Simple Icons 브랜드 로고</text>')
out.append('</svg>')
open("arch.svg", "w", encoding="utf-8").write("\n".join(out))
print("arch.svg", sum(len(s) for s in out) // 1024, "KB")
