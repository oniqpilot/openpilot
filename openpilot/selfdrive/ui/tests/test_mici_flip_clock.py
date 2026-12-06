import time
from datetime import datetime
from types import SimpleNamespace

import pyray as rl
import pytest

from openpilot.common.params import ParamKeyFlag, Params
from openpilot.common.time_helpers import MAX_DATE, MIN_DATE
from openpilot.selfdrive.ui.mici.layouts import flip_clock, hioniq_connect
from openpilot.selfdrive.ui.mici.onroad.alert_renderer import AlertRenderer
from openpilot.system.ui.lib.multilang import Multilang


@pytest.mark.parametrize("seconds, width, count", [(False, 80, 4), (True, 62, 6)])
def test_clock_geometry(seconds, width, count):
  card_width, slots = flip_clock.clock_geometry(seconds)
  assert card_width == width
  assert len(slots) == count
  assert slots[0] + slots[-1] + width == 536
  assert slots[1] - slots[0] == width + 8
  assert slots[2] - slots[1] == width + 24


def test_only_changed_digits_flip_and_toggle_relayouts():
  clock = flip_clock.FlipClock()
  start = int(time.mktime((2026, 12, 6, 17, 23, 59, 0, 0, -1)))
  clock.update(0, start, False)
  assert clock.digits == clock.previous == "1723"
  clock.update(0.1, start, False)
  assert clock.changed_at == 0
  clock.update(0.2, start + 1, False)
  assert clock.digits == "1724"
  assert clock.previous == "1723"
  assert clock.changed_at == 0.2
  clock.update(0.3, start + 2, False)
  assert clock.changed_at == 0.2
  clock.update(0.31, start + 2, True)
  assert clock.digits == clock.previous == "172401"
  clock.update(15, start + 15, True)
  assert clock.digits == clock.previous == "172414"


def test_panel_switches_live_and_stops_pairing_refresh(monkeypatch, mocker):
  now = mocker.Mock(return_value=0.0)
  setup_done = mocker.Mock(return_value=False)
  show_seconds = mocker.Mock(return_value=False)
  monkeypatch.setattr(rl, "get_time", now)
  monkeypatch.setattr(hioniq_connect, "UnifiedLabel", mocker.Mock())
  panel = hioniq_connect.HioniqConnectPanel(mocker.Mock(), setup_done, show_seconds, show_date=lambda: True)
  qr = mocker.patch.object(panel, "_render_pairing")
  clock = mocker.patch.object(panel._clock, "draw")
  rect = rl.Rectangle(0, 0, 536, 240)
  panel._render(rect)
  qr.assert_called_once_with(rect, 0.0)
  clock.assert_not_called()

  setup_done.return_value = True
  now.return_value = 0.5
  panel._render(rect)
  clock.assert_called_once_with(rect, 0.5, False, True)
  show_seconds.return_value = True
  now.return_value = 0.51
  panel._render(rect)
  clock.assert_called_with(rect, 0.51, True, True)
  qr.assert_called_once()
  assert setup_done.call_count == 2


def test_seconds_param_is_persistent_default_off(tmp_path):
  params = Params(str(tmp_path))
  assert flip_clock.SHOW_SECONDS.encode() in params.all_keys()
  assert params.get_key_flag(flip_clock.SHOW_SECONDS) == ParamKeyFlag.PERSISTENT
  assert params.get(flip_clock.SHOW_SECONDS, return_default=True) is False
  params.put_bool(flip_clock.SHOW_SECONDS, True)
  assert Params(str(tmp_path)).get_bool(flip_clock.SHOW_SECONDS) is True


@pytest.mark.parametrize("event, suppressed", [
  ("dashcamMode/permanent", True),
  ("startupNoCar/permanent", True),
  ("startupNoControl/noEntry", True),
  ("carUnrecognized/permanent", True),
  ("startupNoSecOcKey/permanent", False),
  ("impactDashcamReboot/immediateDisable", False),
  ("steerUnavailable/immediateDisable", False),
])
def test_mici_removes_dashcam_advisories_but_keeps_safety_alerts(event, suppressed):
  renderer = AlertRenderer.__new__(AlertRenderer)
  ss = SimpleNamespace(alertType=event, alertSize=SimpleNamespace(raw=2),
                       alertStatus=SimpleNamespace(raw=1), alertHudVisual=0,
                       alertText1="Original title", alertText2="Original details")
  sm = {"selfdriveState": ss}

  class LiveMessages(dict):
    updated = {"selfdriveState": True}

  alert = renderer.get_alert(LiveMessages(sm))
  if suppressed:
    assert alert is None
  else:
    assert alert is not None
    assert alert.text2 == ss.alertText2
    if event.startswith("startupNoSecOcKey"):
      assert alert.text1 != ss.alertText1


def test_changed_digit_draws_a_folding_flap(monkeypatch):
  clock = flip_clock.FlipClock()
  rect = rl.Rectangle(0, 0, 536, 240)
  wall = [int(time.mktime((2026, 12, 6, 17, 23, 59, 0, 0, -1)))]
  monkeypatch.setattr(flip_clock, "time", SimpleNamespace(time=lambda: wall[0], localtime=time.localtime, strftime=time.strftime))
  halves = []

  def draw(rect, color):
    if color in (flip_clock.UPPER, flip_clock.LOWER):
      halves.append((rect.x, rect.y, rect.height))

  monkeypatch.setattr(rl, "draw_rectangle_rec", draw)
  clock.draw(rect, 0.0, False, False)
  assert len(halves) == 8
  wall[0] += 1
  clock.draw(rect, 0.1, False, False)
  halves.clear()
  clock.draw(rect, 0.34, False, False)
  changed_x = flip_clock.clock_geometry(False)[1][-1]
  folded = [(x, y, height) for x, y, height in halves if height < 58]
  assert len(folded) == 1
  x, y, height = folded[0]
  assert x == changed_x
  assert 0 < height < 58
  assert y + height == 117
  halves.clear()
  clock.draw(rect, 0.66, False, False)
  assert len(halves) == 8
  assert all(height == 58 for _, _, height in halves)


@pytest.mark.parametrize("language, expected", [
  ("ko", ("12월 31일 수요일", "1월 1일 목요일")),
  ("en", ("Wed, Dec 31", "Thu, Jan 1")),
])
def test_date_updates_at_local_midnight(monkeypatch, language, expected):
  locale = Multilang()
  locale.change_language(language, persist=False)
  monkeypatch.setattr(flip_clock, "tr", locale.tr)
  start = int(time.mktime((2025, 12, 31, 23, 59, 59, 0, 0, -1)))
  wall = [start]
  monkeypatch.setattr(flip_clock, "time", SimpleNamespace(time=lambda: wall[0], localtime=time.localtime, strftime=time.strftime))
  monkeypatch.setattr(rl, "draw_rectangle_rec", lambda *_: None)
  rendered = []
  monkeypatch.setattr(flip_clock, "gui_label", lambda _, label, *args, **kwargs: rendered.append(label))

  clock = flip_clock.FlipClock()
  clock._earliest_date = MIN_DATE
  rect = rl.Rectangle(0, 0, 536, 240)
  clock.draw(rect, 0, True, True)
  assert clock.digits == "235959"
  wall[0] += 1
  clock.draw(rect, 0.1, True, True)
  assert clock.digits == "000000"
  assert rendered == list(expected)

  # A live toggle hides the date even if the wall-clock second stays the same.
  clock.draw(rect, 0.2, True, False)
  assert rendered == list(expected)
  clock.draw(rect, 0.3, True, True)
  assert rendered[-1] == expected[1] and len(rendered) == 3


@pytest.mark.parametrize("invalid", [datetime(1970, 1, 1), MIN_DATE, MAX_DATE])
def test_invalid_clock_hides_date(invalid):
  assert flip_clock.clock_date(invalid.timetuple(), MIN_DATE) == ""


def test_date_param_is_persistent_default_on(tmp_path):
  params = Params(str(tmp_path))
  assert params.get_key_flag(flip_clock.SHOW_DATE) == ParamKeyFlag.PERSISTENT
  assert params.get(flip_clock.SHOW_DATE, return_default=True) is True
  params.put_bool(flip_clock.SHOW_DATE, False)
  assert Params(str(tmp_path)).get(flip_clock.SHOW_DATE, return_default=True) is False
