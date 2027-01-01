#!/usr/bin/env bash
# Registry inspection never executes foreign code. Runtime tests run natively.
set -euo pipefail
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
mode=$1

lookup() {
  local msg digest
  if ! msg=$(docker buildx imagetools inspect "$1" 2>&1); then
    case "$msg" in *"manifest unknown"*|*"$1: not found"*) return 0 ;; esac
    printf '%s\n' "$msg" >&2
    return 1
  fi
  digest=$(awk '$1=="Digest:" {print $2;exit}' <<<"$msg")
  [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "Missing image index digest" >&2; return 1; }
  printf '%s\n' "$digest"
}

native_arch() {
  case "$(uname -m)" in
    x86_64|amd64) echo amd64 ;;
    aarch64|arm64) echo arm64 ;;
    *) echo "Unsupported host architecture" >&2; return 1 ;;
  esac
}

# The one-use password is scoped to this invocation and not passed on argv.
smoke() (
  local pinned=$1 arch=$2 sha=$3 version=$4 built platform ADMIN_DEFAULT_PASSWORD
  [[ "$(native_arch)" == "$arch" ]] || { echo "Runtime smoke requires native $arch" >&2; exit 1; }
  [[ "$sha" =~ ^[0-9a-f]{40}$ ]] || exit 1
  [[ "$version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z]+([.-][0-9A-Za-z]+)*)?$ ]] || exit 1
  built=$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$pinned")
  [[ "$built" == "$sha" ]] || { echo "Refusing image built from another commit" >&2; exit 1; }
  platform=$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$pinned")
  [[ "$platform" == "linux/$arch" ]] || { echo "Unexpected image platform: $platform" >&2; exit 1; }
  ADMIN_DEFAULT_PASSWORD=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')
  export ADMIN_DEFAULT_PASSWORD
  docker run --rm --network none --pull never --platform "linux/$arch" --env ADMIN_DEFAULT_PASSWORD --entrypoint python "$pinned" -c '
import os, sys
from angemedia_gateway.version import __version__
from angemedia_gateway.server import app
from angemedia_gateway.repositories.admin_auth import verify_admin_login
if __version__ != sys.argv[1] or app is None:
    sys.exit("Runtime version or app does not match release")
if not verify_admin_login(os.getenv("ADMIN_USERNAME", "admin"), os.environ["ADMIN_DEFAULT_PASSWORD"]):
    sys.exit("Runtime administrator login failed")
' "${version%%-*}"
)

verify_child() {
  local image=$1 digest=$2 sha=$3 version=$4 arch=$5 receipt=${6:-} raw child pinned
  [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || exit 1
  [[ "$(native_arch)" == "$arch" ]] || { echo "Runtime smoke requires native $arch" >&2; exit 1; }
  raw=$(docker buildx imagetools inspect --raw "$image@$digest")
  child=$(python3 "$here/image-manifest.py" child "$digest" "$arch" <<<"$raw")
  pinned="$image@$child"
  docker pull --platform "linux/$arch" "$pinned"
  smoke "$pinned" "$arch" "$sha" "$version"
  if [[ -n "$receipt" ]]; then printf '%s\n' "$child" > "$receipt"; fi
}

verify_index() {
  local image=$1 digest=$2 sha=$3 amd=${4:-} arm=${5:-} raw mapped arch child config
  local -a children
  [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ && "$sha" =~ ^[0-9a-f]{40}$ ]] || exit 1
  raw=$(docker buildx imagetools inspect --raw "$image@$digest")
  mapped=$(python3 "$here/image-manifest.py" children "$digest" <<<"$raw")
  if [[ -n "$amd" || -n "$arm" ]]; then
    [[ "$amd" =~ ^sha256:[0-9a-f]{64}$ && "$arm" =~ ^sha256:[0-9a-f]{64}$ ]] || exit 1
    [[ "$mapped" == "$amd"$'\n'"$arm" ]] || { echo "Index differs from natively tested child digests" >&2; exit 1; }
  fi
  mapfile -t children <<<"$mapped"
  for arch in amd64 arm64; do
    if [[ "$arch" == amd64 ]]; then child=${children[0]}; else child=${children[1]}; fi
    config=$(docker buildx imagetools inspect --format '{{json .Image}}' "$image@$child")
    python3 "$here/image-manifest.py" config "$arch" "$sha" <<<"$config"
  done
}

case "$mode" in
  smoke) [[ $# == 5 ]]; smoke "$2" "$3" "$4" "$5" ;;
  lookup) [[ $# == 3 ]]; lookup "$2:$3" ;;
  verify-child) [[ $# == 6 || $# == 7 ]]; verify_child "${@:2}" ;;
  verify-index) [[ $# == 4 || $# == 6 ]]; verify_index "${@:2}" ;;
  *) exit 2 ;;
esac
