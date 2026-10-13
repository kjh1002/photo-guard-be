-- R7 F3·F5: 기존 sessions 테이블에 열 추가 (create_all은 기존 테이블을 바꾸지 않는다). 멱등, 매 배포 migrate가 실행한다.
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS processing_deadline TIMESTAMP WITH TIME ZONE;
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS idem_response_enc BYTEA;
