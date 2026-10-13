#!/bin/sh
# 서버에서 실행되는 배포 스크립트 (GitHub Actions가 rsync 후 호출).
#   deploy.sh <site-address>      예) deploy.sh 203-0-113-38.sslip.io
# - 최초 실행 시 .env를 무작위 비밀로 생성하고 사이트 주소를 넣는다. 이후에는 값이 없는 키만 보강한다.
# - .env는 compose가 직접 읽는다. 이 셸에서 source 하지 않는다 (따옴표가 벗겨져 JSON 값이 깨진다).
# - 비밀 보호(R7 F9): 처음부터 umask 077, .env 수정은 같은 디렉터리의 mktemp + mv(원자 교체), 빈 값(KEY=)은 없음으로 본다.
#   DB에 제휴사가 이미 있으면 SECRETS_KEY·pepper를 자동 생성하지 않는다 (기존 암호문·해시를 복호화·검증할 수 없게 되므로 중단).
#   .env 자체가 없는데 DB 볼륨이 있으면 어떤 비밀도 만들지 않고 중단한다 (백업에서 .env 복구).
# - 순서: postgres·redis 기동 → 역할 보장 → migrate(스키마·권한 수렴) → api·nginx·caddy 기동. 준비 안 된 API가 노출되는 구간 없음.
# - v0 참조 앱 스키마 제거는 migrate에 없다. 일회성 `python -m app.cli drop-legacy-schemas --yes`이며 운영 서버는 이미 적용됨.
set -eu
umask 077
SITE="${1:?site address required}"
cd "$(dirname "$0")/.."

envval() { grep "^$1=" .env | head -1 | cut -d= -f2-; }
has() { [ -n "$(envval "$1")" ]; }                      # 빈 값(KEY=)은 없는 것으로 취급
rnd() { python3 -c 'import secrets; print(secrets.token_urlsafe(32))'; }
aeskey() { python3 -c 'import base64,secrets; print(base64.b64encode(secrets.token_bytes(32)).decode())'; }
# .env의 KEY 행을 교체(없으면 추가). 임시파일은 같은 디렉터리에 mktemp로 만들고 mv로 원자 교체한다.
setenv() {
    tmp="$(mktemp ./.env.XXXXXX)"
    { grep -v "^$1=" .env; printf '%s=%s\n' "$1" "$2"; } > "$tmp" && mv -f "$tmp" .env
}

if [ ! -f .env ]; then
    # .env가 없는데 DB 볼륨이 남아 있으면(R8 F9): 그 DB의 POSTGRES_PASSWORD·pepper·SECRETS_KEY를 알 수 없고, 새로 만들면
    # 기존 암호문·해시와 어긋난다. 비밀을 하나도 생성하지 않고 중단한다 (볼륨 이름은 compose 기본 규칙 <project>_pgdata).
    project="${COMPOSE_PROJECT_NAME:-$(basename "$PWD" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9_-')}"
    if docker volume inspect "${project}_pgdata" >/dev/null 2>&1; then
        echo ".env is missing but the database volume ${project}_pgdata exists." >&2
        echo "Refusing to generate new secrets: restore .env from backup (or remove the volume to start empty) and re-run." >&2
        exit 1
    fi
    ./scripts/gen-env.sh
    setenv ALLOWED_ORIGINS "[\"https://$SITE\"]"        # 로컬 개발용 origin 목록을 운영 주소로 교체
    setenv SITE_ADDRESS "$SITE"
    setenv FE_DIST /opt/photoguard/fe/dist
fi
chmod 600 .env
has SITE_ADDRESS || { echo "SITE_ADDRESS missing in .env" >&2; exit 1; }
# 제휴사 데모(가상 알림장) 호스트: Caddy 두 번째 사이트. 정적 파일은 데모 레포 CI가 /opt/photoguard/demo/web/dist 에 놓는다.
has DEMO_SITE_ADDRESS || setenv DEMO_SITE_ADDRESS "demo-$SITE"
has DEMO_WEB_DIST || setenv DEMO_WEB_DIST /opt/photoguard/demo/web/dist
for key in POSTGRES_USER POSTGRES_PASSWORD POSTGRES_DB REDIS_PASSWORD; do
    has "$key" || { echo "$key missing in .env" >&2; exit 1; }
done

# 1. DB·Redis 먼저. 역할·마이그레이션이 끝나기 전에는 API를 올리지 않는다.
docker compose --profile prod up -d postgres redis
pgq() {  # 관리자로 SQL 한 문장 실행 (결과만 출력)
    docker compose exec -T postgres psql -qtA -v ON_ERROR_STOP=1 -U "$(envval POSTGRES_USER)" -d "$(envval POSTGRES_DB)" -c "$1"
}
i=0
until docker compose exec -T postgres pg_isready -q -U "$(envval POSTGRES_USER)" -d "$(envval POSTGRES_DB)"; do
    i=$((i + 1)); [ "$i" -lt 30 ] || { echo "postgres not ready" >&2; exit 1; }; sleep 1
done

# 2. 전환(2026-10-13) 이후 추가된 비밀값 보강. 기존 값은 절대 바꾸지 않는다.
#    DB에 제휴사가 있으면 이미 그 값으로 만든 암호문·해시가 있으므로 새로 생성하지 않고 중단한다 (복구는 운영자가 백업에서).
partners=0
if [ "$(pgq "SELECT to_regclass('public.partners') IS NOT NULL")" = t ]; then
    partners="$(pgq 'SELECT count(*) FROM partners')"
fi
for key in SVC_API_DB_PASSWORD SVC_CLI_DB_PASSWORD PARTNER_PEPPER SESSION_PEPPER SECRETS_KEY; do
    has "$key" && continue
    if [ "$partners" -gt 0 ] && [ "$key" != SVC_API_DB_PASSWORD ] && [ "$key" != SVC_CLI_DB_PASSWORD ]; then
        echo "$key is missing/empty in .env but the database already has $partners partner(s)." >&2
        echo "Refusing to generate a new value: existing secrets could not be decrypted/verified. Restore it from backup." >&2
        exit 1
    fi
    if [ "$key" = SECRETS_KEY ]; then setenv "$key" "$(aeskey)"; else setenv "$key" "$(rnd)"; fi
done

# 3. 런타임 DB 역할은 최초 initdb 때만 만들어지므로, 기존 클러스터에도 있는지 확인하고 비밀번호를 .env와 맞춘다
for role in svc_api svc_cli; do
    pw="$(envval "$(printf '%s' "$role" | tr '[:lower:]' '[:upper:]')_DB_PASSWORD")"
    docker compose exec -T postgres psql -q -v ON_ERROR_STOP=1 -U "$(envval POSTGRES_USER)" -d "$(envval POSTGRES_DB)" \
        -v role="$role" -v pw="$pw" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT', :'role')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'role') \gexec
ALTER ROLE :"role" WITH LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD :'pw';
SQL
done

# 4. 스키마·권한 적용 (멱등, 파괴 작업 없음). 관리자 URL은 compose 내부망의 postgres를 가리킨다.
docker compose --profile prod build api
ADMIN_URL="postgresql+psycopg://$(envval POSTGRES_USER):$(envval POSTGRES_PASSWORD)@postgres/$(envval POSTGRES_DB)"
docker compose run --rm --no-deps -e PG_ADMIN_URL="$ADMIN_URL" api python -m app.cli migrate

# 5. 준비가 끝난 뒤에 API·프록시 전환
docker compose --profile prod up -d --remove-orphans
# 바인드 마운트된 설정 파일 변경은 up으로 재시작되지 않는다 → 명시적으로 reload
docker compose exec -T nginx nginx -c /etc/photoguard/nginx.conf -s reload
docker compose exec -T caddy caddy reload --config /etc/caddy/Caddyfile
docker image prune -f >/dev/null
docker compose ps --format '{{.Service}} {{.State}}'
