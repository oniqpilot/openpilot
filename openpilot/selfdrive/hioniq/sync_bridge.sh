#!/usr/bin/env bash
# Copy hioniq's bridge package into this folder and stamp where it came from.
#   sync_bridge.sh <hioniq repo> [ref, default main]
# hioniq_bridge/ is replaced by the package at that commit (git archive: tracked files only), and BRIDGE_SOURCE gets the
# commit SHA and a sha256 per file. Never edit hioniq_bridge/ here: change hioniq, then re-run this.
# tests/test_vendored.py fails if the copy and BRIDGE_SOURCE disagree.
set -euo pipefail

repo=${1:?usage: sync_bridge.sh <hioniq repo> [ref]}
ref=${2:-main}
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

sha=$(git -C "$repo" rev-parse --verify "$ref^{commit}")
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
# Through a file, not a pipe: tar can stop at the end-of-archive marker before git archive has written its padding, and
# under pipefail git's SIGPIPE (141) would fail the sync at random.
git -C "$repo" archive -o "$tmp/bridge.tar" "$sha" bridge/hioniq_bridge
tar -x -C "$tmp" -f "$tmp/bridge.tar"

if command -v sha256sum >/dev/null; then sum=(sha256sum); else sum=(shasum -a 256); fi

rm -rf "$here/hioniq_bridge"
cp -R "$tmp/bridge/hioniq_bridge" "$here/hioniq_bridge"
{
  echo "hioniq $sha"
  (cd "$here" && find hioniq_bridge -type f ! -path '*/__pycache__/*' | LC_ALL=C sort | while read -r f; do "${sum[@]}" "$f"; done)
} > "$here/BRIDGE_SOURCE"
echo "synced hioniq_bridge from hioniq $sha"
