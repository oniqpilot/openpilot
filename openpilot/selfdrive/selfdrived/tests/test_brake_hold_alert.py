import pytest

from openpilot.cereal import log
from openpilot.selfdrive.selfdrived import events
from openpilot.system.ui.lib.multilang import TRANSLATIONS_DIR, load_translations

REASON = 'Auto Hold Active'
GUIDANCE = 'Press the gas pedal lightly, then engage'


def no_entry_texts():
  pending = events.Events()
  pending.add(log.OnroadEvent.EventName.brakeHold)
  alert, = pending.create_alerts([events.ET.NO_ENTRY])
  return {alert.alert_text_1, alert.alert_text_2}


def test_no_entry_names_the_hold_and_how_to_release_it(monkeypatch):
  monkeypatch.setattr(events, 'tr', lambda text: text)
  # mici swaps the two lines, so compare as a set.
  assert no_entry_texts() == {REASON, GUIDANCE}


@pytest.mark.parametrize(('locale', 'expected'), [
  ('ko', {'오토홀드 작동 중', '가속 페달을 살짝 밟은 뒤 켜세요'}),
  ('zh-CHS', {'自动驻车已启用', '轻踩油门后再启用'}),
])
def test_no_entry_is_translated(monkeypatch, locale, expected):
  strings, _ = load_translations(TRANSLATIONS_DIR / f'app_{locale}.po')
  monkeypatch.setattr(events, 'tr', lambda text: strings.get(text) or text)
  assert no_entry_texts() == expected
