# 포스터 (1,000mm × 1,200mm 세로형)

`template.html`이 원본이고 `build_poster.py`가 이미지형·텍스트형 두 가지 HTML을 만든 뒤 Chrome 헤드리스로 150dpi PNG·JPG와 1000×1200mm 벡터 PDF를 뽑는다.
본문은 페이지 높이에 맞게 자동으로 축소된다(`load` 시 `.body` zoom 계산). 글꼴은 `photo-guard-fe/node_modules/pretendard`(`npm ci` 후),
화면 캡처는 `../기획/img/round2/`, 구성도는 `../구성도/포스터_운영구성.png`(build_poster_arch.py 가 만드는 포스터용 요약본), 로고는 `photo-guard-fe/public/favicon.svg`를 참조한다.

```bash
python3 build_poster.py            # ~/Desktop/제출_포스터 에 출력
python3 build_poster.py 출력폴더
```
