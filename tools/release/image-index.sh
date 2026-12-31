#!/usr/bin/env bash
# Print an index digest only. An absent tag is distinct from login/network errors.
set -euo pipefail
mode=$1
image=$2
ref=$3
lookup() {
  local manifest msg digest
  if ! msg=$(docker buildx imagetools inspect "$1" 2>&1); then
    case "$msg" in *"manifest unknown"*|*"$1: not found"*) return 0 ;; esac
    printf '%s\n' "$msg" >&2
    return 1
  fi
  digest=$(awk '$1=="Digest:" {print $2;exit}' <<<"$msg")
  [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "Missing image index digest" >&2; return 1; }
  printf '%s\n' "$digest"
}
# Run the same fresh-container check for PR images and registry children.
# The one-use password is scoped to this invocation and is never printed,
# persisted in the image, or taken from repository credentials.
smoke() {
  local pinned=$1 arch=$2 sha=$3 version=$4 built platform ADMIN_DEFAULT_PASSWORD
  built=$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$pinned")
  [[ "$built" == "$sha" ]] || { echo "Refusing image built from another commit" >&2; return 1; }
  platform=$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$pinned")
  [[ "$platform" == "linux/$arch" ]] || { echo "Unexpected image platform: $platform" >&2; return 1; }
  ADMIN_DEFAULT_PASSWORD=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')
  export ADMIN_DEFAULT_PASSWORD
  docker run --rm --network none --pull never --platform "linux/$arch" --env ADMIN_DEFAULT_PASSWORD --entrypoint python "$pinned" -c \
    'import os,sys;from angemedia_gateway.version import __version__;from angemedia_gateway.server import app;from angemedia_gateway.repositories.admin_auth import verify_admin_login;assert __version__==sys.argv[1] and app is not None;assert verify_admin_login(os.getenv("ADMIN_USERNAME","admin"),os.environ["ADMIN_DEFAULT_PASSWORD"])' "${version%%-*}"
  unset ADMIN_DEFAULT_PASSWORD
}
case "$mode" in
  smoke) smoke "$image" "$ref" "$4" "$5" ;;
  lookup) lookup "$image:$ref" ;;
  verify)
    sha=$4 version=$5
    [[ "$ref" =~ ^sha256:[0-9a-f]{64}$ ]] || exit 1
    manifest=$(docker buildx imagetools inspect --raw "$image@$ref")
    # OCI attestations may add unknown/unknown entries. Verify actual child manifests.
    for arch in amd64 arm64; do
      child=$(python3 -c '
import json, sys
matches = [m["digest"] for m in json.load(sys.stdin)["manifests"]
           if m.get("platform", {}).get("os") == "linux"
           and m.get("platform", {}).get("architecture") == sys.argv[1]]
if len(matches) != 1:
    sys.exit(f"Expected one linux/{sys.argv[1]} image, found {len(matches)}")
print(matches[0])' "$arch" <<<"$manifest")
      [[ "$child" =~ ^sha256:[0-9a-f]{64}$ ]] || exit 1
      pinned="$image@$child"
      docker pull --platform "linux/$arch" "$pinned"
      smoke "$pinned" "$arch" "$sha" "$version"
    done ;;
  *) exit 2 ;;
esac
