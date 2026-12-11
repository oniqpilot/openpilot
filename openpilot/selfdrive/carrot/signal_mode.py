"""Single user selection for signal assistance; legacy enable files cannot override it.

0 OFF: no observer, display or control.
1 display, alerts and the stopped-red departure veto.
2 mode 1 plus moving brake preparation.
3 DISPLAY ONLY: the observer runs and feeds the display transport; every control flag stays off.
"""
from pathlib import Path
import time

DIRECTORY = Path('/data/signal-color-shadow')
PARAM = 'SignalAssistMode'
OFF, ASSIST, PREPARE, DISPLAY_ONLY = 0, 1, 2, 3
MODES = (OFF, ASSIST, PREPARE, DISPLAY_ONLY)
# Flags that only run the camera observer and draw its result.
OBSERVER_FLAGS = frozenset({'enabled', 'tracking_enabled', 'display_enabled'})
# Flags that let an observation change acceleration, stopping or alerts.
CONTROL_FLAGS = frozenset({'start_guard_enabled', 'stop_prepare_enabled'})
_params = None
_mode = 0
_next_read = 0.


def read_mode(params):
  try:
    value = params.get_int(PARAM)
    return value if value in MODES else OFF
  except Exception:
    # Includes native UnknownKeyName before Params has been rebuilt after pull.
    # A missing/unreadable setting must never enable control.
    return OFF


def observer_enabled(mode):
  return mode in (ASSIST, PREPARE, DISPLAY_ONLY)


def control_enabled(mode):
  return mode in (ASSIST, PREPARE)


def signal_mode():
  global _params, _mode, _next_read
  now = time.monotonic()
  if now >= _next_read:
    if _params is None:
      from openpilot.common.params import Params
      _params = Params()
    _mode = read_mode(_params)
    _next_read = now + .5
  return _mode


def flag_override(path):
  """Production enable policy. Other paths retain isolated offline-test flags."""
  path = Path(path)
  if path.parent != DIRECTORY:
    return None
  if path.name == 'assist_enabled':
    return False  # retired moving-red override is not one of the new modes
  if path.name in OBSERVER_FLAGS:
    return observer_enabled(signal_mode())
  if path.name in CONTROL_FLAGS:
    return control_enabled(signal_mode())
  return None
