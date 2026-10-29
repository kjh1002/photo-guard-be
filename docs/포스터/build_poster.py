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
    <div class="flow3">
      <figure class="shot card" style="padding:0"><div class="t">① 전체 얼굴 기본 가림</div>
        <div class="view"><img src="../기획/img/round2/03-auto-mask.jpg" alt="">
          <span class="hl" style="left:62.6%;top:1.2%;width:36.2%;height:17.5%"></span><span class="tip" style="right:1.6%;top:20%">자동 가림 12개 · 위치·촬영 정보 삭제</span></div>
        <figcaption>탐지된 얼굴은 모두 가린 상태로 시작합니다. 놓친 얼굴·명찰·배경은 교사가 직접 가립니다.</figcaption></figure>
      <div class="arr">›</div>
      <figure class="shot card" style="padding:0"><div class="t">② 동의한 아이 선택</div>
        <div class="view"><img src="../기획/img/round2/05-group-children.jpg" alt="">
          <span class="hl" style="left:65.2%;top:26%;width:32.8%;height:16%"></span><span class="tip" style="right:1.6%;top:43.5%">가족이 동의한 아이만 켜집니다</span></div>
        <figcaption>얼굴마다 아이를 연결하면 가족의 동의 상태가 보이고, 동의한 아이만 켤 수 있습니다.</figcaption></figure>
      <div class="arr">›</div>
      <figure class="shot card" style="padding:0"><div class="t">③ 최종 확인 후 전달</div>
        <div class="view"><img class="right" src="../기획/img/round2/06-review.jpg" alt="">
          <span class="hl" style="left:49.8%;top:35%;width:48.2%;height:30.5%"></span><span class="tip" style="right:1.6%;top:67%">공유되는 정보 · 지켜지는 정보 안내</span></div>
        <figcaption>가림이 반영된 사진과 공개 목록, 남는 정보·남지 않는 정보를 확인한 뒤 전달합니다.</figcaption></figure>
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
        <li><b>노출면 최소화</b> 서버 4대 모두 private 서브넷. 진입은 로드밸런서 443뿐이며 Cloudflare 대역만 받습니다</li>
        <li><b>운영자 접근</b> 공인 IP 없는 노드에 OCI Bastion 세션으로만 접속 — 허용 IP·시간 제한·키 인증</li>
        <li><b>최소 권한</b> IAM 동적 그룹별 정책, DB 역할 분리(조회·운영·관리자), 컨테이너 비루트·읽기 전용·IMDS 차단</li>
      </ul></div>
      <div class="card"><h3>CI/CD 정적 분석·공급망</h3><ul>
        <li><b>푸시마다</b> 자동 시험 → 정적 분석(보안 규칙) → 의존성 취약점·비밀 유출 검사 → SBOM 생성·일치 확인</li>
        <li><b>의존성 고정</b> 잠금 파일 해시로 설치하고, 새 패키지는 버전 고정·라이선스 확인 뒤 SBOM 재생성</li>
        <li><b>승인 배포</b> 사람이 실행하는 워크플로만. VCN 안 러너가 이미지를 빌드해 LB 분리 → 교체 → 헬스 확인 순으로 교체</li>
      </ul></div>
      <div class="card"><h3>Cloudflare 경계 방어</h3><ul>
        <li><b>오리진 은닉</b> DNS 프록시로 서버 IP를 숨기고, 로드밸런서는 Cloudflare IP 대역만 수용</li>
        <li><b>전송 보호</b> TLS Full(strict)·Origin CA 인증서, 최소 TLS 1.2, HSTS</li>
        <li><b>남용 방지</b> 세션 생성 API는 등록된 제휴사 IP만(WAF), 완료 요청 레이트리밋, Bot Fight Mode</li>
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
    <div><b>0장</b><span>사진지킴이 서버에 저장되는 사진 (원장만 기록)</span></div>
  </div></div>
'''
SEC_FULL = '''  <div>
    <h2>보안약점을 설계로 막았습니다</h2>
    <div class="sec">
      <div class="card"><h3><em>인증</em>인증 누락 방지</h3><p>모든 라우트가 제휴사 키 또는 세션 토큰 중 하나를 선언해야 기동됩니다. 기동 시 검사로 인증 없는 API가 추가되는 것을 막습니다.</p></div>
      <div class="card"><h3><em>상태</em>동시 요청의 중복 처리 방지</h3><p>세션 상태는 PostgreSQL 조건부 UPDATE로만 바뀝니다. 완료·취소·만료가 동시에 와도 한 요청만 진행됩니다.</p></div>
      <div class="card"><h3><em>입력</em>동의·공개 조건 서버 재검증</h3><p>허용 모드·아동 목록·단체 동의·개별 1명·검수 확인값을 서버가 동의 스냅샷으로 다시 검사합니다.</p></div>
      <div class="card"><h3><em>격리</em>이미지 처리 격리</h3><p>디코딩·정규화는 비밀을 지운 별도 프로세스에서 10초·1 GiB 제한으로 실행하고, 결과는 고정 형식 바이트로만 받습니다.</p></div>
      <div class="card"><h3><em>외부</em>콜백 SSRF 방어</h3><p>운영 콜백은 HTTPS·공인 IP만 허용합니다. 접속 시점에 DNS를 다시 검사해 그 IP로 연결하고 리다이렉트는 따르지 않습니다.</p></div>
      <div class="card"><h3><em>비밀</em>비밀 최소 권한</h3><p>키·토큰은 HMAC 해시, 웹훅 비밀은 AES-GCM으로 저장합니다. DB 역할을 조회·운영·관리자로 나누고 비밀은 Vault에서만 읽습니다.</p></div>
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
    <div><h2>운영 구성</h2><div class="card arch-img">{{ARCH_SVG}}</div></div>
    <div>
      <h2>저장 범위</h2><div class="card scope"><ul>
        <li><b>사진지킴이 서버</b> 원본·결과 사진 저장 0장. 세션 원장(상태·표식 토큰·노출 인원수)만 기록하고 동의 스냅샷은 TTL 뒤 삭제</li>
        <li><b>제휴사(알림장) 서버</b> 가림이 반영된 결과 사진과 공개 아이 목록을 저장해 게시</li>
      </ul></div>
      <h2 class="mt">검증 결과</h2>
      <div class="stats">
        <div class="key"><b>126건</b><span>통합 시험 전부 통과 (DB·Redis·콜백 포함)</span></div>
        <div class="key"><b>100/100</b><span>비가시 표식 식별 — 사진 10장×토큰 10개, 원본·JPEG·축소·크롭·화면 캡처 등 7개 조건 각각</span></div>
        <div><b>0건</b><span>무표식 사진 100개 오탐</span></div>
        <div><b>41.8 dB</b><span>표식 삽입 후 PSNR (평균, 최소 39.3)</span></div>
        <div><b>6종</b><span>푸시마다 정적 분석·취약점·비밀·SBOM 검사</span></div>
        <div><b>2건</b><span>외부 보안점검 확정 항목 조치</span></div>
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
        <div><b>100/100</b><span>비가시 표식 식별, 7개 조건 각각 (무표식 100개 오탐 0)</span></div>
        <div><b>41.8 dB</b><span>표식 삽입 후 PSNR (평균, 최소 39.3)</span></div>
        <div><b>2건 조치</b><span>외부 보안점검 확정 항목 전부 반영</span></div>
        <div><b>0장</b><span>사진지킴이 서버에 저장되는 사진 (원장만 기록)</span></div>
      </div>
    </div>
  </div>
''' + INFRA
VARIANTS = {"이미지형": ("", SCREENS_IMG, SEC_FULL, BOTTOM_IMG), "텍스트형": (PROBLEM_FULL, SCREENS_TEXT, SEC_FULL, BOTTOM_TEXT)}
OUT.mkdir(parents=True, exist_ok=True)
for name, (problem, screens, security, bottom) in VARIANTS.items():
    html = HERE / f"poster_{name}.html"
    html.write_text(tpl.replace("{{PROBLEM}}", problem).replace("{{SCREENS}}", screens).replace("{{SECURITY}}", security).replace("{{BOTTOM}}", bottom).replace("{{VARIANT}}", name).replace("{{ARCH_SVG}}", (HERE / "../구성도/포스터_운영구성.svg").read_text(encoding="utf-8")), encoding="utf-8")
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
