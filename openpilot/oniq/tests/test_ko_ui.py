"""Roadmap 0.2: the whole comma four UI starts and keeps running in Korean.

The Korean twin of selfdrive/ui/tests/test_raylib_ui.py: the real ui process (the mici layout on a PC) with
LanguageSetting set as the device will have it. The render checks build screens one by one; this builds them all, the
way the device does at boot. SCALE=1 skips stock's auto-scale probe window, which on macOS crashes the later window
about one run in four (known_fail_mac.tsv).
"""
import os
import time

from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.system.manager.process_config import managed_processes

RUN_SECONDS = 3


class TestKoreanUi(OpenpilotTestCase):
  def setUp(self):
    super().setUp()
    self._scale = os.environ.get("SCALE")
    os.environ["SCALE"] = "1"
    Params().put("LanguageSetting", "main_ko", block=True)

  def tearDown(self):
    managed_processes["ui"].stop()
    if self._scale is None:
      os.environ.pop("SCALE", None)
    else:
      os.environ["SCALE"] = self._scale
    super().tearDown()

  def test_ui_runs_in_korean(self):
    ui = managed_processes["ui"]
    ui.start()
    time.sleep(RUN_SECONDS)
    self.assertIsNotNone(ui.proc)
    self.assertIsNone(ui.proc.exitcode, "the ui process exited while running in Korean")
