"""stock.py: stock v1.0 events as the pinned bridge reads them, one test per adapted row; then the gate and frame log."""
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.oniq.body.bodyd import build as build_body
from openpilot.oniq.body.decode import BodyReading
from openpilot.oniq.compat.view import AbsentField
from openpilot.selfdrive.hioniq import stock
from openpilot.selfdrive.hioniq.hioniq_bridge import frame as bridge_frame
from openpilot.selfdrive.hioniq.hioniq_bridge.sources import sample_frames

T0 = 5_000_000_000
FIXTURES = Path(__file__).resolve().parents[3] / "oniq" / "compat" / "tests" / "data"


def event(service, t, valid=True, **fields):
  msg = messaging.new_message(service, valid=valid, logMonoTime=t)
  member = getattr(msg, service)
  for k, v in fields.items():
    setattr(member, k, v)
  return messaging.log_from_bytes(msg.to_bytes())


def body_event(t, **fields):
  msg = build_body(BodyReading(**fields), t)
  msg.logMonoTime = t
  return messaging.log_from_bytes(msg.to_bytes())


def car_state(events):
  return next(e for e in events if e.which() == "carState").carState


class TestCarState(unittest.TestCase):
  def test_speed_limit_is_nan_so_the_bridge_sends_none(self):
    cs = car_state(stock.StockAdapter().adapt([event("carState", T0)]))
    self.assertTrue(math.isnan(cs.speedLimit))

  def test_brake_lights_is_the_1216_formula(self):
    cases = [  # (brakePressed, aEgo, brakeLamp, expected)
      (False, 0.0, None, False), (True, 0.0, None, True), (False, -0.6, None, True), (False, -0.4, None, False),
      (False, 0.0, True, True), (False, 0.0, False, False),
    ]
    for pressed, a_ego, lamp, want in cases:
      with self.subTest(pressed=pressed, a_ego=a_ego, lamp=lamp):
        events = [event("carState", T0, brakePressed=pressed, aEgo=a_ego)]
        if lamp is not None:
          events.insert(0, body_event(T0 - 50_000_000, brakeLamp=lamp))
        self.assertEqual(car_state(stock.StockAdapter().adapt(events)).brakeLights, want)

  def test_body_state_needs_a_fresh_hioniq_body(self):
    adapter = stock.StockAdapter()
    cs = car_state(adapter.adapt([event("carState", T0)]))
    self.assertIsNone(getattr(cs, "bodyState", None))  # the bridge's own read: getattr(car_state, "bodyState", None)
    with self.assertRaises(AbsentField):
      _ = cs.bodyState
    events = [body_event(T0, locked=True, doorFrontLeft=False, doorRearRight=True, tailgate=False, headlampLow=True,
                         headlampHigh=False, windowFlags=0x01, driverSeatSlide=0.5), event("carState", T0 + 10_000_000)]
    body = car_state(adapter.adapt(events)).bodyState
    self.assertEqual((body.locked, body.frontLeftDoorOpen, body.rearRightDoorOpen, body.frontRightDoorOpen),
                     ("yes", "no", "yes", "unknown"))
    self.assertEqual((body.trunkOpen, body.lowBeam, body.highBeam), ("no", "yes", "no"))
    self.assertEqual((body.windowsKnown, body.windowOpenFlags, body.seatPosition), (True, 1, 0.5))
    stale = car_state(adapter.adapt([event("carState", T0 + stock.BODY_MAX_AGE_NS + 1)]))
    self.assertIsNone(getattr(stale, "bodyState", None))

  def test_body_flows_into_the_bridge_status(self):
    events = stock.StockAdapter().adapt([body_event(T0, locked=False, headlampLow=True, headlampHigh=True),
                                         event("carState", T0)])
    status = bridge_frame.body_status(car_state(events))
    self.assertEqual(status, {"locked": False, "headlights": True, "highBeam": True})

  def test_manual_low_beam_reaches_the_bridge(self):
    # 0x41A b5 0x01 (2026-12-17 night, stalk not on AUTO): 12.16 read it unknown, so the app had no headlights
    events = stock.StockAdapter().adapt([body_event(T0, headlampLow=True, headlampHigh=False, headlampAuto=False),
                                         event("carState", T0)])
    body = car_state(events).bodyState
    self.assertEqual((body.lowBeam, body.highBeam, body.automaticHeadlights), ("yes", "no", "no"))
    self.assertEqual(bridge_frame.body_status(car_state(events)), {"headlights": True, "highBeam": False})

  def test_other_fields_read_through(self):
    cs = car_state(stock.StockAdapter().adapt([event("carState", T0, vEgo=12.5, leftBlinker=True)]))
    self.assertEqual((cs.vEgo, cs.leftBlinker), (12.5, True))


class TestRadar(unittest.TestCase):
  def tracks(self):
    msg = messaging.new_message("radarTracks", valid=True, logMonoTime=T0)
    pts = msg.radarTracks.init("points", 2)
    pts[0].trackId, pts[0].dRel, pts[0].yRel, pts[0].vRel = 40, 20.0, 1.0, -1.0  # an id carrot would call slot 8
    pts[1].trackId, pts[1].dRel = 3, 50.0
    return messaging.log_from_bytes(msg.to_bytes())

  def test_tracks_are_live_tracks_outside_the_front_slot_window(self):
    events = stock.StockAdapter().adapt([self.tracks()])
    self.assertEqual(events[0].which(), "liveTracks")
    points = events[0].liveTracks.points
    self.assertEqual([p.trackId for p in points], [40 + stock.TRACK_ID_OFFSET, 3 + stock.TRACK_ID_OFFSET])
    self.assertTrue(math.isnan(points[0].aRel))
    self.assertEqual(points[0].radarSource, "")
    self.assertEqual(points[0].dRel, 20.0)
    self.assertIsNone(bridge_frame._front_slot(points[0]))  # never claims to copy a raw slot

  def test_lead_ids_move_with_the_tracks(self):
    msg = messaging.new_message("radarState", valid=True, logMonoTime=T0)
    msg.radarState.leadOne.radarTrackId = 40
    msg.radarState.leadOne.present = True
    msg.radarState.leadTwo.radarTrackId = -1
    radar = stock.StockAdapter().adapt([messaging.log_from_bytes(msg.to_bytes())])[0].radarState
    self.assertEqual((radar.leadOne.radarTrackId, radar.leadTwo.radarTrackId), (40 + stock.TRACK_ID_OFFSET, -1))
    self.assertTrue(radar.leadOne.status)  # fork name, stock `present`


class TestEvents(unittest.TestCase):
  def test_can_passes_unwrapped_and_body_is_consumed(self):
    msg = messaging.new_message("can", 1, valid=True, logMonoTime=T0)
    msg.can[0].address, msg.can[0].src, msg.can[0].dat = 0x411, 0, b"\x00" * 8
    can = messaging.log_from_bytes(msg.to_bytes())
    out = stock.StockAdapter().adapt([body_event(T0), can])
    self.assertEqual([e.which() for e in out], ["can"])
    self.assertIsInstance(out[0], stock.CanEvent)
    self.assertEqual(out[0].can[0].address, 0x411)

  def test_renamed_services_read_by_fork_name(self):
    out = stock.StockAdapter().adapt([event("extrinsicsCalibration", T0, calPerc=50)])
    self.assertEqual(out[0].which(), "liveCalibration")
    self.assertEqual(out[0].liveCalibration.calPerc, 50)

  def test_the_stock_fixture_builds_frames(self):
    from openpilot.oniq.compat.logs import read_log
    events = read_log(FIXTURES / "stock_synthetic.events").events
    frames = list(sample_frames(stock.replay_events(events)))
    self.assertGreater(len(frames), 0)
    for f in frames:
      f.to_json()


class TestNav(unittest.TestCase):
  """Stock navInstruction.speedLimit is m/s; the pinned builder guesses units (carrot sent km/h there)."""

  def test_every_stock_limit_reads_as_its_kmh(self):
    from openpilot.selfdrive.hioniq.hioniq_bridge import nav
    for kph in range(1, 251):
      for ms in (kph / 3.6, kph / 3.6 + 0.1, kph / 3.6 - 0.1):
        want = round(ms * 3.6)
        if want < 1:
          continue
        self.assertEqual(nav.nav_instruction_speed_limit_kph(stock.nav_speed_limit_for_pinned(ms)), want, ms)
    self.assertIsNone(nav.nav_instruction_speed_limit_kph(stock.nav_speed_limit_for_pinned(0.0)))
    self.assertIsNone(nav.nav_instruction_speed_limit_kph(stock.nav_speed_limit_for_pinned(math.nan)))

  def test_30_ms_is_108_kmh_in_the_frame(self):
    from openpilot.selfdrive.hioniq.hioniq_bridge import nav
    self.assertEqual(nav.nav_instruction_speed_limit_kph(30.0), 30, "the pinned guess this view corrects")
    events = stock.StockAdapter().adapt([event("navInstruction", T0, speedLimit=30.0, maneuverDistance=120.0)])
    instr = next(e for e in events if e.which() == "navInstruction").navInstruction
    self.assertEqual(nav.build_nav(None, instr, None).speedLimit, 108)
    self.assertEqual(instr.maneuverDistance, 120.0)


class TestCarParams(unittest.TestCase):
  def test_reads_stock_car_params_by_fork_names(self):
    from opendbc.car.structs import car
    with tempfile.TemporaryDirectory() as d:
      self.assertIsNone(stock.read_car_params(Path(d)))
      cp = car.CarParams.new_message(brand="hyundai", carFingerprint="HYUNDAI_IONIQ_9", flags=1 << 13)
      (Path(d) / "CarParams").write_bytes(cp.to_bytes())
      got = stock.read_car_params(Path(d))
      self.assertEqual((str(got.brand), str(got.carFingerprint)), ("hyundai", "HYUNDAI_IONIQ_9"))
      self.assertEqual(getattr(got, "extFlags", 0), 0)  # absent on stock: the bridge's default
      self.assertFalse(bridge_frame.copies_front_slots(got) is None)

  def test_install_points_the_pinned_reader_at_stock(self):
    from openpilot.selfdrive.hioniq.hioniq_bridge import live
    original = live.read_car_params
    try:
      stock.install()
      self.assertIs(live.read_car_params, stock.read_car_params)
    finally:
      live.read_car_params = original


class TestGate(unittest.TestCase):
  def setUp(self):
    self.enterContext(OpenpilotPrefix())  # a params dir of its own: the runner runs test files in parallel
    self.params = Params()

  def test_registered_optional_and_off_by_default(self):
    from openpilot.oniq.lanecenter.process import OptionalProcess
    from openpilot.system.manager import process_config
    proc = process_config.managed_processes["hioniq_bridged"]
    self.assertIsInstance(proc, OptionalProcess)
    self.assertFalse(proc.should_run(True, self.params, None))
    self.params.put_bool("HioniqFrame", True, block=True)
    self.assertTrue(proc.should_run(True, self.params, None))
    self.assertFalse(proc.should_run(False, self.params, None))
    self.params.put_bool("HioniqBridgeTripped", True, block=True)
    self.assertFalse(proc.should_run(True, self.params, None))

  def test_launch_caps_count_on_stock_params(self):
    from openpilot.selfdrive.hioniq import bridged
    self.params.put_bool("HioniqFrame", True, block=True)
    for n in range(1, bridged.MAX_STARTS + 1):
      self.assertTrue(bridged.may_run(self.params, False))
      self.assertEqual(bridged.count_start(self.params), n)
    self.assertFalse(bridged.may_run(self.params, False))
    self.assertTrue(bridged.may_run(self.params, True))
    self.assertEqual(bridged.count_launch(self.params), 1)

  def test_a_dead_child_does_not_skip_the_launch_caps(self):
    from types import SimpleNamespace
    from openpilot.selfdrive.hioniq import bridged
    from openpilot.system.manager import process_config
    proc = process_config.managed_processes["hioniq_bridged"]
    self.addCleanup(setattr, proc, "proc", proc.proc)
    self.params.put_bool("HioniqFrame", True, block=True)
    self.params.put("HioniqBridgeLaunches", bridged.MAX_LAUNCHES, block=True)
    proc.proc = SimpleNamespace(exitcode=None)
    self.assertTrue(proc.should_run(True, self.params, None), "a live one keeps running past the cap")
    proc.proc = SimpleNamespace(exitcode=1)  # crashed, not reaped yet: stock asks before it reaps
    self.assertFalse(proc.should_run(True, self.params, None))
    proc.proc = None
    self.assertFalse(proc.should_run(True, self.params, None))

  def test_the_manager_imports_nothing_of_it_while_off(self):
    code = "\n".join(("import sys", "from openpilot.common.params import Params", "from openpilot.system.manager import process_config as pc",
                       "p = Params(); p.remove('HioniqFrame'); p.remove('HioniqBody')",
                       "assert not pc.managed_processes['hioniq_bridged'].should_run(True, p, None)",
                       "assert not pc.managed_processes['bodyd'].should_run(True, p, None)",
                       "print(sorted(m for m in sys.modules if 'hioniq' in m or 'oniq.body' in m))"))
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip()
    self.assertEqual(out, "[]")

  def test_frame_log_is_off_unless_it_says_1(self):
    from openpilot.selfdrive.hioniq import frame_log
    with tempfile.TemporaryDirectory() as d:
      self.assertFalse(frame_log.enabled(Path(d)))
      for value, want in (("0", False), ("1", True), ("", False)):
        (Path(d) / frame_log.ENABLE_KEY).write_text(value)
        self.assertEqual(frame_log.enabled(Path(d)), want, value)

  def test_params_defaults(self):
    self.assertFalse(self.params.get_bool("HioniqFrame"))
    self.assertFalse(self.params.get_default_value("HioniqFrameLog"))


if __name__ == "__main__":
  unittest.main()
