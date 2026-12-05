import ast
from pathlib import Path

import pytest

from openpilot.selfdrive.ui.carrot_param_cache import (
  BorderParamSnapshot,
  RealtimeUiParamSnapshot,
  TimedSnapshotCache,
  read_border_params,
  read_realtime_ui_params,
)


UI_DIR = Path(__file__).parents[1]


class FakeParams:
  def __init__(self, values, failures=None):
    self.values = values
    self.failures = dict(failures or {})
    self.calls = []

  def _read(self, key):
    self.calls.append(key)
    if self.failures.get(key, 0) > 0:
      self.failures[key] -= 1
      raise RuntimeError(f"failed to read {key}")
    return self.values[key]

  def get(self, key):
    return self._read(key)

  def get_bool(self, key):
    return bool(self._read(key))

  def get_float(self, key):
    return float(self._read(key))

  def get_int(self, key):
    return int(self._read(key))


def test_snapshot_refreshes_at_half_second_boundary():
  values = iter((1, 2))
  calls = []
  cache = TimedSnapshotCache(0, lambda: calls.append(True) or next(values))

  assert cache.refresh(0.0) == 1
  assert cache.next_refresh_time == 0.5
  assert cache.refresh(0.499) == 1
  assert len(calls) == 1

  assert cache.refresh(0.5) == 2
  assert cache.next_refresh_time == 1.0
  assert len(calls) == 2


def test_failed_refresh_keeps_snapshot_and_retries_next_frame():
  calls = 0

  def load():
    nonlocal calls
    calls += 1
    if calls == 1:
      raise RuntimeError("temporary read failure")
    return "complete"

  cache = TimedSnapshotCache("previous", load)

  assert cache.refresh(0.0) == "previous"
  assert cache.next_refresh_time == pytest.approx(0.05)
  assert cache.refresh(0.049) == "previous"
  assert cache.refresh(0.1) == "complete"
  assert cache.next_refresh_time == pytest.approx(0.6)


def test_border_snapshot_is_atomic_when_middle_read_fails():
  values = {
    "CarName": "MX5",
    "HyundaiCameraSCC": 1,
    "NNFFModelName": "nnff",
    "CustomSR": 180,
    "GitBranch": "carrot-ms-ui2",
    "NetworkAddress": "192.168.0.2",
  }
  params = FakeParams(values, failures={"CustomSR": 1})
  params_memory = FakeParams(values)
  previous = BorderParamSnapshot(top_left="previous", custom_sr=12.3)
  cache = TimedSnapshotCache(previous, lambda: read_border_params(params, params_memory))

  assert cache.refresh(0.0) is previous
  assert params.calls == ["CarName", "HyundaiCameraSCC", "NNFFModelName", "CustomSR"]
  assert params_memory.calls == []

  snapshot = cache.refresh(0.1)
  assert snapshot == BorderParamSnapshot(
    top_left="MX5(CAMERA SCC),NNFF",
    top_left_op_long="MX5(CAMERA SCC),NNFF",
    custom_sr=18.0,
    bottom_left="carrot-ms-ui2",
    bottom_right="192.168.0.2",
  )


def test_border_snapshot_prepares_op_long_text_without_changing_order():
  values = {
    "CarName": "MX5",
    "HyundaiCameraSCC": 0,
    "NNFFModelName": "nnff",
    "CustomSR": 180,
    "GitBranch": "carrot-ms-ui2",
    "NetworkAddress": "",
  }

  snapshot = read_border_params(FakeParams(values), FakeParams(values))

  assert snapshot.top_left == "MX5,NNFF"
  assert snapshot.top_left_op_long == "MX5 - OP Long,NNFF"
  assert snapshot.bottom_left == "carrot-ms-ui2"


def test_realtime_ui_snapshot_reads_all_values_once():
  params = FakeParams({"RecordAudio": 1, "IsMetric": 1, "AlwaysOnDM": 0})

  assert read_realtime_ui_params(params) == RealtimeUiParamSnapshot(
    record_audio=True,
    is_metric=True,
    always_on_dm=False,
  )
  assert params.calls == ["RecordAudio", "IsMetric", "AlwaysOnDM"]


def test_persistent_failures_back_off_to_normal_interval():
  calls = []

  def fail():
    calls.append(True)
    raise RuntimeError("Params unavailable")

  cache = TimedSnapshotCache("previous", fail)
  retry_delays = (0.05, 0.1, 0.2, 0.4, 0.5, 0.5)
  now = 0.0
  for retry_delay in retry_delays:
    assert cache.refresh(now) == "previous"
    deadline = now + retry_delay
    assert cache.next_refresh_time == pytest.approx(deadline)
    now = deadline + 1e-6

  assert len(calls) == len(retry_delays)


def test_targeted_param_reads_are_isolated_from_per_frame_paths():
  targets = {
    "CarName",
    "HyundaiCameraSCC",
    "NNFFModelName",
    "CustomSR",
    "GitBranch",
    "NetworkAddress",
    "RecordAudio",
    "IsMetric",
    "AlwaysOnDM",
  }
  production_files = (
    UI_DIR / "onroad" / "augmented_road_view.py",
    UI_DIR / "ui_state.py",
  )
  offenders = []

  for path in production_files:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for call in (node for node in ast.walk(tree) if isinstance(node, ast.Call)):
      if not isinstance(call.func, ast.Attribute) or call.func.attr not in {"get", "get_bool", "get_float", "get_int"}:
        continue
      if not call.args or not isinstance(call.args[0], ast.Constant) or call.args[0].value not in targets:
        continue
      offenders.append((path.name, call.lineno, call.args[0].value))

  assert offenders == []
