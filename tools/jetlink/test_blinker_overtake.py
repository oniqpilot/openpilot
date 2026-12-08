"""Overtake assist lamp source in blink_source: meta state -> automatic ('lane', 'left') hold, AutoBlinkerControl 2 only."""
from types import SimpleNamespace as NS

import pytest

from blink_policy import Policy
from blink_source import overtake_lamp_requested


@pytest.mark.parametrize('state,expected', [('off', False), ('watch', False), ('armed', True), ('signal', True),
                                            ('changing', True), ('passing', False), ('cancelled', False), ('aborted', False)])
def test_lamp_follows_overtake_state(state, expected):
  assert overtake_lamp_requested(NS(overtakeState=state)) is expected


def test_old_messages_without_the_field_never_request():
  assert overtake_lamp_requested(NS()) is False


def run(policy, mode, auto, t0=10., frames=3, valid=True):
  hold = None
  for k in range(frames):
    _, hold = policy.update(t0 + k * .05, mode, True, [], 25., 0., 'drive', False, auto, valid)
  return hold


@pytest.mark.parametrize('mode', [0, 1])
def test_overtake_hold_needs_auto_blinker_mode_two(mode):
  p = Policy()
  run(p, mode, None)
  assert run(p, mode, ('lane', 'left')) is None


def test_overtake_hold_starts_on_edge_and_ends_with_request():
  p = Policy()
  run(p, 2, None)
  hold = run(p, 2, ('lane', 'left'))
  assert hold is not None and hold['direction'] == 'left' and hold['source'] == 'lane'
  assert run(p, 2, None, t0=11.) is None


def test_invalid_overtake_inputs_never_start_a_hold():
  p = Policy()
  run(p, 2, None)
  assert run(p, 2, ('lane', 'left'), valid=False) is None
