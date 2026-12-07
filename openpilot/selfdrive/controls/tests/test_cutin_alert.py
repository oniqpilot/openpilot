import pytest

from openpilot.selfdrive.controls.lib.cutin_alert import CutinAlertCandidate, CutinAlertTracker, is_closing_cutin

# Promoted leadTwo cut-in candidates at each radarCutin event in route
# 00000009--4bd06ef916 (2026-12-07 KST): (time, track id, dRel, yRel, vRel).
RECORDED_CLOSING = [
  ("02:25:46.82 truck braking in front", 2901, 8.3, -2.29, -3.68),
]
RECORDED_HARMLESS = [
  ("02:25:54.76", 2901, 17.7, -2.43, 0.59),
  ("02:27:04.66", 2938, 23.8, -2.24, 1.03),
  ("02:27:05.47 re-fire after a leadTwo dropout", 2938, 24.7, -1.11, 1.08),
  ("02:34:18.66", 3500, 34.8, -2.34, 2.18),
  ("02:40:55.05", 4453, 35.1, -1.85, 0.20),
]


def _candidate(track_id, d_rel, y_rel, v_rel):
  return CutinAlertCandidate(track_id, d_rel, y_rel, v_rel)


@pytest.mark.parametrize("case", RECORDED_CLOSING, ids=lambda c: c[0])
def test_recorded_closing_cutin_chimes(case):
  candidate = _candidate(*case[1:])
  assert is_closing_cutin(candidate)
  assert CutinAlertTracker().update((candidate,), True, is_closing_cutin)


@pytest.mark.parametrize("case", RECORDED_HARMLESS, ids=lambda c: c[0])
def test_recorded_harmless_cutin_is_silent(case):
  candidate = _candidate(*case[1:])
  assert not is_closing_cutin(candidate)
  assert not CutinAlertTracker().update((candidate,), True, is_closing_cutin)


@pytest.mark.parametrize(("d_rel", "v_rel", "closing"), [
  (60.0, -1.6, True),   # fast closing at any range
  (60.0, -1.5, False),  # threshold itself does not count
  (3.5, -1.0, True),    # 3.5 s to contact
  (4.5, -1.0, False),   # 4.5 s to contact
  (5.0, 0.0, False),    # matched speed, however close
])
def test_closing_rule(d_rel, v_rel, closing):
  assert is_closing_cutin(_candidate(7, d_rel, -2.0, v_rel)) == closing


def test_candidate_that_starts_closing_later_stays_silent():
  tracker = CutinAlertTracker()
  assert not tracker.update((_candidate(7, 30.0, -2.0, -1.0),), True, is_closing_cutin)
  assert not tracker.update((_candidate(7, 29.9, -1.9, -1.6),), True, is_closing_cutin)


def test_tracker_without_gate_keeps_alerting_on_new_objects():
  tracker = CutinAlertTracker()
  assert tracker.update((_candidate(7, 30.0, -2.0, 1.0),))
  assert not tracker.update((_candidate(7, 30.1, -2.0, 1.0),))
