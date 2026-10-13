-- 일회성 전환(2026-10-13): v0 참조 앱(태그 v0-reference-app) 잔여물 제거 — 스키마 6개(구 사진·동의·감사 데이터 포함)와 서비스 역할 6개.
-- 파괴 작업이므로 `migrate`에 포함하지 않는다. `python -m app.cli drop-legacy-schemas --yes`만 이 파일을 실행하며,
-- CLI는 대상 DB의 partners가 비어 있는지 확인하고 지울 대상을 로그에 남긴 뒤 실행한다. 운영 서버는 이미 적용됨.
-- 지정 스키마 밖의 객체는 건드리지 않는다 (DROP OWNED 금지, R8 F10): 스키마를 CASCADE로 지우고 이 DB의 public 스키마·DB 권한만
-- 회수한 뒤 역할 삭제를 시도한다. 역할이 아직 다른 객체를 소유하거나 다른 DB에서 쓰이면 NOTICE만 남기고 건너뛴다.

DROP SCHEMA IF EXISTS identity, consent, photo, dist, audit, sec CASCADE;
DO $$
DECLARE r text;
BEGIN
    FOREACH r IN ARRAY ARRAY['svc_identity', 'svc_consent', 'svc_photo', 'svc_distribution', 'svc_verdict', 'svc_notification'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
            -- 고정 역할 목록, 외부 입력 없음
            EXECUTE format('REVOKE ALL PRIVILEGES ON SCHEMA public FROM %I', r);
            EXECUTE format('REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM %I', r);
            EXECUTE format('REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM %I', r);
            EXECUTE format('REVOKE ALL PRIVILEGES ON DATABASE %I FROM %I', current_database(), r);
            BEGIN
                EXECUTE format('DROP ROLE %I', r);
            EXCEPTION WHEN dependent_objects_still_exist THEN
                RAISE NOTICE 'role % still owns objects outside the legacy schemas (or is used in another database); skipped', r;
            END;
        END IF;
    END LOOP;
END $$;
