"""The carrot web port lives in one file; nothing else may spell the number."""
import re
import subprocess
from pathlib import Path

import pytest

from openpilot.common.basedir import BASEDIR
from openpilot.selfdrive.carrot import web_port

ROOT = Path(BASEDIR)
ENV_FILE = ROOT / "openpilot/selfdrive/carrot/web_port.env"
RECOVERY_PORT = 6999
TEXT_SUFFIXES = {".py", ".sh", ".mjs", ".js", ".java", ".md", ".ps1", ".xml", ".yaml", ".json", ".html", ".txt"}
# Directories where a carrot web address, port or its documentation lives.
SCANNED = ("launch_chffrplus.sh", "restart.sh", "scripts", "docs", "tools/carrot_android", "tools/carrot_assistant",
           "tools/carrot_navi_lab", "openpilot/selfdrive/carrot", "openpilot/selfdrive/ui", "openpilot/selfdrive/ionview",
           "openpilot/system")
# The hint responder's own constant is the only place the old number may stay (the env file, read by web_port.py);
# Java and Node keep a copy that test_every_language_copy_matches_the_env_file pins.
LEGACY_ALLOWED = {
  "openpilot/selfdrive/carrot/tests/test_web_port.py",
  "openpilot/selfdrive/carrot/web_port.env",
  "tools/carrot_android/src/me/shind0/carrotweb/WebPort.java",
  "tools/carrot_assistant/web_port.mjs",
}


def _tracked(prefixes):
  out = subprocess.run(["git", "ls-files", "-z", *prefixes], cwd=ROOT, capture_output=True, text=True, check=True).stdout
  return [p for p in out.split("\0") if p and Path(p).suffix in TEXT_SUFFIXES]


def test_ports_come_from_the_env_file():
  assert web_port.WEB_PORT == 4561
  assert web_port.LEGACY_WEB_PORT == 7000
  assert web_port.WEB_PORT not in (web_port.LEGACY_WEB_PORT, RECOVERY_PORT)
  assert web_port.load(ENV_FILE) == (4561, 7000)


def test_a_stale_watchdog_asking_for_the_old_port_still_gets_the_new_one():
  assert web_port.serving_port(web_port.LEGACY_WEB_PORT) == web_port.WEB_PORT
  assert web_port.serving_port(web_port.WEB_PORT) == web_port.WEB_PORT
  assert web_port.serving_port(5151) == 5151


def test_the_env_file_is_shell_sourceable():
  out = subprocess.run(["bash", "-c", f'. "{ENV_FILE}" && printf "%s %s" "$CARROT_WEB_PORT" "$CARROT_WEB_LEGACY_PORT"'],
                       capture_output=True, text=True, check=True).stdout
  assert out == "4561 7000"


def test_a_broken_env_file_fails_loudly(tmp_path):
  bad = tmp_path / "web_port.env"
  bad.write_text("CARROT_WEB_PORT=abc\n")
  with pytest.raises(ValueError):
    web_port.load(bad)


def test_no_old_port_literal_is_left_outside_the_legacy_constant():
  pattern = re.compile(r"(?<![\w.-])7000(?![\w])")
  hits = []
  for rel in _tracked(SCANNED):
    if rel in LEGACY_ALLOWED or not (ROOT / rel).is_file():
      continue
    for number, line in enumerate((ROOT / rel).read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
      if pattern.search(line):
        hits.append(f"{rel}:{number}: {line.strip()[:90]}")
  assert hits == []


def test_the_new_port_is_spelled_once_in_launch_and_server_code():
  # Launch scripts, the server and the UI read the constant; only tests, docs and the per-language copies spell it.
  pattern = re.compile(r"(?<![\w.-])4561(?![\w])")
  spelled = []
  for rel in _tracked(("launch_chffrplus.sh", "restart.sh", "scripts", "openpilot/selfdrive/carrot", "openpilot/selfdrive/ui",
                       "openpilot/system", "tools/carrot_assistant", "tools/carrot_android/src")):
    if "/tests/" in rel or rel.endswith((".test.mjs", ".md", "test.mjs")) or "/web/tests/" in rel:
      continue
    if rel in LEGACY_ALLOWED or rel.endswith(("web_port.env", "server/legacy_port_hint.py")) or rel.startswith("openpilot/selfdrive/carrot/web/js/generated"):
      continue
    if rel.endswith(("catalog.json", "package-lock.json")) or "/assets/" in rel:
      continue
    if (ROOT / rel).is_file() and pattern.search((ROOT / rel).read_text(encoding="utf-8", errors="ignore")):
      spelled.append(rel)
  assert spelled == []


def test_every_language_copy_matches_the_env_file():
  java = (ROOT / "tools/carrot_android/src/me/shind0/carrotweb/WebPort.java").read_text()
  node = (ROOT / "tools/carrot_assistant/web_port.mjs").read_text()
  assert re.search(r"PORT\s*=\s*4561\b", java) and re.search(r"LEGACY_PORT\s*=\s*7000\b", java)
  assert re.search(r"WEB_PORT\s*=\s*4561\b", node) and re.search(r"LEGACY_WEB_PORT\s*=\s*7000\b", node)


def test_launch_scripts_read_the_env_file():
  launch = (ROOT / "launch_chffrplus.sh").read_text()
  watchdog = (ROOT / "scripts/carrot_web_watchdog.sh").read_text()
  assert "web_port.env" in launch and "web_port.env" in watchdog
