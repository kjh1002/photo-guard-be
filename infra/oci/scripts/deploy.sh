#!/usr/bin/env bash
# 같은 image tar를 db1(마이그레이션)과 api 노드에 배포. FE_DIST=<photo-guard-fe의 dist 경로>를 주면 화면 정적 파일도 함께 올린다.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
archive=${1:?usage: deploy.sh image.tar photoguard:COMMIT}
image=${2:?image tag required}
[[ -f "$archive" && "$image" =~ ^photoguard:[a-zA-Z0-9_.-]+$ ]] || exit 2
[[ -z "${FE_DIST:-}" || -f "$FE_DIST/index.html" ]] || { echo "FE_DIST must contain index.html" >&2; exit 2; }
: "${SSH_KEY:?export SSH_KEY=/absolute/path/to/private-key}"
config=$(terraform -chdir="$root" output -json deployment)
region=$(jq -r .region <<<"$config")
profile=$(jq -r .profile <<<"$config")
lb=$(jq -r .lb_id <<<"$config")
backend_set=$(jq -r .backend_set <<<"$config")
oci_cmd=(oci --region "$region" --profile "$profile")
# CI concurrency 또는 운영자 1인이 실행. 서로 다른 호스트에서 동시 실행 금지.
"$root/scripts/connect.sh" db1 sudo /opt/photoguard/release.sh "$image" < "$archive"
for node in $(jq -r '.nodes | to_entries[] | select(.value.role == "api") | .key' <<<"$config" | sort); do
  ip=$(jq -r --arg n "$node" '.nodes[$n].ip' <<<"$config")
  backend="$ip:8080"
  "${oci_cmd[@]}" lb backend update --load-balancer-id "$lb" --backend-set-name "$backend_set" \
    --backend-name "$backend" --weight 1 --backup false --offline false --drain true --wait-for-state SUCCEEDED --max-wait-seconds 300 >/dev/null
  echo "$node drained; waiting 180s for in-flight requests"
  sleep 180
  # 실패하면 drain 유지, 다음 노드는 건드리지 않는다. 상태를 숨기는 자동 재등록 없음.
  "$root/scripts/connect.sh" "$node" sudo /opt/photoguard/release.sh "$image" < "$archive"
  if [[ -n "${FE_DIST:-}" ]]; then
    # 컨테이너가 ./fe 를 바인드 마운트하므로 디렉터리를 바꿔치지 않고 제자리에 푼다. 해시 이름이라 묵은 파일이 남아도 무해
    tar -czf - -C "$FE_DIST" . | "$root/scripts/connect.sh" "$node" sudo sh -c 'umask 022; mkdir -p /opt/photoguard/fe && tar -xzf - -C /opt/photoguard/fe'
  fi
  "${oci_cmd[@]}" lb backend update --load-balancer-id "$lb" --backend-set-name "$backend_set" \
    --backend-name "$backend" --weight 1 --backup false --offline false --drain false --wait-for-state SUCCEEDED --max-wait-seconds 300 >/dev/null
  healthy=false
  for attempt in $(seq 1 30); do
    status=$("${oci_cmd[@]}" lb backend-health get --load-balancer-id "$lb" \
      --backend-set-name "$backend_set" --backend-name "$backend" --query data.status --raw-output)
    if [[ "$status" == OK ]]; then healthy=true; break; fi
    sleep 5
  done
  if [[ "$healthy" != true ]]; then
    "${oci_cmd[@]}" lb backend update --load-balancer-id "$lb" --backend-set-name "$backend_set" \
      --backend-name "$backend" --weight 1 --backup false --offline false --drain true --wait-for-state SUCCEEDED --max-wait-seconds 300 >/dev/null
    echo "$node LB health failed; left drained" >&2
    exit 1
  fi
  echo "$node healthy"
done
echo 'Deployment complete. Validate the API through existing Cloudflare DNS.'
