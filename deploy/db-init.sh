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
# 운영 CLI: 학급 경계 밖 정리(보존기간 만료·고아 객체)를 위해 RLS만 우회. 슈퍼유저·DDL·역할 생성 권한 없음 (R3-F2)
[ -n "${SVC_CLI_DB_PASSWORD:-}" ] || { echo "SVC_CLI_DB_PASSWORD is required" >&2; exit 1; }
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v pw="$SVC_CLI_DB_PASSWORD" <<'SQL'
CREATE ROLE svc_cli LOGIN PASSWORD :'pw' NOSUPERUSER BYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT;
SQL
