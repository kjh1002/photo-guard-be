#!/bin/sh
# 로컬 개발용 .env 생성. 모든 비밀은 실행 시 무작위 생성한다 (소스에 고정값 없음).
set -eu
[ -e .env ] && { echo ".env already exists" >&2; exit 1; }
rnd() { python3 -c 'import secrets; print(secrets.token_urlsafe(32))'; }
umask 077
{
    echo "POSTGRES_DB=photoguard"
    echo "POSTGRES_USER=photoguard_admin"
    echo "POSTGRES_PASSWORD=$(rnd)"
    for s in IDENTITY CONSENT PHOTO DISTRIBUTION VERDICT NOTIFICATION; do echo "SVC_${s}_DB_PASSWORD=$(rnd)"; done
    echo "REDIS_PASSWORD=$(rnd)"
    echo "INVITE_PEPPER=$(rnd)"
    echo "STORAGE_KEY=$(python3 -c 'import base64,secrets; print(base64.b64encode(secrets.token_bytes(32)).decode())')"
    echo 'ALLOWED_ORIGINS=["http://localhost:8080","http://localhost:5173"]'
} > .env
echo "created .env"
