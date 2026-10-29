"""포스터 생성: template.html → 이미지형·텍스트형 HTML → PNG(150dpi)·JPG·PDF(1000×1200mm). 사용: python3 build_poster.py [출력폴더]"""
import os, pathlib, subprocess, sys
from PIL import Image

HERE = pathlib.Path(__file__).resolve().parent
OUT = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "~/Desktop/제출_포스터").expanduser()
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
tpl = (HERE / "template.html").read_text(encoding="utf-8")

PROBLEM_FULL = '''  <div class="row cols-2">
    <div class="card problem"><h3>왜 필요한가</h3>
      <p>학급 단체 사진 한 장에는 여러 아이의 얼굴, 명찰, 반 이름, 현수막이 함께 담깁니다. 동의하지 않은 아이를 가리고 배경까지 검수하는 일이 교사의 수작업으로 남아 있고, 한 번 공개된 사진은 회수할 수 없습니다.</p>
      <div class="big">
        <div><b>86.1%</b><span>자녀 사진을 SNS에 올린 경험이 있는 부모 (세이브더칠드런, 2021)</span></div>
        <div><b>196건</b><span>학교 딥페이크 피해 신고, 2024년 1~8월 (교육부)</span></div>
        <div><b>0장</b><span>우리 서버에 저장되는 사진 — 원본도, 결과물도 남기지 않는 설계</span></div>
      </div>
    </div>
    <div class="card"><h3>무엇이 다른가</h3>
      <ul>
        <li><b>연결형</b> — 자체 회원·앨범을 만들지 않고 제휴사의 계정·학급·동의 정보를 그대로 씁니다. API 키·웹훅 비밀·IP 등록만으로 도입합니다.</li>
        <li><b>기본 가림</b> — 탐지된 얼굴은 모두 가린 상태에서 시작하고, 단체 사진은 동의한 아이만 서버가 노출을 허용합니다.</li>
        <li><b>전달 확정</b> — 서명·해시·멱등 ID·저장 ACK까지 확인해야 완료로 기록합니다. 불확실하면 별도 상태로 남깁니다.</li>
        <li><b>출처 조회</b> — 결과 사진마다 세션별 비가시 표식을 넣어, 유출 사진이 어느 처리 세션에서 나왔는지 제휴사가 조회할 수 있습니다.</li>
      </ul>
    </div>
  </div>
'''
PROBLEM_IMG = '''  <div class="card problem problem-wide">
    <div><h3>왜 필요한가</h3>
      <p>학급 단체 사진 한 장에는 여러 아이의 얼굴, 명찰, 반 이름, 현수막이 함께 담깁니다. 동의하지 않은 아이를 가리고 배경까지 검수하는 일이 교사의 수작업으로 남아 있고, 한 번 공개된 사진은 회수할 수 없습니다.</p></div>
    <div class="big">
      <div><b>86.1%</b><span>자녀 사진을 SNS에 올린 경험이 있는 부모 (세이브더칠드런, 2021)</span></div>
      <div><b>196건</b><span>학교 딥페이크 피해 신고, 2024년 1~8월 (교육부)</span></div>
      <div><b>0장</b><span>우리 서버에 저장되는 사진 — 원본도, 결과물도 남기지 않는 설계</span></div>
    </div>
  </div>
'''
PROBLEM_STRIP = '''  <div class="problem-strip">
    <div><b>86.1%</b><span>자녀 사진을 SNS에 올린 경험이 있는 부모 (세이브더칠드런, 2021) — 공유는 일상, 검수는 수작업</span></div>
    <div><b>196건</b><span>학교 딥페이크 피해 신고, 2024년 1~8월 (교육부) — 공개된 사진은 회수할 수 없음</span></div>
    <div><b>0장</b><span>우리 서버에 저장되는 사진 — 원본은 기기 안에서, 결과물은 제휴사로만</span></div>
  </div>
'''
SCREENS_IMG = '''  <div>
    <h2>실제 화면</h2>
    <div class="shots">
      <figure class="shot"><img src="../기획/img/round2/03-auto-mask.jpg" alt=""><figcaption><b>가리기 확인</b>브라우저 안 MediaPipe BlazeFace로 얼굴을 찾아 전부 가린 상태에서 시작합니다. 자동으로 처리한 것(얼굴 가림, 위치·촬영 정보 제거)과 선생님이 확인할 것(놓친 얼굴, 명찰, 배경 글자)을 나눠 안내하고, 드래그로 직접 가릴 수 있습니다.</figcaption></figure>
      <figure class="shot"><img src="../기획/img/round2/05-group-children.jpg" alt=""><figcaption><b>보여줄 아이 고르기</b>얼굴 번호마다 아이를 연결하면 그 가족의 동의 상태가 바로 표시됩니다. 단체 사진은 동의한 아이만 켤 수 있고, 개별 사진은 한 아이만 골라 그 가족에게만 보냅니다. 얼굴 인식으로 신원을 판정하지 않습니다.</figcaption></figure>
      <figure class="shot"><img src="../기획/img/round2/06-review.jpg" alt=""><figcaption><b>올리기 전 확인</b>가림이 실제로 반영된 사진과 공개할 아이 목록을 다시 보여 줍니다. 올리면 남는 것(가린 사진·아이 목록·확인 기록)과 남지 않는 것(원본·얼굴 위치)을 함께 알리고, 전체 확인을 마쳐야 보낼 수 있습니다.</figcaption></figure>
    </div>
  </div>
'''
SCREENS_TEXT = '''  <div>
    <h2>화면 구성</h2>
    <div class="screens-text">
      <div class="card"><h3>가리기 확인</h3><p>브라우저 안 MediaPipe BlazeFace로 얼굴을 찾아 전부 가린 상태에서 시작합니다. 자동으로 처리한 것(얼굴 가림, 위치·촬영 정보 제거)과 선생님이 확인할 것(놓친 얼굴, 명찰, 배경 글자)을 나눠 안내하고, 드래그로 직접 가릴 수 있습니다.</p></div>
      <div class="card"><h3>보여줄 아이 고르기</h3><p>얼굴 번호마다 아이를 연결하면 그 가족의 동의 상태가 바로 표시됩니다. 단체 사진은 동의한 아이만 켤 수 있고, 개별 사진은 한 아이만 골라 그 가족에게만 보냅니다. 얼굴 인식으로 신원을 판정하지 않습니다.</p></div>
      <div class="card"><h3>올리기 전 확인</h3><p>가림이 실제로 반영된 사진과 공개할 아이 목록을 다시 보여 줍니다. 올리면 남는 것(가린 사진·아이 목록·확인 기록)과 남지 않는 것(원본·얼굴 위치)을 함께 알리고, 전체 확인을 마쳐야 보낼 수 있습니다.</p></div>
    </div>
  </div>
'''
INFRA = '''  <div>
    <h2>인프라·운영에서 막은 것</h2>
    <div class="infra">
      <div class="card"><h3>비인가 접근 차단</h3><ul>
        <li><b>노출면</b> 서버 4대 모두 private 서브넷. 공개 진입점은 로드밸런서 443뿐이고 Cloudflare 대역만 받습니다(NSG)</li>
        <li><b>계층 분리</b> NSG로 LB→앱 8080, 앱→DB·Redis, DB 복제 포트만 허용. 그 외 통신은 없습니다</li>
        <li><b>운영자</b> 공인 IP 없는 노드에 OCI Bastion 세션으로만 접속 — 허용 IP 목록·시간 제한·키 인증</li>
        <li><b>IAM</b> 역할별 동적 그룹 3개. 정책은 자기 Secret 1개 읽기, standby는 LB 조작만. Instance Principal이라 노드에 자격증명 파일이 없습니다</li>
        <li><b>최소 권한</b> DB 역할 svc_api·svc_cli·관리자 분리, 배포 계정은 sudoers 허용 명령만, 컨테이너는 비루트·cap_drop ALL·읽기 전용·IMDS 차단</li>
      </ul></div>
      <div class="card"><h3>CI/CD 정적 분석·공급망</h3><ul>
        <li><b>푸시마다</b> pytest 126 → ruff(보안 규칙 S·B) → bandit → semgrep(python·OWASP Top 10·secrets) → pip-audit → gitleaks → CycloneDX SBOM 생성·일치 검사</li>
        <li><b>프론트</b> oxlint → vitest → npm audit(high 이상 실패) → gitleaks → SBOM 일치 → 빌드</li>
        <li><b>의존성</b> requirements.lock 해시 고정 설치, 새 패키지는 버전 고정과 라이선스 확인 뒤 SBOM 재생성</li>
        <li><b>배포</b> 사람이 누르는 Run workflow만. VCN 안 self-hosted 러너가 ARM64 이미지를 빌드해 LB drain → 교체 → 헬스 확인 순으로 롤링</li>
        <li><b>외부 점검</b> 보안점검 도구 결과(확정 2건·확인 필요 4건)를 리뷰로그로 추적해 제출 범위 항목 전부 조치</li>
      </ul></div>
      <div class="card"><h3>Cloudflare 경계 방어</h3><ul>
        <li><b>오리진 은닉</b> DNS 프록시로 서버 IP를 숨기고, LB는 Cloudflare IP 대역만 수용해 우회 접속을 차단</li>
        <li><b>전송 보호</b> TLS Full(strict)+Origin CA 인증서, 최소 TLS 1.2, Always HTTPS, HSTS 1년</li>
        <li><b>WAF 규칙</b> 세션 생성 API(/api/v1/sessions*)는 등록된 제휴사 서버 IP만 허용 — 앱의 IP 허용목록과 이중 통제</li>
        <li><b>남용 방지</b> 완료 요청 IP당 10회/10초 레이트리밋, Bot Fight Mode로 자동화 트래픽 차단, /api 응답은 캐시 우회</li>
        <li><b>축소</b> Email Obfuscation·AI Labyrinth 등 쓰지 않는 기능 해제, 미사용 DNS 레코드 삭제, 검색엔진 색인 금지</li>
      </ul></div>
    </div>
  </div>
'''
STATS_ROW = '''  <div><h2>검증</h2><div class="stats-row">
    <div><b>126</b><span>통합 시험 전부 통과 (DB·Redis·콜백)</span></div>
    <div><b>6종</b><span>푸시마다 정적 분석·취약점·비밀·SBOM 검사</span></div>
    <div><b>100/100</b><span>비가시 표식 식별, 7가지 변형 (오탐 0)</span></div>
    <div><b>41.8 dB</b><span>표식 삽입 후 PSNR — 화질 변화 없음</span></div>
    <div><b>2건 조치</b><span>외부 보안점검 확정 항목 전부 반영</span></div>
    <div><b>0 저장</b><span>사진·아동 이름은 서버에 남기지 않음</span></div>
  </div></div>
'''
SEC_FULL = '''  <div>
    <h2>보안약점을 설계로 막았습니다</h2>
    <div class="sec">
      <div class="card"><h3><em>인증</em>라우트 전수 강제</h3><p>모든 라우트가 제휴사 Bearer 키 또는 세션 토큰 중 정확히 하나를 선언해야 기동됩니다. 인증 빠진 API가 생길 수 없습니다.</p></div>
      <div class="card"><h3><em>상태</em>조건부 전이 원장</h3><p>세션 상태는 PostgreSQL 조건부 UPDATE로만 바뀝니다. 동시 완료·취소·만료가 겹쳐도 한 요청만 진행합니다.</p></div>
      <div class="card"><h3><em>입력</em>서버 재검증</h3><p>허용 모드·아동 목록·중복 ID·단체 동의·개별 1명·검수 확인값을 서버가 다시 검사합니다. 브라우저 조작으로 미동의 아이를 노출할 수 없습니다.</p></div>
      <div class="card"><h3><em>격리</em>이미지 처리 분리</h3><p>디코딩·정규화는 비밀을 지운 별도 프로세스에서 10초·1 GiB 제한으로 실행하고, 결과는 고정 형식 바이트로만 받습니다.</p></div>
      <div class="card"><h3><em>외부</em>SSRF 없는 콜백</h3><p>운영 콜백은 HTTPS·공인 IP만. 접속 시점에 DNS를 다시 검사해 그 IP로 연결하고 리다이렉트는 따르지 않습니다.</p></div>
      <div class="card"><h3><em>비밀</em>최소 권한</h3><p>API 키·토큰은 HMAC 해시로, 웹훅 비밀은 AES-GCM으로 저장. DB 역할을 조회·운영·관리자로 나누고 비밀은 Vault에서만 읽습니다.</p></div>
    </div>
  </div>
'''
SEC_COMPACT = '''  <div>
    <h2>보안약점을 설계로 막았습니다</h2>
    <div class="sec-compact">
      <div><em>인증</em><b>라우트 전수 강제</b>모든 라우트가 제휴사 키 또는 세션 토큰 중 하나를 선언해야 기동 — 인증 빠진 API 불가</div>
      <div><em>상태</em><b>조건부 전이 원장</b>세션 상태는 PostgreSQL 조건부 UPDATE로만 — 동시 완료·취소·만료 경합 차단</div>
      <div><em>입력</em><b>서버 재검증</b>허용 모드·아동 목록·중복 ID·단체 동의·개별 1명·검수 확인값을 서버가 다시 검사</div>
      <div><em>격리</em><b>이미지 처리 분리</b>비밀을 지운 별도 프로세스에서 10초·1 GiB 제한, 결과는 고정 형식 바이트만</div>
      <div><em>외부</em><b>SSRF 없는 콜백</b>HTTPS·공인 IP만, 접속 시점 DNS 재검사 후 그 IP로 연결, 리다이렉트 비추종</div>
      <div><em>비밀</em><b>최소 권한</b>키·토큰은 HMAC 해시, 웹훅 비밀은 AES-GCM, DB 역할 분리, 비밀은 Vault에서만</div>
    </div>
  </div>
'''
BOTTOM_IMG = '''  <div class="bottom arch-row">
    <div><h2>운영 구성</h2><div class="card arch-img"><img src="../구성도/포스터_운영구성.png" alt=""></div></div>
    <div>
      <h2>무엇이 다른가</h2>      <div class="card diff">
        <ul>
          <li><b>연결형</b> — 자체 회원·앨범을 만들지 않고 제휴사의 계정·학급·동의 정보를 그대로 씁니다. API 키·웹훅 비밀·IP 등록만으로 도입합니다.</li>
          <li><b>기본 가림</b> — 탐지된 얼굴은 모두 가린 상태에서 시작하고, 단체 사진은 동의한 아이만 서버가 노출을 허용합니다.</li>
          <li><b>전달 확정</b> — 서명·해시·멱등 ID·저장 ACK까지 확인해야 완료로 기록합니다. 불확실하면 별도 상태로 남깁니다.</li>
          <li><b>출처 조회</b> — 결과 사진마다 세션별 비가시 표식을 넣어, 유출 사진이 어느 처리 세션에서 나왔는지 제휴사가 조회할 수 있습니다.</li>
        </ul>
      </div>
      <h2 class="mt">검증</h2>
      <div class="stats">
        <div><b>126</b><span>통합 시험 전부 통과 (DB·Redis·콜백)</span></div>
        <div><b>6종</b><span>푸시마다 정적 분석·취약점·비밀·SBOM 검사</span></div>
        <div><b>100/100</b><span>비가시 표식 식별, 7가지 변형 (오탐 0)</span></div>
        <div><b>41.8 dB</b><span>표식 삽입 후 PSNR — 화질 변화 없음</span></div>
        <div><b>2건 조치</b><span>외부 보안점검 확정 항목 전부 반영</span></div>
        <div><b>0 저장</b><span>사진·아동 이름은 서버에 남기지 않음</span></div>
      </div>
    </div>
  </div>
''' + INFRA
BOTTOM_TEXT = '''  <div class="bottom">
    <div><h2>운영 구성</h2><div class="card arch-card"><ul>
      <li><b>경계</b> Cloudflare — TLS Full(strict)·WAF 제휴사 IP 허용목록·레이트리밋·봇 차단, 오리진 숨김</li>
      <li><b>사설망</b> OCI VCN 3계층(LB → 앱 → 데이터), 노드는 모두 private, 운영자 접속은 Bastion 세션만</li>
      <li><b>강화</b> 컨테이너 읽기 전용·권한 제거·IMDS 차단, 비밀은 Vault에서 역할별로만, 배포는 사람이 승인한 워크플로</li>
    </ul></div></div>
    <div><h2>검증</h2>
      <div class="stats">
        <div><b>126</b><span>통합 시험 전부 통과 (DB·Redis·콜백 포함)</span></div>
        <div><b>6종</b><span>푸시마다 ruff·bandit·semgrep·pip-audit·gitleaks·SBOM</span></div>
        <div><b>100/100</b><span>비가시 표식 식별, 7가지 변형 조건 (오탐 0)</span></div>
        <div><b>41.8 dB</b><span>표식 삽입 후 PSNR — 보이는 화질 변화 없음</span></div>
        <div><b>2건 조치</b><span>외부 보안점검 확정 항목 전부 반영</span></div>
        <div><b>0 저장</b><span>사진·아동 이름은 서버에 남기지 않음</span></div>
      </div>
    </div>
  </div>
''' + INFRA
VARIANTS = {"이미지형": (PROBLEM_IMG, SCREENS_IMG, SEC_FULL, BOTTOM_IMG), "텍스트형": (PROBLEM_FULL, SCREENS_TEXT, SEC_FULL, BOTTOM_TEXT)}
OUT.mkdir(parents=True, exist_ok=True)
for name, (problem, screens, security, bottom) in VARIANTS.items():
    html = HERE / f"poster_{name}.html"
    html.write_text(tpl.replace("{{PROBLEM}}", problem).replace("{{SCREENS}}", screens).replace("{{SECURITY}}", security).replace("{{BOTTOM}}", bottom).replace("{{VARIANT}}", name), encoding="utf-8")
    base = OUT / f"퍼플팀_포스터_{name}_1000x1200mm"
    raw = OUT / "raw.png"
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=2", "--window-size=2953,3543",
                    "--virtual-time-budget=20000", f"--screenshot={raw}", html.resolve().as_uri()], check=True, capture_output=True)
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-pdf-header-footer", "--virtual-time-budget=20000",
                    f"--print-to-pdf={base}.pdf", html.resolve().as_uri()], check=True, capture_output=True)
    im = Image.open(raw).convert("RGB")
    im.save(f"{base}_150dpi.png", dpi=(150, 150), optimize=True)
    im.save(f"{base}_150dpi.jpg", quality=95, dpi=(150, 150), subsampling=0)
    im.resize((1000, 1200)).save(pathlib.Path("~/.claude/jobs/73faa5a6/tmp") / f"poster_preview_{name}.png")
    raw.unlink()
    if name == "텍스트형":  # 300dpi(11812×14172) 고해상도본 — Chrome 4배 캡처는 빈 화면이 나와 PDF를 sips(Quartz)로 래스터화한다
        tmp = OUT / "poster300.png"
        subprocess.run(["sips", "-s", "format", "png", "--resampleWidth", "11812", f"{base}.pdf", "--out", str(tmp)], check=True, capture_output=True)
        Image.MAX_IMAGE_PIXELS = None
        hi = Image.open(tmp).convert("RGB")
        hi.save(f"{base}_300dpi.png", dpi=(300, 300), optimize=True)
        hi.save(f"{base}_300dpi.jpg", quality=92, dpi=(300, 300), subsampling=0)
        print("300dpi", hi.size)
        tmp.unlink()
    print(name, im.size, [f.name for f in OUT.glob(f"*{name}*")])
