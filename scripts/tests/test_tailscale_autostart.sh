#!/usr/bin/env bash
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
script="$repo/scripts/tailscale_autostart.sh"
root="$(mktemp -d /tmp/oniq-tailscale.XXXXXX)"
trap 'touch "$root/stop"; wait; rm -rf "$root"' EXIT
export TAILSCALE_AUTOSTART_DIR="$root/tailscale"

# Exercise the hook in a fresh shell for the no-op cases.
run_hook() {
  AUTOSTART_SCRIPT="$script" bash -c 'source "$AUTOSTART_SCRIPT"'
}

await_file() {
  local attempt
  for ((attempt = 0; attempt < 100; attempt++)); do
    [ -e "$1" ] && return 0
    sleep 0.05
  done
  echo "Timed out waiting for $1" >&2
  return 1
}

# Missing or non-executable install is a no-op.
run_hook
test ! -e "$TAILSCALE_AUTOSTART_DIR"
mkdir "$TAILSCALE_AUTOSTART_DIR"
touch "$TAILSCALE_AUTOSTART_DIR/tailscaled"
run_hook
test ! -e "$TAILSCALE_AUTOSTART_DIR/tailscaled.log"

cat > "$TAILSCALE_AUTOSTART_DIR/tailscaled" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
directory="$TAILSCALE_AUTOSTART_DIR"
printf '%s\n' "$@" >> "$directory/starts"
if [ -f "$directory/fail" ]; then
  echo "fake daemon failed"
  exit 17
fi
touch "$directory/ready"
for ((attempt = 0; attempt < 200; attempt++)); do
  [ ! -e "$directory/../stop" ] || break
  sleep 0.05
done
touch "$directory/stopped"
STUB
chmod +x "$TAILSCALE_AUTOSTART_DIR/tailscaled"

# Keep the worker jobs in this shell so wait can verify all invocations finished.
# shellcheck source=/dev/null
source "$script"
await_file "$TAILSCALE_AUTOSTART_DIR/ready"
# shellcheck source=/dev/null
source "$script"
wait "$!"
# shellcheck source=/dev/null
source "$script"
wait "$!"
test ! -e "$TAILSCALE_AUTOSTART_DIR/stopped"
touch "$root/stop"
wait
printf '%s\n' --tun=userspace-networking "--statedir=$TAILSCALE_AUTOSTART_DIR/state" \
  "--socket=$TAILSCALE_AUTOSTART_DIR/ts.sock" > "$root/expected"
cmp "$root/expected" "$TAILSCALE_AUTOSTART_DIR/starts"

# A manually running daemon is recognized by its live Unix socket.
python3 - "$TAILSCALE_AUTOSTART_DIR/ts.sock" <<'PYTHON' &
from pathlib import Path
import socket
import sys

with socket.socket(socket.AF_UNIX) as server:
  server.bind(sys.argv[1])
  server.listen()
  Path(sys.argv[1]).with_suffix(".ready").touch()
  server.settimeout(5)
  client, _ = server.accept()
  client.close()
PYTHON
socket_server=$!
await_file "$TAILSCALE_AUTOSTART_DIR/ts.ready"
# shellcheck source=/dev/null
source "$script"
wait "$!"
wait "$socket_server"
cmp "$root/expected" "$TAILSCALE_AUTOSTART_DIR/starts"

# The stale socket allows a new start. A failed daemon is logged and the hook
# still returns success.
touch "$TAILSCALE_AUTOSTART_DIR/fail"
# shellcheck source=/dev/null
source "$script"
wait
grep -q 'fake daemon failed' "$TAILSCALE_AUTOSTART_DIR/tailscaled.log"
grep -q 'tailscaled exited with status 17' "$TAILSCALE_AUTOSTART_DIR/tailscaled.log"
cat "$root/expected" "$root/expected" > "$root/expected-retry"
cmp "$root/expected-retry" "$TAILSCALE_AUTOSTART_DIR/starts"

# Exercise the production call site after re-exec with the checkout lock and
# another unrelated lock inherited. Replace only the main launch function.
(
  export TAILSCALE_AUTOSTART_DIR="$root/reexec/tailscale"
  mkdir -p "$TAILSCALE_AUTOSTART_DIR"
  trap 'touch "$root/reexec/stop"' EXIT
  cp "$root/tailscale/tailscaled" "$TAILSCALE_AUTOSTART_DIR/tailscaled"
  {
    cat <<'BASH'
launch() { touch "$TAILSCALE_AUTOSTART_DIR/launch-called"; }
BASH
    sed -n '/^# shellcheck source=scripts\/tailscale_autostart\.sh$/,$p' "$repo/launch_chffrplus.sh"
  } > "$root/launcher-tail.sh"
  DIR="$repo" python3 - "$root" <<'PYTHON'
import fcntl
import os
from pathlib import Path
import sys

root = Path(sys.argv[1])
for fd in (7, 9):
  with (root / f"launcher-{fd}.lock").open("a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.dup2(lock.fileno(), fd, inheritable=True)
os.execvp("bash", ["bash", str(root / "launcher-tail.sh")])
PYTHON
  test -f "$TAILSCALE_AUTOSTART_DIR/launch-called"
  await_file "$TAILSCALE_AUTOSTART_DIR/ready"
  test ! -e "$TAILSCALE_AUTOSTART_DIR/stopped"
  python3 - "$root" <<'PYTHON'
import fcntl
from pathlib import Path
import sys

for fd in (9, 7):
  with (Path(sys.argv[1]) / f"launcher-{fd}.lock").open("a") as lock:
    try:
      fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
      sys.exit(f"Autostart worker still holds launcher lock on FD {fd}")
PYTHON
  test ! -e "$TAILSCALE_AUTOSTART_DIR/stopped"
  touch "$root/reexec/stop"
  await_file "$TAILSCALE_AUTOSTART_DIR/stopped"
)

echo "Tailscale autostart tests passed"
