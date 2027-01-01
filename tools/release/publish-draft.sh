#!/usr/bin/env bash
# Publish only verified release files. Never replace a public asset or overwrite
# a conflicting draft. Safe to resume after creating a draft or uploading a file.
set -euo pipefail
: "${TAG:?}" "${SOURCE_COMMIT:?}" "${IMAGE:?}" "${DIGEST:?}" "${GH_REPO:?}" "${GH_TOKEN:?}"
source_dir=$1 dist=$2 notes=$3
control=$(cd "$(dirname "$0")" && pwd)
tag_source() {
  local raw actual
  raw=$(git ls-remote --exit-code origin "refs/tags/$TAG" "refs/tags/$TAG^{}")
  actual=$(awk -v ref="refs/tags/$TAG" '$2==ref {base=$1} $2==ref"^{}" {peeled=$1} END {print (peeled?peeled:base)}' <<<"$raw")
  [[ "$actual" == "$SOURCE_COMMIT" ]] || { echo 'Release tag no longer points at the verified source' >&2; return 1; }
}
guard() {
  tag_source
  [[ "$(bash "$control/image-index.sh" lookup "$IMAGE" "$TAG")" == "$DIGEST" ]] || { echo 'Version image changed' >&2; return 1; }
}
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
# A successful authenticated traversal of every release page is required
# before concluding there is no matching draft or public release.
discover_id() {
  gh api --method GET --paginate "repos/$GH_REPO/releases?per_page=100" >"$scratch/pages" || return
  jq -ser --arg tag "$TAG" '
    if length==0 or any(.[]; type!="array") then error("Malformed release list") else add end
    | if all(.[]; type=="object" and (.tag_name|type=="string" and length>0)
         and (.id|type=="number" and .>0 and floor==.)) then . else error("Malformed release entry") end
    | map(select(.tag_name==$tag))
    | if length==0 then "" elif length==1 then (.[0].id|tostring) else error("Multiple releases for this tag") end
  ' "$scratch/pages"
}
view() {
  local current
  current=$(discover_id) || return
  [[ "$current" == "$id" ]] || { echo 'Release identity changed' >&2; return 1; }
  gh api --method GET "repos/$GH_REPO/releases/$id" >"$scratch/receipt" || return
  jq -e --arg tag "$TAG" --arg id "$id" '
    (.id|type=="number" and tostring==$id) and .tag_name==$tag
    and (.draft|type=="boolean") and (.prerelease|type=="boolean")
    and (.assets|type=="array")
  ' "$scratch/receipt" >/dev/null || { echo 'Unexpected release metadata' >&2; return 1; }
}
verify_local() { python3 "$control/release_payload.py" verify "$source_dir" "$SOURCE_COMMIT" "$TAG" "$IMAGE" "$DIGEST" "$1" "$2"; }
verify_local "$dist" "$notes"
guard
id=$(discover_id)
if [[ -z "$id" ]]; then
  flags=()
  if [[ "$TAG" == *-* ]]; then flags+=(--prerelease); fi
  guard
  id=$(discover_id)
  if [[ -z "$id" ]]; then
    gh release create "$TAG" --verify-tag --draft --title "$TAG" --notes-file "$notes" "${flags[@]}"
    id=$(discover_id)
  fi
fi
[[ "$id" =~ ^[1-9][0-9]*$ ]] || { echo 'Unexpected release ID' >&2; exit 1; }
view
if jq -e '.draft==false' "$scratch/receipt" >/dev/null; then
  python3 "$control/reconcile.py" verify-public --tag "$TAG" --digest "$DIGEST" --source-commit "$SOURCE_COMMIT"
  exit
fi
draft_guard() {
  view
  jq -e --arg tag "$TAG" --rawfile notes "$notes" '
    .draft==true and .prerelease==($tag|contains("-"))
    and ((.body|gsub("\\r\\n";"\n")|sub("\\n+$";""))==($notes|sub("\\n+$";"")))
  ' "$scratch/receipt" >/dev/null || { echo 'Draft identity, notes or status changed' >&2; exit 1; }
}
draft_guard
mkdir "$scratch/partial" "$scratch/download"
if jq -e '.assets|length>0' "$scratch/receipt" >/dev/null; then
  gh release download "$TAG" --dir "$scratch/partial"
fi
shopt -s nullglob dotglob
for file in "$scratch/partial"/*; do
  cmp -- "$file" "$dist/${file##*/}" || { echo 'Draft contains conflicting assets' >&2; exit 1; }
done
for file in "$dist"/*; do
  [[ ! -e "$scratch/partial/${file##*/}" ]] || continue
  guard; draft_guard
  gh release upload "$TAG" "$file"
done
draft_guard
gh release download "$TAG" --dir "$scratch/download"
# Check both the bytes uploaded and the release metadata read from GitHub.
diff -qr -- "$dist" "$scratch/download"
python3 - "$scratch/receipt" "$scratch/remote-notes" <<'PY'
import json, pathlib, sys
body = json.loads(pathlib.Path(sys.argv[1]).read_text())["body"]
pathlib.Path(sys.argv[2]).write_bytes((body.replace("\r\n", "\n").rstrip("\n") + "\n").encode())
PY
verify_local "$scratch/download" "$scratch/remote-notes"
guard; draft_guard
# Do not force an older recovered tag to supersede a newer stable version.
latest=legacy
if [[ "$TAG" == *-* ]]; then latest=false; fi
gh api --method PATCH "repos/$GH_REPO/releases/$id" -F draft=false -f make_latest="$latest" --jq '.draft == false' | grep -Fx true
guard
python3 "$control/reconcile.py" verify-public --tag "$TAG" --digest "$DIGEST" --source-commit "$SOURCE_COMMIT"
