"""StandstillSteerTest: the host-side limits are the only safety layer (panda does not check 0x0CB angles),
so every abort path, the start conditions and the angle/rate/torque caps are tested here, on the state
machine and on the decoded LFA_ALT frames the car controller sends."""
import csv
import math
import threading
from types import SimpleNamespace as NS

import pytest

from opendbc.car import Bus, DT_CTRL, structs
from opendbc.car.hyundai import carcontroller, hyundaicanfd
from opendbc.car.hyundai import standstill_steer_test as sst
from opendbc.car.hyundai.values import CAR, HyundaiFlags

GearShifter = structs.CarState.GearShifter
THRESHOLD = 150


class Harness:
  def __init__(self, armed=True, cap=0, torque=0):
    self.params = {"armed": armed, "cap": cap, "torque": torque}
    self.cleared = 0
    self.saved = []
    self.logs = []
    self.test = sst.StandstillSteerTest(
      lambda: (self.params["armed"], self.params["cap"], self.params["torque"]),
      self.clear, THRESHOLD, self.logs.append, log_dir="/nonexistent", save_rows=lambda p, r: self.saved.append((p, r)))

    self.now = 1_000_000_000

  def clear(self):
    self.cleared += 1
    self.params["armed"] = False

  def update(self, cs, enabled=False, lat=False, inhibited=False, dt_ns=10_000_000):
    self.now += dt_ns
    return self.test.update(cs, enabled, lat, self.now, inhibited)


def make_cs(**out):
  base = dict(gearShifter=GearShifter.drive, standstill=True, vEgoRaw=0.0, brakePressed=True, canValid=True,
              steeringAngleDeg=0.0)
  base.update(out)
  return NS(out=structs.CarState(**base), doors_seatbelts={"DRIVER_DOOR": 0}, lfa_alt={}, mdps={"LFA2_ACTIVE": 1})


def tick(h, cs, follow=True, enabled=False, lat=False):
  """One frame. The simulated EPS follows the previous command exactly (one-frame lag)."""
  cmd = h.update(cs, enabled, lat)
  if follow and cmd is not None:
    cs.out.steeringAngleDeg = cmd.angle_deg
  return cmd


def trigger(h, cs, side="left"):
  # The param is polled on the first frame; a blinker already on at boot is not an edge.
  assert tick(h, cs) is None
  setattr(cs.out, f"{side}Blinker", True)
  return tick(h, cs)


def run_to_end(h, cs, max_frames=int(40 / DT_CTRL)):
  cmds = []
  for _ in range(max_frames):
    cmd = tick(h, cs)
    if cmd is None:
      return cmds
    cmds.append(cmd)
  raise AssertionError("run did not end")


# --- defaults: off means nothing ---

def test_disarmed_never_commands():
  h = Harness(armed=False)
  cs = make_cs()
  for i in range(500):
    cs.out.leftBlinker = (i // 50) % 2 == 0
    cs.out.rightBlinker = (i // 70) % 2 == 1
    assert tick(h, cs) is None
  assert h.saved == [] and h.cleared == 0


def test_params_and_keys_registered_default_off():
  from pathlib import Path
  header = (Path(__file__).resolve().parents[5] / "openpilot" / "common" / "params_keys.h").read_text()
  assert '{"AllowStandstillSteer", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, BOOL}}' in header
  assert '{"StandstillSteerTest", {CLEAR_ON_MANAGER_START | CLEAR_ON_OFFROAD_TRANSITION, BOOL}}' in header
  assert '{"StandstillSteerTestCap", {PERSISTENT, INT, "90"}}' in header
  assert '{"StandstillSteerTestTorque", {PERSISTENT, INT, "150"}}' in header


# --- a full run ---

@pytest.mark.parametrize("side,sign", [("left", 1), ("right", -1)])
def test_full_run_ladder_caps_and_return(side, sign):
  h = Harness()
  cs = make_cs()
  first = trigger(h, cs, side)
  assert first is not None and first.angle_deg == 0.0 and first.max_torque == 0.0
  cmds = [first] + run_to_end(h, cs)
  angles = [c.angle_deg for c in cmds]
  torques = [c.max_torque for c in cmds]
  # rate cap 30 deg/s, angle cap 90, torque cap 150 (defaults)
  assert max(abs(b - a) for a, b in zip(angles, angles[1:], strict=False)) <= sst.RATE_DEG_S * DT_CTRL + 1e-9
  assert max(abs(a) for a in angles) == pytest.approx(90.0)
  assert max(torques) == pytest.approx(150.0)
  assert max(abs(b - a) for a, b in zip(torques, torques[1:], strict=False)) <= 150 * DT_CTRL / sst.TORQUE_RAMP_S + 1e-9
  # first three steps hold for 2 s each at +-10, +-20, +-30, and the run returns to 0
  for step in (10, 20, 30):
    held = sum(1 for a in angles if a == sign * step)
    assert held == pytest.approx(sst.HOLD_S / DT_CTRL, abs=2)
  assert all(a * sign >= 0 for a in angles)
  assert angles[-1] == 0.0
  assert len(cmds) * DT_CTRL < sst.TIMEOUT_S
  assert h.test.last_end == "done" and h.cleared == 1 and h.test.latched
  path, rows = h.saved[0]
  assert path.startswith("/nonexistent/steer_test_") and rows[-1][-1] == "end:done"
  assert rows[0][-1] == "start"


def test_one_run_per_arming():
  h = Harness()
  cs = make_cs()
  trigger(h, cs)
  run_to_end(h, cs)
  h.params["armed"] = True  # param written back by hand without passing through 0
  cs.out.leftBlinker = False
  for _ in range(30):
    tick(h, cs)
  cs.out.leftBlinker = True
  assert tick(h, cs) is None and not h.test.active
  h.params["armed"] = False
  for _ in range(sst.PARAM_READ_FRAMES):
    tick(h, cs)
  h.params["armed"] = True
  cs.out.leftBlinker = False
  for _ in range(sst.PARAM_READ_FRAMES):
    tick(h, cs)
  cs.out.leftBlinker = True
  assert tick(h, cs) is not None


def test_blinker_already_on_when_armed_is_not_a_trigger():
  h = Harness()
  cs = make_cs(leftBlinker=True)
  for _ in range(100):
    assert tick(h, cs) is None


def test_both_edges_at_once_is_not_a_trigger():
  h = Harness()
  cs = make_cs()
  tick(h, cs)
  cs.out.leftBlinker = cs.out.rightBlinker = True
  assert tick(h, cs) is None


# --- caps ---

@pytest.mark.parametrize("cap,expect", [(0, 90), (-5, 90), (5, 10), (45, 45), (175, 175), (500, 175)])
def test_cap_clamp(cap, expect):
  assert sst.clamp_cap(cap) == expect


@pytest.mark.parametrize("torque,expect", [(0, 150), (-1, 150), (5, 10), (100, 100), (250, 250), (999, 250)])
def test_torque_clamp(torque, expect):
  assert sst.clamp_torque(torque) == expect


def test_ladder_odd_cap():
  assert sst.ladder(1, 45) == [10, 20, 30, 40, 45, 0.0]
  assert sst.ladder(-1, 10) == [-10, 0.0]


@pytest.mark.parametrize("cap", [110, 175, 500])
def test_large_cap_returns_to_center_before_timeout(cap):
  h = Harness(cap=cap, torque=999)
  cs = make_cs()
  cmds = [trigger(h, cs)] + run_to_end(h, cs)
  angles = [c.angle_deg for c in cmds]
  assert max(abs(a) for a in angles) <= 175.0
  assert max(c.max_torque for c in cmds) == 250.0
  assert max(abs(b - a) for a, b in zip(angles, angles[1:], strict=False)) <= sst.RATE_DEG_S * DT_CTRL + 1e-9
  assert h.test.last_end == "done", "time budget must bring the wheel back before the hard timeout"
  assert angles[-1] == 0.0
  assert len(cmds) * DT_CTRL < sst.TIMEOUT_S
  assert any(r[-1] == "early_return" for r in h.saved[0][1])


def test_cap_and_torque_frozen_during_run():
  h = Harness(cap=30, torque=100)
  cs = make_cs()
  trigger(h, cs)
  h.params["cap"], h.params["torque"] = 175, 250
  cmds = run_to_end(h, cs)
  assert max(abs(c.angle_deg) for c in cmds) == 30.0
  assert max(c.max_torque for c in cmds) == 100.0


# --- start conditions ---

START_BLOCKERS = {
  "gear_park": dict(gearShifter=GearShifter.park),
  "gear_reverse": dict(gearShifter=GearShifter.reverse),
  "gear_neutral": dict(gearShifter=GearShifter.neutral),
  "moving": dict(standstill=False, vEgoRaw=0.5),
  "creeping": dict(vEgoRaw=0.2),
  "no_brake": dict(brakePressed=False),
  "door": dict(doorOpen=True),
  "seatbelt": dict(seatbeltUnlatched=True),
  "pressed": dict(steeringPressed=True),
  "torque": dict(steeringTorque=THRESHOLD + 1),
  "fault_temp": dict(steerFaultTemporary=True),
  "fault_perm": dict(steerFaultPermanent=True),
  "can": dict(canValid=False),
  "not_centered": dict(steeringAngleDeg=15.0),
}


@pytest.mark.parametrize("name", list(START_BLOCKERS) + ["engaged", "lat_active", "no_lfa_alt", "no_door_signal"])
def test_start_refused(name):
  h = Harness()
  cs = make_cs(**START_BLOCKERS.get(name, {}))
  if name == "no_lfa_alt":
    cs.lfa_alt = None
  if name == "no_door_signal":
    cs.doors_seatbelts = None
  enabled, lat = name == "engaged", name == "lat_active"
  assert h.update(cs, enabled, lat) is None
  cs.out.leftBlinker = True
  assert h.update(cs, enabled, lat) is None
  assert not h.test.active and h.saved == []
  assert any("trigger ignored" in m for m in h.logs)


# --- abort paths: each ends the run on the same frame, hands the wheel back, latches and saves ---

def _set(field, value):
  return lambda h, cs: setattr(cs.out, field, value)


ABORTS = {
  "driver_override": _set("steeringPressed", True),
  "driver_torque": _set("steeringTorque", -(THRESHOLD + 1)),
  "speed": _set("vEgoRaw", 3.1 / 3.6),
  "door": _set("doorOpen", True),
  "seatbelt": _set("seatbeltUnlatched", True),
  "brake_released": _set("brakePressed", False),
  "gear": _set("gearShifter", GearShifter.park),
  "fault_temp": _set("steerFaultTemporary", True),
  "fault_perm": _set("steerFaultPermanent", True),
  "can_invalid": _set("canValid", False),
  "no_lfa_alt_template": lambda h, cs: setattr(cs, "lfa_alt", None),
  "no_door_belt_signal": lambda h, cs: setattr(cs, "doors_seatbelts", None),
  "exception": lambda h, cs: setattr(cs, "out", None),
}
EXPECTED = {"driver_torque": "driver_override", "fault_temp": "steer_fault", "fault_perm": "steer_fault",
            "exception": "exception:AttributeError"}


@pytest.mark.parametrize("name", list(ABORTS))
@pytest.mark.parametrize("at_frame", [10, 200])  # during the torque ramp and on the ladder
def test_abort_paths(name, at_frame):
  h = Harness()
  cs = make_cs()
  trigger(h, cs)
  for _ in range(at_frame):
    assert tick(h, cs) is not None
  ABORTS[name](h, cs)
  assert h.update(cs) is None
  assert not h.test.active and h.test.latched and h.cleared == 1
  assert h.test.last_end == EXPECTED.get(name, name)
  assert len(h.saved) == 1
  if name != "exception":
    assert h.saved[0][1][-1][-1] == f"end:{h.test.last_end}"


@pytest.mark.parametrize("enabled,lat", [(True, False), (False, True)])
def test_abort_when_openpilot_engages_mid_run(enabled, lat):
  h = Harness()
  cs = make_cs()
  trigger(h, cs)
  for _ in range(100):
    tick(h, cs)
  assert h.update(cs, enabled, lat) is None
  assert h.test.last_end == "openpilot_engaged"


def test_abort_when_eps_does_not_follow():
  h = Harness()
  cs = make_cs()
  trigger(h, cs)
  frames = 0
  while tick(h, cs, follow=False) is not None:
    frames += 1
  assert h.test.last_end == "not_tracking"
  # torque ramp 0.5 s, 8 deg at 30 deg/s, then 1 s of sustained error
  expected = sst.TORQUE_RAMP_S + sst.TRACK_ERROR_DEG / sst.RATE_DEG_S + sst.TRACK_ERROR_S
  assert frames * DT_CTRL == pytest.approx(expected, abs=0.05)


def test_abort_on_instant_angle_error():
  h = Harness()
  cs = make_cs()
  trigger(h, cs)
  for _ in range(100):
    tick(h, cs)
  cs.out.steeringAngleDeg = h.test.cmd + 21.0  # wheel jumps (e.g. a wheel knock or a bad sensor)
  assert h.update(cs) is None
  assert h.test.last_end == "angle_error"


def test_eps_lag_within_tracking_tolerance_does_not_abort():
  h = Harness(cap=100)
  cs = make_cs()
  lagged = []
  cmd = trigger(h, cs)
  for _ in range(int(35 / DT_CTRL)):
    lagged.append(cmd.angle_deg)
    cs.out.steeringAngleDeg = lagged[-25] if len(lagged) >= 25 else lagged[0]  # 0.25 s EPS lag
    cmd = h.update(cs)
    if cmd is None:
      break
  assert h.test.last_end == "done"


def test_abort_when_param_turned_off():
  h = Harness()
  cs = make_cs()
  trigger(h, cs)
  for _ in range(100):
    tick(h, cs)
  h.params["armed"] = False
  for _ in range(sst.PARAM_READ_FRAMES):
    if tick(h, cs) is None:
      break
  assert not h.test.active and h.test.last_end == "param_off"


def test_hard_timeout(monkeypatch):
  monkeypatch.setattr(sst, "RETURN_MARGIN_S", -1000.0)  # disable the time budget to reach the hard stop
  h = Harness(cap=175)
  cs = make_cs()
  trigger(h, cs)
  frames = 1 + len(run_to_end(h, cs))
  assert h.test.last_end == "timeout"
  assert frames * DT_CTRL == pytest.approx(sst.TIMEOUT_S, abs=0.02)


def test_save_and_clear_failures_do_not_raise():
  def boom(*a):
    raise OSError("disk")
  h = Harness()
  h.test._save_rows = boom
  h.test._clear_arm = boom
  cs = make_cs()
  trigger(h, cs)
  cs.out.steeringPressed = True
  assert h.update(cs) is None
  assert h.test.latched


def test_csv_writer(tmp_path):
  h = Harness()
  h.test._save_rows = sst.write_csv
  h.test._log_dir = str(tmp_path / "steer_test")
  cs = make_cs()
  trigger(h, cs)
  for _ in range(60):
    tick(h, cs)
  cs.out.brakePressed = False
  tick(h, cs)
  files = list((tmp_path / "steer_test").glob("steer_test_*.csv"))
  assert len(files) == 1
  rows = list(csv.DictReader(files[0].open()))
  assert list(rows[0]) == list(sst.CSV_FIELDS)
  assert rows[0]["event"] == "start" and rows[-1]["event"] == "end:brake_released"
  assert rows[-1]["max_torque_cmd"] == "0"
  assert rows[10]["lfa2_active"] == "1"


# --- car controller: LFA_ALT frames on CAN ---

def decode_lfa_alt(data):
  active = (data[3] >> 4) & 0x3
  raw = data[4] | ((data[5] & 0x3F) << 8)
  if raw & 0x2000:
    raw -= 0x4000
  # hyundaicanfd packs LKAS_ANGLE_CMD = -apply_angle with scale -0.1, so raw * 0.1 is apply_angle
  return active, raw * 0.1, data[6]


def setup_controller(monkeypatch, settings):
  def get_int(key):
    return settings.get(key, 0)

  params = NS(get_int=get_int, get_bool=lambda key: bool(settings.get(key, False)),
              put_bool_nonblocking=lambda key, val: settings.__setitem__(key, val))
  monkeypatch.setattr(carcontroller, "Params", lambda: params)
  monkeypatch.setattr(hyundaicanfd, "Params", lambda: params)
  monkeypatch.setattr(hyundaicanfd, "create_lfahda_cluster", lambda *a, **kw: [])
  monkeypatch.setattr(carcontroller.CarController, "create_button_messages", lambda *a, **kw: [])
  saved = []
  flags = HyundaiFlags.CANFD | HyundaiFlags.ANGLE_CONTROL | HyundaiFlags.CAMERA_SCC
  cp = structs.CarParams(carFingerprint=CAR.KIA_EV6, flags=int(flags), wheelbase=3.0, steerRatio=14.26)
  controller = carcontroller.CarController({Bus.pt: "hyundai_canfd_generated"}, cp)
  controller.standstill_steer_test._save_rows = lambda p, r: saved.append(r)
  cs = make_cs()
  cs.modelV2 = NS(frameId=1, position=NS(yStd=[0.1] * 33))
  cs.is_metric, cs.adrv_0x161, cs.steer_touch_2af, cs.lfa = True, None, None, {}
  cs.mdps = None
  cc = structs.CarControl(enabled=False, latActive=False)
  return controller, cs, cc, saved


def ctl_step(controller, cs, cc):
  actuators, messages = controller.update(cc.as_reader(), cs, (controller.frame + 1) * 10_000_000)
  return actuators, decode_lfa_alt(next(d for a, d, b in messages if a == 0xCB)), messages


def test_platforms_without_angle_camera_scc_have_no_tester(monkeypatch):
  monkeypatch.setattr(carcontroller, "Params", lambda: NS(get_int=lambda k: 0, get_bool=lambda k: False))
  for flags in (HyundaiFlags.CANFD, HyundaiFlags.CANFD | HyundaiFlags.CAMERA_SCC,
                HyundaiFlags.CANFD | HyundaiFlags.ANGLE_CONTROL, 0):
    cp = structs.CarParams(carFingerprint=CAR.KIA_EV6, flags=int(flags), wheelbase=3.0, steerRatio=14.26)
    assert carcontroller.CarController({Bus.pt: "hyundai_canfd_generated"}, cp).standstill_steer_test is None


def test_default_off_can_output_identical_to_no_tester(monkeypatch):
  a, cs_a, cc, _ = setup_controller(monkeypatch, {"MaxAngleFrames": 89})
  b, cs_b, _, _ = setup_controller(monkeypatch, {"MaxAngleFrames": 89})
  b.standstill_steer_test = None
  for i in range(400):
    for cs in (cs_a, cs_b):
      cs.out.leftBlinker = (i // 40) % 2 == 0
      cs.out.rightBlinker = (i // 55) % 2 == 1
      cs.modelV2.frameId = i // 5 + 1
    out_a = ctl_step(a, cs_a, cc)
    out_b = ctl_step(b, cs_b, cc)
    assert out_a[2] == out_b[2]
    assert out_a[0].to_dict() == out_b[0].to_dict()
    assert out_a[1][0] == 1 and out_a[1][2] == 0


def test_controller_sends_ramp_and_releases_on_abort(monkeypatch):
  settings = {"MaxAngleFrames": 89, "StandstillSteerTest": True, "StandstillSteerTestCap": 30,
              "StandstillSteerTestTorque": 120}
  controller, cs, cc, saved = setup_controller(monkeypatch, settings)
  actuators, lfa, _ = ctl_step(controller, cs, cc)
  assert lfa[0] == 1 and lfa[2] == 0
  cs.out.leftBlinker = True
  sent = []
  for _ in range(600):  # torque ramp 0.5 s, then 10 / 20 / 30 with 2 s holds
    actuators, lfa, _ = ctl_step(controller, cs, cc)
    sent.append(lfa)
    cs.out.steeringAngleDeg = lfa[1]  # EPS follows
    assert lfa[0] == 2
    assert abs(actuators.torqueOutputCan - lfa[2]) <= 0.5
    assert actuators.steeringAngleDeg == pytest.approx(lfa[1], abs=0.05)
  # apply_angle_last stays the normal (measured) value, not the test command
  assert controller.apply_angle_last == pytest.approx(cs.out.steeringAngleDeg, abs=1.0)
  angles = [s[1] for s in sent]
  assert max(abs(x - y) for x, y in zip(angles, angles[1:], strict=False)) <= 0.3 + 0.1 + 1e-6  # 0.1 deg CAN resolution
  assert max(angles) <= 30.0 + 0.05 and min(angles) >= -0.05
  assert max(s[2] for s in sent) == 120
  assert 29.9 <= max(angles)
  # driver grabs the wheel: the very same frame goes back to ACTIVE=1 with zero torque
  cs.out.steeringPressed = True
  actuators, lfa, _ = ctl_step(controller, cs, cc)
  assert lfa[0] == 1 and lfa[2] == 0
  assert actuators.torqueOutputCan == 0
  assert settings["StandstillSteerTest"] is False
  assert saved and saved[0][-1][-1] == "end:driver_override"
  cs.out.steeringPressed = False
  for _ in range(50):
    actuators, lfa, _ = ctl_step(controller, cs, cc)
    assert lfa[0] == 1 and lfa[2] == 0
  assert math.isfinite(actuators.steeringAngleDeg)


# --- review r1 ---

def test_trigger_needs_exactly_one_blinker_output():
  # left already on (e.g. hazards half-seen), then right rises: not a trigger
  h = Harness()
  cs = make_cs(leftBlinker=True)
  for _ in range(2 * sst.PARAM_READ_FRAMES):
    assert tick(h, cs) is None
  cs.out.rightBlinker = True
  assert tick(h, cs) is None and not h.test.active
  # both off, then hazards (both rise together): not a trigger
  cs.out.leftBlinker = cs.out.rightBlinker = False
  tick(h, cs)
  cs.out.leftBlinker = cs.out.rightBlinker = True
  assert tick(h, cs) is None and not h.test.active
  # back to a single side: a fresh edge with the other side off starts
  cs.out.leftBlinker = cs.out.rightBlinker = False
  tick(h, cs)
  cs.out.rightBlinker = True
  assert tick(h, cs) is not None and h.test.targets[0] < 0


def test_start_refused_while_controls_inhibited():
  h = Harness()
  cs = make_cs()
  h.update(cs, inhibited=True)
  cs.out.leftBlinker = True
  assert h.update(cs, inhibited=True) is None
  assert not h.test.active and any("output_inhibited" in m for m in h.logs)


@pytest.mark.parametrize("at_frame", [10, 200])
def test_abort_when_controls_inhibited_mid_run(at_frame):
  h = Harness()
  cs = make_cs()
  trigger(h, cs)
  for _ in range(at_frame):
    assert tick(h, cs) is not None
  assert h.update(cs, inhibited=True) is None
  assert h.test.last_end == "output_inhibited" and h.test.latched


@pytest.mark.parametrize("alert", [11, 15, 21, 26])
def test_stock_emergency_steering_blocks_start_and_aborts(alert):
  h = Harness()
  cs = make_cs()
  cs.adrv_0x161 = {"ALERTS_1": alert}
  h.update(cs)
  cs.out.leftBlinker = True
  assert h.update(cs) is None and not h.test.active
  assert any("stock_emergency_steering" in m for m in h.logs)
  # alert appears during the torque ramp: the run ends at once, so no ramp can complete behind stock frames
  cs.adrv_0x161 = {"ALERTS_1": 0}
  cs.out.leftBlinker = False
  h.update(cs)
  cs.out.leftBlinker = True
  assert h.update(cs) is not None
  for _ in range(5):
    tick(h, cs)
  cs.adrv_0x161 = {"ALERTS_1": alert}
  assert h.update(cs) is None
  assert h.test.last_end == "stock_emergency_steering"


@pytest.mark.parametrize("gap_ns", [60_000_000, 2_000_000_000, -10_000_000])
def test_run_never_resumes_across_an_update_gap(gap_ns):
  h = Harness()
  cs = make_cs()
  trigger(h, cs)
  for _ in range(100):
    tick(h, cs)
  assert h.update(cs, dt_ns=gap_ns) is None
  assert h.test.last_end == "update_gap"


def test_timeout_is_wall_time(monkeypatch):
  monkeypatch.setattr(sst, "RETURN_MARGIN_S", -1000.0)
  h = Harness(cap=175)
  cs = make_cs()
  trigger(h, cs)
  start = h.now
  while (cmd := h.update(cs, dt_ns=40_000_000)) is not None:  # slow but gap-free updates
    cs.out.steeringAngleDeg = cmd.angle_deg
  assert h.test.last_end == "timeout"
  assert (h.now - start) * 1e-9 == pytest.approx(sst.TIMEOUT_S, abs=0.05)


def test_runs_in_the_same_second_get_separate_csv_files(tmp_path, monkeypatch):
  monkeypatch.setattr(sst.time, "strftime", lambda fmt, t=None: "20261212-120000")
  h = Harness()
  h.test._save_rows = sst.write_csv
  h.test._log_dir = str(tmp_path)
  cs = make_cs()
  for _ in range(2):
    h.params["armed"] = False
    cs.out.leftBlinker = False
    for _ in range(sst.PARAM_READ_FRAMES):
      tick(h, cs)
    h.params["armed"] = True
    for _ in range(sst.PARAM_READ_FRAMES):
      tick(h, cs)
    cs.out.leftBlinker = True
    assert tick(h, cs) is not None
    for _ in range(20):
      tick(h, cs)
    cs.out.brakePressed = False
    tick(h, cs)
    cs.out.brakePressed = True
  files = sorted(tmp_path.glob("steer_test_20261212-120000_*.csv"))
  assert len(files) == 2
  assert all(len(list(csv.reader(f.open()))) == 23 for f in files)  # header + start + 20 + end


def test_new_controller_instance_never_loses_a_run(tmp_path, monkeypatch):
  # Frozen clock and a restarted controller at the same frame: every run still gets its own file.
  monkeypatch.setattr(sst.time, "strftime", lambda fmt, t=None: "20261212-120000")
  paths = []
  for _ in range(3):
    h = Harness()
    h.test._save_rows = lambda p, r: (sst.write_csv(p, r), paths.append(p))
    h.test._log_dir = str(tmp_path)
    cs = make_cs()
    trigger(h, cs)
    for _ in range(5):
      tick(h, cs)
    cs.out.brakePressed = False
    tick(h, cs)
  assert len(set(paths)) == 3
  assert sorted(p.name for p in tmp_path.iterdir()) == sorted(p.rsplit("/", 1)[1] for p in paths)
  assert all(len(list(csv.reader(open(p)))) == 8 for p in paths)  # header + start + 5 + end


def test_csv_name_is_timestamp_and_uuid(monkeypatch):
  monkeypatch.setattr(sst.time, "strftime", lambda fmt, t=None: "20261212-120000")
  a, b = sst.csv_path_for_run("/d"), sst.csv_path_for_run("/d")
  assert a != b
  for p in (a, b):
    name = p.rsplit("/", 1)[1]
    assert p.startswith("/d/steer_test_20261212-120000_") and name.endswith(".csv")
    assert len(name.removeprefix("steer_test_20261212-120000_").removesuffix(".csv")) == 32


def _lfa(messages):
  return next(d for a, d, b in messages if a == 0x12A)


def test_lfa_frame_keeps_real_lat_active_during_a_run(monkeypatch):
  settings = {"MaxAngleFrames": 89, "StandstillSteerTest": True, "StandstillSteerTestCap": 30}
  # Params is patched module-wide, so both controllers share the armed settings; the plain one has no tester.
  armed, cs_a, cc, _ = setup_controller(monkeypatch, settings)
  plain, cs_b, _, _ = setup_controller(monkeypatch, settings)
  plain.standstill_steer_test = None
  ran = 0
  for i in range(400):
    for cs in (cs_a, cs_b):
      cs.out.leftBlinker = i >= 20
    _, lfa_alt, msgs_a = ctl_step(armed, cs_a, cc)
    _, _, msgs_b = ctl_step(plain, cs_b, cc)
    cs_a.out.steeringAngleDeg = lfa_alt[1]
    ran += lfa_alt[0] == 2
    assert _lfa(msgs_a) == _lfa(msgs_b)
  assert ran > 300


def test_controller_stops_when_card_inhibits(monkeypatch):
  settings = {"MaxAngleFrames": 89, "StandstillSteerTest": True}
  controller, cs, cc, saved = setup_controller(monkeypatch, settings)
  ctl_step(controller, cs, cc)
  cs.out.leftBlinker = True
  for _ in range(100):
    _, lfa, _ = ctl_step(controller, cs, cc)
    cs.out.steeringAngleDeg = lfa[1]
  assert lfa[0] == 2
  controller.controls_inhibited = True
  _, lfa, _ = ctl_step(controller, cs, cc)
  assert lfa[0] == 1 and lfa[2] == 0
  assert saved[0][-1][-1] == "end:output_inhibited"


# --- review r2: queued allowance commands are re-checked on the controller's own CarState ---

@pytest.mark.parametrize("change,expect", [
  (None, 2),
  ("doors_missing", 1),
  ("door_open", 1),
  ("belt", 1),
  ("gear", 1),
  ("pressed", 1),
  ("raw_torque", 1),
  ("raw_torque_at_threshold", 2),
  ("wheel", 1),
])
def test_allowance_command_rechecked_on_apply(monkeypatch, change, expect):
  # The setting is already off at apply time (or never read): the mark alone drives the re-check.
  controller, cs, _, _ = setup_controller(monkeypatch, {"MaxAngleFrames": 89, "AllowStandstillSteer": False})
  if change == "doors_missing":
    cs.doors_seatbelts = None
  elif change == "door_open":
    cs.out.doorOpen = True
  elif change == "belt":
    cs.out.seatbeltUnlatched = True
  elif change == "gear":
    cs.out.gearShifter = GearShifter.reverse
  elif change == "pressed":
    cs.out.steeringPressed = True
  elif change == "raw_torque":
    cs.out.steeringTorque = -(controller.params.STEER_THRESHOLD + 1)  # steeringPressed still False
  elif change == "raw_torque_at_threshold":
    cs.out.steeringTorque = controller.params.STEER_THRESHOLD
  elif change == "wheel":
    cs.out.steeringAngleDeg = 250.0
  cc = structs.CarControl(enabled=True, latActive=True, standstillSteer=True)
  for _ in range(3):
    _, lfa, _ = ctl_step(controller, cs, cc)
  assert lfa[0] == expect


def test_unmarked_lat_active_is_never_touched(monkeypatch):
  # Release commands carry no mark: missing door data, open door etc. change nothing (identical to release).
  controller, cs, _, _ = setup_controller(monkeypatch, {"MaxAngleFrames": 89, "AllowStandstillSteer": True})
  cs.doors_seatbelts = None
  cs.out.doorOpen = True
  cc = structs.CarControl(enabled=True, latActive=True)
  for _ in range(3):
    _, lfa, _ = ctl_step(controller, cs, cc)
  assert lfa[0] == 2


# --- review r6 ---

def test_raw_torque_spike_drops_allowance_for_that_update_and_resumes_from_the_wheel(monkeypatch):
  # One raw driver-torque sample over the threshold (steeringPressed still False) turns LFA_ALT off on that update.
  # controlsd still marks the next command, so steering comes back, starting from where the driver left the wheel.
  controller, cs, _, _ = setup_controller(monkeypatch, {"MaxAngleFrames": 89, "AllowStandstillSteer": False})
  cc = structs.CarControl(enabled=True, latActive=True, standstillSteer=True)
  for _ in range(5):
    _, lfa, _ = ctl_step(controller, cs, cc)
  assert lfa[0] == 2
  cs.out.steeringTorque = controller.params.STEER_THRESHOLD + 50
  cs.out.steeringAngleDeg = 15.0  # the driver turned the wheel
  _, lfa, _ = ctl_step(controller, cs, cc)
  assert lfa[0] == 1
  cs.out.steeringTorque = 0
  _, lfa, _ = ctl_step(controller, cs, cc)
  assert lfa[0] == 2
  # Starts at the wheel (15) and heads for the planner's 0 at the normal angle rate limit: no step back to 0.
  assert 13.0 < lfa[1] <= 15.0


def test_unmarked_lat_active_ignores_raw_torque(monkeypatch):
  controller, cs, _, _ = setup_controller(monkeypatch, {"MaxAngleFrames": 89, "AllowStandstillSteer": True})
  cs.out.steeringTorque = controller.params.STEER_THRESHOLD + 50
  cc = structs.CarControl(enabled=True, latActive=True)
  for _ in range(3):
    _, lfa, _ = ctl_step(controller, cs, cc)
  assert lfa[0] == 2


def run_with_interval(h, cs, intervals):
  """Drive a run with the given update intervals (cycled); the EPS follows each command."""
  start = h.now
  cmds, times = [], []
  i = 0
  while True:
    cmd = h.update(cs, dt_ns=intervals[i % len(intervals)])
    i += 1
    if cmd is None:
      return cmds, times, (h.now - start) * 1e-9
    cmds.append(cmd.angle_deg)
    times.append(h.now)
    cs.out.steeringAngleDeg = cmd.angle_deg
    assert i < 100_000


@pytest.mark.parametrize("intervals_ms", [[10], [20], [40], [50], [10, 40, 50, 20, 30]])
def test_full_cap_returns_to_center_at_any_accepted_update_rate(intervals_ms):
  # Reviewer repro: cap 175, slower updates within the accepted gap, EPS following. The command must move at
  # 30 deg/s of wall time and the time budget must bring it home before the hard timeout.
  h = Harness(cap=175, torque=250)
  cs = make_cs()
  assert trigger(h, cs) is not None
  cmds, times, wall = run_with_interval(h, cs, [ms * 1_000_000 for ms in intervals_ms])
  assert h.test.last_end == "done"
  assert cmds[-1] == 0.0 and wall < sst.TIMEOUT_S
  assert max(abs(c) for c in cmds) <= 175.0
  pairs = list(zip(cmds, times, strict=True))
  for (a, ta), (b, tb) in zip(pairs, pairs[1:], strict=False):
    assert abs(b - a) <= sst.RATE_DEG_S * (tb - ta) * 1e-9 + 1e-9
    assert abs(b - a) <= sst.MAX_STEP_DEG + 1e-9


@pytest.mark.parametrize("interval_ms", [10, 40])
def test_hold_and_torque_ramp_are_wall_time(interval_ms):
  h = Harness()
  cs = make_cs()
  trigger(h, cs)
  cmds, times, _ = run_with_interval(h, cs, [interval_ms * 1_000_000])
  held = [t for c, t in zip(cmds, times, strict=True) if c == 10.0]
  assert (held[-1] - held[0]) * 1e-9 == pytest.approx(sst.HOLD_S, abs=interval_ms * 1e-3 * 1.5)
  torque_end = next(r for r in h.saved[0][1] if r[-1] == "ladder")
  assert float(torque_end[1]) == pytest.approx(sst.TORQUE_RAMP_S, abs=interval_ms * 1e-3 * 1.5)


@pytest.mark.parametrize("interval_ms", [10, 40])
def test_not_tracking_abort_is_wall_time(interval_ms):
  h = Harness()
  cs = make_cs()
  trigger(h, cs)
  start = h.now
  while h.update(cs, dt_ns=interval_ms * 1_000_000) is not None:  # EPS never follows
    pass
  assert h.test.last_end == "not_tracking"
  expected = sst.TORQUE_RAMP_S + sst.TRACK_ERROR_DEG / sst.RATE_DEG_S + sst.TRACK_ERROR_S
  assert (h.now - start) * 1e-9 == pytest.approx(expected, abs=interval_ms * 1e-3 * 2)


def test_clock_that_does_not_advance_is_an_update_gap():
  h = Harness()
  cs = make_cs()
  trigger(h, cs)
  tick(h, cs)
  assert h.update(cs, dt_ns=0) is None
  assert h.test.last_end == "update_gap"


# --- review r3 ---

def join_writers():
  for t in threading.enumerate():
    if t.name == "steer_test_csv":
      t.join(5)

def test_background_writer_logs_the_saved_path(tmp_path):
  logs = []
  target = tmp_path / "steer_test_x.csv"
  sst.write_csv_in_background(str(target), [("row",)], logs.append)
  join_writers()
  assert logs == [f"StandstillSteerTest: csv saved {target}"]
  assert list(csv.reader(target.open()))[1] == ["row"]


def test_background_writer_logs_failures(tmp_path):
  logs = []
  blocker = tmp_path / "file"
  blocker.write_text("")
  sst.write_csv_in_background(str(blocker / "sub" / "steer_test.csv"), [], logs.append)
  join_writers()
  assert len(logs) == 1 and "csv save failed" in logs[0]


def test_default_saver_uses_the_tester_log(tmp_path):
  logs = []
  t = sst.StandstillSteerTest(lambda: (True, 0, 0), lambda: None, THRESHOLD, logs.append, log_dir=str(tmp_path))
  t._save_rows(str(tmp_path / "steer_test_y.csv"), [])
  join_writers()
  assert any(m.startswith("StandstillSteerTest: csv saved ") for m in logs)


# --- review r4 ---

def test_falsy_saver_is_still_used():
  class Saver:
    def __init__(self):
      self.calls = []

    def __call__(self, path, rows):
      self.calls.append((path, rows))

    def __bool__(self):
      return False

  saver = Saver()
  h = Harness()
  h.test = sst.StandstillSteerTest(lambda: (True, 0, 0), lambda: None, THRESHOLD, save_rows=saver)
  cs = make_cs()
  trigger(h, cs)
  cs.out.brakePressed = False
  tick(h, cs)
  assert len(saver.calls) == 1 and saver.calls[0][1][-1][-1] == "end:brake_released"


def test_failed_csv_write_only_logs_and_never_changes_steering(tmp_path):
  # The default background saver aimed at an unwritable directory: the run ends, the wheel is handed back,
  # the arm param is cleared, and the failure shows up only in the log.
  blocker = tmp_path / "file"
  blocker.write_text("")
  h = Harness()
  h.test = sst.StandstillSteerTest(lambda: (h.params["armed"], 0, 0), h.clear, THRESHOLD, h.logs.append,
                                   log_dir=str(blocker / "sub"))
  cs = make_cs()
  trigger(h, cs)
  for _ in range(5):
    assert tick(h, cs) is not None
  cs.out.brakePressed = False
  assert tick(h, cs) is None
  join_writers()
  assert h.test.latched and h.test.last_end == "brake_released" and h.cleared == 1
  assert any("csv save failed" in m for m in h.logs)
  assert tick(h, cs) is None
