#!/bin/sh
set -eu
# 알 수 없는 기존 데이터는 절대 삭제하지 않는다. 실패한 basebackup은 임시 디렉터리만 정리한다.
if [ ! -s "$PGDATA/PG_VERSION" ]; then
    stage="${PGDATA}.seed"
    [ ! -e "$PGDATA" ] || { echo "Refusing incomplete existing PGDATA" >&2; exit 1; }
    mkdir -p "$stage"
    chown postgres:postgres "$stage"
    chmod 700 "$stage"
    export PGPASSWORD="$REPLICATION_PASSWORD"
    # 이전 실패의 임시 데이터만 삭제. 실제 PGDATA는 보존.
    find "$stage" -mindepth 1 -maxdepth 1 -exec rm -rf {} \;
    until pg_isready -h 10.42.20.11 -U replicator >/dev/null 2>&1; do sleep 3; done
    gosu postgres pg_basebackup -h 10.42.20.11 -U replicator -D "$stage" -Fp -Xs -P -R
    # -R의 연결정보에 비밀번호가 저장될 수 있으므로 데이터 볼륨 접근은 root/postgres만 허용.
    mv "$stage" "$PGDATA"
fi
unset REPLICATION_PASSWORD PGPASSWORD
exec docker-entrypoint.sh postgres
