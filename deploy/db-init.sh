#!/bin/sh
# PostgreSQL 최초 기동 시 서비스별 런타임 역할을 만든다. 비밀번호는 환경변수로만 받는다.
# 모든 런타임 역할은 슈퍼유저·RLS 우회·역할/DB 생성 권한이 없다 (상세설계 §8).
set -eu
for svc in identity consent photo distribution verdict notification; do
    var="SVC_$(echo "$svc" | tr '[:lower:]' '[:upper:]')_DB_PASSWORD"
    pw=$(printenv "$var")
    [ -n "$pw" ] || { echo "$var is required" >&2; exit 1; }
    psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
        -v role="svc_$svc" -v pw="$pw" <<'SQL'
CREATE ROLE :"role" LOGIN PASSWORD :'pw' NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT;
SQL
done
