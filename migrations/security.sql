-- 최소 권한 (외부API설계 §10). 관리자(마이그레이션) 역할로 실행한다. svc_api·svc_cli는 deploy/db-init.sh에서 생성된다.
-- 두 역할 모두 NOSUPERUSER·DDL 없음 (db-init.sh). 아래에서 필요한 테이블·연산만 허용한다.

REVOKE ALL ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO svc_api, svc_cli;

-- API 프로세스: 제휴사는 읽기만, 세션 원장은 생성·전이만 (삭제 불가 → 감사 기록 보존)
GRANT SELECT ON partners TO svc_api;
GRANT SELECT, INSERT, UPDATE ON sessions TO svc_api;

-- 운영 CLI: 제휴사 등록·키 교체·정지, 보존기간 지난 세션 삭제
GRANT SELECT, INSERT, UPDATE, DELETE ON partners TO svc_cli;
GRANT SELECT, DELETE ON sessions TO svc_cli;

-- v0 참조 앱(태그 v0-reference-app) 잔여물 제거: 스키마·RLS 함수·서비스 역할 6개.
-- 역할이 다른 DB에서 아직 쓰이면 건너뛴다 (해당 DB를 지운 뒤 다시 migrate 하면 정리된다).
DROP SCHEMA IF EXISTS identity, consent, photo, dist, audit, sec CASCADE;
DO $$
DECLARE r text;
BEGIN
    FOREACH r IN ARRAY ARRAY['svc_identity', 'svc_consent', 'svc_photo', 'svc_distribution', 'svc_verdict', 'svc_notification'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
            BEGIN
                EXECUTE format('DROP OWNED BY %I', r);
                EXECUTE format('DROP ROLE %I', r);
            EXCEPTION WHEN dependent_objects_still_exist THEN
                RAISE NOTICE 'role % is still used in another database', r;
            END;
        END IF;
    END LOOP;
END $$;
