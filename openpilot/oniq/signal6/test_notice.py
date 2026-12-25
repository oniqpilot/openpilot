"""The light notice: the frozen rule picture by picture, what it says and when, who has the model, and that it reaches nothing but screen, sound and log."""
import json
import re
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from openpilot.common.params import Params
from openpilot.system.manager import process_config as pc

from . import detect, notice, observer
from .lights import BIG, GREEN, GREEN_LEFT, LEFT, RED, RED_LEFT, STRAIGHT, WINDOWS, YELLOW, Lights
from .notice import ARROW_ON, BOTH_ON, GREEN_ON, KINDS, NOTHING, RED_AGAIN, First, Notice, Status, Voice, Words

HERE = Path(__file__).parent
S = 10**9


def head(light, x=700, y=200, w=40, score=.9):
  return (x, y, x + w, y + w//3, light, score)


def run(lights, shown, window='HM'):
  return [lights.update(window, [head(c) for c in cs]).go for cs in shown]


class TestLights(TestCase):
  def test_go_needs_three_stops_and_two_goes(self):
    self.assertEqual(run(Lights(), [[RED]]*2 + [[GREEN]]*4), [frozenset()]*6)
    self.assertEqual(run(Lights(), [[RED]]*3 + [[GREEN]]*2), [frozenset()]*4 + [{STRAIGHT}])

  def test_each_light_goes_to_its_own_direction(self):
    for light, go in ((GREEN, {STRAIGHT}), (RED_LEFT, {LEFT}), (GREEN_LEFT, {STRAIGHT, LEFT}), (YELLOW, set()), (RED, set())):
      self.assertEqual(run(Lights(), [[RED]]*3 + [[light]]*2)[-1], go)

  def test_an_arrow_never_says_go_straight_on(self):
    self.assertNotIn(STRAIGHT, frozenset().union(*run(Lights(), [[RED]]*3 + [[RED_LEFT]]*20)))

  def test_one_known_head_on_red_holds_the_others_back(self):
    def two(a, b):
      return [head(a, 600), head(b, 900)]
    lights = Lights()
    for _ in range(3):
      lights.update('HM', two(RED, RED))
    self.assertEqual([lights.update('HM', two(GREEN, RED)).go for _ in range(4)], [frozenset()]*4)

  def test_a_green_that_was_never_red_says_nothing(self):
    lights = Lights()
    for _ in range(3):
      lights.update('HM', [head(RED, 600)])
    self.assertEqual([lights.update('HM', [head(GREEN, 1000)]).go for _ in range(5)], [frozenset()]*5)

  def test_a_big_near_head_may_stop_but_never_go(self):
    for window, wide in (('HM', 2*BIG), ('WM', BIG)):
      for w, go in ((wide, frozenset()), (wide - 1, {STRAIGHT})):
        lights = Lights()
        for _ in range(3):
          lights.update(window, [head(RED, w=w)])
        self.assertEqual(lights.locked, window if go else None)
        self.assertEqual([lights.update(window, [head(GREEN, w=w)]).go for _ in range(2)][-1], go)

  def test_windows_take_turns_until_one_holds_a_known_head(self):
    lights, read = Lights(), []
    for _ in range(8):
      read.append(lights.window())
      lights.update(read[-1], [head(RED)] if read[-1] == 'WM' else [])
    self.assertEqual(read, ['HM', 'WM', 'HM', 'WM', 'HM', 'WM', 'WM', 'WM'])

  def test_a_missed_picture_breaks_the_row(self):
    lights = Lights()
    run(lights, [[RED]]*3 + [[GREEN]])
    lights.missed()
    self.assertEqual(run(lights, [[GREEN]]*2), [frozenset(), {STRAIGHT}])

  def test_recorded_stops(self):
    # The frozen study rule gives the same pictures on these (all 44 of its first round: .work/artifacts/start-on-green/port.py in the lab).
    for stop, words in zip(json.loads((HERE/'recorded_stops.json').read_text()), ([GREEN_ON], [BOTH_ON], [ARROW_ON]), strict=True):
      lights, say, said = Lights(), Words(), []
      for pictures in stop['pictures']:
        if (w := lights.window()) not in pictures:
          lights.pictures += 1
          continue
        t, found = pictures[w]
        if (new := say.update(lights.update(w, found), t)[1]) is not None:
          said.append(new)
          self.assertTrue(stop['change'] - .4 <= t <= stop['change'] + 1.6, (stop['stop'], t))
      self.assertEqual(said, words, stop['stop'])


class TestWords(TestCase):
  def say(self, shown, step=.4):
    lights, words = Lights(), Words()
    return [words.update(lights.update('HM', [head(c) for c in cs]), i*step)[1] for i, cs in enumerate(shown)]

  def said(self, *a, **k):
    return [w for w in self.say(*a, **k) if w is not None]

  def test_waiting_at_red_is_silent(self):
    self.assertEqual(self.said([[RED]]*100), [])

  def test_a_light_is_named_once(self):
    self.assertEqual(self.said([[RED]]*3 + [[GREEN]]*50), [GREEN_ON])
    self.assertEqual(self.said([[RED]]*3 + [[RED_LEFT]]*20 + [[YELLOW]]*8 + [[RED]]*5 + [[GREEN]]*5), [ARROW_ON, RED_AGAIN, GREEN_ON])
    self.assertEqual(self.said([[RED]]*3 + [[GREEN_LEFT]]*20), [BOTH_ON])

  def test_one_picture_does_not_open_the_other_direction(self):
    # The left arrow is on; one misread adds straight on.
    for shown in ([[RED]]*3 + [[RED_LEFT]]*5 + [[GREEN_LEFT], [RED_LEFT]], [[RED]]*3 + [[RED_LEFT], [GREEN_LEFT], [RED_LEFT]]):
      self.assertEqual(self.said(shown), [ARROW_ON], shown)
    self.assertEqual(self.said([[RED]]*3 + [[RED_LEFT]]*5 + [[GREEN_LEFT]]*2), [ARROW_ON, BOTH_ON])

  def test_red_again_needs_two_pictures(self):
    said = self.say([[RED]]*3 + [[GREEN]]*3 + [[RED]]*2)
    self.assertEqual((said[4], said[-2:]), (GREEN_ON, [None, RED_AGAIN]))

  def test_a_flickering_lamp_does_not_talk_on(self):
    self.assertEqual(self.said([[RED]]*3 + ([[RED_LEFT]]*3 + [[RED]]*3)*6), [ARROW_ON, RED_AGAIN])  # 14 s
    self.assertEqual(self.said([[RED]]*3 + [[RED_LEFT]]*3 + ([[]]*2 + [[RED_LEFT]]*3)*6), [ARROW_ON])

  def test_the_next_cycle_is_told_again(self):
    self.assertEqual(self.said([[RED]]*3 + [[GREEN]]*30 + [[RED]]*100 + [[GREEN]]*3), [GREEN_ON, RED_AGAIN, GREEN_ON])


class TestFirst(TestCase):
  def first(self, v=0., gear='drive', lead=lambda t: None, radar=True, seconds=6.):
    first, out = First(), False
    for i in range(int(seconds*10)):
      d = lead(i/10)
      r = SimpleNamespace(leadOne=SimpleNamespace(present=d is not None, dRel=d or 0.)) if radar else None
      out = first.update(SimpleNamespace(vEgo=v, gearShifter=gear), r, i/10)
    return out

  def test_first(self):
    self.assertTrue(self.first())
    self.assertTrue(self.first(lead=lambda t: 40.))
    self.assertTrue(self.first(lead=lambda t: 10. if t % 1 < .3 else None))  # a radar ghost now and then

  def test_not_first(self):
    for k in ({'v': .1}, {'v': 5.}, {'gear': 'park'}, {'gear': 'reverse'}, {'lead': lambda t: 39.}, {'radar': False},
              {'lead': lambda t: 10. if t % 1 < .7 else None}, {'seconds': 1.}):
      self.assertFalse(self.first(**k), k)


def buffer(rng, stride=1408):
  data = rng.integers(0, 256, stride*1152, np.uint8)
  return SimpleNamespace(data=data, width=1344, height=760, stride=stride, uv_offset=stride*768, frame_id=0)


class TestPicture(TestCase):
  def test_crop_is_the_studys_picture(self):
    buf = buffer(np.random.default_rng(3))
    y = np.ndarray((760, 1344), np.uint8, buf.data, strides=(buf.stride, 1)).astype(np.int32)
    uv = np.ndarray((380, 672, 2), np.uint8, buf.data, offset=buf.uv_offset, strides=(buf.stride, 2, 1)).astype(np.int32) - 128
    u, v = uv.repeat(2, 0).repeat(2, 1).transpose(2, 0, 1)
    luma = 298*np.maximum(y - 16, 0) + 128
    im = np.clip(np.stack((luma + 516*u, luma - 100*u - 208*v, luma + 409*v), -1) >> 8, 0, 255).astype(np.uint8)
    for w in WINDOWS.values():
      k = w.scale
      want = im[w.y:w.y + 192*k, w.x:w.x + 416*k].reshape(192, k, 416, k, 3).mean((1, 3)).transpose(2, 0, 1)[None].astype(np.float32)
      np.testing.assert_array_equal(notice.crop(buf, w), want)

  def test_the_narrow_window_of_the_red_light_is_read_the_same_way(self):
    from .lights import Window
    buf = buffer(np.random.default_rng(4))
    np.testing.assert_array_equal(notice.crop(buf, Window(False, 464, 144, 1))[0], detect.crop(buf).transpose(2, 0, 1).astype(np.float32))

  def test_other_cameras_are_refused(self):
    buf = buffer(np.random.default_rng(5))
    buf.width = 1928
    self.assertRaises(ValueError, notice.crop, buf, WINDOWS['WM'])


class Files(TestCase):
  def setUp(self):
    tmp = TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    p = patch.object(notice, 'PATH', Path(tmp.name)/'notice')
    p.start()
    self.addCleanup(p.stop)


class TestNotice(Files):
  """Pictures through Notice.look, with a clock: one every 0.4 s, a result 0.35 s later."""
  def look(self, shown, age=350_000_000, red_at=0):
    clock, reds, events = [100*S], [], []
    camera = SimpleNamespace(frame_id=0, timestamp_sof=0)

    def recv():
      camera.frame_id = self.frame = getattr(self, 'frame', 0) + 8
      camera.timestamp_sof = clock[0]
      return SimpleNamespace(frame_id=camera.frame_id)
    camera.recv = recv

    def infer(image):
      clock[0] += age
    messaging = SimpleNamespace(SubMaster=lambda services: None)
    n, out = Notice(messaging, camera, camera, infer, reds.append), []
    for cs in shown:
      with (patch.object(notice, 'crop', return_value=None), patch.object(notice, 'boxes', return_value=[]),
            patch.object(notice, 'in_camera', return_value=[head(c) for c in cs]),
            patch.object(notice.time, 'monotonic_ns', side_effect=lambda: clock[0])):
        n.look(clock[0]/1e9, red_at, SimpleNamespace(event=lambda name, **k: events.append(k)))
        out.append((notice.visible(), notice.latest().words))
      clock[0] += 400_000_000 - age if age < 400_000_000 else 0
    return n, out, reds, events

  def test_shown_and_said(self):
    n, out, _, events = self.look([[RED]]*5 + [[GREEN]]*3 + [[RED]]*2)
    self.assertEqual(out[4:], [(None, '-'), (None, '-'), (GREEN_ON, GREEN_ON), (GREEN_ON, GREEN_ON), (None, GREEN_ON), (None, RED_AGAIN)])
    n.stop()
    self.assertEqual(notice.latest(), NOTHING)
    self.assertEqual(len(events), 10)  # every reading is logged
    self.assertEqual([e['say'] for e in events if e['say']], [GREEN_ON, RED_AGAIN])
    self.assertEqual({k for e in events for k in e}, {'capture_ns', 'frame', 'window', 'locked', 'age_ms', 'infer_ms', 'on', 'say', 'boxes'})
    json.dumps(events)

  def test_a_dark_lamp_leaves_the_text_until_it_runs_out(self):
    _, out, _, _ = self.look([[RED]]*5 + [[GREEN]]*2 + [[]]*4)
    self.assertEqual([k for k, _ in out[6:]], [GREEN_ON]*3 + [None]*2)

  def test_a_late_result_says_nothing(self):
    _, out, reds, events = self.look([[RED]]*5 + [[GREEN]]*5, age=1_000_000_001)
    self.assertEqual({k for k, _ in out}, {None})
    self.assertEqual((reds, len(events)), ([], 10))

  def test_red_text_goes_on_from_the_same_pictures(self):
    # Taking over: the text stays while any red head is read; without it, it comes with the first known head.
    for red_at, first in ((99*S, 0), (0, 4)):
      _, _, reds, _ = self.look([[RED]]*6 + [[GREEN]]*4, red_at=red_at)
      self.assertEqual(reds, [100*S + i*400_000_000 for i in range(first, 6)] + [0])

  def test_a_picture_without_a_light_does_not_end_the_red_text(self):
    n, _, reds, _ = self.look([[RED], [], [RED], []], red_at=99*S)
    self.assertEqual(reds, [100*S, 100*S + 800_000_000])
    self.assertEqual((n.stop(), n.stop()), (reds[-1], 0))
    self.assertEqual(self.look([[]]*4, red_at=99*S)[2], [0])  # but it does not outlive its time
    self.assertEqual(self.look([[YELLOW]], red_at=99*S)[2], [0])

  def test_a_new_rest_starts_from_nothing(self):
    n, _, _, _ = self.look([[RED]]*5 + [[GREEN]])
    n.stop()
    self.assertFalse(n.active)
    n._start(1., 0)
    self.assertEqual((n.lights.places, n.words.last), ([], None))

  def test_no_camera(self):
    n, _, _, _ = self.look([[RED]])
    self.assertRaises(TimeoutError, n.look, 1e6, 0, None)

  def test_status_reaches_only_screen_and_sound(self):
    root = HERE.parents[1]
    word = re.compile(r'signal6(\.| import .*)\bnotice\b|oniq-light-notice')
    users = {str(p.relative_to(root)) for p in root.rglob('*.py') if word.search(p.read_text(errors='ignore')) and not p.name.startswith('test_')}
    self.assertEqual(users, {'selfdrive/ui/mici/onroad/oniq_signal.py', 'selfdrive/ui/soundd.py', 'oniq/signal6/notice.py', 'oniq/tests/hud_probe.py'})
    for name in ('notice.py', 'lights.py'):
      self.assertNotIn('PubMaster', (HERE/name).read_text())


class TestSharing(Files):
  """The observer's loop: who gets the model, picture by picture."""
  def drive(self, on, steps, looking=lambda i: False, broken=False, wide=True, real=False):
    """steps: the speed, one picture each. real: 0.37 s each, with a clock that runs in 10 ms and an inference of 0.12 s; every light is red,
    in the narrow camera only. Then self.calls has the camera frame of each model call and self.shown the red text (time, on)."""
    self.calls, self.shown, text = [], [], [0]
    class Stop(Exception):
      pass
    taken, logs, i = [], [], [-1]
    state = {'modelV2': SimpleNamespace(action=SimpleNamespace(desiredAcceleration=-1., shouldStop=True), frameDropPerc=0.,
                                         position=SimpleNamespace(x=[0., 3.], y=[0., 0.]), velocity=SimpleNamespace(x=[1., 0.])),
                 'deviceState': SimpleNamespace(thermalStatus='ok', cpuTempC=[]), 'longitudinalPlan': SimpleNamespace(aTarget=-1.),
                 'extrinsicsCalibration': SimpleNamespace(rpyCalib=[0., 0., 0.], calStatus='calibrated'),
                 'radarState': SimpleNamespace(leadOne=SimpleNamespace(present=False, dRel=0.))}
    clock = [100.]

    test = self

    class SubMaster(dict):
      def __init__(self, services):
        super().__init__({k: state[k] for k in services if k in state})
        self.main = 'carState' in services

      def update(self, timeout):
        if real:
          clock[0] += .01*self.main
          i[0] = int((clock[0] - 100.)/.37)
          test.shown.append((clock[0], text[0] > 0 and clock[0] - text[0]/1e9 <= 1.4))
          if i[0] >= len(steps):
            raise Stop
        elif self.main and sys_step[0]:
          sys_step[0] = False
          i[0] += 1
          clock[0] += .4
          if i[0] >= len(steps):
            raise Stop
        v = steps[max(i[0], 0)]
        self['carState'] = SimpleNamespace(vEgo=v, aEgo=0., gearShifter='drive', gasPressed=False, brakePressed=False, standstill=v == 0,
                                           leftBlinker=False, rightBlinker=False)

      def all_alive(self, services=None):
        return True
      all_valid = all_alive
    sys_step = [True]

    def camera(kind):
      def recv():
        c.frame_id = int(clock[0]*20) if real else 8*(i[0] + 1)
        c.timestamp_sof = c.frame_id*50_000_000 if real else int(clock[0]*1e9)
        return SimpleNamespace(frame_id=c.frame_id)
      c = SimpleNamespace(connect=lambda wait: kind == 'narrow' or wide, recv=recv, frame_id=0, timestamp_sof=0)
      return c

    def infer(*a):
      sys_step[0] = True
      self.calls.append(int(clock[0]*20))
      clock[0] += .12*real
      return np.zeros((1, 1, 1638, 12))

    def red_crop(buf):
      taken.append('red')
      return np.zeros((192, 416, 3), np.uint8)

    def notice_crop(buf, w):
      if broken:
        raise ValueError('unexpected camera geometry')
      taken.append('wide' if w.wide else 'narrow')

    def rest(seconds):
      if not sys_step[0]:
        taken.append('-')
      sys_step[0] = True
    log = SimpleNamespace(info=lambda *a: logs.append(a), event=lambda *a, **k: None, warning=logs.append)
    cameras = iter((camera('narrow'), camera('wide')))
    gap = SimpleNamespace(looking=lambda now: looking(i[0]))
    with (patch('openpilot.cereal.messaging.SubMaster', SubMaster),
          patch('msgq.visionipc.VisionIpcClient', side_effect=lambda *a: next(cameras)),
          patch.object(observer, 'load_session', return_value=SimpleNamespace(outputs_meta=[], run=infer)),
          patch.object(observer, 'publish', lambda t: text.__setitem__(0, t)),
          patch.object(observer, 'GapWatch', return_value=gap), patch.object(observer, 'crop', red_crop), patch.object(notice, 'crop', notice_crop),
          patch.object(observer, 'Publisher'), patch.object(observer, 'Params', return_value=SimpleNamespace(get_bool=lambda k: k in on)),
          patch.object(observer, 'signal'), patch.object(observer, 'paired', return_value=real),
          patch.object(notice, 'in_camera', lambda found, w: [head(RED)] if real and not w.wide else []),
          patch.object(notice.time, 'monotonic_ns', lambda: int(clock[0]*1e9)),
          patch.object(observer, 'time', SimpleNamespace(monotonic=lambda: clock[0], monotonic_ns=lambda: int(clock[0]*1e9), sleep=rest)),
          patch.multiple(observer.os, create=True, nice=lambda n: 0, sched_setaffinity=lambda *a: None, sched_setscheduler=lambda *a: None,
                         sched_param=lambda n: None, SCHED_IDLE=5)):
      try:
        observer.run(log)
      except Stop:
        pass
    return taken, logs

  RED_ON, NOTICE_ON = observer.RED_PARAM, observer.NOTICE_PARAM

  def test_red_alone_reads_everything_itself(self):
    self.assertEqual(self.drive({self.RED_ON}, [5., 1., 0., 0., 0., 1.])[0], ['red']*6)

  def test_both_share_one_model_call_per_turn(self):
    self.assertEqual(self.drive({self.RED_ON, self.NOTICE_ON}, [5., 1., .1, 0., 0., 0., .1, 1.])[0],
                     ['red']*3 + ['narrow', 'wide', 'narrow'] + ['red']*2)

  def test_never_two_model_calls_in_one_turn(self):
    for on in ({self.RED_ON}, {self.NOTICE_ON}, {self.RED_ON, self.NOTICE_ON}):
      for speeds in ([2.]*4 + [0.]*8 + [2.]*4, [2.]*4 + [0., .12]*10):
        self.drive(on, speeds, real=True)
        self.assertGreater(len(self.calls), 5)
        self.assertGreaterEqual(min(np.diff(self.calls)), 8, (on, speeds))

  def test_the_red_text_stays_through_stop_and_start(self):
    for on in ({self.RED_ON}, {self.RED_ON, self.NOTICE_ON}):
      self.drive(on, [2.]*6 + [0.]*12 + [.5]*8, real=True)
      begin = next(t for t, red in self.shown if red)
      self.assertLess(begin, 102.)
      self.assertEqual([t for t, red in self.shown if t > begin and not red], [], on)

  def test_the_notice_alone_works_only_at_rest(self):
    self.assertEqual(self.drive({self.NOTICE_ON}, [5., 1., 1., 0., 0., 1.])[0], ['-', '-', '-', 'narrow', 'wide', '-'])

  def test_closing_up_comes_first(self):
    self.assertEqual(self.drive({self.RED_ON, self.NOTICE_ON}, [0.]*7, looking=lambda i: i in (4, 5))[0][3:6], ['narrow', '-', '-'])

  def test_a_broken_notice_leaves_the_red_light_alone(self):
    for k in ({'broken': True}, {'wide': False}):
      taken, logs = self.drive({self.RED_ON, self.NOTICE_ON}, [0.]*4, **k)
      self.assertEqual(set(taken[-3:]), {'red'}, k)
      self.assertEqual(sum('light notice off' in str(x) for x in logs), 1)

  def test_what_red_does_while_moving_is_the_same_with_the_notice_on(self):
    drive = [8., 6., 4., 2., 1., .5, .3, .2]
    (a, alone), (b, both) = self.drive({self.RED_ON}, drive), self.drive({self.RED_ON, self.NOTICE_ON}, drive)
    self.assertEqual(a, b)
    self.assertEqual([x[:16] for x in map(str, alone)], [x[:16] for x in map(str, both)])
    self.assertEqual([x[2:15] for x in alone], [x[2:15] for x in both])


class TestVoice(Files):
  def soundd(self):
    from openpilot.selfdrive.ui.soundd import Soundd
    return Soundd()

  def say(self, words, at=10*S):
    notice.publish(Status(at, GREEN_ON, at, words))

  def test_the_files_play(self):
    for name in KINDS:
      with wave.open(str(notice.VOICE/f'{name}.wav')) as f:
        self.assertEqual((f.getnchannels(), f.getsampwidth(), f.getframerate()), (1, 2, 48000))
        self.assertTrue(.3 < f.getnframes()/48000 < 2, name)

  def test_said_once_and_only_fresh(self):
    s = self.soundd()
    self.say(GREEN_ON)
    with patch.object(notice.time, 'monotonic_ns', return_value=10*S + 50_000_000):
      s.voice.poll(False)
      heard = [np.abs(s.get_sound_data(4096)).max() > 0 for _ in range(20)]
      self.assertTrue(heard[1])
      self.assertFalse(heard[-1])
      s.voice.poll(False)
      self.assertEqual(np.abs(s.get_sound_data(4096)).max(), 0)
    late = Voice()
    with patch.object(notice.time, 'monotonic_ns', return_value=11*S + 1):
      late.poll(False)
    self.assertIsNone(late.playing)

  def test_an_alert_cuts_it_at_once_and_it_does_not_come_back(self):
    from openpilot.selfdrive.ui.soundd import AudibleAlert
    s, plain = self.soundd(), self.soundd()
    self.say(GREEN_ON)
    with patch.object(notice.time, 'monotonic_ns', return_value=10*S):
      s.voice.poll(False)
      s.get_sound_data(4096)
      for x in (s, plain):
        x.update_alert(AudibleAlert.warningImmediateUser)
      np.testing.assert_array_equal(s.get_sound_data(4096), plain.get_sound_data(4096))
      s.voice.poll(True)
      for x in (s, plain):
        x.current_alert = AudibleAlert.none
      s.voice.poll(False)
      self.assertEqual(np.abs(s.get_sound_data(4096)).max(), 0)

  def test_during_an_alert_it_is_dropped(self):
    v = Voice()
    self.say(GREEN_ON)
    with patch.object(notice.time, 'monotonic_ns', return_value=10*S):
      v.poll(True)
      v.poll(False)
    self.assertIsNone(v.playing)

  def test_missing_or_broken_files_only_cost_the_words(self):
    with TemporaryDirectory() as tmp:
      (Path(tmp)/'green.wav').write_bytes(b'nothing')
      with patch.object(notice, 'VOICE', Path(tmp)), patch.object(notice.time, 'monotonic_ns', return_value=10*S):
        s = self.soundd()
        self.say(GREEN_ON)
        s.voice.poll(False)
        self.assertEqual(np.abs(s.get_sound_data(4096)).max(), 0)

  def test_broken_status(self):
    for text in ('', 'x', '1 green 2', '1 nonsense 1 nonsense'):
      notice.PATH.write_text(text)
      v = Voice()
      v.poll(False)
      self.assertIsNone(v.playing)
      self.assertIsNone(notice.visible())


class TestSetting(TestCase):
  def setUp(self):
    pc._at_start.clear()
    self.addCleanup(pc._at_start.clear)

  def test_off_by_default(self):
    self.assertEqual(Params().get_default_value(notice.PARAM), False)

  def test_either_setting_starts_the_observer(self):
    for on, wanted in (((), False), ((notice.PARAM,), True), ((notice.RED_PARAM,), True), ((notice.PARAM, notice.RED_PARAM), True)):
      pc._at_start.clear()
      params = SimpleNamespace(get_bool=lambda k, on=on: k in on)
      self.assertEqual(pc.observer_wanted('signal6d', notice.RED_PARAM, True, params), wanted)
      self.assertFalse(pc.observer_wanted('persond', 'OniqPersonShadow', True, params))
