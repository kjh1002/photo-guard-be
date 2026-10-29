-- 기존 sessions 테이블에 열 추가 (create_all은 기존 테이블을 바꾸지 않는다). 멱등, 매 배포 migrate가 실행한다.
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS processing_deadline TIMESTAMP WITH TIME ZONE;
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS idem_response_enc BYTEA;
-- R8 F3: 기한 도입 전에 선점된 processing 행은 기한이 NULL이라 영구 제외됐다 → 만료 + 90초(처리 기한)로 백필한다
UPDATE sessions SET processing_deadline = expires_at + interval '90 seconds'
WHERE state = 'processing' AND processing_deadline IS NULL;
-- 2026-10-19: 제휴사 서버 IP 허용목록 (쉼표 구분 CIDR, NULL = 제한 없음)
ALTER TABLE partners ADD COLUMN IF NOT EXISTS allowed_cidrs VARCHAR(512);
-- 2026-10-21: 비가시 표식 토큰·전송 사진 크기 (출처 조회)
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS mark_token BYTEA;
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS image_width INTEGER;
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS image_fingerprint BYTEA;
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS image_height INTEGER;
CREATE UNIQUE INDEX IF NOT EXISTS uq_sessions_mark_token ON sessions (mark_token);
