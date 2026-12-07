from types import SimpleNamespace

import pytest

from openpilot.cereal import car
from openpilot.common.constants import CV
from openpilot.selfdrive.car import cruise
from opendbc.car.hyundai.values import HyundaiFlags

ButtonType = car.CarState.ButtonEvent.Type
LONG_DELAY = 40


@pytest.fixture(params=[0, 2])
def drive(monkeypatch, request):
  # Route 9 Ioniq 9 settings: CAN-FD camera SCC, openpilot long, no auto-engage, CruiseButtonMode 0.
  values = {"CruiseButtonLongDelay": LONG_DELAY, "CruiseSpeedUnit": 10, "CruiseSpeedUnitBasic": 1,
            "CruiseButtonMode": request.param, "AutoCruiseControl": 0}

  class Settings:
    def __init__(self, *args):
      pass

    def get_int(self, key):
      return values.get(key, 0)

    def get_float(self, key):
      return float(self.get_int(key))

    def get_bool(self, key):
      return False

  monkeypatch.setattr(cruise, "Params", Settings)
  monkeypatch.setattr(cruise, "CommandReader", lambda *args: SimpleNamespace(read=lambda **kwargs: None))
  # Navigation input: no road limit and no command unless a test sets one.
  carrot_man = SimpleNamespace(nRoadLimitSpeed=0, desiredSpeed=250, carrotCmdIndex=0, carrotCmd="", carrotArg="")
  monkeypatch.setattr(cruise, "get_carrot_man", lambda sm: carrot_man)
  cp = car.CarParams(brand="hyundai", flags=int(HyundaiFlags.CANFD | HyundaiFlags.CAMERA_SCC),
                     openpilotLongitudinalControl=True, pcmCruise=False)
  helper = cruise.VCruiseCarrot(cp)
  sm = type("Messages", (dict,), {"alive": {"longitudinalPlan": False, "radarState": False,
                                           "drivingModelData": False}, "seen": {"carrotMan": False}})(
    carControl=car.CarControl(enabled=False))

  def tick(kph, *, enabled, brake=False, event=None, standstill=False):
    sm["carControl"] = car.CarControl(enabled=enabled)
    cs = car.CarState(canValid=True, gearShifter="drive", vEgo=kph * CV.KPH_TO_MS, vEgoCluster=kph * CV.KPH_TO_MS,
                      brakePressed=brake, standstill=standstill)
    cs.cruiseState.available = True
    cs.cruiseState.standstill = standstill
    cs.buttonEvents = [] if event is None else [car.CarState.ButtonEvent(type=event[0], pressed=event[1])]
    helper.update_v_cruise(cs, sm, True)
    return helper

  def brake_from_60_to(kph):
    for _ in range(3):
      tick(60, enabled=True)
    helper.v_cruise_kph = helper.v_cruise_cluster_kph = 60
    tick(60, enabled=True)
    tick(55, enabled=True, brake=True)  # First brake frame while engaged saves 60.
    for _ in range(20):
      tick(kph, enabled=False, brake=True)
    for _ in range(20):
      tick(kph, enabled=False)
    assert helper._v_cruise_kph_at_brake == 60

  def press(kph, button=ButtonType.accelCruise, hold_frames=3):
    tick(kph, enabled=False, event=(button, True))
    for _ in range(hold_frames):
      tick(kph, enabled=False)
    return tick(kph, enabled=False, event=(button, False))

  return SimpleNamespace(helper=helper, tick=tick, brake_from_60_to=brake_from_60_to, press=press, values=values,
                         carrot_man=carrot_man)


@pytest.mark.parametrize("kph, expected", [(8, 8), (17, 17), (29, 29), (0, 5)])
def test_short_res_below_30_resumes_at_current_speed(drive, kph, expected):
  # Route 9 02:51:12: braked from 60, RES/+ at 8 km/h jumped back to 60.
  drive.brake_from_60_to(kph)
  shown = drive.helper.v_cruise_cluster_kph
  helper = drive.press(kph)
  assert helper.v_cruise_kph == expected
  assert shown == expected  # The cluster showed what RES/+ gave.
  assert helper._v_cruise_kph_at_brake == 0


@pytest.mark.parametrize("button", [ButtonType.accelCruise, ButtonType.resumeCruise])
def test_short_res_below_30_never_restores_60(drive, button):
  drive.brake_from_60_to(12)
  assert drive.press(12, button).v_cruise_kph == 12


def test_long_res_below_30_restores_saved_speed(drive):
  drive.brake_from_60_to(8)
  helper = drive.press(8, hold_frames=LONG_DELAY + 2)
  assert helper.v_cruise_kph == 60
  for _ in range(10):  # Engaged on release.
    drive.tick(9, enabled=True)
  assert helper.v_cruise_kph == 60


@pytest.mark.parametrize("kph", [30, 45])
def test_short_res_at_or_above_30_still_restores_saved_speed(drive, kph):
  drive.brake_from_60_to(kph)
  shown = drive.helper.v_cruise_cluster_kph
  helper = drive.press(kph)
  assert helper.v_cruise_kph == 60
  assert shown == 60  # The cluster shows 60 while disengaged, because RES/+ gives 60.


def test_engaged_standstill_resume_keeps_set_speed(drive):
  # Stop-and-go while engaged is not a disengaged low-speed resume.
  helper = drive.helper
  for _ in range(3):
    drive.tick(0, enabled=True, standstill=True)
  helper.v_cruise_kph = 60
  helper._v_cruise_kph_at_brake = 60
  drive.tick(0, enabled=True, standstill=True, event=(ButtonType.accelCruise, True))
  drive.tick(0, enabled=True, standstill=True, event=(ButtonType.accelCruise, False))
  assert helper.v_cruise_kph == 60


def test_cluster_matches_resume_while_disengaged_across_speeds(drive):
  helper = drive.helper
  drive.brake_from_60_to(20)
  for kph in (20, 25, 29, 31, 40, 28, 5):
    drive.tick(kph, enabled=False)
    assert helper.v_cruise_cluster_kph == helper._disengaged_resume_kph(helper.v_cruise_kph)
    assert helper.v_cruise_cluster_kph == (max(kph, 5) if kph < cruise.LOW_SPEED_RESUME_MAX_KPH else 60)


def test_long_res_hold_stays_at_saved_speed(drive):
  # A long hold fires every 0.4 s; later fires must not go 60 -> 70 -> 80.
  drive.brake_from_60_to(8)
  helper = drive.press(8, hold_frames=3 * LONG_DELAY + 10)
  assert helper.v_cruise_kph == 60
  for _ in range(10):
    drive.tick(9, enabled=True)
  drive.tick(9, enabled=True, event=(ButtonType.accelCruise, True))
  drive.tick(9, enabled=True, event=(ButtonType.accelCruise, False))
  assert helper.v_cruise_kph > 60  # Engaged +, as before.
  assert helper._v_cruise_kph_at_brake == 0


def test_long_dedicated_res_below_30_restores_saved_speed(drive):
  # Cars with a dedicated RES button (resumeCruise, e.g. VW ID.4) keep the long-hold restore.
  drive.brake_from_60_to(12)
  helper = drive.press(12, ButtonType.resumeCruise, hold_frames=LONG_DELAY + 2)
  assert helper.v_cruise_kph == 60
  for _ in range(10):  # Engaged on release.
    drive.tick(13, enabled=True)
  assert helper.v_cruise_kph == 60


@pytest.mark.parametrize("kph, expected", [(12, 12), (0, 5)])
@pytest.mark.parametrize("button", [ButtonType.accelCruise, ButtonType.resumeCruise])
def test_short_res_below_30_not_lifted_by_model_speed(drive, button, kph, expected):
  # ApplyModelSpeed 100 %, model plans 30, road limit 50: the resume at 12 (or 5 at a stop) must not jump to 30.
  drive.values["ApplyModelSpeed"] = 100
  drive.carrot_man.nRoadLimitSpeed = 50
  drive.helper.model_v_kph = 30
  drive.brake_from_60_to(kph)
  shown = drive.helper.v_cruise_cluster_kph
  helper = drive.press(kph, button)
  assert helper.v_cruise_kph == shown == expected
  for _ in range(20):  # Engaged on release, still at the same speed.
    drive.tick(kph, enabled=True, standstill=kph == 0)
  assert helper.v_cruise_kph == helper.v_cruise_cluster_kph == expected


@pytest.mark.parametrize("cancel_button", [True, False])
def test_stop_resume_pause_ends_with_the_engagement(drive, cancel_button):
  # Resume at a stop, disengage (CANCEL or brake) before moving, re-engage with SET still stopped: auto speed-up is
  # back, as before the stop-resume pause existed.
  drive.values["ApplyModelSpeed"] = 100
  drive.carrot_man.nRoadLimitSpeed = 50
  drive.helper.model_v_kph = 30
  drive.brake_from_60_to(0)
  helper = drive.press(0)
  for _ in range(5):
    drive.tick(0, enabled=True, standstill=True)
  assert helper.v_cruise_kph == 5
  if cancel_button:
    drive.tick(0, enabled=True, standstill=True, event=(ButtonType.cancel, True))
    drive.tick(0, enabled=True, standstill=True, event=(ButtonType.cancel, False))
  for _ in range(5):
    drive.tick(0, enabled=False, standstill=True)
  drive.press(0, ButtonType.setCruise)
  for _ in range(5):
    drive.tick(0, enabled=True, standstill=True)
  assert helper.v_cruise_kph == 30


def test_stop_after_moving_re_enables_model_speed(drive):
  # Pulling away from a stop resume ends the pause; the next stop re-enables auto speed-up as before.
  drive.values["ApplyModelSpeed"] = 100
  drive.carrot_man.nRoadLimitSpeed = 50
  drive.helper.model_v_kph = 30
  drive.brake_from_60_to(0)
  helper = drive.press(0)
  assert helper.v_cruise_kph == 5
  drive.tick(3, enabled=True)
  drive.tick(0, enabled=True, standstill=True)
  assert helper.v_cruise_kph == 30


def speed_command_80_at_45(drive):
  # Saved 60 at the brake, then Carrot SPEED 80 while disengaged at 45 km/h.
  drive.brake_from_60_to(45)
  drive.carrot_man.carrotCmd, drive.carrot_man.carrotArg = "SPEED", "80"
  drive.carrot_man.carrotCmdIndex += 1
  drive.tick(45, enabled=False)
  return drive.helper.v_cruise_cluster_kph


@pytest.mark.parametrize("button", [ButtonType.accelCruise, ButtonType.resumeCruise])
def test_short_res_after_speed_command_matches_cluster(drive, button):
  shown = speed_command_80_at_45(drive)
  assert shown == 80
  assert drive.press(45, button).v_cruise_kph == shown


def test_long_dedicated_res_after_speed_command_restores_saved_speed(drive):
  # A long hold keeps its old meaning: the speed saved at the brake, not the higher SPEED 80.
  assert speed_command_80_at_45(drive) == 80
  assert drive.press(45, ButtonType.resumeCruise, hold_frames=LONG_DELAY + 2).v_cruise_kph == 60
