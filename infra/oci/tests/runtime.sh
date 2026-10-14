#!/usr/bin/env bash
# 실제 클라우드/기존 컨테이너와 격리된 PostgreSQL·Redis 복제 시험.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/photoguard-iac-test.XXXXXX")
project="pg-iac-test-$$"
cleanup() {
  docker compose -p "$project" -f "$tmp/compose.json" down -v --remove-orphans >/dev/null 2>&1 || true
  rm -rf "$tmp"
}
trap cleanup EXIT
umask 077
cat > "$tmp/.env" <<'ENV'
POSTGRES_PASSWORD=only_for_isolated_test
SVC_API_DB_PASSWORD=only_for_isolated_test
SVC_CLI_DB_PASSWORD=only_for_isolated_test
REPLICATION_PASSWORD=only_for_isolated_test
REDIS_PASSWORD=only_for_isolated_test
PRIVATE_IP=127.0.0.1
APP_IMAGE=photoguard:mock
ENV
cp "$root/templates/db-init.sh" "$root/templates/replica.sh" "$root/templates/nginx.conf" "$tmp/"
chmod 644 "$tmp/db-init.sh" "$tmp/replica.sh" "$tmp/nginx.conf"
for role in primary standby api; do
  docker compose --project-directory "$tmp" --env-file "$tmp/.env" -f "$root/templates/$role.compose.yaml" config --format json > "$tmp/$role.json"
done
python3 - "$tmp" <<'PY'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
# 포트 publish 없음. 테스트 전용 Docker 네트워크에서만 통신한다.
subnet = '10.231.253'
spec = {'services': {}, 'networks': {'test': {'ipam': {'config': [{'subnet': f'{subnet}.0/24'}]}}}, 'volumes': {'primary': {}, 'standby': {}}}
for role, offset in [('primary', 11), ('standby', 12)]:
    source = json.loads((root / f'{role}.json').read_text())
    for service, config in source['services'].items():
        config.pop('ports', None)
        config['restart'] = 'no'
        config['networks'] = {'test': {'ipv4_address': f'{subnet}.{offset + (10 if service == "redis" else 0)}'}}
        for mount in config.get('volumes', []):
            if mount['type'] == 'volume': mount['source'] = role
        config['volumes'] = [v for v in config.get('volumes', []) if v['type'] == 'volume']
        if role == 'standby' and service == 'redis':
            config['command'] = [part.replace('10.42.20.11', f'{subnet}.21') for part in config['command']]
        spec['services'][f'{role}-{service}'] = config
(root / 'replica.sh').write_text((root / 'replica.sh').read_text().replace('10.42.20.11', f'{subnet}.11'))
(root / 'db-init.sh').write_text((root / 'db-init.sh').read_text().replace('10.42.20.12/32', f'{subnet}.12/32'))
(root / 'compose.json').write_text(json.dumps(spec))
PY
compose=(docker compose -p "$project" -f "$tmp/compose.json")
# Docker Desktop의 macOS bind mount 실행권한 변환을 피하고 같은 파일을 Linux FS에 복사.
"${compose[@]}" create
docker cp "$tmp/db-init.sh" "$("${compose[@]}" ps -aq primary-postgres):/docker-entrypoint-initdb.d/01-init.sh"
docker cp "$tmp/replica.sh" "$("${compose[@]}" ps -aq standby-postgres):/opt/replica.sh"
if ! "${compose[@]}" up -d --wait --wait-timeout 180; then
  "${compose[@]}" logs --tail 50
  exit 1
fi
"${compose[@]}" exec -T primary-postgres psql -v ON_ERROR_STOP=1 -U photoguard_admin -d photoguard -c \
  "CREATE TABLE iac_replication_probe (id integer PRIMARY KEY); INSERT INTO iac_replication_probe VALUES (42);" >/dev/null
replicated=false
for attempt in $(seq 1 30); do
  value=$("${compose[@]}" exec -T standby-postgres psql -At -U photoguard_admin -d photoguard -c 'SELECT id FROM iac_replication_probe' 2>/dev/null || true)
  if [[ "$value" == 42 ]]; then replicated=true; break; fi
  sleep 1
done
[[ "$replicated" == true ]]
[[ $("${compose[@]}" exec -T standby-postgres psql -At -U photoguard_admin -d photoguard -c 'SELECT pg_is_in_recovery()') == t ]]
"${compose[@]}" exec -T primary-redis sh -c 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli SET iac-probe 42 EX 30' >/dev/null
replicated=false
for attempt in $(seq 1 30); do
  value=$("${compose[@]}" exec -T standby-redis sh -c 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli GET iac-probe')
  if [[ "$value" == 42 ]]; then replicated=true; break; fi
  sleep 1
done
[[ "$replicated" == true ]]
# nginx 문법 검사도 pinned 이미지로 실행 (DNS upstream은 resolve 사용).
nginx_image=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["services"]["nginx"]["image"])' "$tmp/api.json")
docker run --rm -v "$tmp/nginx.conf:/etc/photoguard/nginx.conf:ro" "$nginx_image" nginx -t -c /etc/photoguard/nginx.conf
printf '%s\n' 'PASS: Compose rendering, PostgreSQL streaming/read-only standby, Redis replication, nginx config'
