"""The shadow estimator on synthetic straights: what it learns, what it must never learn from, its bounds, the
calibration reset and the stored record."""
import math
import unittest

import numpy as np

from openpilot.oniq.lanecenter import estimator as E
from openpilot.oniq.lanecenter.tests.helpers import Drive, frame, isclose
import itertools


class TestLearning(unittest.TestCase):
  def test_centred_car_learns_zero_and_proposes_nothing(self):
    d = Drive()
    d.runs(4, 40)
    L = d.learner
    assert L.n >= E.CONFIDENT_WINDOWS and L.runs == 4 and L.confident
    assert isclose(L.mean, 0.0, 1e-9) and L.trim == 0.0
    assert all(o.applied_trim == 0.0 for o in d.outs)

  def test_left_bias_is_learned_and_the_trim_opposes_it_within_bounds(self):
    d = Drive()
    d.runs(6, 40, offset=-0.08)
    L = d.learner
    assert isclose(L.mean, -0.08, 1e-6) and isclose(L.mean_oem, -0.08, 1e-6)
    assert L.confident and L.trim == E.TRIM_MAX  # a right shift, capped
    trims = [o.proposed_trim for o in d.outs]
    assert max(abs(b - a) for a, b in itertools.pairwise(trims)) <= E.TRIM_RATE + 1e-12
    assert trims[next(i for i, o in enumerate(d.outs) if o.estimate_valid) - 1] == 0.0  # nothing before confidence
    assert all(o.applied_trim == 0.0 for o in d.outs)

  def test_right_bias_gives_a_left_trim(self):
    d = Drive()
    d.runs(5, 40, offset=0.06)
    assert isclose(d.learner.mean, 0.06, 1e-6) and d.learner.trim < 0

  def test_bias_inside_the_deadband_is_left_alone(self):
    d = Drive()
    d.runs(6, 40, offset=0.02)
    assert d.learner.confident and isclose(d.learner.mean, 0.02, 1e-6) and d.learner.trim == 0.0

  def test_noisy_frames_still_find_the_bias(self):
    rng = np.random.default_rng(0)
    d = Drive()
    for _ in range(5):
      for _ in range(800):
        d.t += E.DT
        off = -0.07 + rng.normal(0, 0.015)
        d.outs.append(d.core.step(frame(d.t, off)))
      d.run(1, blinker=True)
    assert isclose(d.learner.mean, -0.07, 0.005) and d.learner.se < 0.01

  def test_first_window_after_holds_and_warmup(self):
    d = Drive()
    d.run(200)
    first = next(i for i, o in enumerate(d.outs) if o.window == "accepted")
    # start of drive: the steering and signal holds (nothing proves no hand or blinker before it), warm-up 2 s, a 1 s window
    hold = round(E.SIGNAL_HOLD_S / E.DT)
    assert hold + E.WARMUP_FRAMES + E.WINDOW_FRAMES - 2 <= first <= hold + E.WARMUP_FRAMES + E.WINDOW_FRAMES + 2
    assert {o.reason for o in d.outs[:first - E.WINDOW_FRAMES + 1]} <= {"gap", "steering", "signal", "warmup"}


class TestNeverLearns(unittest.TestCase):
  """A whole drive of each: not one window."""
  VARIANTS = {
    "manual": {"lat_active": False},
    "driver torque": {"steering_pressed": True},
    "blinker": {"blinker": True},
    "lane change": {"lane_change": True},
    "uncalibrated": {"cal_status": E.CAL_UNCALIBRATED},
    "invalid calibration": {"cal_status": E.CAL_INVALID},
    "no calibration": {"cal_status": None},
    "stale calibration": {"cal_age": 2.0},
    "stale carState": {"inputs_age": 0.5},
    "too slow": {"v_ego": 35 / 3.6},
    "too fast": {"v_ego": 105 / 3.6},
    "curve": {"model_curvature": 0.002},
    "weak line": {"left_prob": 0.85},
    "wide std": {"right_std": 0.3},
    "narrow lane": {"width": 2.5},
    "wide lane": {"width": 4.5},
    "camera missing": {"oem_age": 1.0},
    "camera quality": {"oem": {"left_quality": 1}},
    "camera departure": {"oem": {"right_departure": 2}},
    "camera counter": {"oem": {"counter_ok": False}},
    "camera curve": {"oem": {"left_curvature": 0.002, "right_curvature": 0.002}},
    "camera disagrees": {"offset": -0.15, "oem_offset": -0.03},  # same side, 12 cm apart
    "opposite sides": {"offset": -0.045, "oem_offset": 0.045},
    "off the scale": {"offset": -0.30},
    "nan lines": {"left_prob": math.nan},
  }

  def test_variants(self):
    for name, kw in self.VARIANTS.items():
      with self.subTest(name):
        d = Drive()
        d.runs(4, 40, **kw)
        assert d.learner.n == 0 and d.learner.trim == 0.0 and d.learner.resets == 0, name
        assert not any(o.eligible for o in d.outs) or name == "off the scale", name

  def test_steering_and_signal_holds(self):
    for kw, hold_s in (({"steering_pressed": True}, E.STEER_HOLD_S), ({"blinker": True}, E.SIGNAL_HOLD_S)):
      with self.subTest(kw=kw):
        d = Drive()
        d.run(200)
        d.run(1, **kw)
        after = d.run(200)
        hold = round(hold_s / E.DT)
        assert all(o.reason in ("steering", "signal") for o in after[:hold - 1])
        first = next(i for i, o in enumerate(after) if o.window == "accepted")
        assert first >= hold + E.WARMUP_FRAMES + E.WINDOW_FRAMES - 2


class TestRuns(unittest.TestCase):
  def test_short_lane_quality_lapse_keeps_the_run(self):
    for lapse, restarts in ((E.SOFT_MISS_FRAMES, False), (E.SOFT_MISS_FRAMES + 1, True)):
      with self.subTest(lapse=lapse):
        d = Drive()
        d.run(200)
        d.run(lapse, left_prob=0.5)
        after = d.run(60)
        assert any(o.reason == "warmup" for o in after) == restarts
        assert d.learner.runs == (2 if restarts else 1)

  def test_disagreement_or_curve_restarts_at_once(self):
    for kw in ({"offset": -0.15, "oem_offset": -0.03}, {"model_curvature": 0.002}, {"oem": {"counter_ok": False}}):
      with self.subTest(kw=kw):
        d = Drive()
        d.run(200)
        d.run(1, **kw)
        after = d.run(30)
        assert after[0].reason == "warmup" and all(o.reason == "warmup" for o in after)

  def test_lane_swap_restarts(self):
    d = Drive()
    d.run(200, offset=-0.05)
    after = d.run(60, offset=0.35)  # the centre jumped 0.4 m: a line was swapped
    assert after[0].reason == "laneJump" and any(o.reason == "warmup" for o in after)

  def test_wandering_window_is_not_learned(self):
    d = Drive()
    for i in range(400):
      d.t += E.DT
      d.outs.append(d.core.step(frame(d.t, -0.12 if i % 2 else 0.0)))
    assert any(o.window == "unsteady" for o in d.outs) and d.learner.n == 0

  def test_one_missed_frame_is_not_a_gap(self):
    d = Drive()
    d.run(200)
    d.t += E.DT  # one model frame dropped
    after = d.run(60)
    assert "gap" not in {o.reason for o in after} and "warmup" not in {o.reason for o in after} and d.learner.runs == 1

  def test_gap_restarts(self):
    d = Drive()
    d.run(200)
    d.t += 0.5  # 10 model frames missing
    after = d.run(200)
    assert after[0].reason == "gap" and after[1].reason == "steering" and d.learner.runs == 2


class TestMalformed(unittest.TestCase):
  def test_garbage_never_raises(self):
    core = E.LaneCenterShadow()
    t = 0.0
    bad = [
      {"line_x": np.zeros(0), "left_y": np.zeros(0), "right_y": np.zeros(0)},
      {"left_y": np.zeros(5)},
      {"left_y": np.full(33, math.nan)},
      {"line_x": np.full(33, math.nan)},
      {"v_ego": math.inf}, {"v_ego": math.nan}, {"model_curvature": math.nan}, {"right_std": math.inf},
      {"oem": None}, {"rpy": None}, {"cal_status": 7}, {"inputs_age": math.nan},
    ]
    for kw in bad:
      for _ in range(3):
        t += E.DT
        f = frame(t)
        for k, v in kw.items():
          setattr(f, k, v)
        out = core.step(f)
        assert out.reason in E.REASONS and out.window in E.WINDOW_RESULTS, kw
    t += E.DT
    f = frame(t, oem={"left": math.nan})
    assert core.step(f).reason in E.REASONS
    assert core.learner.n == 0


class TestCalibration(unittest.TestCase):
  def learned(self) -> Drive:
    d = Drive()
    d.runs(1, 20, offset=-0.08)
    assert d.learner.n > 0
    return d

  def test_restarted_calibration_wipes(self):
    for status in (E.CAL_UNCALIBRATED, E.CAL_RECALIBRATING):
      with self.subTest(status=status):
        d = self.learned()
        d.run(1, offset=-0.08, cal_status=status)
        L = d.learner
        assert (L.n, L.mean, L.trim, L.runs, L.resets) == (0, 0.0, 0.0, 0, 1) and d.core.generation > 0
        d.run(100, offset=-0.08, cal_status=status)
        assert d.learner.resets == 1  # once, not every frame

  def test_moved_calibration_wipes_small_drift_does_not(self):
    d = self.learned()
    d.run(1, rpy=(0.0, 0.003, -0.003))  # 0.17 deg
    assert d.learner.resets == 0 and d.learner.n > 0
    d.run(1, rpy=(0.0, 0.0, math.radians(0.6)))
    assert d.learner.resets == 1 and d.learner.n == 0

  def test_invalid_freezes_without_wiping(self):
    d = self.learned()
    n = d.learner.n
    d.run(400, offset=-0.08, cal_status=E.CAL_INVALID)
    assert d.learner.n == n and d.learner.resets == 0

  def test_fresh_learner_and_first_calibration_is_no_reset(self):
    d = Drive()
    d.run(50, cal_status=E.CAL_UNCALIBRATED)
    d.run(300)
    assert d.learner.resets == 0 and d.learner.n > 0


class TestRecord(unittest.TestCase):
  def test_round_trip(self):
    d = Drive()
    d.runs(4, 40, offset=-0.08)
    L = d.learner
    back = E.Learner.from_dict(L.to_dict(1000.0), 1000.0)
    for k in ("mean", "var", "mean_oem", "n", "runs", "valid_seconds", "trim", "rpy", "resets"):
      assert getattr(back, k) == getattr(L, k), k
    assert back.confident

  def test_fades_with_age_and_a_clock_going_back_adds_nothing(self):
    L = E.Learner(mean=-0.08, var=1e-4, n=200, runs=5, trim=0.04, rpy=(0.0, 0.0, 0.0))
    d = L.to_dict(0.0)
    old = E.Learner.from_dict(d, E.HALF_LIFE_DAYS * 86400)
    assert isclose(old.n, 100, 1e-9) and isclose(old.trim, 0.02, 1e-12) and old.mean == L.mean
    back = E.Learner.from_dict(d, -86400.0)
    assert back.n == 200 and back.trim == 0.04

  def test_bad_records_start_from_zero(self):
    good = E.Learner(mean=-0.08, n=10, runs=1).to_dict(0.0)
    bad = [None, "x", [], {}, {**good, "version": E.VERSION + 1}, {**good, "mean": math.nan}, {**good, "mean": 1.0},
           {**good, "trim": 0.2}, {**good, "n": -1}, {**good, "rpy": [0, 0]}, {**good, "runs": "many"},
           {k: v for k, v in good.items() if k != "var"}]
    for rec in bad:
      with self.subTest(rec=rec):
        L = E.Learner.from_dict(rec, 0.0)
        assert (L.n, L.mean, L.trim) == (0, 0.0, 0.0)


class TestSchema(unittest.TestCase):
  def test_message_keeps_the_reserved_struct_id(self):
    from openpilot.cereal import custom, log
    assert custom.LaneCenterShadow.schema.node.id == 0xda96579883444c35  # CustomReserved3's id (custom.capnp: DON'T change it)
    assert log.Event.schema.fields["laneCenterShadow"].proto.ordinal.explicit == 110

  def test_reason_and_window_enums_match_the_message(self):
    from openpilot.cereal import custom
    assert tuple(custom.LaneCenterShadow.Reason.schema.enumerants) == E.REASONS or \
      sorted(custom.LaneCenterShadow.Reason.schema.enumerants.items(), key=lambda kv: kv[1]) == list(zip(E.REASONS, range(len(E.REASONS)), strict=True))
    assert sorted(custom.LaneCenterShadow.WindowResult.schema.enumerants.items(), key=lambda kv: kv[1]) == \
      list(zip(E.WINDOW_RESULTS, range(len(E.WINDOW_RESULTS)), strict=True))


if __name__ == "__main__":
  unittest.main()


def until(d: Drive, pred, limit: int = 2000, **kw) -> E.Output:
  """Step one frame at a time until pred(output); returns that output."""
  for _ in range(limit):
    out = d.run(1, **kw)[0]
    if pred(out):
      return out
  raise AssertionError("never happened")


class TestReviewR1(unittest.TestCase):
  """Review r1 repros (.work/reviews/feature-lane-center-shadow-r1.md)."""

  def test_pose_reset_drops_the_pending_window(self):
    # estimator.py:367 -- learned at -8 cm, 19 old-pose frames pending, then a fresh calibrated frame at -1.5 cm with
    # yaw moved 0.6 deg: the reset must not let that frame complete the mixed window
    d = Drive()
    until(d, lambda o: o.window == "accepted", offset=-0.08)
    d.run(E.WINDOW_FRAMES - 1, offset=-0.08)
    assert len(d.core.windows.model) == E.WINDOW_FRAMES - 1
    out = d.run(1, offset=-0.015, rpy=(0.0, 0.0, math.radians(0.6)))[0]
    assert d.learner.resets == 1 and d.learner.n == 0 and d.learner.mean == 0.0 and out.window == "none"
    after = d.run(E.WARMUP_FRAMES, offset=-0.015, rpy=(0.0, 0.0, math.radians(0.6)))
    assert all(o.window == "none" for o in after) and d.learner.n == 0  # warm-up again under the new pose

  def test_nonfinite_pose_never_reaches_the_record(self):
    # estimator.py:285 -- calibrated, fresh, rpyCalib [0, 0, NaN]
    for rpy in ((0.0, 0.0, math.nan), (math.inf, 0.0, 0.0), None):
      with self.subTest(rpy=rpy):
        d = Drive()
        out = d.run(400, rpy=rpy)
        assert d.learner.n == 0 and all(o.reason == "calibration" for o in out[1:])
        rec = d.learner.to_dict(0.0)
        assert E.Learner.from_dict(rec, 0.0) == d.learner

  def test_two_missed_frames_are_a_gap_whatever_the_rounding(self):
    # estimator.py:127 -- 16.000 then 16.150 (two 20 Hz frames missing); 16.15 - 16.0 < 0.15 in floating point
    assert 16.15 - 16.0 < 0.15
    core = E.LaneCenterShadow()
    for i in range(300, 0, -1):
      core.step(frame(16.0 - (i - 1) * E.DT))
    assert core.windows.running
    out = core.step(frame(16.15))
    assert out.reason == "gap" and not core.windows.running and core.gate.since_steer == 0.0

  def test_one_missed_frame_with_jitter_is_not_a_gap(self):
    for dt in (0.08, 0.10, 0.12):
      with self.subTest(dt=dt):
        d = Drive()
        d.run(200)
        d.t += dt - E.DT
        after = d.run(5)
        assert after[0].reason == "ok"

  def test_no_soft_miss_before_the_warmup_is_complete(self):
    # estimator.py:211 -- 39 eligible frames after the holds expire, one low-confidence frame, two eligible frames
    d = Drive()
    until(d, lambda o: o.reason == "warmup")
    d.run(E.WARMUP_FRAMES - 2)
    assert d.core.windows.run_frames == E.WARMUP_FRAMES - 1
    d.run(1, left_prob=0.5)
    after = d.run(2)
    assert [o.reason for o in after] == ["warmup", "warmup"] and d.core.windows.model == []
    after = d.run(E.WARMUP_FRAMES)
    assert after[E.WARMUP_FRAMES - 3].reason == "warmup" and after[-1].reason == "ok"

  def test_soft_miss_after_the_warmup_keeps_the_run(self):
    d = Drive()
    until(d, lambda o: o.reason == "warmup")
    d.run(E.WARMUP_FRAMES - 1)
    assert d.core.windows.run_frames == E.WARMUP_FRAMES
    d.run(1, left_prob=0.5)
    after = d.run(2)
    assert [o.reason for o in after] == ["ok", "ok"] and len(d.core.windows.model) == 2

  def test_nonfinite_pose_never_wipes_a_learned_estimate(self):
    # estimator.py:285, second path: the reset decision must not use a pose that is not three finite angles
    for rpy in ((0.0, math.inf, 0.0), (0.0, 0.0, -math.inf), (0.0, math.nan, 0.0)):
      with self.subTest(rpy=rpy):
        d = Drive()
        d.runs(1, 30, offset=-0.08)
        n = d.learner.n
        assert n > 0
        out = d.run(5, offset=-0.08, rpy=rpy)
        assert d.learner.resets == 0 and d.learner.n == n and all(o.reason == "calibration" for o in out)
