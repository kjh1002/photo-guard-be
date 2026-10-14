#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")/../../.." && pwd)
cd "$root"
tag=${1:?usage: build-image.sh COMMIT_TAG}
[[ "$tag" =~ ^[a-zA-Z0-9_.-]+$ ]] || exit 2
mkdir -p infra/oci/artifacts
docker buildx build --platform linux/arm64 --load -t "photoguard:$tag" .
docker save -o "infra/oci/artifacts/photoguard-$tag.tar" "photoguard:$tag"
echo "infra/oci/artifacts/photoguard-$tag.tar"
