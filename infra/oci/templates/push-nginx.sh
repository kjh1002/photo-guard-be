#!/bin/sh
# nginx 설정 반영: stdin의 tar.gz(nginx.conf + realip.conf)를 임시 디렉터리에 풀어 고정 이미지로 `nginx -t` 검사한 뒤
# /opt/photoguard/nginx 안에서 파일 단위로 교체(바인드 마운트된 디렉터리라 같은 디렉터리 안 rename 만 컨테이너에 보인다)하고 reload 한다.
# 보안점검 2026-10-21 #3: 배포 계정(deploy)은 sudoers로 이 스크립트·push-fe.sh·release.sh 만 실행할 수 있다.
set -eu
umask 022
cd /opt/photoguard
image=$(grep -o 'nginx:[^ ]*@sha256:[0-9a-f]*' compose.yaml | head -1)
[ -n "$image" ] || { echo 'nginx image not found in compose.yaml' >&2; exit 1; }
tmp=$(mktemp -d /opt/photoguard/.nginx-XXXXXX)
trap 'rm -rf "$tmp"' EXIT
tar -xzf - -C "$tmp"
[ -f "$tmp/nginx.conf" ] && [ -f "$tmp/realip.conf" ] || { echo 'nginx.conf and realip.conf required' >&2; exit 2; }
chmod 755 "$tmp"; chmod 644 "$tmp"/*
mkdir -p fe nginx
docker run --rm --user 101:101 --read-only --tmpfs /tmp -v "$tmp:/etc/photoguard:ro" -v /opt/photoguard/fe:/srv/fe:ro \
  "$image" nginx -c /etc/photoguard/nginx.conf -t
for f in nginx.conf realip.conf; do cp "$tmp/$f" "nginx/.$f.new" && mv -f "nginx/.$f.new" "nginx/$f"; done
if [ -f release.env ] && docker compose --env-file .env --env-file release.env ps --status running nginx 2>/dev/null | grep -q nginx; then
  docker compose --env-file .env --env-file release.env exec -T nginx nginx -c /etc/photoguard/nginx.conf -t
  docker compose --env-file .env --env-file release.env exec -T nginx nginx -c /etc/photoguard/nginx.conf -s reload
fi
