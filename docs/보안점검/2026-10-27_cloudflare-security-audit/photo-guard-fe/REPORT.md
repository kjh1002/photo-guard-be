# 보안 감사 보고서 — photo-guard-fe (run-1)

## 1. 실행 범위와 조건

- **대상**: `2026-KISA-PURPLETEAM/photo-guard-fe`, 커밋 `2d565763501f28df333119c5fdc5c547a736e745`, 워킹트리 깨끗함
- **방법**: Cloudflare `security-audit-skill` 6단계 전체 감사, 프로필 `standard`, 범위 저장소 전체, 예산 미설정
- **에이전트 사용**: 정찰 4개(be와 공유), 헌터 6개(2 웨이브), 커버리지 비평가 4개(웨이브별 사후 + 최종), 후보 검증 2개, 기록 재검증 2개
- **실행 정책**: 소스 검토와 샌드박스 안 로컬 실행만 수행(`sandboxed-source-and-local-only`)
  - 대상 코드는 Docker 컨테이너에서만 실행: `--network none`, 읽기 전용 루트FS, 깨끗한 `git archive` 사본, 메모리·CPU·PID·시간 제한
  - 배포 환경, GitHub, 레지스트리에는 접속하지 않음
- **이전 실행**: 없음(첫 실행)
- **범위 밖(out_of_scope)**: 서버 쪽 `/opt/photoguard/bin/push-fe.sh`와 deploy 계정의 sudoers 설정. 두 저장소 어디에도 없어 소스로 검토할 수 없음
- **연관 실행**: 응답 헤더(CSP, frame-ancestors), 서버 측 세션 검증, 노출 규칙은 `photo-guard-be/run-1`에서 감사

## 2. 보안 상태 요약

브라우저 코드 안에서 경계를 넘는 취약점은 확인되지 않았습니다. 확인된 방어 장치:

- 세션 토큰은 URL 프래그먼트에서 한 번 읽은 뒤 주소창에서 지우고 메모리에만 둡니다.
- 서버가 보낸 문자열은 React 텍스트로만 렌더링합니다.
- `return_url`은 http(s) 스킴만 허용합니다.
- 업로드되는 것은 마스킹된 캔버스뿐이며, dev 목(mock) 코드는 운영 번들에서 빠져 있음을 빌드로 확인했습니다.

남은 위험은 모두 **CI/CD 공급망** 쪽이고, GitHub·레지스트리 설정을 봐야 판단할 수 있어 `needs_validation` 2건으로 남았습니다.

## 3. 확정(confirmed) 취약점

없음.

## 4. 확정 취약점 상세

해당 없음.

## 5. NEEDS VALIDATION (확인 필요, 심각도 미부여)

| 제목 | 소스 경로 | 막힌 사실 | 로컬 다음 단계 | 소유자 확인 사항 |
|---|---|---|---|---|
| PR이 트리거하는 워크플로 코드가 배포 권한이 있는 self-hosted runner에 닿을 수 있음 | `.github/workflows/ci.yml:6` (pull_request) → `:42` (배포 `if:`가 유일한 게이트) → `:43` (라벨만으로 runner 선택) → `:55` (`ssh deploy@… sudo push-fe.sh`) | 저장소 공개 여부·포크 정책, 포크 PR 승인 설정, runner 등록 범위·runner group 제한, 쓰기 권한자 목록 | 자격증명 없는 일회용 GitHub 픽스처 저장소와 더미 라벨 runner로 PR job이 승인 없이 runner에 잡히는지 관찰 | Settings에서 공개 여부·포크, Actions의 포크 PR 승인 수준, runner/runner group 범위와 Selected workflows, 쓰기 권한자와 main 보호 규칙 |
| 가변 태그 gitleaks 컨테이너가 테스트와 운영 빌드 사이에 워크스페이스 쓰기 권한을 가짐 | `.github/workflows/ci.yml:29` (`ghcr.io/gitleaks/gitleaks:v8.24.3`, `-v "$PWD:/repo"` 읽기·쓰기) → `:31` (sbom/만 diff) → `:32` (`npm run build`) → `:33` (dist 업로드) → `:55` (운영 배포) | ghcr 태그를 바꿔치기할 수 있는지(게시자 권한, 태그 불변성) | (부분 재현됨) 샌드박스에서 테스트 이후 바꾼 소스가 sbom 검사를 통과해 dist에 포함됨(`agents/v-fe-2/artifacts/check-1.txt`). 남은 단계: 로컬 대체 이미지로 `--pull=never` 재현 | GHCR 패키지의 게시자와 태그 가변성 확인, 과거 CI 로그의 v8.24.3 digest 기록 |

상세는 `NEEDS-VALIDATION.md` 참조.

## 6. 하드닝 메모와 긍정적 패턴

### 하드닝 (취약점 아님)

**CI 공급망**
- CI action(`@v4`)과 gitleaks 이미지를 커밋 SHA / `@sha256` digest로 고정하세요.
- gitleaks 마운트에 `:ro`를 붙이고, `actions/checkout`에 `persist-credentials: false`를 설정하세요.
- dist tarball의 sha256을 빌드에서 기록하고 배포에서 검증하세요.
- `npm ci --ignore-scripts`를 쓰고 copy-wasm은 명시적 단계로 분리하세요. `scripts/fetch-models.sh`에는 sha256 검증을 추가하세요.

**에디터 / 세션 페이지**
- `src/editor/index.ts:212-222`: 얼굴 일부에 수동 마스크를 덧그리면, 마스크가 원본 픽셀을 다시 샘플링해 그 영역의 모자이크 블록이 더 잘게 바뀔 수 있습니다(6×6 블록 보장 약화). 교사 본인의 동작이라 취약점은 아닙니다.
- `src/editor/index.ts:245-247`: 얼굴 배지의 '삭제'·'얼굴 아님'을 누르면 그 얼굴은 마스크 없이 내보내지고, 동의 규칙 검사에도 잡히지 않습니다. 확인 단계를 두거나, 삭제한 영역을 검토 전까지 마스킹 상태로 유지하는 방안을 권합니다.
- `src/editor/index.ts:119-131`: 얼굴 탐지에 실패해도 `#loaded=true`로 남습니다. 이 상태에서 파트너 앱에 임베드된 에디터가 `exportJpeg()`를 호출하면 원본이 그대로 나옵니다.
- `src/pages/SessionPage.tsx:253`: 확인 화면에서 미리 보여준 Blob 대신 전송 시점에 캔버스를 다시 내보냅니다. 미리 본 Blob을 그대로 업로드하는 편이 안전합니다.
- `src/main.tsx:12`: 형식이 어긋난 토큰 프래그먼트는 주소창에서 지워지지 않습니다.
- `src/editor/geometry.ts:105-107`: 얼굴 id가 재사용됩니다(주석·README와 불일치).

**배포·문서**
- FE 자체에는 frame-ancestors / XFO 설정이 없습니다. be 쪽 edge 설정(`X-Frame-Options DENY`, `frame-ancestors 'none'`)에 의존합니다.
- README의 배포 절차가 실제 ci.yml과 다릅니다.

### 긍정적 패턴
- 세션 토큰을 프래그먼트로만 받고, 즉시 `replaceState`로 지우며, 메모리에만 둡니다. API 호출은 `credentials:'omit'`이고 브라우저 저장소를 쓰지 않습니다.
- `dangerouslySetInnerHTML`이 없고, 웹 컴포넌트도 `textContent`와 `createElement`만 사용합니다.
- 업로드는 마스킹된 `#view` 캔버스의 JPEG뿐이라 EXIF 등 메타데이터가 붙지 않습니다.
- dev 목, 데모·프로토타입 페이지는 운영 번들에 없습니다(샌드박스 `vite build`로 확인).
- npm lockfile v3: 263개 항목 모두 registry.npmjs.org에서 받으며 integrity 해시가 있습니다.

## 7. 커버리지 요약 (ledger 기준)

- 단위 10개
  - covered 7
  - candidate 2 (둘 다 `needs_validation`으로 최종 판정)
  - blocked 0
  - deferred 0
  - out_of_scope 1
- 웨이브 1 사후 비평가: 추가 없음
- 웨이브 1 최종 확인 비평가: 2단위 추가(CI 가변 태그, Clickjacking). 웨이브 2에서 처리
- 웨이브 2 사후 비평가와 최종 확인 비평가: 추가 없음 → 커버리지 종료
- 제외한 companion
  - AI-AND-LLM: 얼굴 탐지는 로컬 마스크 배치에만 쓰임
  - WEB-PROTOCOL-AND-AUTH, CLOUD-AND-DEPLOYMENT: 서버·인프라는 be 실행에서 다룸
  - MEMORY-SAFETY-AND-BINARY, DESKTOP-MOBILE-AND-LOCAL-IPC, PROTOCOLS-RPC-AND-MESSAGING, RESOURCE-EXHAUSTION-AND-AVAILABILITY: 해당 경계가 없음
- 한 번의 실행이 대상을 완전히 소진했다는 뜻은 아닙니다.
