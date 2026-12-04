"""The update screen wakes updated: the real pkill, the real signal handlers.

A child process that runs updated's own WaitTimeHelper stands in for system/updated. The test matches it by a token
unique to this run, never the real "system.updated.updated" (pkill -f is machine-wide: it would also hit editors,
other agents' shells and a second copy of this test). What to do travels in IonpilotUpdateRequest; the signal only
wakes updated, and it is SIGUSR1 (a stock CHECK) for every tap, so a wake that arrives after updated already took the
request costs one more check, never a second download.
"""
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path

from openpilot.selfdrive.ui import ionpilot_update as upd
from openpilot.selfdrive.ui.ionpilot_update import signal_updater
from openpilot.system.updated.updated import UserRequest

REPO = Path(__file__).resolve().parents[4]
CHILD = """
from openpilot.system.updated.updated import WaitTimeHelper
helper = WaitTimeHelper()
print("ready", flush=True)
helper.ready_event.wait(10)
print(int(helper.user_request), flush=True)
"""


def test_all_taps_wake_with_sigusr1(monkeypatch):
  token = f"ionpilot-signal-test-{uuid.uuid4().hex}"
  monkeypatch.setattr(upd, "UPDATER_MATCH", token)
  env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, (str(REPO), os.environ.get("PYTHONPATH"))))}
  child = subprocess.Popen([sys.executable, "-c", CHILD, token], stdout=subprocess.PIPE, text=True, env=env)
  try:
    assert child.stdout.readline().strip() == "ready"
    signal_updater()
    out, _ = child.communicate(timeout=15)
  finally:
    child.kill()
  assert int(out.strip()) == UserRequest.CHECK
  assert upd.WAKE_SIGNAL == "SIGUSR1"


def test_the_real_match_finds_the_managed_updated_process():
  config = (REPO / "openpilot/system/manager/process_config.py").read_text()
  module = re.search(r'PythonProcess\("updated", "([^"]+)"', config).group(1)
  assert upd.UPDATER_MATCH == "system.updated.updated"
  assert re.search(upd.UPDATER_MATCH, module), module
