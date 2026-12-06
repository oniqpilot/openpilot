"""Exercise the production namespace launcher with stub system binaries on macOS."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

import pytest

LAUNCHER = Path(__file__).resolve().parents[4] / "scripts/remote_debug/enter.sh"
STUB = """
import json
import os
from pathlib import Path
import subprocess
import sys

name = Path(sys.argv[0]).name
args = sys.argv[1:]
root = Path(os.environ["RD_FIXTURES"])
with (root / "commands").open("a") as stream:
  stream.write(json.dumps([name, *args]) + "\\n")
if name == "nft":
  location = os.environ.get("RD_NAMESPACE", "host")
  chain = args[-1]
  if os.environ.get("RD_FAIL") == f"{location}/{chain}":
    sys.exit(1)
  if chain == "output" and location != "oniq-rd":
    sys.exit(1)
elif name == "ip":
  if args[:3] != ["netns", "exec", "oniq-rd"]:
    sys.exit(1)
  environment = {**os.environ, "RD_NAMESPACE": "oniq-rd"}
  result = subprocess.run([str(root / args[3]), *args[4:]], env=environment)
  sys.exit(result.returncode)
elif name == "setpriv":
  expected = ["--reuid=1000", "--regid=1000", "--clear-groups", "--no-new-privs",
              "--bounding-set=-all", "--inh-caps=-all", "--ambient-caps=-all",
              "/usr/bin/python3", "-I", "/usr/local/libexec/oniq-remote-debug-watchdog.py",
              "/dev/shm/oniq-rd-abcdefgh", "/data/tailscale/managed/release-abcdefgh", "net:[host]"]
  if args != expected or os.environ.get("RD_NAMESPACE") != "oniq-rd":
    sys.exit(1)
  (root / "watchdog").write_text(os.environ["RD_NAMESPACE"])
else:
  sys.exit(1)
"""


def launch(tmp_path, failure=""):
  for name in ("ip", "nft", "setpriv"):
    binary = tmp_path / name
    binary.write_text(f"#!{sys.executable}\n" + STUB)
    binary.chmod(0o700)
  # Filesystem and sudo admission need AGNOS. All firewall checks and the
  # namespaced handoff below run from the installed launcher's actual function.
  script = """
source "$1"
validate_remote_debug_paths() { return 0; }
nft() { "$RD_FIXTURES/nft" "$@"; }
ip() { "$RD_FIXTURES/ip" "$@"; }
readlink() { [[ $1 == /proc/self/ns/net ]] && printf 'net:[host]\\n'; }
exec() { "$@"; exit $?; }
enter_remote_debug /dev/shm/oniq-rd-abcdefgh /data/tailscale/managed/release-abcdefgh
"""
  result = subprocess.run(["bash", "-c", script, "test", str(LAUNCHER)],
                          env={**os.environ, "RD_FIXTURES": str(tmp_path), "RD_FAIL": failure,
                               "SUDO_UID": "1000", "SUDO_GID": "1000"},
                          capture_output=True, text=True, timeout=5)
  commands = [json.loads(line) for line in (tmp_path / "commands").read_text().splitlines()]
  return result, commands


def test_real_launcher_enters_namespace_after_all_firewall_checks(tmp_path):
  result, commands = launch(tmp_path)
  assert result.returncode == 0, result.stderr
  assert commands[:5] == [
    ["nft", "list", "chain", "inet", "oniq_rd", "input"],
    ["nft", "list", "chain", "inet", "oniq_rd", "forward"],
    ["nft", "list", "chain", "inet", "oniq_rd", "postrouting"],
    ["ip", "netns", "exec", "oniq-rd", "nft", "list", "chain", "inet", "oniq_rd_guard", "output"],
    ["nft", "list", "chain", "inet", "oniq_rd_guard", "output"],
  ]
  assert (tmp_path / "watchdog").read_text() == "oniq-rd"
  assert commands[-2][:5] == ["ip", "netns", "exec", "oniq-rd", "setpriv"]


@pytest.mark.parametrize("prerequisite", ["host/input", "host/forward", "host/postrouting", "oniq-rd/output"])
def test_missing_firewall_prerequisite_never_launches_watchdog(tmp_path, prerequisite):
  result, commands = launch(tmp_path, prerequisite)
  assert result.returncode != 0
  assert not (tmp_path / "watchdog").exists()
  assert not any(command[0] == "setpriv" for command in commands)


@pytest.mark.parametrize("uid", ["", "0", "not-an-id"])
def test_production_admission_rejects_invalid_sudo_owner(uid):
  result = subprocess.run(["bash", "-c", f"source {shlex.quote(str(LAUNCHER))}; validate_remote_debug_paths a b"],
                          env={**os.environ, "SUDO_UID": uid, "SUDO_GID": "1000"}, capture_output=True, timeout=2)
  assert result.returncode != 0


def test_actual_watchdog_refuses_host_namespace():
  watchdog = LAUNCHER.parents[2] / "openpilot/selfdrive/remote_debug/ns_watchdog.py"
  fixture = """
import os
import runpy
import sys

os.getuid = lambda: 1000
os.isatty = lambda fd: False
os.readlink = lambda path: "net:[host]"
sys.argv = [sys.argv[1], "/dev/shm/oniq-rd-abcdefgh", "/data/tailscale/managed/release-abcdefgh", "net:[host]"]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
  result = subprocess.run([sys.executable, "-c", fixture, str(watchdog)],
                          capture_output=True, text=True, timeout=2)
  assert result.returncode == 125, result.stderr
