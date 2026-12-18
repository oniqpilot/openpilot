"""Factory-navi speed targets (rows 8, 10, 11): Carrot's vehicle-navi slowdowns, fed from our own input record.

Ported from Carrot a8506841a carrot_serv.py `update_navi` (1924-2120) and its helpers, the vehicle-navi (factory navi
CAN) sources only, with 12.16's defaults:
  camera   _vehicle_speed_camera_enabled (540-544) + calculate_current_speed(dist, limit * SafetyFactor, CtrlEnd, DecelRate)
           (2003-2008). 12.16: VehicleSpeedCameraControlMode 1 (on).
  section  _vehicle_section_zone_enabled (687-690): the section limit * SafetyFactor while inside (2032-2034).
           12.16: VehicleNaviCanControl 0 (off).
  bump     _speed_bump_control_active + calculate_current_speed(dist, BumpSpeed, BumpTime, DecelRate) (2010-2015).
           12.16: VehicleNaviCanControl 0 (off). The 0.5 s dropout hold (_effective_vehicle_bump_distance) is not ported.
  school   _vehicle_school_zone_speed (684-685): 30 km/h while inside. 12.16: VehicleNaviSchoolZoneControl 0 (off).
  curve    _vehicle_navi_curve_available / _enabled / _calculated_speed (614-652). 12.16: ramp curves on
           (VehicleNaviRampCurveControl 1), other curves off (VehicleNaviCurveControl 0).
Not ported: external navi (Carrot app, Waze), ATC turn speeds, map ramp curves, the gas-floor overrides
(_apply_navigation_speed_overrides), the school-zone gas suppression, countdown alerts.

NaviInput is ours: one record per frame, None where the source said nothing (CONTRACTS rule 6, absent is not zero).
Two producers: `from_oniq_navi` (the oniqNavi message of oniq/navi, live) and oniq/compat (12.16 logs, replay).
"""
from dataclasses import dataclass

from openpilot.oniq.long.carrot import (AUTO_CURVE_SPEED_LOWER_LIMIT, AUTO_NAVI_SPEED_BUMP_SPEED, AUTO_NAVI_SPEED_BUMP_TIME,
                                        AUTO_NAVI_SPEED_CTRL_END, AUTO_NAVI_SPEED_DECEL_RATE, AUTO_NAVI_SPEED_SAFETY_FACTOR,
                                        NO_LIMIT_KPH, SCHOOL_ZONE_KPH, VEHICLE_NAVI_CURVE_CTRL_END,
                                        VEHICLE_NAVI_CURVE_SPEED_FACTOR, calculate_current_speed,
                                        speed_bump_control_active)


@dataclass(frozen=True)
class NaviCurve:
  distance: float       # m to the curve spot
  ref_kph: float        # 100% reference speed of the decoded curvature
  curvature: float      # 1/m, signed
  road_allowed: bool    # freeway or IC/JC road class
  route_active: bool    # guided by a calculated route (CalculatedRoute == 1)
  route_state: int      # 0 most-probable path, 1 calculated route, 2 recalculating, 3 invalid
  is_ramp: bool


@dataclass(frozen=True)
class NaviInput:
  camera_kph: float | None = None      # limit of the camera ahead
  camera_distance: float | None = None
  section_kph: float | None = None     # inside a section-enforcement zone: its limit
  bump_distance: float | None = None
  school_zone: bool | None = None      # inside a school zone
  curve: NaviCurve | None = None


@dataclass(frozen=True)
class NaviSources:
  camera: bool = False
  section: bool = False
  bump: bool = False
  school: bool = False
  ramp_curve: bool = False
  curve: bool = False


def curve_available(c: NaviCurve) -> bool:
  """_vehicle_navi_curve_available (614-624)."""
  handed_off_ramp = c.route_state == 2 and c.is_ramp
  return c.road_allowed and (c.route_active or c.route_state in (0, 1) or handed_off_ramp) and c.ref_kph > 0.0 and abs(c.curvature) >= 1e-7


def curve_enabled(c: NaviCurve, ramp_control: bool, curve_control: bool, mpp_control: bool = True) -> bool:
  """_vehicle_navi_curve_enabled (626-637). VehicleNaviCurveMppControl defaults to on (Carrot, 12.16 has no key)."""
  if not curve_available(c):
    return False
  if c.is_ramp:
    if not ramp_control:
      return False
  elif not curve_control:
    return False
  return c.route_active or (mpp_control and (c.route_state == 0 or (c.is_ramp and c.route_state == 2)))


def navi_speed(inp: NaviInput, src: NaviSources) -> tuple[float, str]:
  """The lowest enabled factory-navi target (km/h) and its source; (NO_LIMIT_KPH, "") when none applies."""
  out = [(NO_LIMIT_KPH, "")]
  if src.camera and inp.camera_kph and inp.camera_kph > 0 and inp.camera_distance and inp.camera_distance > 0:
    out.append((calculate_current_speed(inp.camera_distance, inp.camera_kph * AUTO_NAVI_SPEED_SAFETY_FACTOR,
                                        AUTO_NAVI_SPEED_CTRL_END, AUTO_NAVI_SPEED_DECEL_RATE), "camera"))
  if src.section and inp.section_kph and inp.section_kph > 0:
    out.append((inp.section_kph * AUTO_NAVI_SPEED_SAFETY_FACTOR, "section"))
  if src.bump and inp.bump_distance is not None and speed_bump_control_active(inp.bump_distance):
    out.append((calculate_current_speed(inp.bump_distance, AUTO_NAVI_SPEED_BUMP_SPEED, AUTO_NAVI_SPEED_BUMP_TIME,
                                        AUTO_NAVI_SPEED_DECEL_RATE), "bump"))
  if src.school and inp.school_zone:
    out.append((SCHOOL_ZONE_KPH, "school"))
  c = inp.curve
  if c is not None and curve_enabled(c, src.ramp_curve, src.curve):
    target = max(AUTO_CURVE_SPEED_LOWER_LIMIT, c.ref_kph * VEHICLE_NAVI_CURVE_SPEED_FACTOR)
    out.append((calculate_current_speed(c.distance, target, VEHICLE_NAVI_CURVE_CTRL_END, AUTO_NAVI_SPEED_DECEL_RATE),
                "ramp" if c.is_ramp else "curve"))
  return min(out, key=lambda x: x[0])


def _valid(struct, name):
  """A sub-struct of oniqNavi when it exists and says valid, else None (an older or newer schema: absent, never zero)."""
  sub = getattr(struct, name, None)
  return sub if sub is not None and getattr(sub, "valid", False) else None


def from_oniq_navi(msg) -> NaviInput:
  """oniqNavi (oniq/navi, draft schema of 2026-12-18: camera / bump Spot, curve Curve) -> NaviInput.

  Mapped: camera, bump, curve (as a plain curve: the draft has no ramp flag, so the ramp-only default never fires on
  it). Not mapped yet: section and school zone (the draft has a school-zone spot ahead but no "inside" flag).
  A field the message does not have (the draft renamed) gives an empty NaviInput: no cap, as stock, never an exception
  in plannerd."""
  try:
    return _from_oniq_navi(msg)
  except AttributeError:
    return NaviInput()


def _from_oniq_navi(msg) -> NaviInput:
  camera, bump, curve = _valid(msg, "camera"), _valid(msg, "bump"), _valid(msg, "curve")
  guidance = _valid(msg, "guidance")
  return NaviInput(
    camera_kph=float(camera.kph) if camera is not None and camera.kph > 0 else None,
    camera_distance=float(camera.distance) if camera is not None else None,
    bump_distance=float(bump.distance) if bump is not None else None,
    curve=NaviCurve(distance=float(curve.distance), ref_kph=float(curve.refKph), curvature=float(curve.curvature),
                    road_allowed=bool(curve.roadAllowed), route_active=guidance is not None and guidance.state == 1,
                    route_state=int(guidance.state) if guidance is not None else 3,
                    is_ramp=False) if curve is not None else None,
  )
