from pathlib import Path

import pytest

from openpilot.system.ui.lib.multilang import TRANSLATIONS_DIR, load_translations

UI_DIR = Path(__file__).resolve().parents[1]
KO, _ = load_translations(TRANSLATIONS_DIR / "app_ko.po")
DESCRIPTION = ("Anyone on the same Wi-Fi can run commands on the device. Turn it on only when you need it. " +
               "It turns off when the device restarts.")


@pytest.mark.parametrize("msgid,ko", [
  ("allow web terminal", "웹 터미널 허용"),
  ("Allow Web Terminal", "웹 터미널 허용"),
  (DESCRIPTION, "같은 Wi-Fi의 누구나 기기에서 명령을 실행할 수 있어요. 필요할 때만 켜세요. 재부팅하면 꺼져요"),
])
def test_the_toggle_strings_are_in_korean(msgid, ko):
  assert KO[msgid] == ko


def test_both_developer_panels_have_the_device_only_toggle():
  from openpilot.selfdrive.ui.layouts.settings.developer import DESCRIPTIONS
  assert DESCRIPTIONS["web_terminal"] == DESCRIPTION
  for path, label in (("mici/layouts/settings/developer.py", "allow web terminal"),
                      ("layouts/settings/developer.py", "Allow Web Terminal")):
    source = (UI_DIR / path).read_text(encoding="utf-8")
    assert '"IonpilotWebTerminalAllowed"' in source and f'tr("{label}")' in source
