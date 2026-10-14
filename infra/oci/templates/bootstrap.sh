#!/bin/bash
set -euo pipefail
umask 077
cd /opt/photoguard
# 재부팅 시 정상 DB를 건드리지 않는다. 비밀값 갱신은 명시적으로 수행한다.
[[ ! -f .bootstrap-ready ]] || exit 0
if [[ ! -x sdk/bin/python ]]; then python3 -m venv sdk; fi
sdk/bin/pip install --disable-pip-version-check 'oci==2.187.1' >/dev/null
# IAM 전파 전에는 실패해 systemd가 재시도한다. 응답/환경은 로그에 기록하지 않는다.
sdk/bin/python fetch-secret.py 2>/dev/null || { echo "Vault not ready: check IAM propagation and network" >&2; exit 1; }
role=$(python3 -c 'import json; print(json.load(open("node.json"))["role"])')
# Ubuntu OCI 기본 REJECT 규칙보다 앞에 필요한 규칙만 삽입한다. 기존 방화벽은 유지.
iptables -C INPUT -s 10.42.0.0/16 -p tcp --dport 22 -j ACCEPT 2>/dev/null || \
  iptables -I INPUT 1 -s 10.42.0.0/16 -p tcp --dport 22 -j ACCEPT
# Docker 공개 포트도 NSG 외에 호스트 FORWARD 경로에서 제한한다.
iptables -N PHOTOGUARD 2>/dev/null || true
iptables -F PHOTOGUARD
iptables -A PHOTOGUARD -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
iptables -A PHOTOGUARD -s 10.42.0.0/16 -j RETURN
interface=$(ip -o route show default | awk '{print $5; exit}')
[[ -n "$interface" ]]
iptables -A PHOTOGUARD -i "$interface" -j DROP
iptables -A PHOTOGUARD -j RETURN
iptables -C DOCKER-USER -j PHOTOGUARD 2>/dev/null || iptables -I DOCKER-USER 1 -j PHOTOGUARD
netfilter-persistent save >/dev/null
if [[ "$role" != api ]]; then
  docker compose up -d --wait --wait-timeout 300
fi
if [[ "$role" == primary ]]; then systemctl enable --now photoguard-purge.timer; fi
touch .bootstrap-ready
