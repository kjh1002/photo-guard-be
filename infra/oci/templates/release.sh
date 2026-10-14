#!/bin/bash
# root 전용. 검증된 ARM64 image tar를 stdin으로 전달한다.
set -euo pipefail
umask 077
cd /opt/photoguard
image=${1:?image tag required}
[[ "$image" =~ ^photoguard:[a-zA-Z0-9_.-]+$ ]] || exit 2
[[ -f .bootstrap-ready ]] || { echo 'Bootstrap not ready: journalctl -u photoguard-bootstrap' >&2; exit 1; }
exec 9>/run/photoguard-release.lock
flock -n 9 || { echo 'another release is running' >&2; exit 1; }
docker load >/dev/null
[[ $(docker image inspect "$image" --format '{{.Os}}/{{.Architecture}}') == linux/arm64 ]] || { echo 'ARM64 image required' >&2; exit 1; }
role=$(python3 -c 'import json; print(json.load(open("node.json"))["role"])')
if [[ "$role" == primary ]]; then
  docker run --rm --network host --read-only --tmpfs /tmp --cap-drop ALL \
    --security-opt no-new-privileges --env-file .env "$image" python -m app.cli migrate
  printf 'APP_IMAGE=%s\n' "$image" > release.env
  exit 0
fi
[[ "$role" == api ]] || { echo 'No application on standby' >&2; exit 2; }
# /health는 liveness만 검사하므로, 서비스 자격증명으로 DB 테이블과 Redis를 별도로 확인.
docker run --rm --network host --read-only --tmpfs /tmp --cap-drop ALL \
  --security-opt no-new-privileges --env-file .env "$image" python -c '
import os, psycopg, redis
with psycopg.connect(os.environ["DATABASE_URL"].replace("postgresql+psycopg:", "postgresql:"), connect_timeout=10) as conn:
    conn.execute("SELECT id FROM partners LIMIT 0")
assert redis.Redis.from_url(os.environ["REDIS_URL"], socket_connect_timeout=10).ping()
'
[[ ! -f release.env ]] || cp release.env previous.env
printf 'APP_IMAGE=%s\n' "$image" > release.env
if ! docker compose --env-file .env --env-file release.env up -d --wait --wait-timeout 180; then
  if [[ -f previous.env ]]; then
    cp previous.env release.env
    docker compose --env-file .env --env-file release.env up -d --wait --wait-timeout 180 || true
  fi
  echo 'Release failed; node must remain drained until checked' >&2
  exit 1
fi
ip=$(python3 -c 'import json; print(json.load(open("node.json"))["private_ip"])')
curl --fail --silent --show-error "http://$ip:8080/api/v1/health"
