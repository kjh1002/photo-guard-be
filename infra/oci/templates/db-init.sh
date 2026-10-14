#!/bin/sh
set -eu
for role in api cli; do
    var="SVC_$(echo "$role" | tr '[:lower:]' '[:upper:]')_DB_PASSWORD"
    pw=$(printenv "$var")
    psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v role="svc_$role" -v pw="$pw" <<'SQL'
CREATE ROLE :"role" LOGIN PASSWORD :'pw' NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT;
SQL
done
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v pw="$REPLICATION_PASSWORD" <<'SQL'
CREATE ROLE replicator WITH REPLICATION LOGIN PASSWORD :'pw';
SQL
printf '\nhost replication replicator 10.42.20.12/32 scram-sha-256\n' >> "$PGDATA/pg_hba.conf"
