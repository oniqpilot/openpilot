"""OniqLaneChangeWait: a blocked request keeps its lamp, waits for its gap and goes by itself only when that is safe to know."""
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest

from openpilot.cereal import custom, log
from openpilot.common.params import Params
from openpilot.oniq.blinker.piggyback import PARAM_MODE, BlinkerPiggyback
from openpilot.oniq.blinker.tests import test_drive as drive_tests
from openpilot.oniq.blinker.tests.test_drive import STEP, FakeParams, can_list, ioniq9_params, lever_frame, panda
from openpilot.oniq.blinker.triggers import LEFT, NONE, RIGHT
from openpilot.oniq.ko.event_texts import LANE_WAIT_TEXTS
from openpilot.oniq.lanechange.cancel import LeverVeto
from openpilot.oniq.lanechange.lever import COUNTER_PUSH_FRAMES, GAP_CLEAR_NS, NO_LANE_FRAMES, PARAM_WAIT, LeverDesireHelper
from openpilot.oniq.lanechange.tests.test_lever import OFF, PRE, STARTING, UNSEEN, cs
from openpilot.oniq.lanechange.tests.test_side import FRAME, V, corner, lane_model, radar
from openpilot.selfdrive.selfdrived.events import ET, EVENTS

CLEAR = GAP_CLEAR_NS // FRAME  # frames
OUTWAIT = 160  # frames, 8 s: the time the user chose, so not read from the code
ONE_TOUCH, TAKEOVER = 92, 40   # frames the driver's lamp flashes, and until card takes it over (blinker/drive.py)
BESIDE = corner((0., 3.8, 0.))


class Car:
  """The helper with a driver who taps the lever and card's lamp: taken over 2 s after the tap while it is wanted, and hidden from carState."""

  def __init__(self, wait=True, card_lamp=True, side=LEFT):
    self.side = side
    self.dh = LeverDesireHelper(need_torque=0, lever_min_kph=20., side_data_required=True, wait=wait)
    self.now, self.tapped, self.card_lamp, self.states = 1_000_000_000, -1000, card_lamp, []
    self.cancel = 0
    self.step(20)

  def tap(self):
    self.tapped = 0
    return self

  def step(self, n=1, *, corner=corner(), radar=radar(), v=V, lat=True, m=None, blue=False, navi=None, bit=False, infers=True, **state):  # noqa: B008
    for _ in range(n):
      self.now += FRAME
      self.tapped += 1
      wanted = self.dh.wait_side != NONE or self.dh.lane_change_state == STARTING
      held = self.card_lamp and wanted and self.tapped > TAKEOVER
      lamp, left = 0 < self.tapped <= ONE_TOUCH and not held, self.side == LEFT
      if bit:
        state["lbsd" if left else "rbsd"] = True
      c = cs(v=v, left=lamp and left, right=lamp and not left, **{k: s for k, s in state.items() if k != "brake"})
      c.brakePressed = state.get("brake", False)
      lever = NS(sampleNs=self.now, cancelLeftNs=self.cancel, cancelRightNs=0, paintSampleNs=self.now, leftPaintColor=3 if blue else 1,
                 rightPaintColor=1, leftDashed=False, heldLamp=self.side if held else NONE)
      if navi is not None:
        navi.ts = self.now
      kw = {"radar": radar, "corner": corner, "navi": navi}
      self.dh.before_inference(c, lever, self.now, lateral_active=lat, **kw)
      if infers:
        self.dh.update(c, lat, float(self.dh.lane_change_state == STARTING), lane_model() if m is None else m, now_ns=self.now, **kw)
      self.states.append(self.dh.lane_change_state)
    return self.dh.lane_change_state

  def waits(self, n, **kw):
    return all(self.step(1, **kw) == PRE and self.dh.wait_side == self.side for _ in range(n))

  def leaves(self, v=V):
    """the car beside us drives off ahead"""
    for x in (1., 2.5, 4., 5.5, 7., 8.5, 10., 11.5):
      self.step(3, corner=corner((x, 3.8, 8.)), v=v)


def blocked(frames=ONE_TOUCH + 20, **kw):
  car = Car(**kw).tap()
  car.step(frames, corner=BESIDE)
  return car


def test_default_off_and_only_with_side_data():
  assert Params().get_default_value(PARAM_WAIT) is False
  Params().put_bool(PARAM_WAIT, True, block=True)
  assert LeverDesireHelper(side_data_required=True).keep_waiting
  assert not LeverDesireHelper(side_data_required=False).keep_waiting
  Params().remove(PARAM_WAIT)
  assert not LeverDesireHelper(side_data_required=True).keep_waiting


def test_off_the_request_ends_with_the_one_touch():
  car = Car(wait=False).tap()
  for _ in range(ONE_TOUCH):
    assert car.step(corner=BESIDE) == PRE and car.dh.wait_side == NONE and not car.dh.make_room
  assert car.step(corner=BESIDE) == OFF
  car.leaves()
  assert car.step(CLEAR + 40) == OFF


def test_waits_past_the_one_touch_and_goes_once_the_lane_stays_clear():
  car = Car().tap()
  assert car.waits(1, corner=BESIDE)
  assert car.waits(ONE_TOUCH + 20, corner=BESIDE) and car.dh.make_room
  car.leaves()
  assert not car.dh.make_room
  left = next(i for i in range(CLEAR + 1) if car.step() == STARTING)
  assert left > CLEAR - 25  # the clear time starts while the car is still pulling away
  assert car.step(30) == STARTING and car.dh.wait_side == NONE  # its lamp is now the running change's


def no_lane():
  m = lane_model()
  m.roadEdges[0].y = [-2.6] * len(m.roadEdges[0].y)
  m.laneLineProbs[0] = 0.
  return m


def turn_left():
  return NS(enabled=True, error="", guidance=NS(valid=True, state=1), ts=0, nextTurn=NS(valid=True, direction="left", distance=90.))


@pytest.mark.parametrize("why", [{"m": no_lane()}, {"blue": True}, {"navi": turn_left()}], ids=["no lane", "blue line", "guided turn"])
def test_does_not_wait_or_slow_down_where_a_gap_would_not_help(why):
  car = Car()
  car.step(NO_LANE_FRAMES, **why)
  car.tap()
  for _ in range(ONE_TOUCH):
    assert car.step(corner=BESIDE, **why) == PRE and car.dh.wait_side == NONE and not car.dh.make_room
  assert car.step(corner=BESIDE, **why) == OFF


def test_a_car_that_hides_the_lines_of_its_lane_does_not_end_the_wait():
  car = Car().tap()
  assert car.waits(10, corner=BESIDE)
  assert car.waits(ONE_TOUCH, corner=BESIDE, m=no_lane())
  car.leaves()
  assert car.step(CLEAR) == STARTING


def test_a_car_that_shows_up_starts_the_clear_time_again():
  car = blocked(60)
  car.leaves()
  car.step(CLEAR // 2)
  assert car.waits(4, lbsd=True)
  assert STARTING not in car.states
  car.leaves()
  assert car.waits(CLEAR - 25)


@pytest.mark.parametrize("v", [25 / 3.6, 75 / 3.6])
def test_outside_its_speeds_only_the_driver_starts_it(v):
  car = Car().tap()
  car.step(60, corner=BESIDE, v=v)
  car.leaves(v)
  assert car.waits(CLEAR + 10, v=v) and car.dh.ask_again
  assert car.tap().step(2, v=v) == STARTING


def test_a_car_that_only_vanished_needs_a_new_tap():
  car = Car().tap()
  car.step(60, lbsd=True)
  assert car.waits(UNSEEN + CLEAR // 3) and car.dh.ask_again
  assert car.tap().step(2) == STARTING


def bit_out(lit=20, limit_s=10, **kw):
  """The blind-spot bit is lit from the tap on and has just gone out; nothing else saw that car."""
  car = Car(**kw).tap()
  car.dh.bsm_wait_sec = limit_s
  car.step(lit, bit=True)
  return car


@pytest.mark.parametrize("side", [LEFT, RIGHT])
def test_outwaits_the_blind_spot_bit(side):
  # user 2026-12-24: 8 s after it was last lit
  car = bit_out(side=side)
  assert car.waits(OUTWAIT - 1) and not car.dh.ask_again
  assert car.step() == STARTING
  assert car.dh.desire == (log.Desire.laneChangeLeft if side == LEFT else log.Desire.laneChangeRight)
  assert car.step(10) == STARTING


def test_says_signal_again_only_when_it_will_not_go_by_itself():
  car = bit_out(lit=41)  # the 8 s would end after the request
  assert car.waits(UNSEEN + 2) and car.dh.ask_again
  assert car.tap().step(2) == STARTING
  car = bit_out(lit=39)
  assert car.waits(UNSEEN + 2) and not car.dh.ask_again


@pytest.mark.parametrize("side", [LEFT, RIGHT])
def test_the_bit_back_at_7_9_s_starts_the_8_s_again(side):
  car = bit_out(side=side, limit_s=30)
  assert car.waits(OUTWAIT - 2)
  assert car.waits(1, bit=True)
  assert car.waits(OUTWAIT - 1)
  assert car.step() == STARTING


@pytest.mark.parametrize("side", [LEFT, RIGHT])
def test_a_car_unseen_for_5_5_s_comes_back(side):
  # 2026-12-24 11:16:53
  car = bit_out(side=side, limit_s=30)
  assert car.waits(110)
  back = corner((3., 3.8 if side == LEFT else -3.8, 0.5))
  assert car.waits(60, corner=back)
  assert car.waits(OUTWAIT + 80)  # that one had a place and only vanished: not without the driver
  assert car.dh.ask_again and car.tap().step(2) == STARTING


@pytest.mark.parametrize("side", [LEFT, RIGHT])
def test_a_car_seen_leaving_starts_the_8_s_again(side):
  # Codex wait r3: not lost, so only its sighting holds the start back
  car = bit_out(side=side, limit_s=30)
  assert car.waits(90)
  for x in (3., 3.5, 4., 4.5, 5., 5.5):  # at 5.5 m it no longer blocks: that is it driving off, the last we need of it
    assert car.waits(1, corner=corner((x, 3.8 if side == LEFT else -3.8, 4.)))
  assert car.waits(OUTWAIT - 1)
  assert car.step() == STARTING


def test_the_8_s_count_only_at_speeds_the_blind_spot_sensor_works_at():
  car = bit_out(limit_s=30)
  assert car.waits(150, v=24 / 3.6)
  assert car.waits(OUTWAIT - 1, v=31 / 3.6)
  assert car.step(v=31 / 3.6) == STARTING


BLIND = {"corner radars": {"corner": None}, "front radar": {"radar": None}, "camera": {"m": NS(laneLines=[], roadEdges=[], laneLineProbs=[])},
         "model": {"infers": False}}


@pytest.mark.parametrize("why", BLIND)
def test_the_8_s_need_every_sensor_all_along(why):
  car = bit_out(limit_s=30)
  assert car.waits(100)
  assert car.waits(4, **BLIND[why])  # 0.2 s without it
  assert car.waits(OUTWAIT - 1)
  assert STARTING in (car.step(), car.step())  # a frame later after the model: the one before was too old then


@pytest.mark.parametrize("end", [{"brake": True}, {"pressed": True, "torque": -300.}, {"lat": False}, {"v": 15 / 3.6}])
def test_what_ends_it_while_it_outwaits_the_bit(end):
  car = bit_out()
  assert car.waits(120)
  assert car.step(COUNTER_PUSH_FRAMES, **end) == OFF
  assert car.step(OUTWAIT) == OFF and STARTING not in car.states


def test_outside_its_speeds_it_does_not_outwait_the_bit():
  car = bit_out()
  assert car.waits(OUTWAIT + 10, v=75 / 3.6) and car.dh.ask_again


def test_with_the_setting_off_a_held_lever_does_not_outwait_the_bit():
  car = bit_out(wait=False, limit_s=30)
  for _ in range(OUTWAIT + 100):
    car.tapped = 10  # the driver holds the lever
    assert car.step() == PRE and not car.dh.ask_again


def test_a_tap_while_blocked_starts_nothing():
  car = blocked()
  car.tap()
  assert car.waits(ONE_TOUCH, corner=BESIDE)


@pytest.mark.parametrize("end", [{"brake": True}, {"pressed": True, "torque": -300.}, {"lat": False}, {"v": 15 / 3.6}, "other side", "lamp out"])
def test_what_ends_it(end):
  car = blocked()
  assert car.dh.wait_side == LEFT
  if end == "other side":
    car.cancel = car.now + 1
    end = {}
  elif end == "lamp out":  # card gave the lamp up: a fault, or it never lit
    car.card_lamp = False
    end = {}
  assert car.step(COUNTER_PUSH_FRAMES, corner=BESIDE, **end) == OFF
  car.leaves()
  assert car.step(CLEAR + 40) == OFF and STARTING not in car.states  # nor does the lane coming free start it again


@pytest.mark.parametrize("brake", [1, 5])
def test_a_tap_made_while_braking_is_not_kept(brake):
  # Codex wait r1: tap, neighbour and brake in one frame, then the brake is let go
  car = Car().tap()
  car.step(brake, corner=BESIDE, brake=True)
  car.step(20, corner=BESIDE)
  assert car.dh.wait_side == NONE
  car.leaves()
  assert car.step(CLEAR + 40) == OFF and STARTING not in car.states


def test_torque_against_a_plain_start_with_the_setting_off():
  # Codex wait r2: the same veto, for every lever start. The model gets nothing while it is not clear whether the push is held
  car = Car(wait=False).tap()
  assert car.step(2) == STARTING
  for _ in range(COUNTER_PUSH_FRAMES):
    car.now += FRAME
    against = cs(v=V, left=True, pressed=True, torque=-300.)
    car.dh.before_inference(against, None, car.now, radar=radar(), corner=corner())
    assert car.dh.desire == log.Desire.none
    car.dh.update(against, True, 0., lane_model(), now_ns=car.now, radar=radar(), corner=corner())
    assert car.dh.lane_change_state != STARTING
  assert car.dh.lane_change_state == OFF
  assert car.step(CLEAR) == OFF


def test_torque_against_it_before_the_model_took_the_start():
  # Codex wait r1: the kept request starts, and the next carState already has the driver steering against it
  car = blocked()
  car.leaves()
  while car.step() != STARTING:
    pass
  assert car.dh.desire == log.Desire.laneChangeLeft
  against = {"pressed": True, "torque": -300.}
  car.states.clear()
  assert car.step(COUNTER_PUSH_FRAMES, **against) == OFF and STARTING not in car.states and car.dh.wait_side == NONE
  assert car.step(CLEAR) == OFF


def test_a_rebound_before_the_model_took_the_start_only_delays_it():
  car = blocked()
  car.leaves()
  while car.step() != STARTING:
    pass
  car.states.clear()
  assert car.step(COUNTER_PUSH_FRAMES - 1, pressed=True, torque=-300.) == PRE and STARTING not in car.states
  assert car.dh.wait_side == LEFT
  assert car.step(2) == STARTING


def test_the_setting_is_read_once_a_drive():
  # Codex wait r1: the planner reads it only at the start as well
  params = Params()
  params.put_bool(PARAM_WAIT, False, block=True)
  before = LeverDesireHelper(side_data_required=True)
  params.put_bool(PARAM_WAIT, True, block=True)
  after = LeverDesireHelper(side_data_required=True)
  params.put_bool(PARAM_WAIT, False, block=True)
  for dh in (before, after):
    dh._refresh_settings()
  assert not before.keep_waiting and after.keep_waiting
  params.remove(PARAM_WAIT)


def test_without_cards_lamp_it_is_part_1():
  car = blocked(ONE_TOUCH, card_lamp=False)
  assert car.step(2, corner=BESIDE) == OFF


def test_time_limit():
  car = blocked(1)
  assert car.waits(car.dh.bsm_wait_sec * 20 - 5, corner=BESIDE)
  assert car.step(10, corner=BESIDE) == OFF
  car.leaves()
  assert car.step(CLEAR + 40) == OFF


def test_a_neighbour_falling_back_is_not_slowed_for():
  car = Car().tap()
  car.step(5, corner=corner((1., 3.8, -4.)))
  assert car.dh.wait_side == LEFT and not car.dh.make_room


class TestWithCard:
  """The whole loop with card's real lamp owner at 100 Hz: gate -> want -> lamp taken over and hidden -> oniqLever.heldLamp -> the request lives on."""

  def drive(self, dark_s):
    """seconds from the tap to (the request's end or None, the start or None); the car beside us leaves at 6 s"""
    bp = BlinkerPiggyback(ioniq9_params(), FakeParams(**{PARAM_MODE: 2}))
    veto, obs, car = LeverVeto(), drive_tests.TestObserve(), Car()
    t0 = t = 10_000_000_000
    ended = started = None
    for i in range(1800):
      t += STEP
      el = (t - t0) / 1e9 - 3.  # the lever has been quiet for 3 s before the tap
      ours = bp.blink == 3 and el > 4.6 + dark_s  # after the one-touch the lamp is dark for a moment before ours flashes
      frames = [(0x3C1, lever_frame(left=0 <= el < .2, tap_left=0 <= el < .2), 0)] if i % 20 == 0 else []
      c = obs.cs(left=.15 < el < 4.6 or ours)
      wants = [car.dh.wait_side - 1] if car.dh.wait_side else [0] if car.dh.lane_change_state == STARTING else []
      sm = obs.wants_sm(wants, t)
      bp.observe(c, can_list(frames), obs.SM(panda(), t=t), wants_sm=sm, now=t)
      veto.observe([(t, frames)])
      veto.hold_lamp(bp.held)
      if i % 5:
        continue
      c.vEgo = V
      x = max(0., (el - 6.) * 8.)
      kw = {"radar": radar(), "corner": corner((x, 3.8, 8. if x else 0.)) if x < 14. else corner()}
      car.dh.before_inference(c, veto.state, t, **kw)
      car.dh.update(c, True, float(car.dh.lane_change_state == STARTING), lane_model(), now_ns=t, **kw)
      if el > .5 and ended is None and car.dh.lane_change_state == OFF:
        ended = el
      if started is None and car.dh.lane_change_state == STARTING:
        started = el
    return ended, started

  def test_the_lamp_is_kept_and_the_change_goes(self):
    ended, started = self.drive(dark_s=0.8)  # 1.3 s without a flash, the longest in our logs
    assert ended is None and started is not None and 9. < started < 10.5

  def test_a_lamp_that_stays_dark_ends_it(self):
    ended, started = self.drive(dark_s=60.)
    assert started is None and ended is not None and ended < 7.


@pytest.mark.parametrize("gate, text", [({}, "Next Lane Not Clear"), ({"waitSide": 1}, "Waiting for a Gap"),
                                       ({"waitSide": 255}, "Next Lane Not Clear"),
                                       ({"waitSide": 1, "askAgain": True}, "Signal Again to Go")])
def test_the_screen_says_which(gate, text):
  for known in (True, False):
    sm = MagicMock(alive={"oniqLaneGate": known}, valid={"oniqLaneGate": True})
    sm.__getitem__.return_value = custom.OniqLaneGate.new_message(**gate)
    alert = EVENTS[log.OnroadEvent.EventName.laneChangeBlocked][ET.WARNING](None, None, sm, True, 0, None)
    assert alert.alert_text_1 == (text if known else "Next Lane Not Clear")
    assert alert.alert_text_1 in LANE_WAIT_TEXTS and len(LANE_WAIT_TEXTS) == 3
