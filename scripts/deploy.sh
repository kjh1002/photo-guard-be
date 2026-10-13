#!/bin/sh
# 서버에서 실행되는 배포 스크립트 (GitHub Actions가 rsync 후 호출).
#   deploy.sh <site-address>      예) deploy.sh 203-0-113-38.sslip.io
# - 최초 실행 시 .env를 무작위 비밀로 생성하고 사이트 주소를 넣는다. 이후에는 .env를 건드리지 않는다.
# - .env는 compose가 직접 읽는다. 이 셸에서 source 하지 않는다 (따옴표가 벗겨져 JSON 값이 깨진다).
set -eu
SITE="${1:?site address required}"
cd "$(dirname "$0")/.."

if [ ! -f .env ]; then
    ./scripts/gen-env.sh
    # 로컬 개발용 origin 목록을 운영 주소로 교체하고 Caddy 사이트 주소를 추가
    grep -v '^ALLOWED_ORIGINS=' .env > .env.tmp && mv .env.tmp .env
    printf 'ALLOWED_ORIGINS=["https://%s"]\nSITE_ADDRESS=%s\nFE_DIST=/opt/photoguard/fe/dist\n' "$SITE" "$SITE" >> .env
    chmod 600 .env
fi
grep -q '^SITE_ADDRESS=' .env || { echo "SITE_ADDRESS missing in .env" >&2; exit 1; }

envval() { grep "^$1=" .env | head -1 | cut -d= -f2-; }

docker compose --profile prod up -d --build --remove-orphans
# 바인드 마운트된 설정 파일 변경은 up으로 재시작되지 않는다 → 명시적으로 reload
docker compose exec -T nginx nginx -c /etc/photoguard/nginx.conf -s reload
docker compose exec -T caddy caddy reload --config /etc/caddy/Caddyfile
# 스키마·권한·RLS 적용 (멱등). 관리자 URL은 compose 내부망의 postgres를 가리킨다.
ADMIN_URL="postgresql+psycopg://$(envval POSTGRES_USER):$(envval POSTGRES_PASSWORD)@postgres/$(envval POSTGRES_DB)"
docker compose run --rm --no-deps -e PG_ADMIN_URL="$ADMIN_URL" identity python -m app.cli migrate
docker image prune -f >/dev/null
docker compose ps --format '{{.Service}} {{.State}}'
