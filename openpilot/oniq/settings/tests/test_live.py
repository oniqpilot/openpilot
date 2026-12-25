"""Settings followed while a process runs: re-read only when the file changed, and never dropped on a bad read."""
import builtins
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from openpilot.common.params import Params
from openpilot.oniq.long.road_speed_limit import FOLLOW_PARAM, OFFSET_PARAM, parse_offset_kph, read_offset_kph
from openpilot.oniq.settings.live import LiveSettings, parse_bool


@pytest.fixture
def params(tmp_path):
  p = Params(str(tmp_path))
  p.put_bool(FOLLOW_PARAM, True, block=True)
  p.put(OFFSET_PARAM, 5, block=True)
  return p


@pytest.fixture
def live(params):
  return LiveSettings(params, {FOLLOW_PARAM: (lambda: params.get_bool(FOLLOW_PARAM), parse_bool),
                               OFFSET_PARAM: (lambda: read_offset_kph(params), parse_offset_kph)})


def test_a_change_replaces_the_values_as_a_whole(params, live):
  before = live.values
  assert before == {FOLLOW_PARAM: True, OFFSET_PARAM: 5}
  params.put(OFFSET_PARAM, -10, block=True)
  live.poll()
  assert live.values == {FOLLOW_PARAM: True, OFFSET_PARAM: -10} and before[OFFSET_PARAM] == 5
  params.put_bool(FOLLOW_PARAM, False, block=True)
  live.poll()
  assert live.values == {FOLLOW_PARAM: False, OFFSET_PARAM: -10}


def test_the_same_value_written_again_keeps_the_same_values(params, live):
  live.poll()
  before = live.values
  params.put(OFFSET_PARAM, 5, block=True)
  live.poll()
  assert live.values is before


def test_a_file_that_goes_away(params):
  # a key given a value for that takes it, and logs nothing; any other keeps its last value
  live = LiveSettings(params, {key: (lambda key=key: params.get_bool(key), parse_bool) for key in (FOLLOW_PARAM, "SpeedCameraSlowdown")},
                      absent={FOLLOW_PARAM: False})
  params.put_bool("SpeedCameraSlowdown", True, block=True)
  live.poll()
  assert live.values == {FOLLOW_PARAM: True, "SpeedCameraSlowdown": True}
  params.remove(FOLLOW_PARAM)
  with patch("openpilot.oniq.settings.live.cloudlog") as told:
    live.poll()
    told.warning.assert_not_called()
  params.remove("SpeedCameraSlowdown")
  live.poll()
  assert live.values == {FOLLOW_PARAM: False, "SpeedCameraSlowdown": True}
  params.put_bool(FOLLOW_PARAM, True, block=True)
  live.poll()
  assert live.values[FOLLOW_PARAM] is True


def test_an_unchanged_file_is_not_read(live):
  live.poll()
  with patch.object(builtins, "open", side_effect=AssertionError("read")):
    live.poll()


def test_a_change_between_the_first_stamp_and_the_first_read_is_not_lost(params):
  def start():
    value = read_offset_kph(params)
    params.put(OFFSET_PARAM, 20, block=True)
    return value
  live = LiveSettings(params, {OFFSET_PARAM: (start, parse_offset_kph)})
  assert live.values == {OFFSET_PARAM: 5}
  live.poll()
  assert live.values == {OFFSET_PARAM: 20}


@pytest.mark.parametrize(("key", "raw"), [(FOLLOW_PARAM, raw) for raw in (None, b"", b"2", b"1x", b"\xff")]
                         + [(OFFSET_PARAM, raw) for raw in (None, b"", b"n/a", b"2.5", b"31", b"-31", b"0" * 31 + b"1X")])
def test_a_bad_file_keeps_the_last_value_until_a_good_one(params, live, key, raw):
  path = Path(params.get_param_path(key))
  if raw is None:
    path.unlink()
  else:
    path.write_bytes(raw)
  with patch("openpilot.oniq.settings.live.cloudlog.warning") as warn:
    live.poll()
    live.poll()
    assert warn.call_count == 1
  assert live.values == {FOLLOW_PARAM: True, OFFSET_PARAM: 5}
  params.put(key, False if key == FOLLOW_PARAM else 7, block=True)
  live.poll()
  assert live.values[key] == (False if key == FOLLOW_PARAM else 7)


def test_a_read_that_failed_is_tried_again_without_a_new_change(params, live):
  live.poll()
  params.put(OFFSET_PARAM, 12, block=True)
  with patch.object(builtins, "open", side_effect=OSError("busy")):
    live.poll()
  assert live.values[OFFSET_PARAM] == 5
  live.poll()
  assert live.values[OFFSET_PARAM] == 12


def test_a_start_read_that_failed_is_tried_again_though_the_file_never_changed(params):
  live = LiveSettings(params, {FOLLOW_PARAM: (lambda: False, parse_bool)})  # stored on, but the read at start failed
  live.poll()
  assert live.values == {FOLLOW_PARAM: True}


def test_two_files_written_during_a_poll_are_handed_over_together(params, live):
  live.poll()
  params.put(OFFSET_PARAM, 6, block=True)
  seen, read = [], live._read_changed

  def read_then_write(new):
    read(new)
    if not seen:
      params.put(OFFSET_PARAM, -30, block=True)
      params.put_bool(FOLLOW_PARAM, False, block=True)
    seen.append(dict(new))
  with patch.object(live, "_read_changed", side_effect=read_then_write):
    live.poll()
  assert seen[0] == {OFFSET_PARAM: 6}
  assert live.values == {FOLLOW_PARAM: False, OFFSET_PARAM: -30}


def test_the_thread_picks_up_a_change(params, live):
  live.start(period=0.01)
  params.put(OFFSET_PARAM, 9, block=True)
  deadline = time.monotonic() + 5
  while live.values[OFFSET_PARAM] != 9 and time.monotonic() < deadline:
    time.sleep(0.01)
  assert live.values[OFFSET_PARAM] == 9
