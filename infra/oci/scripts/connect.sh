#!/usr/bin/env bash
# 지정 노드에 임시 Bastion 세션으로 SSH. 종료 시 세션 삭제. 인자는 shell escape하여 전달.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
node=${1:?usage: connect.sh backend1|backend2|db1|db2 [remote command ...]}
shift
[[ "$node" =~ ^(backend[12]|db[12])$ ]] || exit 2
: "${SSH_KEY:?export SSH_KEY=/absolute/path/to/private-key}"
[[ "$SSH_KEY" = /* && -f "$SSH_KEY" && -f "$SSH_KEY.pub" ]] || { echo 'SSH_KEY and SSH_KEY.pub required' >&2; exit 2; }
for cmd in oci jq ssh terraform; do command -v "$cmd" >/dev/null; done
umask 077
mkdir -p "$root/.sessions"
config=$(terraform -chdir="$root" output -json deployment)
region=$(jq -r .region <<<"$config")
profile=$(jq -r .profile <<<"$config")
bastion=$(jq -r .bastion_id <<<"$config")
ip=$(jq -r --arg n "$node" '.nodes[$n].ip' <<<"$config")
instance=$(jq -r --arg n "$node" '.nodes[$n].id' <<<"$config")
oci_cmd=(oci --region "$region" --profile "$profile")
session=$("${oci_cmd[@]}" bastion session create-port-forwarding --bastion-id "$bastion" \
  --target-private-ip "$ip" --target-port 22 --ssh-public-key-file "$SSH_KEY.pub" \
  --session-ttl 10800 --query data.id --raw-output)
cleanup() { "${oci_cmd[@]}" bastion session delete --session-id "$session" --force >/dev/null 2>&1 || true; }
trap cleanup EXIT
active=false
for attempt in $(seq 1 60); do
  state=$("${oci_cmd[@]}" bastion session get --session-id "$session" --query 'data."lifecycle-state"' --raw-output)
  if [[ "$state" == ACTIVE ]]; then active=true; break; fi
  [[ "$state" != FAILED && "$state" != DELETED ]] || break
  sleep 5
done
[[ "$active" == true ]] || { echo 'Bastion session not active' >&2; exit 1; }
# TOFU: 최초 호스트 키 저장, 이후 변경 시 접속 거부. 새 노드는 OCID별 alias 사용.
known="$root/.sessions/known_hosts"
printf -v proxy 'ssh -i %q -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=%q -W %%h:%%p %q' \
  "$SSH_KEY" "$known" "$session@host.bastion.$region.oci.oraclecloud.com"
opts=(-i "$SSH_KEY" -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new -o "UserKnownHostsFile=$known" \
  -o "HostKeyAlias=$instance" -o "ProxyCommand=$proxy" -o ServerAliveInterval=30 -o ServerAliveCountMax=3)
# 세션이 ACTIVE여도 Bastion 호스트에 키가 실리기까지 수십 초 걸려 "Permission denied (publickey)"가 난다 → 붙을 때까지 재시도
# 한 번 붙었다가 바로 다음 접속이 거부되는 경우가 있어, 5초 간격으로 두 번 연속 성공해야 본 명령을 보낸다
ok=0
for attempt in $(seq 1 10); do
  if ssh "${opts[@]}" -n -o BatchMode=yes -o ConnectTimeout=20 "ubuntu@$ip" true 2>/dev/null; then
    ok=$((ok + 1)); [[ "$ok" -ge 2 ]] && break; sleep 5; continue
  fi
  ok=0; sleep 15
done
[[ "$ok" -ge 2 ]] || { echo 'Bastion session not reachable' >&2; exit 1; }
if [[ $# == 0 ]]; then
  ssh "${opts[@]}" -t "ubuntu@$ip"
else
  printf -v remote '%q ' "$@"
  ssh "${opts[@]}" "ubuntu@$ip" "$remote"
fi
