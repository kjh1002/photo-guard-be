#!/usr/bin/env bash
# 같은 image tar를 db1(마이그레이션)과 api 노드에 롤링 배포. FE_DIST=<photo-guard-fe의 dist>를 주면 화면 정적 파일도 올린다.
#   노트북:  SSH_KEY=~/.ssh/photoguard ./deploy.sh image.tar photoguard:TAG      (Bastion 경유, terraform output 사용)
#   러너(db2): DEPLOY_FROM_RUNNER=1 ./deploy.sh image.tar photoguard:TAG            (노드 직접 ssh, Instance Principal, deployment.json)
#   FE_ONLY=1 FE_DIST=dist ./deploy.sh                                            (화면 파일만)
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
# drain 뒤 진행 중 요청이 끝나길 기다리는 시간. 가장 긴 요청은 완료 업로드(사진 ≤10 MiB + 콜백 기한 20초)라 45초면 충분하다.
# 배포 2대 × 이 시간이 전체 소요의 대부분이므로 필요할 때만 늘린다 (DRAIN_SECONDS=180 등).
drain_seconds=${DRAIN_SECONDS:-45}
if [[ "${FE_ONLY:-}" != 1 ]]; then
  archive=${1:?usage: deploy.sh image.tar photoguard:COMMIT}
  image=${2:?image tag required}
  [[ -f "$archive" && "$image" =~ ^photoguard:[a-zA-Z0-9_.-]+$ ]] || exit 2
fi
[[ -z "${FE_DIST:-}" || -f "$FE_DIST/index.html" ]] || { echo "FE_DIST must contain index.html" >&2; exit 2; }
if [[ "${DEPLOY_FROM_RUNNER:-}" == 1 ]]; then
  config=$(cat "$root/deployment.json")
  oci_cmd=(oci --auth instance_principal --region "$(jq -r .region <<<"$config")")
  connect() { local ip; ip=$(jq -r --arg n "$1" '.nodes[$n].ip' <<<"$config"); shift
    ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ServerAliveInterval=30 "ubuntu@$ip" "$(printf '%q ' "$@")"; }
else
  : "${SSH_KEY:?export SSH_KEY=/absolute/path/to/private-key}"
  config=$(terraform -chdir="$root" output -json deployment)
  oci_cmd=(oci --region "$(jq -r .region <<<"$config")" --profile "$(jq -r .profile <<<"$config")")
  connect() { "$root/scripts/connect.sh" "$@"; }
fi
lb=$(jq -r .lb_id <<<"$config")
backend_set=$(jq -r .backend_set <<<"$config")
lb_backend() { # <ip> <drain true|false>
  "${oci_cmd[@]}" lb backend update --load-balancer-id "$lb" --backend-set-name "$backend_set" \
    --backend-name "$1:8080" --weight 1 --backup false --offline false --drain "$2" --wait-for-state SUCCEEDED --max-wait-seconds 300 >/dev/null
}
push_fe() { # 컨테이너가 ./fe 를 바인드 마운트하므로 디렉터리를 바꿔치지 않고 제자리에 푼다. 해시 이름이라 묵은 파일이 남아도 무해
  tar -czf - -C "$FE_DIST" . | connect "$1" sudo sh -c 'umask 022; mkdir -p /opt/photoguard/fe && tar -xzf - -C /opt/photoguard/fe'
}
# CI concurrency 또는 운영자 1인이 실행. 서로 다른 호스트에서 동시 실행 금지.
[[ "${FE_ONLY:-}" == 1 ]] || connect db1 sudo /opt/photoguard/release.sh "$image" < "$archive"
for node in $(jq -r '.nodes | to_entries[] | select(.value.role == "api") | .key' <<<"$config" | sort); do
  ip=$(jq -r --arg n "$node" '.nodes[$n].ip' <<<"$config")
  if [[ "${FE_ONLY:-}" == 1 ]]; then push_fe "$node"; echo "$node fe updated"; continue; fi
  lb_backend "$ip" true
  echo "$node drained; waiting ${drain_seconds}s for in-flight requests"
  sleep "$drain_seconds"
  # 실패하면 drain 유지, 다음 노드는 건드리지 않는다. 상태를 숨기는 자동 재등록 없음.
  connect "$node" sudo /opt/photoguard/release.sh "$image" < "$archive"
  [[ -z "${FE_DIST:-}" ]] || push_fe "$node"
  lb_backend "$ip" false
  healthy=false
  for attempt in $(seq 1 30); do
    status=$("${oci_cmd[@]}" lb backend-health get --load-balancer-id "$lb" \
      --backend-set-name "$backend_set" --backend-name "$ip:8080" --query data.status --raw-output)
    if [[ "$status" == OK ]]; then healthy=true; break; fi
    sleep 5
  done
  if [[ "$healthy" != true ]]; then
    lb_backend "$ip" true
    echo "$node LB health failed; left drained" >&2
    exit 1
  fi
  echo "$node healthy"
done
echo 'Deployment complete.'
