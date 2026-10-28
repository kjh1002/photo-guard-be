# 포스터 (1,000mm × 1,200mm 세로형)

`poster.html`이 원본이다. 캔버스는 2953×3543px(75dpi 기준)이며 Chrome 헤드리스로 2배(150dpi, 5906×7087px) PNG와 1000×1200mm 벡터 PDF를 만든다.
글꼴은 `photo-guard-fe/node_modules/pretendard`(`npm ci` 후)를 쓰고, 화면 캡처는 `../기획/img/round2/`, 로고는 `photo-guard-fe/public/favicon.svg`를 참조한다.

```bash
C="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
"$C" --headless=new --hide-scrollbars --force-device-scale-factor=2 --window-size=2953,3543 --virtual-time-budget=20000 --screenshot=poster.png "file://$PWD/poster.html"
"$C" --headless=new --no-pdf-header-footer --virtual-time-budget=20000 --print-to-pdf=poster.pdf "file://$PWD/poster.html"
```
