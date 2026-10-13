**판정: 제출 전 수정 필요.** 현재 작업 트리 기준입니다.

| 항목 | 판정·근거 |
|---|---|
| F1 | **[부분]** 읽기 기한·수신량 제한은 추가됐지만 TLS 전에 timeout을 갱신하지 않고, DNS 스레드도 기한 후 남음 — [webhook.py:183](~/dev/photo-guard-be/app/core/webhook.py:183), [101](~/dev/photo-guard-be/app/core/webhook.py:101). |
| F2 | **[해소]** 최초 전송·재시도 직전에 제휴사 상태와 서명 비밀 재조회 — [webhook.py:263](~/dev/photo-guard-be/app/core/webhook.py:263). |
| F3 | **[부분]** 기한 지난 processing은 수렴하지만, 기존 행의 `processing_deadline=NULL`은 영구 제외됨 — [sessions.py:58](~/dev/photo-guard-be/app/core/sessions.py:58), [마이그레이션:2](~/dev/photo-guard-be/migrations/2026-10-13_sessions_r7.sql:2). |
| F4 | **[해소]** 전송 전 전이에 `clock_timestamp()` 만료 조건, 복귀 실패 시 expired 처리 — [sessions.py:40](~/dev/photo-guard-be/app/core/sessions.py:40), [api.py:298](~/dev/photo-guard-be/app/services/api.py:298). |
| F5 | **[부분]** 생성 직렬화·멱등 선조회·응답 DB 저장은 반영됐지만 잠금 안에서 Redis 호출 — [api.py:171](~/dev/photo-guard-be/app/services/api.py:171), [192](~/dev/photo-guard-be/app/services/api.py:192). |
| F6 | **[해소]** 세션 인증 전 IP 제한과 인증 후 세션·제휴사 완료 제한 추가 — [auth.py:59](~/dev/photo-guard-be/app/core/auth.py:59), [api.py:236](~/dev/photo-guard-be/app/services/api.py:236). |
| F7 | **[해소]** 문자열 payload를 UTF-8 바이트로 복원하고 제휴사·delivery ID·내용 해시 검증 — [receiver_example.py:22](~/dev/photo-guard-be/docs/examples/receiver_example.py:22), [44](~/dev/photo-guard-be/docs/examples/receiver_example.py:44). |
| F8 | **[해소]** 검증 입력 숨김 및 기동 오류를 필드명만 출력하도록 변경 — [config.py:16](~/dev/photo-guard-be/app/core/config.py:16), [55](~/dev/photo-guard-be/app/core/config.py:55). |
| F9 | **[부분]** 안전한 임시파일·키 행 유실 방어·배포 순서는 개선됐지만 `.env` 전체 유실 시 DB 확인 전에 비밀 재생성 — [deploy.sh:25](~/dev/photo-guard-be/scripts/deploy.sh:25), [49](~/dev/photo-guard-be/scripts/deploy.sh:49). |
| F10 | **[부분]** 일반 migrate에서 파괴 작업은 분리됐으나 별도 명령의 `DROP OWNED`는 여전히 지정 스키마 밖까지 영향 — [cli.py:92](~/dev/photo-guard-be/app/cli.py:92), [전환 SQL:13](~/dev/photo-guard-be/migrations/2026-10-13_drop_reference_app.sql:13). |
| F11 | **[부분]** callable identity·기동 재검사는 반영됐지만 문서 경로 예외는 경로만 검사하고 health endpoint identity도 미검사 — [app_factory.py:157](~/dev/photo-guard-be/app/core/app_factory.py:157). |
| F12 | **[부분]** 원문 Redis 캐시는 암호화 DB 저장으로 교체됐지만 재응답의 만료·종료 조건 없음 — [api.py:187](~/dev/photo-guard-be/app/services/api.py:187), [198](~/dev/photo-guard-be/app/services/api.py:198). |
| F13 | **[해소]** UI는 loopback, 콜백 리스너 분리, 동일 ID·다른 내용은 409 — [demo_host.py:91](~/dev/photo-guard-be/scripts/demo_host.py:91), [186](~/dev/photo-guard-be/scripts/demo_host.py:186). |
| 3xx 메모 | **[해소]** 리다이렉트 미추종을 유지하며 `delivery_unknown` 처리 — [webhook.py:293](~/dev/photo-guard-be/app/core/webhook.py:293). |

**이번 수정으로 생긴 제출 전 필수 수정**

- **Redis 지연이 DB 잠금으로 전파됨:** advisory lock 보유 중 `put_snapshot()`을 호출합니다. Redis 지연·재시도로 같은 제휴사의 생성/재조회가 막히고 DB 연결도 점유됩니다. 스냅샷 준비를 잠금 밖으로 옮기되 실패·중복 정리를 보존해야 합니다. [api.py:192](~/dev/photo-guard-be/app/services/api.py:192)
- **만료된 세션을 201로 재발급처럼 응답:** DB 멱등 응답에는 TTL이 없고 만료 검사도 없습니다. 과거 만료값으로 **201 재현**; 계약대로 만료 후 409를 반환해야 합니다. [api.py:198](~/dev/photo-guard-be/app/services/api.py:198)
- **운영에서도 문서 경로로 guard 우회:** docs 비활성 상태에도 기본 `swagger_ui_oauth2_redirect_url`이 예외에 포함됩니다. 해당 경로의 무인증 POST Route가 검사 통과 후 **200 재현**; 실제 등록된 문서 endpoint·메서드까지 한정해야 합니다. [app_factory.py:157](~/dev/photo-guard-be/app/core/app_factory.py:157)

파일 수정 없음. 정적·메모리 검증만 수행했으며 DB·Redis·실제 TLS 통합시험은 실행하지 않았습니다.