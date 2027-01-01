#!/usr/bin/env bash
# The expected SHA is an assertion, never a ref to check out. Consumers resolve
# the source again in their own fresh, full checkout before reading any files.
set -euo pipefail
mode=$1 tag=$2 expected=$3 materialize=$4
die() { echo "Invalid release source: $1" >&2; exit 1; }
[[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z]+([.-][0-9A-Za-z]+)*)?$ ]] || die tag
[[ "$expected" =~ ^[0-9a-f]{40}$ ]] || die SHA
head=$(git rev-parse --verify 'HEAD^{commit}')
[[ "$GITHUB_SHA" =~ ^[0-9a-f]{40}$ && "$head" == "$(git rev-parse --verify "${GITHUB_SHA}^{commit}")" ]] || die checkout
case "$GITHUB_EVENT_NAME:$mode" in
  pull_request:preview) source=$head ;;
  push:release|workflow_dispatch:recover)
    if [[ "$mode" == release ]]; then
      [[ "$GITHUB_REF" == "refs/tags/$tag" ]] || die 'tag event'
    else
      [[ "$GITHUB_REF" == "refs/heads/$DEFAULT_BRANCH" ]] || die 'recovery branch'
    fi
    source=$(git rev-parse --verify "refs/tags/${tag}^{commit}")
    git merge-base --is-ancestor "$source" "refs/remotes/origin/$DEFAULT_BRANCH" || die ancestry
    git merge-base --is-ancestor "$source" "$head" || die 'event ancestry'
    if [[ "$mode" == release && "$source" != "$head" ]]; then die 'tag moved'; fi ;;
  *) die event ;;
esac
[[ "$source" == "$expected" ]] || die 'commit mismatch'
case "$materialize" in
  resolve) printf '%s\n' "$source" ;;
  tests) git worktree add --detach -- source "$source" ;;
  # Packing and publishing read the committed Git objects directly. No file
  # from the historical tree needs to exist on disk or run in these jobs.
  objects) git worktree add --detach --no-checkout -- source "$source" ;;
  *) die 'unknown consumer' ;;
esac
