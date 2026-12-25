"""Standstill steering test, end to end: the car's frames, card's gate, the real events and state machine, the car controller
and the panda's safety code. First of all: releasing the brake must never let the car set off."""
import ast
import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

from opendbc.car.hyundai.tests.test_hyundai_ioniq9_controller import LFA_ALT, SCC_CONTROL, Loop, lfa_alt_fields, only, scc_accel
from opendbc.car.hyundai.values import CAR, Buttons, HyundaiSafetyFlags
from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.common.params import ParamKeyFlag, Params
from openpilot.oniq import owner, steer_test
from openpilot.oniq.settings.live import LiveSettings, parse_bool
from openpilot.oniq.steer_test import REQUEST, STOP, StatusFile, parse_request, read_link
from openpilot.selfdrive.car.car_events import CarEvents
from openpilot.selfdrive.car.cruise import VCruiseHelper
from openpilot.selfdrive.selfdrived.state import StateMachine

CARD = Path(__file__).resolve().parents[2] / "selfdrive/car/card.py"
State = log.SelfdriveState.OpenpilotState
LAG = 3  # frames from a carState to the CarControl that knows it: selfdrived, controlsd, card


def card_block(function: str, source: str):
  func = next(n for n in ast.walk(ast.parse(CARD.read_text())) if isinstance(n, ast.FunctionDef) and n.name == function)
  node = next(n for n in func.body if isinstance(n, ast.If) and source in ast.unparse(n.test))
  return compile(ast.Module(body=[node], type_ignores=[]), str(CARD), "exec")


def acc_mode(dat: bytes) -> int:
  return (dat[8] >> 4) & 0x7


class Rig(Loop):
  """openpilot always asks for full acceleration, and for the opposite lock: neither may ever reach the car"""

  def __init__(self, setting=True, gate=True):
    super().__init__(alpha_long=True)
    self.set_speed(0.)
    self.bench.values["MDPS"]["MDPS_EstStrAnglVal"] = 0.
    self.setting = setting
    self.gate = card_block("state_update", "self.standstill_steer is not None") if gate else None
    self.card = NS(standstill_steer=self.CI.CC.standstill_steer,
                   live=NS(values={REQUEST: None, STOP: None}), sm={}, v_cruise_helper=VCruiseHelper(self.CP))
    self.events, self.machine = CarEvents(self.CP), StateMachine()
    self.prev = car.CarState.new_message()
    self.pending = [(False, False)] * LAG
    self.states: list = []
    self.scc: list[tuple[int, int, int]] = []
    self.lfa: list[dict] = []

  def rx(self, dt=10_000_000, cam_delay=None):
    CS = super().rx(dt, cam_delay)
    enabled = self.pending[0][0]
    self.card.sm = {"carControl": NS(enabled=enabled)}
    if self.setting is not None:
      self.card.live.values = {**self.card.live.values, "StandstillSteerTest": self.setting}
    if self.gate is not None:
      exec(self.gate, {"REQUEST": REQUEST, "STOP": STOP, "self": self.card, "CS": CS})
    self.card.v_cruise_helper.update_v_cruise(CS, enabled, True)
    CS_msg = CS.as_reader() if hasattr(CS, "as_reader") else CS
    self.pending.append(self.machine.update(self.events.update(CS_msg, self.prev, car.CarControl.new_message())))
    self.states.append(self.machine.state)
    self.prev = CS_msg
    return CS

  def frame(self, n=1):
    for _ in range(n):
      enabled, active = self.pending[0]
      sends = self.step(enabled=enabled, lat_active=active, long_active=enabled, accel=2.0, angle=-170.)
      self.pending.pop(0)
      assert all(allowed for *_, allowed in sends), [hex(a) for a, _, _, ok in sends if not ok]
      self.scc += [(acc_mode(d), *scc_accel(d)) for a, _, d, _ in sends if a == SCC_CONTROL]
      self.lfa.append(lfa_alt_fields(only(sends, LFA_ALT)[2]))
    return self

  def brake(self, on):
    self.bench.values["TCS"]["DriverBraking"] = int(on)
    return self

  def set_button(self):
    for button in (Buttons.SET_DECEL, Buttons.NONE):
      self.bench.values["CRUISE_BUTTONS"]["CRUISE_BUTTONS"] = button
      self.frame(10)
    return self

  def lamp(self, left):
    self.bench.values["BLINKERS"]["LEFT_LAMP_ALT" if left else "RIGHT_LAMP_ALT"] = 1
    return self

  def ready(self):
    self.frame(20).brake(True).frame(20).set_button().frame(110)
    assert self.machine.state == State.preEnabled and self.lib.get_controls_allowed()
    return self

  @property
  def test(self):
    return self.CI.CC.standstill_steer


def check_brake_release(seconds):
  rig = Rig().ready()
  if seconds:
    rig.lamp(left=True).frame(int(seconds * 100))
    assert rig.test.running == (seconds < 60)
  rig.scc.clear()
  rig.states.clear()
  rig.lfa.clear()
  rig.brake(False).frame(300)
  assert State.enabled not in rig.states and rig.states[0] == State.disabled  # on the very carState that shows the release
  assert set(rig.scc) == {(0, 0, 0)}  # no ACC mode, no acceleration, from the same frame on
  assert all((f["lvl2"], f["gain"]) == (1, 0) for f in rig.lfa)


@patch.dict(os.environ, {owner.ENV: '["developer_items"]'})
def check_card_opt_in(kw):
  tester = object()
  CP = NS(carFingerprint=kw.get("fingerprint", CAR.HYUNDAI_IONIQ_9), openpilotLongitudinalControl=kw.get("long", True),
          safetyConfigs=[NS(safetyParam=kw.get("param", 0x640D))])
  self = NS(CP=CP, CI=NS(CC=NS(standstill_steer=tester)), standstill_steer=None)
  func = next(n for n in ast.walk(ast.parse(CARD.read_text())) if isinstance(n, ast.FunctionDef) and n.name == "__init__")
  node = next(n for n in func.body if isinstance(n, ast.If) and "self.standstill_steer = self.CI.CC" in ast.unparse(n))
  exec(compile(ast.Module(body=[node], type_ignores=[]), str(CARD), "exec"),
       {"self": self, "owner": owner, "controller_available": kw.get("controller", True), "HyundaiCar": CAR, "HyundaiSafetyFlags": HyundaiSafetyFlags})
  assert (self.standstill_steer is tester) == (not kw)


class Device:
  """steer_test.py beside card's settings thread and the car, all on the car's clock: its sleeps are the car's frames"""

  def __init__(self, armed=True):
    self.tmp = tempfile.TemporaryDirectory()
    self.path, self.link = Path(self.tmp.name) / "status", Path(self.tmp.name) / "link"
    self.linked = True
    self.params = Params(self.tmp.name)
    if armed:
      self.params.put_bool("StandstillSteerTest", True, block=True)  # the driver, on the settings page
    func = next(n for n in ast.walk(ast.parse(CARD.read_text())) if isinstance(n, ast.FunctionDef) and n.name == "__init__")
    node = next(n for n in func.body if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "self.live")
    self.rig = Rig(setting=None)
    self.rig.card.params = self.params
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(CARD), "exec"),
         {"self": self.rig.card, "LiveSettings": LiveSettings, "parse_bool": parse_bool, "parse_request": parse_request, "REQUEST": REQUEST, "STOP": STOP})
    self.status = StatusFile(self.path)
    self.frames = 0
    self.at: dict = {}  # what happens at a time (s) while the script runs

  def sleep(self, seconds):
    for _ in range(round(seconds * 100)):
      if self.frames % 10 == 0:
        self.rig.card.live.poll()
        self.status.write(self.rig.test.status)
        if self.rig.test.running:
          self.rig.test.link = read_link(self.link)
      for t in [t for t in self.at if t * 100 <= self.frames]:
        self.at.pop(t)()
      self.rig.frame()
      self.frames += 1

  def run(self, *argv):
    self.frames = 0
    clock = NS(sleep=self.sleep, monotonic=lambda: self.rig.bench.t * 1e-9, monotonic_ns=lambda: self.rig.bench.t)
    with patch.object(steer_test, "time", clock), patch.object(steer_test, "heard", lambda: self.linked), contextlib.redirect_stdout(io.StringIO()) as out:
      code = steer_test.main(list(argv), self.params, self.path, self.link)
    return code, out.getvalue()


class TestSentAngle(unittest.TestCase):
  """The same from the script: file, card's settings, controller, panda, and what it prints"""

  def ready(self):
    device = Device()
    device.sleep(0.3)
    device.rig.ready()
    return device

  def test_an_angle_and_back(self):
    device = self.ready()
    code, out = device.run("to", "90", "left")
    assert code == 0 and "asked 90.0 deg, reached 90.0 deg" in out and "faults none" in out, out
    assert max(f["angle"] for f in device.rig.lfa) == 900
    assert "turning, next 0.0" in device.run("status")[1]
    device.sleep(8)  # the script is gone: the wheel comes back
    assert abs(device.rig.measured()) < 1 and device.rig.machine.state == State.disabled
    code, out = device.run("max", "right")
    assert code == 1 and "refused: disengaged" in out  # SET again first

  def test_link_lost(self):
    # the network goes at 6 s of a way to 175: the step to 50 is finished and held, and the wheel comes back
    device = self.ready()
    device.at = {6.: lambda: setattr(device, "linked", False)}
    code, out = device.run("max", "left")
    assert code == 1 and "ended: done" in out, out
    assert max(f["angle"] for f in device.rig.lfa) == 500 and abs(device.rig.measured()) < 1

  def test_replaced_by_another_script(self):
    device = self.ready()
    device.at = {3.: lambda: device.params.put(REQUEST, f"{device.rig.bench.t} 175.0", block=True)}
    code, out = device.run("to", "90", "left")
    assert code == 1 and "replaced by a newer request" in out, out
    # and its line on stdin no longer speaks for anyone
    assert read_link(device.link)[0] != device.rig.test.run_request
    device.sleep(20)
    assert max(f["angle"] for f in device.rig.lfa) <= 500 and not device.rig.test.running

  def test_file_cleared_while_running(self):
    device = self.ready()
    device.at = {5.: lambda: device.params.remove("StandstillSteerTest")}
    code, out = device.run("to", "90", "left")
    assert code == 1 and "ended: setting_off" in out, out

  def test_nobody_on_stdin(self):
    device = self.ready()
    device.linked = False
    assert device.run("max", "left")[0] == 1
    assert max(f["angle"] for f in device.rig.lfa) == 250

  def test_the_most(self):
    device = self.ready()
    code, out = device.run("max", "right")
    assert code == 0 and "asked -175.0 deg, reached -175.0 deg" in out and out.count("\n") == 8, out
    assert device.run("center")[0] == 0 and abs(device.rig.measured()) < 1

  def test_brake_released_with_a_sent_angle(self):
    device = self.ready()

    def release():
      device.rig.scc.clear()
      device.rig.states.clear()
      device.rig.brake(False)
    device.at = {5.: release}
    code, out = device.run("to", "90", "left")
    assert code == 1 and "ended: brake_released" in out, out
    device.sleep(3)
    assert State.enabled not in device.rig.states and set(device.rig.scc) == {(0, 0, 0)}

  def test_stop(self):
    device = self.ready()
    device.at = {5.: lambda: device.params.put(STOP, "1", block=True)}
    code, out = device.run("to", "90", "left")
    assert code == 1 and "ended: stopped" in out, out
    assert "last end: stopped" in device.run("stop")[1]

  def test_cannot_arm(self):
    device = Device(armed=False)
    device.sleep(0.3)
    device.rig.frame(20).brake(True).frame(20)
    before = {p.name for p in Path(device.params.get_param_path()).iterdir()}
    for argv in (("to", "90", "left"), ("max", "right"), ("center",), ("stop",), ("status",)):
      _, out = device.run(*argv)
      assert ("refused: not_armed" in out) if argv[0] in ("to", "max", "center") else ("not armed" in out), out
    after = {p.name for p in Path(device.params.get_param_path()).iterdir()}
    assert {name for name in after - before if not name.startswith(".")} == {REQUEST, STOP}
    assert not device.params.get_bool("StandstillSteerTest") and not device.rig.test.armed
    # nor is one still waiting when the driver arms it
    device.params.put_bool("StandstillSteerTest", True, block=True)
    device.sleep(0.3)
    device.rig.set_button().frame(500)
    assert device.rig.test.armed and all(f["lvl2"] == 1 for f in device.rig.lfa)

  def test_too_late_for_the_car(self):
    # card does not read for 3.2 s: the script gives up and the car does not act on what it finds
    device = self.ready()
    poll = device.rig.card.live.poll
    device.rig.card.live.poll = lambda: None
    device.at = {3.2: lambda: setattr(device.rig.card.live, "poll", poll)}
    code, out = device.run("to", "90", "left")
    assert code == 1 and ("no answer" in out or "refused: expired" in out), out
    device.sleep(5)
    assert not device.rig.test.running and all(f["lvl2"] == 1 for f in device.rig.lfa)

  def test_only_sane_angles(self):
    for argv in (("to", "176", "left"), ("to", "-20", "left"), ("to", "nan", "left"), ("to", "90")):
      with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
        steer_test.main(list(argv), None)

  def test_nothing_to_say_while_unused(self):
    # card's settings on a car that never uses the test: no failed reads in the log
    with patch("openpilot.oniq.settings.live.cloudlog") as told:
      device = Device(armed=False)
      for key in ("OniqSteadyHand",):  # the manager writes every default at start
        device.params.put_bool(key, True, block=True)
      device.sleep(1.)
    told.warning.assert_not_called()
    assert device.rig.test.status is None and not device.path.exists()

  def test_garbage_in_the_file(self):
    device = self.ready()
    for raw in ("x", "1 2 3", "", "9" * 40):
      device.params.put(REQUEST, raw, block=True)
      device.sleep(0.3)
    assert device.rig.card.live.values[REQUEST] is None and not device.rig.test.running


class TestStandstillSteer(unittest.TestCase):
  # before the lamp, on a move, on holds, coming back, after the end
  def test_brake_release_before_the_lamp(self):
    check_brake_release(0.)

  def test_brake_release_while_turning(self):
    check_brake_release(1.)

  def test_brake_release_on_a_hold(self):
    check_brake_release(4.)

  def test_brake_release_at_a_large_angle(self):
    check_brake_release(24.)

  def test_brake_release_coming_back(self):
    check_brake_release(36.)

  def test_brake_release_after_the_end(self):
    check_brake_release(80.)

  def test_without_the_gate_the_car_would_set_off(self):
    # what the gate and the controller's own block are for: today's openpilot, brake held, SET, brake released
    rig = Rig(setting=False).ready()
    rig.brake(False).frame(100)
    assert rig.machine.state == State.enabled and max(accel for _, accel, _ in rig.scc) > 0

  def test_the_controller_blocks_alone(self):
    rig = Rig().ready()
    rig.gate = None  # card's half fails: openpilot becomes enabled
    rig.scc.clear()
    rig.lfa.clear()
    rig.brake(False).frame(100)
    assert rig.machine.state == State.enabled
    assert set(rig.scc) == {(0, 0, 0)}
    rig.set_speed(3.)
    rig.frame(100)
    assert set(rig.scc) == {(0, 0, 0)} and all(f["lvl2"] == 1 for f in rig.lfa)

  def test_does_not_come_back_by_itself_and_can_run_again(self):
    rig = Rig().ready().lamp(left=True).frame(300)
    rig.brake(False).frame(100).brake(True).frame(300)
    assert rig.machine.state == State.disabled and not rig.test.running
    rig.bench.values["BLINKERS"]["LEFT_LAMP_ALT"] = 0
    rig.bench.values["MDPS"]["MDPS_EstStrAnglVal"] = 0.  # the driver turns the wheel back
    rig.frame(100).set_button().frame(110).lamp(left=False).frame(300)
    assert rig.test.running and rig.lfa[-1]["angle"] < 0

  def test_full_run_ends_disengaged_with_the_wheel_back(self):
    rig = Rig().ready().lamp(left=True).frame(6000)
    assert max(f["angle"] for f in rig.lfa) == 1750
    assert abs(rig.measured()) < 1 and rig.machine.state == State.disabled and not rig.test.running
    assert set(rig.scc) == {(0, 0, 0)}

  def test_openpilot_cannot_engage_without_the_brake_while_armed(self):
    rig = Rig().frame(20).set_button().frame(20)
    assert rig.machine.state == State.disabled
    rig.set_speed(2.5)
    rig.frame(100).set_button().frame(20)
    assert rig.machine.state == State.disabled

  def test_turned_on_while_engaged_waits(self):
    # not from the settings page (locked while engaged); a param written from elsewhere must not cut a drive
    rig = Rig(setting=False).frame(20).set_button().frame(20)
    rig.set_speed(5.)
    rig.frame(100)
    assert rig.machine.state == State.enabled
    rig.setting = True
    rig.frame(100)
    assert rig.machine.state == State.enabled and not rig.test.armed

  def test_turned_off_right_after_set(self):
    # card does not know yet that this SET was accepted: the brake is released onto it
    for frames in range(1, 12):
      with self.subTest(frames=frames):
        rig = Rig().frame(20).brake(True).frame(20)
        rig.bench.values["CRUISE_BUTTONS"]["CRUISE_BUTTONS"] = Buttons.SET_DECEL
        rig.frame(10)
        rig.bench.values["CRUISE_BUTTONS"]["CRUISE_BUTTONS"] = Buttons.NONE
        rig.frame(frames)
        rig.setting = False
        rig.frame(1).brake(False).frame(300)
        assert State.enabled not in rig.states and set(rig.scc) == {(0, 0, 0)} and not rig.test.armed

  def test_turned_off_and_back_to_normal(self):
    rig = Rig().ready()
    rig.setting = False
    rig.frame(90)
    assert rig.machine.state == State.disabled and rig.test.armed
    rig.set_button()  # a press starts the second anew, and is not taken
    rig.frame(90)
    assert rig.machine.state == State.disabled and rig.test.armed
    rig.frame(20)
    assert not rig.test.armed
    rig.set_button()
    assert rig.machine.state == State.preEnabled

  def drive_off(self, rig, kph):
    for speed in range(1, kph + 1):
      rig.set_speed(speed / 3.6)
      rig.frame(20)
    return rig.frame(100)

  def after_a_run(self):
    rig = Rig().ready().lamp(left=True).frame(300)
    rig.brake(False).frame(50)
    rig.bench.values["BLINKERS"]["LEFT_LAMP_ALT"] = 0
    return rig

  def test_driving_off_ends_the_test(self):
    rig = self.after_a_run()
    self.drive_off(rig, 9).set_button().frame(20)  # creeping: still the test's, no engagement
    assert rig.machine.state == State.disabled and rig.test.armed and set(rig.scc) == {(0, 0, 0)}
    self.drive_off(rig, 12)
    assert not rig.test.armed and rig.machine.state == State.disabled and set(rig.scc) == {(0, 0, 0)}  # not by itself
    rig.set_button().frame(20)
    assert rig.machine.state == State.enabled and max(accel for _, accel, _ in rig.scc) > 0

  def test_after_driving_off_a_stop_is_as_without_the_test(self):
    # 12 km/h, stop, SET with the brake held, brake released: as with the setting off (test_without_the_gate_...)
    rig = self.drive_off(self.after_a_run(), 12)
    rig.set_speed(0.)
    rig.brake(True).frame(300)
    assert rig.machine.state == State.disabled and not rig.test.armed
    rig.set_button().frame(20)
    assert rig.machine.state == State.preEnabled
    rig.lamp(left=True).frame(200)
    assert not rig.test.running  # nor does the test start
    rig.brake(False).frame(100)
    assert rig.machine.state == State.enabled

  def test_after_driving_off_only_off_and_on_arms_again(self):
    rig = self.drive_off(self.after_a_run(), 12)
    rig.set_speed(0.)
    rig.brake(True).frame(300)
    assert not rig.test.armed
    rig.setting = False
    rig.frame(5)
    rig.setting = True
    rig.frame(5)
    assert rig.test.armed

  def test_a_release_missed_while_off(self):
    # SET held past 10 km/h, switched off, released: on and off again still disarms after its second
    rig = self.drive_off(self.after_a_run(), 9)
    rig.bench.values["CRUISE_BUTTONS"]["CRUISE_BUTTONS"] = Buttons.SET_DECEL
    self.drive_off(rig, 12)
    assert not rig.test.armed
    rig.setting = False
    rig.bench.values["DOORS_SEATBELTS"]["DRIVER_DOOR"] = 1  # or the release engages openpilot, as ever with the setting off
    rig.frame(10)
    rig.bench.values["CRUISE_BUTTONS"]["CRUISE_BUTTONS"] = Buttons.NONE
    rig.frame(20)
    rig.bench.values["DOORS_SEATBELTS"]["DRIVER_DOOR"] = 0
    rig.brake(True).set_speed(0.)
    rig.frame(100)
    assert rig.machine.state == State.disabled
    rig.setting = True
    rig.frame(10)
    assert rig.test.armed
    rig.setting = False
    rig.frame(110)
    assert not rig.test.armed

  def test_creeping_and_stopping_keeps_it_armed(self):
    rig = self.drive_off(self.after_a_run(), 9)
    rig.set_speed(0.)
    rig.brake(True).frame(100).set_button().frame(20)
    assert rig.test.armed and rig.machine.state == State.preEnabled
    rig.scc.clear()
    rig.states.clear()
    rig.brake(False).frame(300)
    assert State.enabled not in rig.states and set(rig.scc) == {(0, 0, 0)}

  def test_turned_off_during_a_run_disengages(self):
    rig = Rig().ready().lamp(left=True).frame(300)
    rig.setting = False
    rig.frame(10)
    assert rig.machine.state == State.disabled and not rig.test.running
    rig.scc.clear()
    rig.brake(False).frame(300)
    assert set(rig.scc) == {(0, 0, 0)}

  def test_setting_is_off_by_default_and_cleared_at_ignition_off(self):
    tmp = tempfile.TemporaryDirectory()
    params = Params(tmp.name)
    read = {"StandstillSteerTest": (lambda: params.get_bool("StandstillSteerTest"), parse_bool)}
    live = LiveSettings(params, read)
    live.poll()
    assert live.values["StandstillSteerTest"] is False
    for flag in (ParamKeyFlag.CLEAR_ON_OFFROAD_TRANSITION, ParamKeyFlag.CLEAR_ON_MANAGER_START):
      params.put_bool("StandstillSteerTest", True, block=True)
      live.poll()
      assert live.values["StandstillSteerTest"] is True
      params.clear_all(flag)
      assert LiveSettings(params, read).values["StandstillSteerTest"] is False

  def test_card_opt_in(self):
    for kw in ({}, {"fingerprint": CAR.HYUNDAI_IONIQ_5}, {"long": False}, {"controller": False}, {"param": 0x000D}):
      with self.subTest(**kw):
        check_card_opt_in(kw)


if __name__ == "__main__":
  unittest.main()
