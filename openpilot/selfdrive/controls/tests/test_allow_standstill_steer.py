"""AllowStandstillSteer: off must be the release gate exactly; on lifts only the speed/standstill gate on
the Hyundai angle path, and only in D with the belt on, the door shut and no driver torque."""
import itertools

import pytest

from openpilot.cereal import car
from openpilot.selfdrive.controls.lib.latcontrol import MIN_LATERAL_CONTROL_SPEED
from openpilot.selfdrive.controls.tests.test_lateral_startup_control import control_fixture


def fixture(brand="hyundai", angle=True, allow=False):
  control, step = control_fixture()
  cp = control.CP.as_builder()
  cp.brand = brand
  cp.steerControlType = car.CarParams.SteerControlType.angle if angle else car.CarParams.SteerControlType.torque
  control.CP = cp.as_reader()
  settings = {'AlwaysLateral': True, 'SteerRatioRate': 88, 'CustomSR': 0, 'LatSmoothSec': 13,
              'AllowStandstillSteer': allow}
  reads = []

  def get_bool(key):
    reads.append(key)
    return bool(settings.get(key, False))
  control.params.get_bool = get_bool
  control.sm['selfdriveState'].enabled = control.sm['selfdriveState'].active = True
  return control, step, settings, reads


def set_cs(control, *, v=0.0, standstill=True, gear='drive', belt_off=False, door=False, pressed=False, angle=-2.2):
  cs = control.sm['carState']
  cs.steeringAngleDeg = angle
  cs.vEgo = v
  cs.standstill = standstill
  cs.gearShifter = gear
  cs.seatbeltUnlatched = belt_off
  cs.doorOpen = door
  cs.steeringPressed = pressed


def release_gate(active, v, standstill, gear, min_steer_speed=0.0):
  # release: (engaged or AlwaysLateral in a driving gear) and not standstill and |v| > max(minSteerSpeed, 0.3)
  driving = gear not in ('neutral', 'park', 'reverse', 'unknown')
  return (active or driving) and not standstill and abs(v) > max(min_steer_speed, MIN_LATERAL_CONTROL_SPEED)


# 0.3 itself is not exact in float32 vEgo
GRID = list(itertools.product([False, True], [0.0, 0.2, 0.29, 0.31, 5.0], [True, False], ['drive', 'reverse', 'park'],
                              [False, True], [False, True], [False, True]))


@pytest.mark.parametrize('brand,angle', [('hyundai', True), ('hyundai', False), ('toyota', True)])
def test_default_off_matches_release_gate(brand, angle):
  control, step, _, _ = fixture(brand, angle, allow=False)
  for active, v, standstill, gear, belt_off, door, pressed in GRID:
    control.sm['selfdriveState'].enabled = control.sm['selfdriveState'].active = active
    set_cs(control, v=v, standstill=standstill, gear=gear, belt_off=belt_off, door=door, pressed=pressed)
    cc, _ = step()
    assert cc.latActive == release_gate(active, v, standstill, gear), (active, v, standstill, gear, belt_off, door, pressed)
    assert not cc.standstillSteer


def test_other_platforms_never_read_the_setting():
  for brand, angle in (('hyundai', False), ('toyota', True), ('tesla', True)):
    control, step, _, reads = fixture(brand, angle, allow=True)
    set_cs(control)
    cc, _ = step()
    assert 'AllowStandstillSteer' not in reads
    assert not cc.latActive


@pytest.mark.parametrize('v,standstill', [(0.0, True), (0.2, False), (0.29, False)])
def test_on_lifts_only_the_speed_gate(v, standstill):
  control, step, settings, _ = fixture(allow=True)
  set_cs(control, v=v, standstill=standstill)
  cc = step()[0]
  assert cc.latActive and cc.standstillSteer  # marked: the car controller re-checks it on apply
  settings['AllowStandstillSteer'] = False
  cc = step()[0]
  assert not cc.latActive and not cc.standstillSteer


@pytest.mark.parametrize('kw', [{"gear": 'reverse'}, {"gear": 'park'}, {"gear": 'neutral'}, {"gear": 'sport'},
                                {"belt_off": True}, {"door": True}, {"pressed": True}])
def test_on_still_requires_d_belt_door_and_no_driver_torque(kw):
  control, step, _, _ = fixture(allow=True)
  set_cs(control, **kw)
  assert not step()[0].latActive


def test_on_keeps_fault_and_driver_intent_gates():
  control, step, _, _ = fixture(allow=True)
  set_cs(control)
  cs = control.sm['carState']
  cs.steerFaultTemporary = True
  assert not step()[0].latActive
  cs.steerFaultTemporary = False
  cs.latEnabled = False
  assert not step()[0].latActive
  cs.latEnabled = True
  assert step()[0].latActive


def test_on_does_not_change_moving_behavior():
  for allow in (False, True):
    control, step, _, _ = fixture(allow=allow)
    for kw in ({"belt_off": True}, {"door": True}, {"pressed": True}, {}):
      set_cs(control, v=5.0, standstill=False, **kw)
      cc = step()[0]
      assert cc.latActive and not cc.standstillSteer


@pytest.mark.parametrize('angle,active', [(-180.0, True), (179.0, True), (181.0, False), (-250.0, False), (480.0, False)])
def test_on_stays_off_with_the_wheel_beyond_the_command_clip(angle, active):
  # +-175 command clip: from 250 deg the first command would be a 75 deg step, not a ramp
  control, step, _, _ = fixture(allow=True)
  set_cs(control, angle=angle)
  assert step()[0].latActive == active
