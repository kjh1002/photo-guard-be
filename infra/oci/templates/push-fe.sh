#!/bin/sh
# 화면 정적 파일 반영: stdin의 tar.gz 를 /opt/photoguard/fe 에 제자리로 푼다 (nginx 컨테이너가 바인드 마운트).
# 보안점검 2026-10-21 #3: 배포 계정(deploy)은 sudoers로 이 스크립트와 release.sh 만 실행할 수 있다 — 임의 sh -c 금지.
set -eu
umask 022
mkdir -p /opt/photoguard/fe
tar -xzf - -C /opt/photoguard/fe
