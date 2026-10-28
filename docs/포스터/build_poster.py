"""포스터 생성: template.html → 이미지형·텍스트형 HTML → PNG(150dpi)·JPG·PDF(1000×1200mm). 사용: python3 build_poster.py [출력폴더]"""
import os, pathlib, subprocess, sys
from PIL import Image

HERE = pathlib.Path(__file__).resolve().parent
OUT = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "~/Desktop/제출_포스터").expanduser()
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
tpl = (HERE / "template.html").read_text(encoding="utf-8")

SCREENS_IMG = '''  <div>
    <h2>실제 화면</h2>
    <div class="shots">
      <figure class="shot"><img src="../기획/img/round2/03-auto-mask.jpg" alt=""><figcaption><b>가리기 확인</b>브라우저 안 MediaPipe로 얼굴을 찾아 모두 가리고, 자동으로 한 것과 선생님이 확인할 것을 나눠 안내합니다.</figcaption></figure>
      <figure class="shot"><img src="../기획/img/round2/05-group-children.jpg" alt=""><figcaption><b>보여줄 아이 고르기</b>얼굴 번호에 아이를 연결하면 동의·미응답·미동의 상태가 바로 보이고, 동의한 아이만 켤 수 있습니다.</figcaption></figure>
      <figure class="shot"><img src="../기획/img/round2/06-review.jpg" alt=""><figcaption><b>올리기 전 확인</b>가림이 반영된 사진과 공개 아이 목록을 다시 확인하고, 남는 것·남지 않는 것을 보여준 뒤 보냅니다.</figcaption></figure>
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
OPS_IMG = '''    <div><h2>운영 구성</h2><div class="card arch-card"><img src="../구성도/시스템_아키텍처.png" alt=""><ul>
      <li><b>경계</b> Cloudflare — TLS·WAF 제휴사 IP 허용목록·레이트리밋·봇 차단</li>
      <li><b>사설망</b> OCI VCN 3계층, 노드는 모두 private, 운영자는 Bastion 세션만</li>
      <li><b>강화</b> 컨테이너 읽기 전용·권한 제거·IMDS 차단, 비밀은 Vault, 배포는 승인된 워크플로만</li>
    </ul></div></div>
'''
OPS_TEXT = '''    <div><h2>운영 구성</h2><div class="card arch-card"><ul>
      <li><b>경계</b> Cloudflare — TLS Full(strict)·WAF 제휴사 IP 허용목록·레이트리밋·봇 차단, 오리진 숨김</li>
      <li><b>사설망</b> OCI VCN 3계층(LB → 앱 → 데이터), 노드는 모두 private, 운영자 접속은 Bastion 세션만</li>
      <li><b>강화</b> 컨테이너 읽기 전용·권한 제거·IMDS 차단, 비밀은 Vault에서 역할별로만, 배포는 사람이 승인한 워크플로</li>
    </ul></div></div>
'''
VARIANTS = {"이미지형": (SCREENS_IMG, OPS_IMG), "텍스트형": (SCREENS_TEXT, OPS_TEXT)}
OUT.mkdir(parents=True, exist_ok=True)
for name, (screens, ops) in VARIANTS.items():
    html = HERE / f"poster_{name}.html"
    html.write_text(tpl.replace("{{SCREENS}}", screens).replace("{{OPS}}", ops).replace("{{VARIANT}}", name), encoding="utf-8")
    base = OUT / f"퍼플팀_포스터_{name}_1000x1200mm"
    raw = OUT / "raw.png"
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=2", "--window-size=2953,3543",
                    "--virtual-time-budget=20000", f"--screenshot={raw}", html.resolve().as_uri()], check=True, capture_output=True)
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-pdf-header-footer", "--virtual-time-budget=20000",
                    f"--print-to-pdf={base}.pdf", html.resolve().as_uri()], check=True, capture_output=True)
    im = Image.open(raw).convert("RGB")
    im.save(f"{base}_150dpi.png", dpi=(150, 150), optimize=True)
    im.save(f"{base}_150dpi.jpg", quality=95, dpi=(150, 150), subsampling=0)
    im.resize((1000, 1200)).save(OUT / f"미리보기_{name}.png")
    raw.unlink()
    print(name, im.size, [f.name for f in OUT.glob(f"*{name}*")])
