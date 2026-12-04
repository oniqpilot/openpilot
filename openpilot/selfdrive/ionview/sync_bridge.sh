#!/usr/bin/env bash
# Copy ionview's bridge package into this folder and stamp where it came from.
#   sync_bridge.sh <ionview repo> [ref, default main]
# ionview_bridge/ is replaced by the package at that commit (git archive: tracked files only), and BRIDGE_SOURCE gets the
# commit SHA and a sha256 per file. Never edit ionview_bridge/ here: change ionview, then re-run this.
# tests/test_vendored.py fails if the copy and BRIDGE_SOURCE disagree.
set -euo pipefail

repo=${1:?usage: sync_bridge.sh <ionview repo> [ref]}
ref=${2:-main}
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

sha=$(git -C "$repo" rev-parse --verify "$ref^{commit}")
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
# Through a file, not a pipe: tar can stop at the end-of-archive marker before git archive has written its padding, and
# under pipefail git's SIGPIPE (141) would fail the sync at random.
git -C "$repo" archive -o "$tmp/bridge.tar" "$sha" bridge/ionview_bridge
tar -x -C "$tmp" -f "$tmp/bridge.tar"

if command -v sha256sum >/dev/null; then sum=(sha256sum); else sum=(shasum -a 256); fi

rm -rf "$here/ionview_bridge"
cp -R "$tmp/bridge/ionview_bridge" "$here/ionview_bridge"
{
  echo "ionview $sha"
  (cd "$here" && find ionview_bridge -type f ! -path '*/__pycache__/*' | LC_ALL=C sort | while read -r f; do "${sum[@]}" "$f"; done)
} > "$here/BRIDGE_SOURCE"
echo "synced ionview_bridge from ionview $sha"
