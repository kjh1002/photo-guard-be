HEAD `8cddfb2` 기준입니다. 파일은 수정하지 않았습니다.

| 항목 | 판정·근거 |
|---|---|
| F1 | **[해소]** DB명 정규식·Redis 정수 검증, `URL.create`, 삭제 직전 실제 DB 확인 — [conftest.py:34](~/dev/photo-guard-be/tests/conftest.py:34), [conftest.py:102](~/dev/photo-guard-be/tests/conftest.py:102). |
| F2 | **[해소]** JSON 16KiB 실제 수신 제한과 nginx 파싱 전 요청 제한 적용 — [app_factory.py:104](~/dev/photo-guard-be/app/core/app_factory.py:104), [nginx.conf:48](~/dev/photo-guard-be/deploy/nginx.conf:48). |
| F3 | **[해소]** 잠금 후 지정 교사·계정·해당 아동 관계 재검증 — [verdict.py:61](~/dev/photo-guard-be/app/services/verdict.py:61), [consent.py:131](~/dev/photo-guard-be/app/services/consent.py:131), [photo.py:478](~/dev/photo-guard-be/app/services/photo.py:478). |
| F4 | **[부분]** 신규 승인은 `clock_timestamp()` 적용, 재사용 경로의 마지막 승인 판정에는 만료 조건 누락 — [distribution.py:263](~/dev/photo-guard-be/app/services/distribution.py:263), [distribution.py:275](~/dev/photo-guard-be/app/services/distribution.py:275). |
| F5 | **[부분]** 신규 역할·학급 컨텍스트는 수정됐지만 기존 `svc_cli`의 BYPASSRLS를 변경하는 마이그레이션 없음 — [db-init.sh:17](~/dev/photo-guard-be/deploy/db-init.sh:17), [cli.py:99](~/dev/photo-guard-be/app/cli.py:99), [cli.py:110](~/dev/photo-guard-be/app/cli.py:110). |
| F6 | **[부분]** 업로드 기한·사용자 제한과 앱 전송 슬롯은 적용; nginx→클라이언트 구간의 전체 기한·배포 연결 상한은 없음 — [photo.py:128](~/dev/photo-guard-be/app/services/photo.py:128), [distribution.py:132](~/dev/photo-guard-be/app/services/distribution.py:132), [nginx.conf:17](~/dev/photo-guard-be/deploy/nginx.conf:17). |
| F7 | **[해소]** 최종 파일·`.tmp` 동시 삭제와 부재 확인, 오래된 고아 `.tmp` 회수 적용 — [storage.py:83](~/dev/photo-guard-be/app/core/storage.py:83), [cli.py:196](~/dev/photo-guard-be/app/cli.py:196). |
| F8 | **[해소]** 번호가 들어가지 않으면 캔버스 확장, 최소 글꼴 유지 — [marking.py:65](~/dev/photo-guard-be/photoguard/marking.py:65). |
| F9 | **[해소]** multipart 중복 오류 위치를 고정하고 추가 필드명 정제 — [photo.py:151](~/dev/photo-guard-be/app/services/photo.py:151), [app_factory.py:73](~/dev/photo-guard-be/app/core/app_factory.py:73). |
| F10 | **[해소]** 아동별 목록에 실제 시각 만료·학급 활성 조건 적용 — [photo.py:379](~/dev/photo-guard-be/app/services/photo.py:379), [photo.py:429](~/dev/photo-guard-be/app/services/photo.py:429). |
| 조건부 위험 | **[부분]** 자식 환경변수는 제거하지만 초기 환경 메모리·파일시스템·네트워크 격리는 없음 — [jobs.py:38](~/dev/photo-guard-be/app/core/jobs.py:38). |
| A-1 | **[해소]** 운영 훅 제거, 시험에서 렌더 함수 래핑 — [distribution.py:244](~/dev/photo-guard-be/app/services/distribution.py:244), [test_distribution.py:239](~/dev/photo-guard-be/tests/test_distribution.py:239). |
| A-2 | **[해소]** 세션·레이트리밋 키에 용도 분리 HMAC 적용 — [security.py:107](~/dev/photo-guard-be/app/core/security.py:107), [security.py:194](~/dev/photo-guard-be/app/core/security.py:194). |
| A-3 | **[해소]** 배포 의존성 해시 검증·이미지 digest 고정 — [Dockerfile:3](~/dev/photo-guard-be/Dockerfile:3), [Dockerfile:7](~/dev/photo-guard-be/Dockerfile:7), [compose.yaml:30](~/dev/photo-guard-be/compose.yaml:30). |
| A-4 | **[해소]** CLI logging, smoke의 `check()`·클라이언트 회수, 시험 비밀번호 무작위 생성 — [cli.py:298](~/dev/photo-guard-be/app/cli.py:298), [smoke.py:93](~/dev/photo-guard-be/scripts/smoke.py:93), [conftest.py:77](~/dev/photo-guard-be/tests/conftest.py:77). |
| A-5 | **[해소]** nginx가 전달 IP를 덮어쓰고 Uvicorn은 고정 프록시 IP만 신뢰 — [nginx.conf:44](~/dev/photo-guard-be/deploy/nginx.conf:44), [compose.yaml:56](~/dev/photo-guard-be/compose.yaml:56), [security.py:189](~/dev/photo-guard-be/app/core/security.py:189). |
| A-6 | **[해소]** 보안 이벤트 로그·현재 비밀번호 검증·`auth_version` 증가·세션 재발급 구현 — [security.py:36](~/dev/photo-guard-be/app/core/security.py:36), [identity.py:210](~/dev/photo-guard-be/app/services/identity.py:210). |
| A-7 | **[부분]** 순차 요청은 승인 토큰 재사용; 동시 최초 요청은 각각 발급해 번호·행이 중복 생성될 수 있음 — [distribution.py:237](~/dev/photo-guard-be/app/services/distribution.py:237), [distribution.py:241](~/dev/photo-guard-be/app/services/distribution.py:241). |
| A-8 | **[미해소]** 합의대로 보류됐으며 현재 TLS·HSTS 미구현 — [nginx.conf:29](~/dev/photo-guard-be/deploy/nginx.conf:29), [리뷰로그.md:104](~/dev/photo-guard-be/docs/개발/리뷰로그.md:104). |
| A-9 | **[해소]** 제출물을 `git archive HEAD`로 만드는 절차 명시 — [README.md:29](~/dev/photo-guard-be/README.md:29). |
| A-10 | **[해소]** 합의된 소명 유지: 최외곽에서 예외 타입만 기록하고 고정 오류 처리 — [app_factory.py:122](~/dev/photo-guard-be/app/core/app_factory.py:122). |
| A-11 | **[부분]** 배포 이미지·자체 검사에서 tests 제외; 사무국의 제출 소스 진단 범위 확정 근거는 없음 — [.dockerignore:5](~/dev/photo-guard-be/.dockerignore:5), [리뷰로그.md:107](~/dev/photo-guard-be/docs/개발/리뷰로그.md:107). |

**이번 수정으로 생긴 제출 전 필수 수정: 1건.** 토큰 재사용 시 사진 만료 검사 후 동의 재조회 도중 만료되면, 마지막 쿼리는 토큰 존재만 확인해 배포를 허용합니다. 재사용 승인 쿼리에도 `share_ends_at > clock_timestamp()` 조건을 넣어야 합니다 — [distribution.py:261](~/dev/photo-guard-be/app/services/distribution.py:261), [distribution.py:267](~/dev/photo-guard-be/app/services/distribution.py:267).

검증: 이미지·번호 순수 시험 28건 메모리 실행 통과. DB·Redis 통합시험과 nginx 부하시험은 미실행입니다.