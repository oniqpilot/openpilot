"""navid: off unless asked, never required, never raises, publishes only oniqNavi at 10 Hz."""
from collections import defaultdict
from unittest import mock

from openpilot.cereal import log, messaging
from openpilot.common.params import Params
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.navi import navid
from openpilot.oniq.navi.messages import SERVICE, fill
from openpilot.oniq.navi.receiver import Curve, NaviOutput, Spot
from openpilot.oniq.navi.tests.helpers import camera_value, hda, position, profile, segment, stub

PATH = 8


class FakeSM:
  def __init__(self):
    self.data, self.updated, self.logMonoTime = {}, defaultdict(bool), defaultdict(int)

  def __getitem__(self, k):
    return self.data[k]


class FakePM:
  def __init__(self):
    self.sent: list = []

  def send(self, service, msg):
    self.sent.append(messaging.log_from_bytes(msg.to_bytes()))


def can_event(t_ns: int, frames) -> log.Event:
  ev = messaging.new_message("can", len(frames))
  ev.logMonoTime = t_ns
  for i, (address, dat, src) in enumerate(frames):
    ev.can[i].address, ev.can[i].dat, ev.can[i].src = address, dat, src
  return messaging.log_from_bytes(ev.to_bytes())


class TestGate(OpenpilotTestCase):
  def test_off_by_default_and_on_with_one_put(self):
    from openpilot.system.manager.process_config import managed_processes, oniq_navi
    from openpilot.oniq.lanecenter.process import OptionalProcess
    p = managed_processes["navid"]
    assert isinstance(p, OptionalProcess) and p.should_run is oniq_navi
    params = Params()
    assert params.get_bool("OniqNavi") is False
    assert not p.should_run(True, params, None) and not p.should_run(False, params, None)
    params.put_bool("OniqNavi", True, block=True)
    assert p.should_run(True, params, None) and not p.should_run(False, params, None)

  def test_gate_off_starts_nothing(self):
    from openpilot.system.manager import process_config
    from openpilot.system.manager.process import ensure_running
    procs = {"navid": process_config.managed_processes["navid"]}
    with mock.patch.object(type(procs["navid"]), "start") as start, mock.patch.object(type(procs["navid"]), "stop") as stop:
      running = ensure_running(procs.values(), True, Params(), None)
    assert running == [] and not start.called and stop.called

  def test_never_reported_as_required(self):
    from openpilot.system.manager.process_config import managed_processes
    assert managed_processes["navid"].get_process_state_msg().shouldBeRunning is False


class TestDaemon(OpenpilotTestCase):
  def make(self):
    sm, pm = FakeSM(), FakePM()
    cs = messaging.new_message("carState").carState
    cs.vEgo = 10.0
    sm.data["carState"] = cs
    return navid.Daemon(sm, None, pm), sm, pm

  def tick(self, d, sm, t, frames=()):
    sm.logMonoTime["carState"] = t + 5_000_000  # card publishes carState a few ms after the CAN it read
    with mock.patch.object(navid.messaging, "drain_sock", return_value=[can_event(t, list(frames))]):
      d.tick()

  def test_publishes_every_tenth_frame_with_the_turn(self):
    d, sm, pm = self.make()
    t = 100_000_000_000
    for i in range(300):
      frames = [hda(), position()] if i % 20 == 0 else []
      if i == 0:
        frames.append(segment(1, PATH))
      if i == 20:
        frames += [stub(PATH, 300, 90.0), profile(camera_value(50), 600, PATH)]
      self.tick(d, sm, t, frames)
      t += 10_000_000
    assert len(pm.sent) == 30 and all(m.which() == SERVICE and m.valid for m in pm.sent)
    last = pm.sent[-1].oniqNavi
    assert last.version == 1 and last.enabled and last.error == ""
    assert last.nextTurn.valid and last.nextTurn.direction == "right"
    # the stub arrived at frame 20 (odometer 1.9 m), published at frame 290 (odometer 28.9 m)
    assert abs(last.nextTurn.distance - (300 + 1.9 - 28.9)) < 0.01
    assert last.camera.valid and last.camera.kph == 50 and last.camera.onPath
    assert last.guidance.valid and last.guidance.state == 1 and last.guidance.pathIndex == PATH
    assert last.hda.valid and last.hda.limitKph == 50
    assert not last.clusterSign.valid and not last.statusSign.valid and not last.bump.valid and not last.curve.valid
    # published at frame 290, decoded before its own vEgo step (12.16 order): 289 steps of 10 ms
    assert abs(last.odometer - 10.0 * 0.01 * 289) < 1e-3

  def test_skipped_frames_still_count_as_distance(self):
    # SubMaster conflates carState: navid may see only every fifth frame, the distance must not shrink
    d, sm, pm = self.make()
    t = 100_000_000_000
    for i in range(101):
      self.tick(d, sm, t, [hda(), position()] if i % 4 == 0 else [])
      t += 50_000_000
    assert abs(d.receiver.total_distance - 10.0 * 0.05 * 100) < 1e-6
    assert len(pm.sent) == 51  # every 100 ms of carState time

  def test_a_long_gap_is_not_integrated(self):
    d, sm, _ = self.make()
    self.tick(d, sm, 100_000_000_000)
    self.tick(d, sm, 105_000_000_000)  # 5 s without carState: the speed over it is unknown
    assert d.receiver.total_distance == 0.0

  def test_a_failing_frame_publishes_the_error_and_starts_clean(self):
    d, sm, pm = self.make()
    with mock.patch.object(navid.messaging, "drain_sock", side_effect=RuntimeError("boom")):
      d.tick()
    assert d.errors == 1 and len(pm.sent) == 1
    m = pm.sent[0]
    assert not m.valid and "boom" in m.oniqNavi.error and not m.oniqNavi.nextTurn.valid
    for i in range(1, 12):
      self.tick(d, sm, i * 10_000_000)
    assert pm.sent[-1].valid and pm.sent[-1].oniqNavi.error == ""

  def test_only_wanted_frames_reach_the_parsers(self):
    ev = can_event(1, [(0x4B9, b"\x00" * 8, 0), (0x4B9, b"\x00" * 8, 130), (0x380, b"\x00" * 24, 1),
                       (0x380, b"\x00" * 8, 0), (0x123, b"\x00" * 8, 0)])
    (t, frames), = navid.can_strings([ev])
    assert t == 1 and [(a, s) for a, _, s in frames] == [(0x4B9, 0), (0x380, 1)]


class TestMessage(OpenpilotTestCase):
  def test_absent_parts_stay_invalid(self):
    msg = messaging.new_message(SERVICE)
    fill(msg.oniqNavi, NaviOutput(), 5)
    with log.Event.from_bytes(msg.to_bytes()) as ev:
      n = ev.oniqNavi
      assert n.ts == 5 and n.enabled
      for part in (n.hda, n.guidance, n.nextTurn, n.clusterSign, n.statusSign, n.camera, n.bump, n.schoolZone, n.curve):
        assert not part.valid

  def test_every_part_round_trips(self):
    out = NaviOutput(odometer=12.5, hda_valid=True, link_class=1, frw_info=2, hda_limit_kph=80, map_source=2, tunnel=True,
                     segment_valid=True, segment_state=1, path_index=8, turn=(1, 120.0), cluster_kph=80, status_kph=70,
                     camera=Spot(300.0, 80, 1, True), bump=Spot(50.0, 0, 6, False), school_zone=Spot(900.0, 30, 9, True),
                     curve=Curve(400.0, -0.004, 90.0, True))
    msg = messaging.new_message(SERVICE)
    fill(msg.oniqNavi, out, 7)
    with log.Event.from_bytes(msg.to_bytes()) as ev:
      n = ev.oniqNavi
      assert (n.hda.valid, n.hda.linkClass, n.hda.frwInfo, n.hda.limitKph, n.hda.mapSource, n.hda.tunnel) == (True, 1, 2, 80, 2, True)
      assert (n.guidance.state, n.guidance.pathIndex) == (1, 8)
      assert (n.nextTurn.direction, n.nextTurn.distance) == ("left", 120.0)
      assert (n.clusterSign.kph, n.statusSign.kph) == (80, 70)
      assert (n.camera.distance, n.camera.kph, n.camera.kind, n.camera.onPath) == (300.0, 80, 1, True)
      assert (n.bump.kind, n.bump.onPath) == (6, False) and n.schoolZone.kph == 30
      assert n.curve.valid and n.curve.roadAllowed and abs(n.curve.curvature + 0.004) < 1e-7
