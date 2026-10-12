-- 서비스별 최소 권한과 행 수준 보안 (상세설계 §8)
-- 관리자(마이그레이션) 역할로 실행한다. 서비스 역할 6개와 svc_cli는 deploy/db-init.sh 에서 생성된다.
-- 모든 서비스 역할과 운영 CLI 역할(svc_cli): NOSUPERUSER NOBYPASSRLS (db-init.sh), 아래에서 필요한 테이블·열·연산만 허용.

CREATE SCHEMA IF NOT EXISTS sec;

-- 기존 클러스터의 운영 CLI 역할도 RLS 우회 금지로 맞춘다 (R4-F5/R5: 마이그레이션으로 강제)
ALTER ROLE svc_cli NOBYPASSRLS;

-- 요청 컨텍스트. 미설정이면 NULL / 빈 배열 → 정책상 0행 (기본 거부)
CREATE OR REPLACE FUNCTION sec.user_id() RETURNS uuid
    LANGUAGE sql STABLE
    AS $$ SELECT nullif(current_setting('app.user_id', true), '')::uuid $$;

CREATE OR REPLACE FUNCTION sec.class_ids() RETURNS uuid[]
    LANGUAGE sql STABLE
    AS $$ SELECT coalesce(string_to_array(nullif(current_setting('app.class_ids', true), ''), ',')::uuid[], '{}'::uuid[]) $$;

REVOKE ALL ON SCHEMA identity, consent, photo, dist, audit, sec FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA identity, consent, photo, dist, audit FROM PUBLIC;

GRANT USAGE ON SCHEMA identity, consent, photo, dist, audit, sec
    TO svc_identity, svc_consent, svc_photo, svc_distribution, svc_verdict, svc_notification;
GRANT EXECUTE ON FUNCTION sec.user_id(), sec.class_ids()
    TO svc_identity, svc_consent, svc_photo, svc_distribution, svc_verdict, svc_notification;

-- ---------------------------------------------------------------- 공통: 인증·권한 계산·학급 잠금
-- 모든 서비스가 요청마다 사용자 상태와 소속을 확인하고, 쓰기 흐름에서 학급 행을 잠근다.
-- lock_seq 열 UPDATE는 SELECT ... FOR UPDATE/SHARE에 필요한 권한일 뿐 실제로 갱신하지 않는다.
GRANT SELECT (id, role, status, auth_version, display_name, lock_seq), UPDATE (lock_seq)
    ON identity.users
    TO svc_consent, svc_photo, svc_distribution, svc_verdict, svc_notification;
GRANT SELECT, UPDATE (lock_seq) ON identity.classes
    TO svc_identity, svc_consent, svc_photo, svc_distribution, svc_verdict, svc_notification;
GRANT SELECT ON identity.class_teachers, identity.guardian_links, identity.children
    TO svc_identity, svc_consent, svc_photo, svc_distribution, svc_verdict, svc_notification;

-- ---------------------------------------------------------------- identity-service
GRANT SELECT, INSERT, UPDATE ON identity.users TO svc_identity;
GRANT INSERT ON identity.children TO svc_identity;
GRANT SELECT, INSERT, UPDATE (used_count, revoked_at) ON identity.invites TO svc_identity;
GRANT INSERT, UPDATE (status, decided_by, decided_at) ON identity.guardian_links TO svc_identity;
-- 관계 확인·해제는 아동 동의 버전을 올린다 (상세설계 §4)
GRANT SELECT, INSERT, UPDATE (version, effective) ON consent.child_consent_state TO svc_identity;
GRANT SELECT, DELETE ON consent.guardian_consents TO svc_identity;
GRANT INSERT ON consent.consent_events TO svc_identity;
-- 동의 버전 변경 시 노출 사진 차단·교사 알림 (app/core/consent_state.py)
GRANT SELECT, UPDATE (status, blocked_reason, revision) ON photo.photos TO svc_identity;
GRANT SELECT ON photo.version_children TO svc_identity;
GRANT INSERT ON audit.notifications TO svc_identity;

-- ---------------------------------------------------------------- consent-service
GRANT SELECT ON consent.consent_texts TO svc_consent;
GRANT SELECT, INSERT, UPDATE (granted, text_id, updated_at) ON consent.guardian_consents TO svc_consent;
GRANT SELECT, INSERT, UPDATE (version, effective) ON consent.child_consent_state TO svc_consent;
GRANT SELECT, INSERT ON consent.consent_events TO svc_consent;
-- 철회 시 해당 아동 노출 사진 차단
GRANT SELECT, UPDATE (status, blocked_reason, revision) ON photo.photos TO svc_consent;
GRANT SELECT ON photo.photo_versions, photo.version_children TO svc_consent;
GRANT INSERT ON audit.notifications TO svc_consent;

-- ---------------------------------------------------------------- photo-service
GRANT SELECT, INSERT, UPDATE (state), DELETE ON photo.objects TO svc_photo;
GRANT SELECT, INSERT, UPDATE (status, blocked_reason, revision, current_version_id), DELETE ON photo.photos TO svc_photo;
GRANT SELECT, INSERT, UPDATE (status), DELETE ON photo.photo_versions TO svc_photo;
GRANT SELECT, INSERT, DELETE ON photo.version_children TO svc_photo;
GRANT SELECT, INSERT, DELETE ON photo.reports TO svc_photo;
-- 사진 삭제 시 발급 행 정리. DELETE ... WHERE photo_id 조건 평가에 필요한 열만 조회 허용
GRANT SELECT (photo_id), DELETE ON dist.tokens TO svc_photo;
GRANT SELECT ON consent.child_consent_state TO svc_photo;
GRANT INSERT ON audit.notifications TO svc_photo;

-- ---------------------------------------------------------------- distribution-service
GRANT SELECT ON photo.photos, photo.photo_versions, photo.version_children, photo.objects TO svc_distribution;
GRANT SELECT ON consent.child_consent_state TO svc_distribution;
GRANT SELECT, INSERT, UPDATE (approved_at) ON dist.tokens TO svc_distribution;

-- ---------------------------------------------------------------- verdict-service
GRANT SELECT ON dist.tokens, photo.photos, photo.photo_versions TO svc_verdict;

-- ---------------------------------------------------------------- notification-service
GRANT SELECT, UPDATE (read_at) ON audit.notifications TO svc_notification;

-- ---------------------------------------------------------------- 운영 CLI (app/cli.py, R3-F2·R4-F5)
-- NOBYPASSRLS (db-init.sh). 학급 범위 작업은 학급 잠금 후 처리 학급만 app.class_ids로 설정해야 행이 보인다.
-- 비밀번호 해시 읽기·감사 기록 변경·DDL 불가. 정리 작업에 필요한 삭제와 계정·학급 생성·종료만.
GRANT USAGE ON SCHEMA identity, consent, photo, dist, audit, sec TO svc_cli;
GRANT EXECUTE ON FUNCTION sec.user_id(), sec.class_ids() TO svc_cli;
GRANT SELECT (id, login_id, role), INSERT ON identity.users TO svc_cli;
GRANT SELECT, INSERT, UPDATE (status, lock_seq) ON identity.classes TO svc_cli;
GRANT SELECT, INSERT, UPDATE (can_lookup_provenance) ON identity.class_teachers TO svc_cli;
GRANT SELECT, INSERT, UPDATE (active) ON consent.consent_texts TO svc_cli;
GRANT SELECT, UPDATE (status, current_version_id, revision), DELETE ON photo.photos TO svc_cli;
GRANT SELECT, DELETE ON photo.photo_versions, photo.version_children, photo.reports TO svc_cli;
GRANT SELECT, UPDATE (state), DELETE ON photo.objects TO svc_cli;
GRANT SELECT, DELETE ON dist.tokens TO svc_cli;
GRANT SELECT, DELETE ON audit.notifications TO svc_cli;

-- ---------------------------------------------------------------- 감사 기록: INSERT만 (변경·삭제 불가)
GRANT INSERT ON audit.access_logs
    TO svc_identity, svc_consent, svc_photo, svc_distribution, svc_verdict, svc_notification, svc_cli;

-- ---------------------------------------------------------------- 행 수준 보안
-- 모든 정책은 TO로 적용 역할을 명시한다. 나열되지 않은 역할에는 정책이 없어 기본 거부 (permissive OR 결합 확대 방지).
-- 동적 SQL 없이 테이블마다 고정 문장으로 쓴다 (시큐어코딩가이드 입력데이터검증-SQL 삽입).
-- 학급 경계: 정확히 계산된 허용 학급 목록 밖의 행은 읽기·쓰기 모두 거부
ALTER TABLE identity.children ENABLE ROW LEVEL SECURITY, FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS class_scope ON identity.children;
CREATE POLICY class_scope ON identity.children
    TO svc_identity, svc_consent, svc_photo, svc_distribution, svc_verdict, svc_notification, svc_cli
    USING (class_id = ANY (sec.class_ids())) WITH CHECK (class_id = ANY (sec.class_ids()));

ALTER TABLE identity.guardian_links ENABLE ROW LEVEL SECURITY, FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS class_scope ON identity.guardian_links;
CREATE POLICY class_scope ON identity.guardian_links
    TO svc_identity, svc_consent, svc_photo, svc_distribution, svc_verdict, svc_notification, svc_cli
    USING (class_id = ANY (sec.class_ids())) WITH CHECK (class_id = ANY (sec.class_ids()));

ALTER TABLE consent.guardian_consents ENABLE ROW LEVEL SECURITY, FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS class_scope ON consent.guardian_consents;
CREATE POLICY class_scope ON consent.guardian_consents
    TO svc_identity, svc_consent, svc_photo, svc_distribution, svc_verdict, svc_notification, svc_cli
    USING (class_id = ANY (sec.class_ids())) WITH CHECK (class_id = ANY (sec.class_ids()));

ALTER TABLE consent.child_consent_state ENABLE ROW LEVEL SECURITY, FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS class_scope ON consent.child_consent_state;
CREATE POLICY class_scope ON consent.child_consent_state
    TO svc_identity, svc_consent, svc_photo, svc_distribution, svc_verdict, svc_notification, svc_cli
    USING (class_id = ANY (sec.class_ids())) WITH CHECK (class_id = ANY (sec.class_ids()));

ALTER TABLE consent.consent_events ENABLE ROW LEVEL SECURITY, FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS class_scope ON consent.consent_events;
CREATE POLICY class_scope ON consent.consent_events
    TO svc_identity, svc_consent, svc_photo, svc_distribution, svc_verdict, svc_notification, svc_cli
    USING (class_id = ANY (sec.class_ids())) WITH CHECK (class_id = ANY (sec.class_ids()));

ALTER TABLE photo.objects ENABLE ROW LEVEL SECURITY, FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS class_scope ON photo.objects;
CREATE POLICY class_scope ON photo.objects
    TO svc_identity, svc_consent, svc_photo, svc_distribution, svc_verdict, svc_notification, svc_cli
    USING (class_id = ANY (sec.class_ids())) WITH CHECK (class_id = ANY (sec.class_ids()));

ALTER TABLE photo.photos ENABLE ROW LEVEL SECURITY, FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS class_scope ON photo.photos;
CREATE POLICY class_scope ON photo.photos
    TO svc_identity, svc_consent, svc_photo, svc_distribution, svc_verdict, svc_notification, svc_cli
    USING (class_id = ANY (sec.class_ids())) WITH CHECK (class_id = ANY (sec.class_ids()));

ALTER TABLE photo.photo_versions ENABLE ROW LEVEL SECURITY, FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS class_scope ON photo.photo_versions;
CREATE POLICY class_scope ON photo.photo_versions
    TO svc_identity, svc_consent, svc_photo, svc_distribution, svc_verdict, svc_notification, svc_cli
    USING (class_id = ANY (sec.class_ids())) WITH CHECK (class_id = ANY (sec.class_ids()));

ALTER TABLE photo.version_children ENABLE ROW LEVEL SECURITY, FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS class_scope ON photo.version_children;
CREATE POLICY class_scope ON photo.version_children
    TO svc_identity, svc_consent, svc_photo, svc_distribution, svc_verdict, svc_notification, svc_cli
    USING (class_id = ANY (sec.class_ids())) WITH CHECK (class_id = ANY (sec.class_ids()));

ALTER TABLE photo.reports ENABLE ROW LEVEL SECURITY, FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS class_scope ON photo.reports;
CREATE POLICY class_scope ON photo.reports
    TO svc_identity, svc_consent, svc_photo, svc_distribution, svc_verdict, svc_notification, svc_cli
    USING (class_id = ANY (sec.class_ids())) WITH CHECK (class_id = ANY (sec.class_ids()));

ALTER TABLE dist.tokens ENABLE ROW LEVEL SECURITY, FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS class_scope ON dist.tokens;
CREATE POLICY class_scope ON dist.tokens
    TO svc_identity, svc_consent, svc_photo, svc_distribution, svc_verdict, svc_notification, svc_cli
    USING (class_id = ANY (sec.class_ids())) WITH CHECK (class_id = ANY (sec.class_ids()));

-- 보호자 권한 계산용: 본인 관계만 조회 (class_ids 계산 전 단계). 운영 CLI 제외
DROP POLICY IF EXISTS own_read ON identity.guardian_links;
CREATE POLICY own_read ON identity.guardian_links FOR SELECT
    TO svc_identity, svc_consent, svc_photo, svc_distribution, svc_verdict, svc_notification
    USING (guardian_id = sec.user_id());

-- 가입·초대 수락(identity-service만): 본인의 pending 관계만, 유효한 초대와 같은 학급·아동일 때만 생성
DROP POLICY IF EXISTS invite_insert ON identity.guardian_links;
CREATE POLICY invite_insert ON identity.guardian_links FOR INSERT
    TO svc_identity
    WITH CHECK (
        guardian_links.guardian_id = sec.user_id()
        AND guardian_links.status = 'pending'
        AND EXISTS (
            SELECT 1 FROM identity.invites i
            WHERE i.id = guardian_links.invite_id
              AND i.child_id = guardian_links.child_id
              AND i.class_id = guardian_links.class_id
              AND i.revoked_at IS NULL
              AND i.expires_at > now()
        )
    );

-- 교사 알림: 수신자 본인만 조회·읽음 처리(notification), 생성은 학급 범위 안에서만(생성 서비스)
ALTER TABLE audit.notifications ENABLE ROW LEVEL SECURITY, FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS own_read ON audit.notifications;
CREATE POLICY own_read ON audit.notifications FOR SELECT
    TO svc_notification
    USING (recipient_user_id = sec.user_id());
DROP POLICY IF EXISTS own_update ON audit.notifications;
CREATE POLICY own_update ON audit.notifications FOR UPDATE
    TO svc_notification
    USING (recipient_user_id = sec.user_id()) WITH CHECK (recipient_user_id = sec.user_id());
DROP POLICY IF EXISTS class_insert ON audit.notifications;
CREATE POLICY class_insert ON audit.notifications FOR INSERT
    TO svc_identity, svc_consent, svc_photo
    WITH CHECK (class_id = ANY (sec.class_ids()));
-- 운영 CLI(demo-reset): 잠금·설정한 학급의 알림만 조회·삭제
DROP POLICY IF EXISTS cli_read ON audit.notifications;
CREATE POLICY cli_read ON audit.notifications FOR SELECT
    TO svc_cli
    USING (class_id = ANY (sec.class_ids()));
DROP POLICY IF EXISTS cli_delete ON audit.notifications;
CREATE POLICY cli_delete ON audit.notifications FOR DELETE
    TO svc_cli
    USING (class_id = ANY (sec.class_ids()));
