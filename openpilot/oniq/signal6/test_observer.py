from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from . import green, observer, status
from .detect import boxes, crop, direction, paired
from .observer import DISPLAY_GAP_NS, SERVICE, SERVICES, SHADOW_AGE_NS, SHADOW_GAP_NS, GapWatch, Vote, display_age, healthy


class TestObserver(TestCase):
  def setUp(self):
    tmp = TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    light = patch.object(green, "PATH", Path(tmp.name)/"light")
    light.start()
    self.addCleanup(light.stop)

  def test_registered_services(self):
    import runpy
    registry = runpy.run_path(str(Path(__file__).parents[2] / 'cereal/services.py'))
    self.assertFalse(set(SERVICES) - registry['SERVICE_LIST'].keys())

  def test_drop_and_heat(self):
    for state, drops, allowed in [('ok', 0., True), ('ok', .001, False), ('overheated', 0., False), ('critical', 0., False)]:
      self.assertEqual(healthy(SimpleNamespace(thermalStatus=state), SimpleNamespace(frameDropPerc=drops)), allowed)

  def test_leaves_the_cores_while_the_gap_is_watched(self):
    class SubMaster:
      def __init__(self, services):
        self.seen, self.logMonoTime = {SERVICE: False}, {SERVICE: 0}

      def update(self, timeout):
        pass

      def __getitem__(self, service):
        return SimpleNamespace(resting=resting)
    resting = False
    gap_watch = GapWatch(True, SimpleNamespace(SubMaster=SubMaster))
    self.assertFalse(gap_watch.looking(.5))
    gap_watch.sm.seen[SERVICE], gap_watch.sm.logMonoTime[SERVICE] = True, 10*10**9
    self.assertTrue(gap_watch.looking(11.1))  # the slowest spacing of results on 2026-12-24 was 1.0 s
    self.assertFalse(gap_watch.looking(12.1))
    resting = True
    self.assertFalse(gap_watch.looking(11.1))
    self.assertFalse(GapWatch(False, None).looking(10.))

  def test_the_loop_takes_no_picture_while_the_gap_is_watched(self):
    class Stop(Exception):
      pass
    plan = SimpleNamespace(action=SimpleNamespace(desiredAcceleration=-1., shouldStop=True), frameDropPerc=0.,
                           position=SimpleNamespace(x=[0., 5.]), velocity=SimpleNamespace(x=[1., 0.]))

    for looking, expected in ((False, 'picture'), (True, 'rest')):
      class SubMaster(dict):
        def __init__(self, services, looking=looking):
          super().__init__({'modelV2': plan, 'deviceState': SimpleNamespace(thermalStatus='ok'), SERVICE: SimpleNamespace(resting=False)})
          self.seen, self.logMonoTime = {SERVICE: looking}, {SERVICE: observer.time.monotonic()*1e9}

        def update(self, timeout):
          pass

        def all_alive(self, services=None):
          return True
        all_valid = all_alive
      did = []

      def stop(what, did=did):
        did.append(what)
        raise Stop
      client = SimpleNamespace(connect=lambda wait: True, recv=lambda stop=stop: stop('picture'))
      with (patch('openpilot.cereal.messaging.SubMaster', SubMaster), patch('msgq.visionipc.VisionIpcClient', return_value=client),
            patch.object(observer, 'load_session', return_value=SimpleNamespace(outputs_meta=[])),
            patch.object(observer, 'Params', return_value=SimpleNamespace(get_bool=lambda key: key != observer.NOTICE_PARAM)),
            patch.object(observer, 'signal'), patch.object(observer.time, 'sleep', side_effect=lambda s, stop=stop: stop('rest')),
            patch.multiple(observer.os, create=True, nice=lambda n: 0, sched_setaffinity=lambda *a: None, sched_setscheduler=lambda *a: None,
                           sched_param=lambda n: None, SCHED_IDLE=5)):
        self.assertRaises(Stop, observer.run, None)
      self.assertEqual(did, [expected])

  def test_vote_deadline(self):
    for age in [-1, SHADOW_AGE_NS+1]:
      vote = Vote(SHADOW_GAP_NS)
      for i in range(2):
        self.assertFalse(vote.update(i*400_000_000, 200_000_000, SHADOW_AGE_NS, True, -2., False))
      self.assertFalse(vote.update(800_000_000, age, SHADOW_AGE_NS, True, -1., False))
      self.assertIsNone(vote.cap)
      self.assertFalse(vote.update(1_200_000_000, 200_000_000, SHADOW_AGE_NS, True, -1., False))

  def test_vote_three(self):
    vote = Vote(SHADOW_GAP_NS)
    for i in range(3):
      self.assertEqual(vote.update(i*400_000_000, 250_000_000, SHADOW_AGE_NS, True, -2.+i, False), i == 2)
    self.assertEqual(vote.cap, -2.)
    vote.update(1_200_000_000, 200_000_000, SHADOW_AGE_NS, True, -1., True)
    self.assertIsNone(vote.cap)
    self.assertFalse(vote.update(2_000_000_000, 200_000_000, SHADOW_AGE_NS, True, -1., False))
    self.assertFalse(vote.update(2_400_000_000, 200_000_000, SHADOW_AGE_NS, False, -1., False))

  def test_display_vote_survives_one_skipped_picture(self):
    for skipped, shown in ((800_000_000, True), (1_200_000_000, False)):
      vote = Vote(DISPLAY_GAP_NS)
      for capture in (0, 400_000_000):
        vote.update(capture, 350_000_000, 600_000_000, True, 0., False)
      self.assertEqual(vote.update(400_000_000 + skipped, 350_000_000, 600_000_000, True, 0., False), shown)

  def test_display_age(self):
    self.assertEqual([display_age(v) for v in (0., -.1, .29, .3, 10.)], [1_000_000_000]*3 + [600_000_000]*2)

  def observe(self, age, v, pictures=3, steps=None, news=None, state=0):
    """Run the loop on pictures that all show our light, red if not told otherwise, the next one taken once the last result is out.

    steps: camera frames before picture n, if not 8. news: what the messages say from ('result', n), read after its inference, or
    from ('picture', n), read before it is taken: a new speed, or alive=False for that one reading.
    Returns what was published and logged."""
    class Stop(Exception):
      pass
    clock, published, logged, busy = [10**10], [], [], []
    steps, news = steps or {}, dict(news or {})
    sms = {'modelV2': SimpleNamespace(action=SimpleNamespace(desiredAcceleration=-1., shouldStop=True), frameDropPerc=0.,
                                      position=SimpleNamespace(x=[0., 3.], y=[0., 0.]), velocity=SimpleNamespace(x=[1., 0.])),
           'deviceState': SimpleNamespace(thermalStatus='ok', cpuTempC=[]), 'longitudinalPlan': SimpleNamespace(aTarget=-1.),
           'extrinsicsCalibration': SimpleNamespace(rpyCalib=[0., 0., 0.], calStatus='calibrated'),
           'carState': SimpleNamespace(vEgo=v, aEgo=0., gasPressed=False, brakePressed=False, standstill=False, leftBlinker=False, rightBlinker=False)}

    class SubMaster(dict):
      def __init__(self, services):
        super().__init__(sms)
        self.alive = True

      def update(self, timeout):
        new = news.pop(('result' if busy else 'picture', len(logged)+1), {})
        busy.clear()
        self.alive = new.get('alive', True)
        if 'v' in new:
          self['carState'] = SimpleNamespace(**vars(self['carState']) | {'vEgo': new['v']})

      def all_alive(self, services=None):
        return self.alive
      all_valid = all_alive
    client = SimpleNamespace(connect=lambda wait: True, frame_id=0, timestamp_sof=0)

    def recv():
      if len(logged) == pictures:
        raise Stop
      client.frame_id = max(client.frame_id+steps.get(len(logged)+1, 8), -(-(clock[0]-10**10)//50_000_000))
      clock[0] = 10**10 + client.frame_id*50_000_000
      client.timestamp_sof = clock[0]
      return SimpleNamespace(frame_id=client.frame_id)

    def infer(*a):
      clock[0] += age
      busy.append(True)
      return np.zeros((1, 1, 1638, 12))
    image = np.zeros((192, 416, 3), np.uint8)
    image[61:65, 242:247, 2] = image[61:65, 382:387, 2] = 255
    heads = [(240, 60, 270, 70, state, .9), (380, 60, 410, 70, state, .9)]
    with (patch('openpilot.cereal.messaging.SubMaster', SubMaster), patch('msgq.visionipc.VisionIpcClient', return_value=client),
          patch.object(client, 'recv', recv, create=True), patch.object(observer, 'crop', return_value=image),
          patch.object(observer, 'boxes', return_value=heads),
          patch.object(observer, 'load_session', return_value=SimpleNamespace(outputs_meta=[], run=infer)), patch.object(observer, 'publish', published.append),
          patch.object(observer, 'Params', return_value=SimpleNamespace(get_bool=lambda key: False)), patch.object(observer, 'signal'),
          patch.object(observer, 'time', SimpleNamespace(monotonic=lambda: clock[0]/1e9, monotonic_ns=lambda: clock[0], sleep=lambda s: None)),
          patch.multiple(observer.os, create=True, nice=lambda n: 0, sched_setaffinity=lambda *a: None, sched_setscheduler=lambda *a: None,
                         sched_param=lambda n: None, SCHED_IDLE=5)):
      self.assertRaises(Stop, observer.run, SimpleNamespace(info=lambda text, *a: logged.append(text % a)))
    return published, logged

  def test_red_is_shown_at_the_ages_of_the_road(self):
    # Ages that all pass 0.85 s also space the pictures further apart than the vote allows.
    for age, v, third in ((352_000_000, 0., 24), (780_000_000, 0., 40), (872_000_000, 0., None),
                          (357_000_000, 5., 24), (600_000_001, 5., None)):
      published, logged = self.observe(age, v)
      self.assertEqual(published, [0, 0, 10**10 + third*50_000_000 if third else 0], (age, v))
      self.assertTrue(all('shadow_confirmed=0 shadow_cap=None' in line for line in logged))

  def test_the_light_for_the_go_count_is_written_while_standing(self):
    for state, light in ((0, green.STOP), (2, green.PAIR)):
      green.PATH.unlink(missing_ok=True)
      published, _ = self.observe(352_000_000, 0., state=state)
      self.assertEqual(green.PATH.read_text(), f"{10**10 + 24*50_000_000} {light} 3")
      self.assertEqual(published[-1] > 0, state == 0)  # only red reaches the screen

  def test_the_braking_study_keeps_its_own_limit(self):
    _, logged = self.observe(250_000_000, 5.)
    self.assertIn('confirmed=1 shadow_confirmed=1 shadow_cap=-1.0', logged[-1])

  def test_the_age_limit_follows_the_speed_when_the_result_comes(self):
    self.assertEqual(self.observe(700_000_000, 0.)[0], [0, 0, 10**10 + 36*50_000_000])
    published, _ = self.observe(700_000_000, 0., news={('result', 3): {'v': 5.}})
    self.assertEqual(published, [0, 0, 0])

  def test_a_skipped_picture_ends_only_the_braking_study(self):
    _, logged = self.observe(200_000_000, 5., steps={3: 16})
    self.assertIn(' confirmed=1 shadow_confirmed=0 ', logged[-1])

  def test_missing_messages_take_the_text_away_and_start_both_votes_over(self):
    published, logged = self.observe(200_000_000, 5., pictures=4, news={('picture', 4): {'alive': False}})
    self.assertEqual(published, [0, 0, 10**10 + 24*50_000_000, 0, 0])
    self.assertIn(' confirmed=1 shadow_confirmed=1 ', logged[2])
    self.assertIn(' confirmed=0 shadow_confirmed=0 ', logged[3])

  def test_a_result_without_live_messages_does_not_count(self):
    published, logged = self.observe(200_000_000, 5., news={('result', 3): {'alive': False}})
    self.assertEqual(published, [0, 0, 0])
    self.assertIn(' confirmed=0 shadow_confirmed=0 ', logged[2])

  def test_status_reaches_only_the_screen_and_a_log(self):
    root = Path(__file__).parents[2]
    users = {str(p.relative_to(root)) for p in root.rglob('*.py') if 'signal6.status' in p.read_text(errors='ignore') and not p.name.startswith('test_')}
    self.assertEqual(users, {'selfdrive/ui/mici/onroad/oniq_signal.py', 'oniq/lead_depart.py'})

  def test_status(self):
    with TemporaryDirectory() as tmp, patch.object(status, 'PATH', Path(tmp)/'state'), patch.object(status.time, 'monotonic_ns', return_value=2*10**9):
      self.assertFalse(status.visible_red())
      status.publish(600_000_000)
      self.assertTrue(status.visible_red())
      for t in [0, 1, 599_999_999, 3*10**9]:
        status.publish(t)
        self.assertFalse(status.visible_red())
      status.PATH.write_text('broken')
      self.assertFalse(status.visible_red())

  def test_padded_crop(self):
    data = np.full(1408 * 1152, 128, np.uint8)
    data[:1408*768] = 16
    data[144*1408+464] = 235
    a = crop(SimpleNamespace(data=data, width=1344, height=760, stride=1408, uv_offset=1408*768))
    self.assertEqual(a.shape, (192, 416, 3))
    self.assertEqual(int(a.sum()), 765)

  def test_scene(self):
    image = np.zeros((192, 416, 3), np.uint8)
    image[61:65, 122:127, 2] = image[61:65, 242:247, 2] = 255
    heads = [(120, 60, 150, 70, 0, .9), (240, 60, 270, 70, 0, .9)]
    self.assertTrue(paired(image, heads, 208))
    self.assertFalse(paired(image, heads, 54))
    self.assertTrue(paired(image, heads, 56))
    self.assertFalse(paired(image, heads[:1]*3, 208))
    for c in range(1, 5):
      self.assertFalse(paired(image, heads+[(1, 2, 10, 6, c, .8)], 208))
    image[61:65, 122:127, 1] = 220
    self.assertFalse(paired(image, heads, 208))

  def test_direction(self):
    self.assertAlmostEqual(direction([0., 30., 60.], [0., 3., 9.], .01), 208 + 1141.5*.11)
    for x in ([0., 4.9], [0., 0.]):
      self.assertAlmostEqual(direction(x, [0., 3.], -.005), 208 - 1141.5*.005)

  def test_decode(self):
    y = np.zeros((1638, 12))
    y[53, 4:6] = (1, .5)
    self.assertEqual(list(boxes(y)), [(4., 4., 12., 12., 0, .5)])
