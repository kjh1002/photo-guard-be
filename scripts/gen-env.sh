#!/bin/sh
# 로컬 개발용 .env 생성. 모든 비밀은 실행 시 무작위 생성한다 (소스에 고정값 없음).
set -eu
set -o noclobber  # 기존 .env(또는 그 자리의 링크)를 덮어쓰지 않는다 — 생성은 O_EXCL로 원자적
rnd() { python3 -c 'import secrets; print(secrets.token_urlsafe(32))'; }
umask 077
{
    echo "POSTGRES_DB=photoguard"
    echo "POSTGRES_USER=photoguard_admin"
    echo "POSTGRES_PASSWORD=$(rnd)"
    for s in IDENTITY CONSENT PHOTO DISTRIBUTION VERDICT NOTIFICATION CLI; do echo "SVC_${s}_DB_PASSWORD=$(rnd)"; done
    echo "REDIS_PASSWORD=$(rnd)"
    echo "INVITE_PEPPER=$(rnd)"
    echo "SESSION_PEPPER=$(rnd)"
    echo "STORAGE_KEY=$(python3 -c 'import base64,secrets; print(base64.b64encode(secrets.token_bytes(32)).decode())')"
    echo 'ALLOWED_ORIGINS=["http://localhost:8080","http://localhost:5173"]'
} > .env || { echo ".env already exists" >&2; exit 1; }
echo "created .env"
