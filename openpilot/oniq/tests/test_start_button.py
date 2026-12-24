"""RES at a standstill: the presses card counts, and the start in the real planner."""
import itertools
import time
from types import SimpleNamespace as NS
import unittest

from opendbc.car.hyundai.values import CAR
from opendbc.car.structs import car
from openpilot.common.params import Params
from openpilot.oniq import start_button
from openpilot.oniq.closeup.test_planner import CP, DT, frame
from openpilot.oniq.start_button import Around, ButtonType, Crossing, Phase, StartButton, StartPress, is_attentive
from openpilot.selfdrive.car.cruise import VCruiseHelper
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState
from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner

RES, SET = ButtonType.accelCruise, ButtonType.decelCruise


class Wheel:
  """The real set speed logic and StartPress, one carState after the other, as in card."""
  def __init__(self, kph=70.0):
    self.helper, self.press = VCruiseHelper(NS(**vars(CP), pcmCruise=False)), StartPress()
    self.helper.v_cruise_kph = self.helper.v_cruise_cluster_kph = kph
    self.run()

  def run(self, frames=1, buttons=(), enabled=True, **state):
    for i in range(frames):
      events = [car.CarState.ButtonEvent.new_message(type=b, pressed=p) for b, p in buttons] if i == 0 else []
      cs = NS(**{'standstill': True, 'vEgo': 0.0, 'gasPressed': False, 'brakePressed': False, **state},
              buttonEvents=events, cruiseState=NS(available=True, standstill=False, speed=0.0, speedCluster=0.0))
      self.helper.update_v_cruise(cs, enabled, True)
      self.press.update(self.helper, cs, enabled)

  def tap(self, button=RES, held=15, release=None, **state):
    self.run(held, [(button, True)], **state)
    self.run(1, [(button, False)], **{**state, **(release or {})})
    return self.press.count


class TestStartPress(unittest.TestCase):
  def test_a_short_press_counts_and_leaves_the_set_speed(self):
    w = Wheel()
    self.assertEqual([w.tap(), w.tap(held=2), w.tap(held=45)], [1, 2, 3])
    self.assertEqual((w.helper.v_cruise_kph, w.helper.v_cruise_cluster_kph), (70.0, 70.0))

  def test_other_presses_do_what_they_did(self):
    for how, count, kph in (({'held': 60}, 0, None), ({'button': SET}, 0, 69.0), ({'standstill': False, 'vEgo': 5.0}, 0, 71.0),
                            ({'brakePressed': True}, 0, 71.0), ({'release': {'standstill': False, 'vEgo': 0.5}}, 0, 71.0)):
      with self.subTest(how):
        w, plain = Wheel(), Wheel()
        plain.press.update = lambda *a: None
        self.assertEqual(w.tap(**how), count)
        plain.tap(**how)
        self.assertEqual(w.helper.v_cruise_kph, plain.helper.v_cruise_kph)
        if kph is not None:
          self.assertEqual(w.helper.v_cruise_kph, kph)

  def test_the_press_that_switches_openpilot_on_is_not_a_start(self):
    w = Wheel()
    w.run(10, [(RES, True)], enabled=False)
    w.run(1, [(RES, False)], enabled=True)
    self.assertEqual(w.press.count, 0)
    self.assertEqual(w.tap(), 1)


class Road:
  """The real planner on a car that answers its request 0.3 s later and rolls off with a jump, as recorded."""
  def __init__(self, model=lambda road: -0.1):
    self.model = model
    self.on, self.off = LongitudinalPlanner(CP), LongitudinalPlanner(CP)
    self.on.close_up = self.off.close_up = None
    self.around = {'presses': 0, 'attentive': True, 'points': (), 'corners': ()}
    self.on.start_button = StartButton(lambda: Around(**self.around))
    self.k = self.free = 0
    self.v = self.a = self.way = 0.0
    self.asked, self.stop = [-2.0]*6, True
    self.scene = lambda sm: None
    self.log = []

  @property
  def phase(self):
    return self.on.start_button.phase

  def step(self, seconds=DT):
    for _ in range(round(seconds/DT)):
      sm = frame(self.k, self.v, 100.0)
      sm['radarState'].leadOne = sm['radarState'].leadTwo
      sm['modelV2'].leadsV3[0].prob = 0.0
      action = sm['modelV2'].action
      action.desiredAcceleration = self.model(self)
      action.shouldStop = self.v < 0.3 and action.desiredAcceleration < 0.1
      sm['controlsState'].longControlState = LongCtrlState.stopping if self.stop else LongCtrlState.pid
      self.scene(sm)
      for planner in (self.on, self.off):
        planner.update(sm)
      self.stop = self.on.published_should_stop
      self.asked.append(max(-2.0, min(self.asked[-1], 0.0) - DT) if self.stop else self.on.published_a_target)
      self.free = 0 if self.stop and self.v < 0.02 else self.free + 1
      self.v *= self.free > 0
      t = self.free*DT - 1.0
      self.a = 0.0 if t < 0 else self.asked[-7] + 0.1 + 2.718**(-t/0.6)
      self.v = max(0.0, self.v + self.a*DT)
      self.way += self.v*DT
      self.k += 1
      self.log.append((self.v, self.asked[-1], self.phase))
    return self

  def press(self, seconds=DT):
    self.around['presses'] += 1
    return self.step(seconds)


def goes(road):
  return -0.1 if road.v < 0.3 else 0.8


class TestStartButton(unittest.TestCase):
  def test_the_model_agrees_and_drives_on(self):
    r = Road(goes).step(1.0)
    r.press(6.0)
    self.assertEqual(r.phase, Phase.wait)
    self.assertGreater(r.v, 3.0)
    self.assertIsNone(r.on.start_plan)
    asked = [a for _, a, p in r.log if p in (Phase.go, Phase.hand)]
    self.assertLessEqual(max(abs(b - a) for a, b in itertools.pairwise(asked)), start_button.JERK*DT + 1e-6)

  def test_the_model_wants_to_stay_and_the_car_stops_again(self):
    for answer in (-0.1, -0.4, 0.1):
      with self.subTest(answer):
        r = Road(lambda road, answer=answer: answer if road.v > 0.3 else -0.1).step(1.0)
        r.press(8.0)
        self.assertGreater(r.way, 0.5)
        self.assertLess(r.way, 3.5)
        self.assertEqual((r.v, r.phase, r.on.published_should_stop), (0.0, Phase.wait, True))
        way = r.way
        r.step(5.0)
        self.assertEqual(r.way, way)  # one press, one start
        r.press(3.0)
        self.assertGreater(r.way, way)

  def test_the_model_changes_its_mind_while_it_takes_over(self):
    r = Road(goes).step(1.0)
    r.press()
    while r.phase != Phase.hand:
      r.step()
    r.model = lambda road: -0.1
    r.step(6.0)
    self.assertEqual((r.v, r.phase), (0.0, Phase.wait))

  def test_what_blocks_a_start(self):
    def lead(sm):
      sm['radarState'].leadOne = NS(**{**vars(sm['radarState'].leadOne), 'present': True, 'status': True, 'radar': True, 'dRel': 20.0})

    def camera(sm):
      sm['modelV2'].leadsV3[0].prob, sm['modelV2'].leadsV3[0].x = 0.9, [15.0]*6

    def brake(sm):
      sm['carState'].brakePressed = True

    def old(sm):
      sm.valid = {**sm.valid, 'radarState': False}

    cases = {'lead': {'scene': lead}, 'camera': {'scene': camera}, 'brake': {'scene': brake}, 'radar': {'scene': old},
             'driver': {'around': {'attentive': False}}, 'no_tracks': {'around': {'points': None}},
             'ahead': {'around': {'points': ((7, 6.0, -1.0),)}},
             'corner': {'around': {'corners': ((2.0, 1.0),)}}}
    for name, how in cases.items():
      with self.subTest(name):
        r = Road(goes)
        r.around.update(how.get('around', {}))
        r.scene = how.get('scene', r.scene)
        r.step(1.5).press(3.0)
        self.assertEqual((r.way, r.phase), (0.0, Phase.wait))
        r.scene = lambda sm: None
        r.around.update(attentive=True, points=(), corners=())
        self.assertEqual(r.step(3.0).way, 0.0)  # a refused press is forgotten

  def test_a_glance_at_the_button_does_not_block(self):
    r = Road(goes).step(1.0)
    r.around['attentive'] = False
    r.step(0.5).press(3.0)
    self.assertGreater(r.way, 1.0)

  def test_closing_up_goes_first(self):
    r = Road(goes).step(1.0)
    r.on.close_up = NS(update=lambda *a: start_button.Plan(0.1, False))
    r.press(0.2)
    self.assertEqual((r.phase, r.on.published_a_target), (Phase.wait, 0.1))

  def test_it_starts_only_from_rest(self):
    r = Road(goes).step(1.0)
    r.v = 1.0
    r.press()
    self.assertEqual(r.phase, Phase.wait)

  def test_one_yes_or_a_yes_below_walking_pace_is_not_enough(self):
    for name, model in (('one frame', lambda road: 0.8 if 0.8 <= road.v < 0.83 else -0.1), ('slow', lambda road: 0.8 if 0.1 < road.v < 0.78 else 0.0)):
      with self.subTest(name):
        r = Road(model).step(1.0)
        r.press(8.0)
        self.assertNotIn(Phase.hand, [p for _, _, p in r.log])
        self.assertEqual(r.v, 0.0)

  def test_a_slow_car_gives_up_after_the_distance(self):
    r = Road(lambda road: 0.0).step(1.0)
    r.press()
    while r.phase == Phase.go and r.k < 400:
      r.v = min(r.v, 0.6)
      r.step()
    self.assertEqual(r.phase, Phase.halt)
    self.assertLess(r.on.start_button.way, start_button.GIVE_UP_WAY + 0.7*DT)  # within a frame, at the 0.6 m/s it is held to

  def test_the_model_brakes_hard(self):
    r = Road(goes).step(1.0)
    r.press()
    while r.v < 0.5:
      r.step()
    r.model = lambda road: -1.0
    r.step()
    self.assertEqual((r.phase, r.on.published_a_target), (Phase.halt, start_button.FIRM))

  def test_something_steps_in(self):
    r = Road(goes).step(1.0)
    r.press()
    while r.v < 0.7:
      r.step()
    r.around['points'] = ((9, 5.0, 0.5),)
    way = r.way
    r.step()
    self.assertEqual((r.on.published_a_target, r.phase), (start_button.FIRM, Phase.halt))
    r.around['points'] = ()  # it does not go on by itself
    r.step(4.0)
    self.assertEqual((r.v, r.phase), (0.0, Phase.wait))
    self.assertLess(r.way - way, 1.0)

  def test_a_car_far_ahead_is_left_to_openpilot(self):
    r = Road(goes).step(1.0)
    r.press()
    while r.v < 0.5:
      r.step()
    r.scene = lambda sm: sm['radarState'].__dict__.update(leadOne=NS(**{**vars(sm['radarState'].leadOne), 'present': True, 'status': True, 'radar': True,
                                                                      'dRel': 30.0, 'vLead': 5.0, 'vLeadK': 5.0, 'vRel': 4.5}))
    r.step(3.0)
    self.assertGreaterEqual(min(a for _, a, _ in r.log[-60:]), 0.0)
    self.assertEqual(r.phase, Phase.wait)

  def test_a_pedal_ends_it_at_once(self):
    for pedal in ('gasPressed', 'brakePressed'):
      with self.subTest(pedal):
        r = Road(goes).step(1.0)
        r.press(1.5)
        r.scene = lambda sm, pedal=pedal: setattr(sm['carState'], pedal, True)
        r.step()
        self.assertEqual((r.phase, r.on.start_plan), (Phase.wait, None))

  def test_only_the_published_request_changes(self):
    r = Road(goes).step(1.0)
    acted = 0
    for k in range(120):
      r.press() if k == 0 else r.step()
      self.assertEqual((r.off.output_a_target, r.off.output_should_stop), (r.on.output_a_target, r.on.output_should_stop))
      if r.on.start_plan is None:
        self.assertEqual((r.off.published_a_target, r.off.published_should_stop), (r.on.published_a_target, r.on.published_should_stop))
      else:
        acted += 1
    self.assertGreater(acted, 20)

  def test_presses_before_the_first_look_and_a_restarted_card(self):
    r = Road(goes)
    r.around['presses'] = 5
    self.assertEqual(r.step(3.0).way, 0.0)
    r.around['presses'] = None
    self.assertEqual(r.step(1.0).way, 0.0)
    r.around['presses'] = 0
    self.assertEqual(r.step(3.0).way, 0.0)


class TestCrossing(unittest.TestCase):
  def test_a_car_on_its_way_across_counts_before_it_is_in_front(self):
    for y0, speed, hit in ((8.0, -3.0, True), (-8.0, 3.0, True), (8.0, 3.0, False), (8.0, 0.0, False), (14.0, -1.0, False)):
      with self.subTest(y0=y0, speed=speed):
        c, near = Crossing(), None
        for k in range(12):
          near = c.update(((1, 9.0, y0 + speed*k*DT),), k*DT)
        self.assertEqual(near is not None, hit)


class TestSetting(unittest.TestCase):
  def setUp(self):
    self.params = Params()
    self.addCleanup(self.params.remove, start_button.PARAM)

  def test_off_by_default_and_only_for_this_car(self):
    self.assertEqual(self.params.get_default_value(start_button.PARAM), False)
    self.params.remove(start_button.PARAM)
    self.assertIsNone(StartPress.create(CP))
    self.assertIsNone(LongitudinalPlanner(CP).start_button)
    self.params.put_bool(start_button.PARAM, True, block=True)
    self.assertIsNotNone(StartPress.create(CP))
    self.assertIsNone(StartPress.create(NS(**{**vars(CP), 'openpilotLongitudinalControl': False})))
    self.assertIsNone(StartPress.create(NS(**{**vars(CP), 'carFingerprint': CAR.HYUNDAI_IONIQ_5})))

  def test_the_messages(self):
    from openpilot.cereal import messaging
    steering, monitoring = messaging.new_message('oniqSteering', valid=True), messaging.new_message('driverMonitoringState', valid=True)
    steering.oniqSteering.startPress = 3
    self.assertEqual(steering.as_reader().oniqSteering.startPress, 3)
    state = monitoring.driverMonitoringState
    state.activePolicy = 'vision'
    self.assertFalse(is_attentive(state))  # no face
    state.visionPolicyState.faceDetected = True
    self.assertTrue(is_attentive(state))
    state.visionPolicyState.isDistracted = True
    self.assertFalse(is_attentive(state))
    state.activePolicy = 'wheeltouch'
    self.assertTrue(is_attentive(state))
    state.alertLevel = 'one'
    self.assertFalse(is_attentive(state))
    self.assertIsNone(start_button.around_reader()().presses)

  def test_the_reader_hears_the_real_messages(self):
    from openpilot.cereal import messaging
    services = ['oniqSteering', 'driverMonitoringState', 'radarTracks', 'oniqSide']
    read, pm = start_button.around_reader(), messaging.PubMaster(services)
    got = Around()
    for _ in range(40):
      msgs = {s: messaging.new_message(s, valid=True) for s in services}
      msgs['oniqSteering'].oniqSteering.startPress = 3
      msgs['driverMonitoringState'].driverMonitoringState.activePolicy = 'wheeltouch'
      track = msgs['radarTracks'].radarTracks.init('points', 1)[0]
      track.trackId, track.dRel, track.yRel = 7, 6.0, -1.0
      corner = msgs['oniqSide'].oniqSide.init('objects', 1)[0]
      corner.x, corner.y = 2.0, 1.0
      for s, m in msgs.items():
        pm.send(s, m)
      time.sleep(0.02)
      got = read()
      if got.presses is not None and got.points is not None and got.corners and got.attentive:
        break
    self.assertEqual(got, Around(3, True, ((7, 6.0, -1.0),), ((2.0, 1.0),)))
