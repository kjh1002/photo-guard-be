-- 최소 권한 (외부API설계 §10). 관리자(마이그레이션) 역할로 `migrate`가 매 배포마다 실행한다 (멱등, 파괴 작업 없음).
-- svc_api·svc_cli는 deploy/db-init.sh(최초 initdb) 또는 scripts/deploy.sh(기존 클러스터)가 만든다: NOSUPERUSER·DDL 없음.
-- 먼저 두 역할의 테이블 권한을 전부 철회한 뒤 필요한 것만 다시 준다 → 기존 클러스터에 남은 추가 권한도 최소 권한으로 수렴한다.
-- v0 참조 앱 잔여물 제거는 2026-10-13_drop_reference_app.sql (CLI `drop-legacy-schemas --yes`로만 실행).

REVOKE ALL ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC;
REVOKE ALL ON SCHEMA public FROM svc_api, svc_cli;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM svc_api, svc_cli;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM svc_api, svc_cli;
GRANT USAGE ON SCHEMA public TO svc_api, svc_cli;

-- API 프로세스: 제휴사는 읽기만, 세션 원장은 생성·전이만 (삭제 불가 → 감사 기록 보존)
GRANT SELECT ON partners TO svc_api;
GRANT SELECT, INSERT, UPDATE ON sessions TO svc_api;

-- 운영 CLI: 제휴사 등록·키 교체·정지, 보존기간 지난 세션 삭제
GRANT SELECT, INSERT, UPDATE, DELETE ON partners TO svc_cli;
GRANT SELECT, DELETE ON sessions TO svc_cli;
