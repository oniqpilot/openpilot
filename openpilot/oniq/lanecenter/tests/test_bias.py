"""The lane-centre bias: its sign against controlsd's curvature, the closed-loop result on a model that holds the car
left, its bounds and rates, and every condition that stops it learning or pushing."""
import math
import unittest
from dataclasses import replace
from types import SimpleNamespace

from openpilot.oniq.lanecenter import bias as B
from openpilot.oniq.lanecenter.bias_hook import LaneCenterBiasHook

LANE = 2.8


def inp(offset=0.0, v=15.0, **kw) -> B.Inputs:
  """A clear straight with the car `offset` m right of the lane centre."""
  base = B.Inputs(v_ego=v, lat_active=True, steering_pressed=False, blinker=False, lane_change=False,
                  left_y=-LANE / 2 - offset, right_y=LANE / 2 - offset, left_prob=0.95, right_prob=0.95,
                  left_edge_y=-5.0, right_edge_y=5.0, model_curvature=0.0)
  return replace(base, **kw)


def drive(model_gain=1.2e-3, neutral=-0.12, seconds=60.0, v=15.0, on=True, heading_gain=0.08, delay=0.3):
  """A model that steers toward `neutral` (curvature = gain*(neutral - e) - heading_gain*psi, + right) through a
  `delay`, on a kinematic car. Returns the final offset and the bias module."""
  lc = B.LaneCenterBias()
  e, psi = neutral, 0.0
  queue = [0.0] * max(int(delay / B.DT), 1)
  n = int(seconds / B.DT)
  for _ in range(n):
    model = model_gain * (neutral - e) - heading_gain * psi
    extra = lc.update(inp(e, v=v, model_curvature=model)) if on else 0.0
    queue.append(model + extra)
    k = queue.pop(0)
    psi += v * k * B.DT
    e += v * psi * B.DT
  return e, lc


class TestSign(unittest.TestCase):
  def test_positive_curvature_is_a_right_turn_in_controlsd(self):
    # controlsd: curvature = -VM.calc_curvature(radians(steeringAngleDeg - offset)); a left wheel angle is positive in
    # openpilot, so a left turn is negative curvature and the bias (+ right, like the lane lines) shares its sign.
    from opendbc.car.vehicle_model import VehicleModel
    CP = SimpleNamespace(wheelbase=3.13, centerToFront=1.4, steerRatio=14.0, rotationalInertiaPerMass=1.6,
                         tireStiffnessFrontPerMass=80.0, tireStiffnessRearPerMass=80.0)
    vm = VehicleModel(CP)
    left_angle = math.radians(10.0)
    assert -vm.calc_curvature(left_angle, 15.0, 0.0) < 0.0

  def test_car_left_of_centre_gets_a_rightward_bias(self):
    lc = B.LaneCenterBias()
    for _ in range(100):
      lc.update(inp(-0.12))
    assert lc.bias > 0.0 and lc.output > 0.0

  def test_car_right_of_centre_gets_a_leftward_bias(self):
    lc = B.LaneCenterBias()
    for _ in range(100):
      lc.update(inp(+0.12))
    assert lc.bias < 0.0 and lc.output < 0.0


class TestClosedLoop(unittest.TestCase):
  def test_without_bias_the_model_holds_its_neutral(self):
    e, _ = drive(on=False)
    assert abs(e - (-0.12)) < 0.005

  def test_bias_brings_the_car_to_the_target_for_both_fitted_gains(self):
    for gain in (1.2e-3, 2.2e-3):
      for v in (10.0, 15.0):
        e, lc = drive(model_gain=gain, v=v, seconds=90.0)
        assert abs(e - B.TARGET) < 0.02, (gain, v, e)
        assert abs(lc.bias) <= B.BIAS_MAX

  def test_overshoot_is_small_at_low_speed(self):
    for gain in (1.2e-3, 2.2e-3):
      for head_gain in (0.064, 0.15):
        lc = B.LaneCenterBias()
        e, psi, q, peak = -0.12, 0.0, [0.0] * 6, -1.0
        for _ in range(int(120 / B.DT)):
          model = gain * (-0.12 - e) - head_gain * psi
          q.append(model + lc.update(inp(e, v=8.5, model_curvature=model)))
          k = q.pop(0)
          psi += 8.5 * k * B.DT
          e += 8.5 * psi * B.DT
          peak = max(peak, e)
        assert peak - B.TARGET < 0.06, (gain, head_gain, peak)

  def test_shift_is_bounded_when_the_model_pulls_hard(self):
    # a model 0.4 m off at the lower gain needs 4.8e-4: the bias stops at BIAS_MAX, a 0.20 m shift
    e, lc = drive(model_gain=1.2e-3, neutral=-0.40, seconds=120.0)
    assert math.isclose(lc.bias, B.BIAS_MAX, rel_tol=1e-6)
    assert abs((e - (-0.40)) - 0.20) < 0.01


class TestBounds(unittest.TestCase):
  def test_rates(self):
    lc = B.LaneCenterBias()
    prev_b = prev_o = 0.0
    for _ in range(int(60 / B.DT)):
      lc.update(inp(-1.0, left_y=-0.3, right_y=2.4))  # far off: the error alone would step much faster
      assert abs(lc.bias - prev_b) <= B.RATE_MAX * B.DT + 1e-12
      assert abs(lc.output - prev_o) <= B.OUTPUT_RATE * B.DT + 1e-12
      assert abs(lc.bias) <= B.BIAS_MAX and abs(lc.output) <= B.BIAS_MAX
      prev_b, prev_o = lc.bias, lc.output

  def test_inactive_pauses_and_comes_back_through_the_rate(self):
    lc = B.LaneCenterBias()
    for _ in range(200):
      lc.update(inp(-0.12))
    kept = lc.bias
    assert lc.output > 0
    for _ in range(200):
      lc.update(inp(-0.12, lat_active=False))
    assert lc.bias == kept and lc.output == 0.0
    lc.update(inp(-0.12))
    assert 0.0 < lc.output <= B.OUTPUT_RATE * B.DT + 1e-12

  def test_re_engage_waits_for_the_lines(self):
    lc = B.LaneCenterBias()
    for _ in range(200):
      lc.update(inp(-0.12))
    lc.update(inp(-0.12, lat_active=False))
    for _ in range(20):  # engaged again, but no usable lines yet
      lc.update(inp(-0.12, left_prob=0.2))
    assert lc.output == 0.0 and lc.bias > 0.0

  def test_edge_still_checked_while_the_lines_lapse(self):
    lc = B.LaneCenterBias()
    for _ in range(200):
      lc.update(inp(-0.12))
    for _ in range(40):
      lc.update(inp(-0.12, left_prob=0.2, right_edge_y=1.3))
    assert lc.output == 0.0

  def test_nan_inputs_never_learn(self):
    lc = B.LaneCenterBias()
    for _ in range(100):
      lc.update(inp(left_y=math.nan))
      lc.update(inp(model_curvature=math.nan))
      lc.update(inp(v=math.nan))
      lc.update(inp(lane_curvature=math.nan))
    assert lc.bias == 0.0 and lc.output == 0.0


def learned(n=200, **kw) -> B.LaneCenterBias:
  lc = B.LaneCenterBias()
  for _ in range(n):
    lc.update(inp(-0.12, **kw))
  return lc


class TestGates(unittest.TestCase):
  def test_no_learning(self):
    cases = {"steering": {"steering_pressed": True}, "signal": {"blinker": True},
             "speed": {"v": 7.5}, "lines": {"left_prob": 0.4}, "curve": {"model_curvature": 1.2e-3},
             "curve ": {"lane_curvature": -1.2e-3}}
    for reason, kw in cases.items():
      lc = learned(**kw)
      assert lc.bias == 0.0 and lc.reason == reason.strip(), (reason, lc.bias, lc.reason)
    lc = learned(lane_change=True)
    assert lc.bias == 0.0 and lc.reason == "signal"
    lc = learned(left_y=-1.0, right_y=1.0)  # 2.0 m wide: not a lane
    assert lc.bias == 0.0 and lc.reason == "lines"

  def test_no_learning_toward_a_close_edge(self):
    # car 0.12 m left in its lane, but the road edge is 1.6 m right of the camera
    lc = learned(right_edge_y=1.6)
    assert lc.bias == 0.0 and lc.reason == "room"

  def test_line_jump_frame_is_not_learned(self):
    lc = learned(n=100)
    b = lc.bias
    lc.update(inp(-0.12 + 0.3))
    assert lc.reason == "lines" and lc.bias == b

  def test_output_leaves_during_a_signal_or_lane_change_and_comes_back(self):
    for kw in ({"blinker": True}, {"lane_change": True}, {"steering_pressed": True}):
      lc = learned()
      kept = lc.bias
      for _ in range(int(10 / B.DT)):
        lc.update(inp(-0.12, **kw))
      assert lc.output == 0.0 and lc.bias == kept, kw  # held, not leaked: the model's lean does not change meanwhile
      for _ in range(40):
        lc.update(inp(-0.12))
      assert lc.output > 0.9 * lc.bias, kw

  def test_output_leaves_near_the_pushed_line_or_edge(self):
    for kw in ({"left_y": -1.6, "right_y": 1.0}, {"right_edge_y": 1.4}):
      lc = learned()
      for _ in range(40):
        lc.update(inp(-0.12, **kw))
      assert lc.output == 0.0, kw

  def test_inside_of_a_bend_fades_before_the_outside(self):
    k = 1.5e-3  # past INSIDE_FADE, short of OUTSIDE_FADE
    for field in ("model_curvature", "lane_curvature"):  # steering into it now, or seeing it ahead
      right = learned()
      left = learned()
      for _ in range(40):
        right.update(inp(-0.12, **{field: +k}))  # right bend: a rightward bias pushes inside
        left.update(inp(-0.12, **{field: -k}))
      assert right.output == 0.0 and left.output > 0.9 * left.bias, field

  def test_lane_curvature_sign(self):
    x = [0.0, 10.0, 20.0, 30.0, 40.0, 50.0]
    bend_right = [0.5 * 1e-3 * xi ** 2 for xi in x]  # the lane centre moves right as it goes: + right
    k = B.lane_curvature([y - 1.4 for y in bend_right], [y + 1.4 for y in bend_right], x)
    assert k > 0 and abs(k - 1e-3) < 1e-4
    assert math.isnan(B.lane_curvature([0.0], [0.0], [0.0]))

  def test_each_curvature_fades_on_its_own(self):
    # rightward bias; the model steers left hard (outside, below OUTSIDE_FADE) while the lane bends right ahead
    lc = learned()
    for _ in range(40):
      lc.update(inp(-0.12, model_curvature=-1.8e-3, lane_curvature=+1.5e-3))
    assert lc.output == 0.0

  def test_jumped_frames_still_take_room_away(self):
    lc = learned()
    assert lc.output > 0.0
    for n in range(40):  # a lane split: confident lines alternate, the right one 1.0 m away every other frame
      lc.update(inp(+0.40) if n % 2 == 0 else inp(-0.12))
    assert lc.output == 0.0

  def test_long_lapse_leaks_to_zero(self):
    lc = learned()
    for _ in range(int(80 / B.DT)):
      lc.update(inp(-0.12, model_curvature=5e-3))
    assert abs(lc.bias) < 0.01 * B.BIAS_MAX and lc.output == 0.0

  def test_low_speed_output_fades(self):
    lc = learned()
    for _ in range(40):
      lc.update(inp(-0.12, v=5.5))
    assert lc.output == 0.0


class FakeParams:
  def __init__(self, on: bool):
    self.on = on

  def get_bool(self, key):
    assert key == B.PARAM
    return self.on


def model_msg(offset=-0.12):
  line = lambda y: SimpleNamespace(x=[0.0, 20.0, 40.0, 60.0], y=[y] * 4)  # noqa: E731
  return SimpleNamespace(laneLines=[line(-3.0), line(-LANE / 2 - offset), line(LANE / 2 - offset), line(3.0)],
                         laneLineProbs=[0.5, 0.95, 0.95, 0.5], roadEdges=[line(-5.0), line(5.0)],
                         meta=SimpleNamespace(laneChangeState=0), action=SimpleNamespace(desiredCurvature=0.0))


class TestHook(unittest.TestCase):
  def run_hook(self, fingerprint, on, lat_active=True, n=400):
    hook = LaneCenterBiasHook(SimpleNamespace(carFingerprint=fingerprint), FakeParams(on))
    sm = {'modelV2': model_msg()}
    cs = SimpleNamespace(vEgo=15.0, steeringPressed=False, leftBlinker=False, rightBlinker=False)

    class SM:
      updated = {'modelV2': True}
      valid = {'modelV2': True}

      def __getitem__(self, k):
        return sm[k]
    out = 0.0
    for _ in range(n):
      out = hook.update(SM(), cs, lat_active)
    return out

  def test_ioniq9_on(self):
    assert self.run_hook("HYUNDAI_IONIQ_9", True) > 0.0

  def test_hook_inputs_from_a_message(self):
    from openpilot.oniq.lanecenter.bias_hook import inputs
    cs = SimpleNamespace(vEgo=15.0, steeringPressed=False, leftBlinker=False, rightBlinker=True)
    i = inputs(model_msg(-0.12), cs, True)
    assert abs(-(i.left_y + i.right_y) / 2 - (-0.12)) < 1e-9 and i.blinker and not i.lane_change
    assert i.lane_curvature == 0.0 and i.right_edge_y == 5.0

  def test_stale_model_drops_the_output(self):
    hook = LaneCenterBiasHook(SimpleNamespace(carFingerprint="HYUNDAI_IONIQ_9"), FakeParams(True))
    msg = {'modelV2': model_msg()}
    cs = SimpleNamespace(vEgo=15.0, steeringPressed=False, leftBlinker=False, rightBlinker=False)

    class SM:
      updated = {'modelV2': True}
      valid = {'modelV2': True}

      def __getitem__(self, k):
        return msg[k]
    sm = SM()
    for _ in range(400):
      out = hook.update(sm, cs, True)
    assert out > 0.0
    sm.updated = {'modelV2': False}
    for _ in range(30):
      out = hook.update(sm, cs, True)
    assert out == 0.0

  def test_maneuver_plan_suspends_until_fresh_lines(self):
    hook = LaneCenterBiasHook(SimpleNamespace(carFingerprint="HYUNDAI_IONIQ_9"), FakeParams(True))
    msg = {'modelV2': model_msg()}
    cs = SimpleNamespace(vEgo=15.0, steeringPressed=False, leftBlinker=False, rightBlinker=False)

    class SM:
      updated = {'modelV2': True}
      valid = {'modelV2': True}

      def __getitem__(self, k):
        return msg[k]
    sm = SM()
    for _ in range(400):
      hook.update(sm, cs, True)
    assert hook.bias.output > 0.0 and hook.bias.bias > 0.0
    hook.suspend()
    sm.updated = {'modelV2': False}
    assert hook.update(sm, cs, True) == 0.0  # back on the model branch, no fresh frame yet
    msg['modelV2'] = model_msg(-0.12)
    msg['modelV2'].laneLineProbs = [0.5, 0.2, 0.2, 0.5]  # a fresh frame without usable lines
    sm.updated = {'modelV2': True}
    assert hook.update(sm, cs, True) == 0.0

  def test_other_car_setting_off_or_inactive_is_zero(self):
    assert self.run_hook("HYUNDAI_IONIQ_5", True) == 0.0
    assert self.run_hook("HYUNDAI_IONIQ_9", False) == 0.0
    assert self.run_hook("HYUNDAI_IONIQ_9", True, lat_active=False) == 0.0


if __name__ == "__main__":
  unittest.main()
