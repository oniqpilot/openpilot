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
    assert helper.v_cruise_cluster_kph == helper._resume_target(helper.v_cruise_kph, False).kph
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


def model_speed_30_road_limit_50(drive):
  drive.values["ApplyModelSpeed"] = 100
  drive.carrot_man.nRoadLimitSpeed = 50
  drive.helper.model_v_kph = 30


@pytest.mark.parametrize("button", [ButtonType.accelCruise, ButtonType.resumeCruise])
def test_short_res_below_30_not_lifted_by_model_speed(drive, button):
  # ApplyModelSpeed 100 %, model plans 30, road limit 50: the resume at 12 pauses auto speed-up like SET.
  model_speed_30_road_limit_50(drive)
  drive.brake_from_60_to(12)
  shown = drive.helper.v_cruise_cluster_kph
  helper = drive.press(12, button)
  assert helper.v_cruise_kph == shown == 12
  for _ in range(20):  # Engaged on release.
    drive.tick(12, enabled=True)
  assert helper.v_cruise_kph == helper.v_cruise_cluster_kph == 12


@pytest.mark.parametrize("button", [ButtonType.accelCruise, ButtonType.resumeCruise])
def test_resume_at_a_stop_holds_shown_speed_until_moving(drive, button):
  # A short RES at a stop selects the 5 km/h the cluster showed and keeps it while stopped; pulling away ends the
  # hold, and the next stop re-enables auto speed-up as before.
  model_speed_30_road_limit_50(drive)
  drive.brake_from_60_to(0)
  shown = drive.helper.v_cruise_cluster_kph
  helper = drive.press(0, button)
  assert helper.v_cruise_kph == shown == 5
  for _ in range(20):
    drive.tick(0, enabled=True, standstill=True)
  assert helper.v_cruise_kph == helper.v_cruise_cluster_kph == 5
  drive.tick(3, enabled=True)
  drive.tick(0, enabled=True, standstill=True)
  assert helper.v_cruise_kph == 30


def test_set_at_a_stop_keeps_existing_behavior(drive):
  model_speed_30_road_limit_50(drive)
  drive.brake_from_60_to(0)
  helper = drive.press(0, ButtonType.setCruise)
  for _ in range(5):
    drive.tick(0, enabled=True, standstill=True)
  assert helper.v_cruise_kph == 30


@pytest.mark.parametrize("cancel_button", [True, False])
def test_stop_hold_ends_with_the_engagement(drive, cancel_button):
  # Resume at a stop, disengage (CANCEL or brake) before moving, re-engage with SET still stopped: SET's existing
  # stop behavior (auto speed-up to 30) is back.
  model_speed_30_road_limit_50(drive)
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


@pytest.mark.parametrize("button", [ButtonType.accelCruise, ButtonType.resumeCruise])
def test_short_release_uses_speed_at_release(drive, button):
  # Pressed at 31 (would restore 60), released at 29 before the long-press threshold: 29, as the cluster shows.
  drive.brake_from_60_to(31)
  drive.tick(31, enabled=False, event=(button, True))
  for _ in range(3):
    drive.tick(29, enabled=False)
  shown = drive.helper.v_cruise_cluster_kph
  helper = drive.tick(29, enabled=False, event=(button, False))
  assert helper.v_cruise_kph == shown == 29


def test_long_res_without_saved_speed_uses_native_step(drive):
  # Disengaged at 45 with 60 set and no brake snapshot: a long RES/+ steps to 70, as before.
  drive.brake_from_60_to(45)
  helper = drive.helper
  helper._v_cruise_kph_at_brake = 0
  helper.v_cruise_kph = 60
  drive.tick(45, enabled=False)
  assert helper.v_cruise_kph == 60
  assert drive.press(45, hold_frames=LONG_DELAY + 2).v_cruise_kph == 70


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


@pytest.mark.parametrize("button", [ButtonType.accelCruise, ButtonType.resumeCruise])
@pytest.mark.parametrize("kph", [8, 45])
def test_long_res_after_speed_command_restores_saved_speed(drive, button, kph):
  # A long press restores the speed saved at the brake only, not the higher SPEED 80, below and above 30.
  drive.brake_from_60_to(kph)
  drive.carrot_man.carrotCmd, drive.carrot_man.carrotArg = "SPEED", "80"
  drive.carrot_man.carrotCmdIndex += 1
  drive.tick(kph, enabled=False)
  assert drive.press(kph, button, hold_frames=LONG_DELAY + 2).v_cruise_kph == 60


@pytest.mark.parametrize("long_press", [False, True])
@pytest.mark.parametrize("saved, set_kph, ego, initialized, short", [
  (60, 60, 8, True, (8, True, False)),     # below 30: current speed, paused like SET
  (60, 60, 0, True, (5, True, True)),      # at a stop: the minimum, held until the car moves
  (60, 80, 45, True, (80, False, False)),  # above 30: the higher of set and saved
  (0, 70, 45, True, (70, False, False)),
  (0, 70, 45, False, (45, False, False)),
])
def test_resume_target_rule(saved, set_kph, ego, initialized, short, long_press):
  # Long press: the saved brake speed only, or None (native step) when nothing is saved.
  expected = ((saved, False, False) if saved > 0 else None) if long_press else short
  assert cruise.resume_target(saved, set_kph, ego, long_press, initialized) == expected


def test_res_in_carrot_cruise_mode_matches_cluster(drive):
  # Disengaged in Carrot Cruise mode at 8 km/h with 60 set: the cluster and RES/+ both give 8.
  drive.brake_from_60_to(8)
  drive.carrot_man.carrotCmd, drive.carrot_man.carrotArg = "SPEED", "60"
  drive.carrot_man.carrotCmdIndex += 1
  drive.helper.carrot_cruise_active = True
  drive.tick(8, enabled=False)
  assert drive.helper.v_cruise_kph == 60
  shown = drive.helper.v_cruise_cluster_kph
  helper = drive.press(8)
  assert helper.v_cruise_kph == shown == 8
  assert not helper.carrot_cruise_active


def test_road_limit_change_on_release_frame_keeps_resume_target(drive):
  # AutoRoadSpeedAdjust sets the new limit when it changes; a change on the release frame must not replace 12.
  drive.values.update(AutoSpeedUptoRoadSpeedLimit=100, AutoRoadSpeedAdjust=-100, AutoRoadSpeedLimitOffset=0)
  drive.carrot_man.nRoadLimitSpeed = 40
  drive.brake_from_60_to(12)
  drive.tick(12, enabled=False, event=(ButtonType.accelCruise, True))
  for _ in range(3):
    drive.tick(12, enabled=False)
  drive.carrot_man.nRoadLimitSpeed = 50
  helper = drive.tick(12, enabled=False, event=(ButtonType.accelCruise, False))
  assert helper.v_cruise_kph == helper.v_cruise_cluster_kph == 12
  for _ in range(10):
    drive.tick(12, enabled=True)
  assert helper.v_cruise_kph == 12


def test_res_hold_is_not_re_evaluated_as_ego_speed_rises(drive):
  # One RES/+ hold from 8 km/h restores 60 and stays there while ego passes 30; no +10 from later repeats.
  drive.brake_from_60_to(8)
  helper = drive.tick(8, enabled=False, event=(ButtonType.accelCruise, True))
  for _ in range(LONG_DELAY + 2):
    drive.tick(8, enabled=False)
  assert helper.v_cruise_kph == 60
  for _ in range(3 * LONG_DELAY):
    drive.tick(35, enabled=False)
  assert drive.tick(35, enabled=False, event=(ButtonType.accelCruise, False)).v_cruise_kph == 60


# --- review r1 ---

@pytest.mark.parametrize("button", [ButtonType.accelCruise, ButtonType.resumeCruise])
def test_stop_hold_survives_frames_before_engagement_is_acknowledged(drive, button):
  # selfdrived acknowledges the engagement a few frames after the release; those disengaged frames are not a disengagement.
  model_speed_30_road_limit_50(drive)
  drive.brake_from_60_to(0)
  helper = drive.press(0, button)
  for _ in range(3):
    drive.tick(0, enabled=False, standstill=True)
  for _ in range(20):
    drive.tick(0, enabled=True, standstill=True)
  assert helper.v_cruise_kph == helper.v_cruise_cluster_kph == 5


def test_stop_hold_ends_when_engagement_never_comes(drive):
  # No-entry: the resume never engages. After the wait the hold is gone, and SET at the stop behaves as before.
  model_speed_30_road_limit_50(drive)
  drive.brake_from_60_to(0)
  helper = drive.press(0)
  for _ in range(cruise.RESUME_ENGAGE_WAIT_FRAMES + 1):
    drive.tick(0, enabled=False, standstill=True)
  assert not helper._resume_paused_at_stop
  drive.press(0, ButtonType.setCruise)
  for _ in range(5):
    drive.tick(0, enabled=True, standstill=True)
  assert helper.v_cruise_kph == 30


@pytest.mark.parametrize("button", [ButtonType.accelCruise, ButtonType.resumeCruise])
def test_road_limit_change_during_stop_hold_keeps_resume_target(drive, button):
  # AutoRoadSpeedAdjust -100 sets a changed road limit as the set speed; while the stop hold lasts it must not.
  drive.values.update(AutoSpeedUptoRoadSpeedLimit=100, AutoRoadSpeedAdjust=-100, AutoRoadSpeedLimitOffset=0)
  drive.carrot_man.nRoadLimitSpeed = 40
  drive.brake_from_60_to(0)
  helper = drive.press(0, button)
  assert helper.v_cruise_kph == 5
  drive.carrot_man.nRoadLimitSpeed = 50
  for _ in range(20):
    drive.tick(0, enabled=True, standstill=True)
  assert helper.v_cruise_kph == helper.v_cruise_cluster_kph == 5
  # The change was consumed during the hold; pulling away does not apply it late.
  drive.tick(3, enabled=True)
  assert helper.v_cruise_kph == 5


@pytest.mark.parametrize("button", [ButtonType.accelCruise, ButtonType.resumeCruise])
def test_long_res_restores_brake_speed_not_road_limit_offset(drive, button):
  # AutoRoadSpeedLimitOffset > 0 makes auto speed-up write road limit + offset (45) as the resume speed every frame;
  # a long press still restores the 60 saved at the brake.
  drive.brake_from_60_to(8)
  drive.values.update(AutoSpeedUptoRoadSpeedLimit=100, AutoRoadSpeedLimitOffset=5)
  drive.carrot_man.nRoadLimitSpeed = 40
  for _ in range(20):
    drive.tick(8, enabled=False)
  assert drive.press(8, button, hold_frames=LONG_DELAY + 2).v_cruise_kph == 60


def test_long_res_after_set_does_not_revive_old_brake_speed(drive):
  # SET clears the speed saved at the brake. A later CANCEL (no brake) and a long RES/+ take the native step, not 60.
  drive.brake_from_60_to(8)
  helper = drive.press(8, ButtonType.setCruise)
  for _ in range(5):
    drive.tick(8, enabled=True)
  drive.tick(8, enabled=True, event=(ButtonType.cancel, True))
  drive.tick(8, enabled=True, event=(ButtonType.cancel, False))
  for _ in range(5):
    drive.tick(8, enabled=False)
  assert drive.press(8, hold_frames=LONG_DELAY + 2).v_cruise_kph == 10
  assert helper.v_cruise_kph != 60


@pytest.mark.parametrize("button", [ButtonType.accelCruise, ButtonType.resumeCruise])
@pytest.mark.parametrize("hold_frames, expected", [(LONG_DELAY - 1, 8), (LONG_DELAY, 60)])
def test_long_press_boundary_is_the_same_for_both_buttons(drive, button, hold_frames, expected):
  # Released 40 frames after the press: short for RES/+ (its long fires only while still held), so short for RES too.
  drive.brake_from_60_to(8)
  assert drive.press(8, button, hold_frames=hold_frames).v_cruise_kph == expected


def bluetooth(drive, action):
  drive.helper.bluetooth_commands = SimpleNamespace(read=lambda allowed: action if allowed else None)
  helper = drive.tick(8, enabled=False)
  drive.helper.bluetooth_commands = SimpleNamespace(read=lambda allowed: None)
  return helper


def test_bluetooth_res_tap_below_30_resumes_at_current_speed(drive):
  drive.brake_from_60_to(8)
  helper = bluetooth(drive, 'accelCruise')
  assert helper._activate_cruise == 1
  assert helper.v_cruise_kph == 8
  for _ in range(10):
    drive.tick(8, enabled=True)
  assert helper.v_cruise_kph == 8


def test_bluetooth_res_long_action_below_30_restores_saved_speed(drive):
  drive.brake_from_60_to(8)
  helper = bluetooth(drive, 'accelCruiseLong')
  assert helper._activate_cruise == 1
  assert helper.v_cruise_kph == 60


def test_bluetooth_res_long_action_without_saved_speed_uses_native_step(drive):
  drive.brake_from_60_to(8)
  drive.helper._v_cruise_kph_at_brake = 0
  drive.helper.v_cruise_kph = 60
  drive.tick(8, enabled=False)
  helper = bluetooth(drive, 'accelCruiseLong')
  assert helper._activate_cruise == 1
  assert helper.v_cruise_kph == 70


def test_long_dedicated_res_without_saved_speed_is_an_applied_resume(drive):
  # Review r2: nothing saved at the brake, but auto speed-up wrote road limit + offset (45) as the resume speed.
  # The dedicated RES fallback (45) is this frame's resume: the cluster shows it and the engage wait covers it.
  drive.brake_from_60_to(8)
  helper = drive.helper
  helper._v_cruise_kph_at_brake = 0
  drive.values.update(AutoSpeedUptoRoadSpeedLimit=100, AutoRoadSpeedLimitOffset=5)
  drive.carrot_man.nRoadLimitSpeed = 40
  for _ in range(20):
    drive.tick(8, enabled=False)
  assert helper._brake_saved_kph == 0 and helper._v_cruise_kph_at_brake == 45
  drive.press(8, ButtonType.resumeCruise, hold_frames=LONG_DELAY + 2)
  assert helper.v_cruise_kph == helper.v_cruise_cluster_kph == 45
  assert helper._resume_applied and helper._resume_engage_wait == cruise.RESUME_ENGAGE_WAIT_FRAMES
