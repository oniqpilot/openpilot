#!/usr/bin/env bash

start_tailscale() {
  local tailscale_dir="${TAILSCALE_AUTOSTART_DIR:-/data/tailscale}"
  [ -f "$tailscale_dir/tailscaled" ] && [ -x "$tailscale_dir/tailscaled" ] || return 0

  (
    exec >> "$tailscale_dir/tailscaled.log" 2>&1
    exec nohup python3 -u - "$tailscale_dir" <<'PY'
import fcntl
import os
from pathlib import Path
import socket
import subprocess
import sys

# A staged update re-execs the launcher with its checkout lock still open.
# Drop every other inherited descriptor before opening our own daemon lock.
os.closerange(3, os.sysconf("SC_OPEN_MAX"))

directory = Path(sys.argv[1])
socket_path = directory / "ts.sock"

# Keep the advisory lock for the lifetime of the managed daemon. A leftover
# lock file after a crash or reboot does not hold a lock.
with (directory / "autostart.lock").open("a") as lock:
  try:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
  except BlockingIOError:
    sys.exit(0)

  # Also recognize a manually started daemon. A stale socket is harmless.
  with socket.socket(socket.AF_UNIX) as probe:
    probe.settimeout(1)
    try:
      probe.connect(str(socket_path))
    except (FileNotFoundError, ConnectionRefusedError):
      pass
    else:
      sys.exit(0)

  # tailscaled logs its login state. The saved profile also contains any
  # persistent Serve rules created with tailscale serve --bg.
  result = subprocess.run(
    [directory / "tailscaled", "--tun=userspace-networking",
     f"--statedir={directory / 'state'}", f"--socket={socket_path}"],
    stdin=subprocess.DEVNULL, start_new_session=True, pass_fds=(lock.fileno(),),
  )
  if result.returncode:
    print(f"tailscaled exited with status {result.returncode}")
PY
  ) </dev/null >/dev/null 2>&1 9>&- &
  return 0
}

start_tailscale
