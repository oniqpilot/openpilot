"""12.16 (fork) logs as the stock planner and oniq/long read them, for oniq/long/replay.py.

  planner_input   fork events -> the services LongitudinalPlanner.update reads, under stock names (liveParameters is
                  vehicleParameters; a radar lead's `status` is `present`, CONTRACTS ordinal table)
  navi_input      fork carState factory-navi fields (fork car.capnp @64-65, @87-92, @120-127) -> NaviInput. Stock carState
                  has none of them, so they are read here with the other fork names (CONTRACTS rule 2). Each mirrors
                  what Carrot a8506841a carrot_serv.py reads from CS for the same source (540-690).
  carrot_targets  what 12.16 itself computed (carrotMan @107): the vision curve speed and the merged speed target
  write_synthetic_segment  a made-up fork rlog for oniq/long's replay tests (no drive data)
"""
from pathlib import Path

from openpilot.oniq.compat import logs
from openpilot.oniq.long.navi import NaviCurve, NaviInput
from openpilot.selfdrive.modeld.constants import ModelConstants

PLANNER_SERVICES = {"carState": "carState", "selfdriveState": "selfdriveState", "controlsState": "controlsState",
                    "radarState": "radarState", "modelV2": "modelV2", "liveParameters": "vehicleParameters",
                    "carControl": "carControl"}


class _Lead:
  def __init__(self, lead):
    self._lead = lead

  def __getattr__(self, name):
    return getattr(self._lead, "status" if name == "present" else name)


class _Radar:
  def __init__(self, radar):
    self._radar = radar
    self.leadOne, self.leadTwo = _Lead(radar.leadOne), _Lead(radar.leadTwo)

  def __getattr__(self, name):
    return getattr(self._radar, name)


def planner_input(event):
  """(stock service name, message) for a fork event the planner reads, else None."""
  which = event.which()
  name = PLANNER_SERVICES.get(which)
  if name is None:
    return None
  msg = getattr(event, which)
  return name, _Radar(msg) if name == "radarState" else msg


def navi_input(cs) -> NaviInput:
  """A fork carState -> NaviInput. A field the fork left at 0 / False is "nothing announced" (None), as Carrot's enable
  checks treat it."""
  camera = cs.speedLimit > 0 and cs.speedLimitDistance > 0
  section = bool(cs.vehicleNaviSectionActive) and cs.vehicleNaviSpeed > 0
  return NaviInput(
    camera_kph=float(cs.speedLimit) if camera else None,
    camera_distance=float(cs.speedLimitDistance) if camera else None,
    section_kph=float(cs.vehicleNaviSpeed) if section else None,
    bump_distance=float(cs.speedBumpDistance) if cs.speedBumpDistance > 0 else None,
    school_zone=bool(cs.schoolZoneActive),
    curve=NaviCurve(distance=float(cs.vehicleNaviCurveDistance), ref_kph=float(cs.vehicleNaviCurveSpeed),
                    curvature=float(cs.vehicleNaviCurveCurvature), road_allowed=bool(cs.vehicleNaviCurveRoadAllowed),
                    route_active=bool(cs.vehicleNaviCurveRouteActive), route_state=int(cs.vehicleNaviCurveRouteState),
                    is_ramp=bool(cs.vehicleNaviCurveIsRamp))
    if cs.vehicleNaviCurveSpeed > 0 else None,
  )


def carrot_targets(event) -> tuple[float, float, str] | None:
  """(|vision curve speed|, merged target, its source) from a fork carrotMan event, km/h; None for other events."""
  if event.which() != "carrotMan":
    return None
  m = event.carrotMan
  return abs(float(m.vTurnSpeed)), float(m.desiredSpeed), str(m.desiredSource)


DT_NS = 50_000_000  # 20 Hz


def _event(schema, mono, which):
  e = schema.Event.new_message()
  e.logMonoTime, e.valid = mono, True
  return e, e.init(which)


def write_synthetic_segment(path: Path, frames: int, curve_from: int = 80, long: bool = True, cs_invalid=(),
                            cs_until: int | None = None, model: bool = True):
  """One fork rlog, engaged at 72 km/h with the cruise speed at 100: a 50 km/h camera 400 m ahead and closing, a curve
  in the model from frame `curve_from`, a radar lead every other second, 12.16's own targets alongside.
  long: carParams.openpilotLongitudinalControl; cs_invalid: frames whose carState is logged invalid; cs_until: no
  carState from that frame on; model=False leaves out modelV2 (no planner frame)."""
  schema = logs.fork_schema()
  out = []
  e, d = _event(schema, 0, "initData")
  d.version = "0.11.1"
  out.append(e)
  e, cp = _event(schema, 1, "carParams")
  cp.openpilotLongitudinalControl, cp.longitudinalActuatorDelay = long, 0.5
  out.append(e)
  t_idx = [float(t) for t in ModelConstants.T_IDXS]
  for i in range(frames):
    mono = 1_000_000_000 + i * DT_NS
    v = 20.
    e, cs = _event(schema, mono, "carState")
    cs.vEgo, cs.vEgoCluster, cs.aEgo, cs.vCruise = v, v * 1.03, 0., 100.
    cs.speedLimit, cs.speedLimitDistance = 50., max(400. - i * v * 0.05, 0.)
    e.valid = i not in cs_invalid
    if cs_until is None or i < cs_until:
      out.append(e)
    e, ss = _event(schema, mono + 1, "selfdriveState")
    ss.enabled, ss.active, ss.personality = True, True, "standard"
    out.append(e)
    e, ctl = _event(schema, mono + 2, "controlsState")
    ctl.longControlState = "pid"
    out.append(e)
    e, cc = _event(schema, mono + 2, "carControl")
    cc.orientationNED = [0., 0., 0.]
    out.append(e)
    e, rs = _event(schema, mono + 3, "radarState")
    rs.leadOne.status = (i // 20) % 2 == 1
    rs.leadOne.dRel, rs.leadOne.vLead, rs.leadOne.aLeadTau = 40., 18., 1.5
    out.append(e)
    e, lp = _event(schema, mono + 4, "liveParameters")
    lp.roll = 0.
    out.append(e)
    e, cm = _event(schema, mono + 5, "carrotMan")
    cm.vTurnSpeed, cm.desiredSpeed, cm.desiredSource = 250, 52, "hda"
    out.append(e)
    if not model:
      continue
    e, m = _event(schema, mono + 6, "modelV2")
    yaw = 0.15 if i >= curve_from else 0.
    m.position.x, m.position.y, m.position.z, m.position.t = [v * t for t in t_idx], [0.] * len(t_idx), [0.] * len(t_idx), t_idx
    m.velocity.x = [v] * len(t_idx)
    m.orientationRate.z = [yaw] * len(t_idx)
    m.init("leadsV3", 3)
    m.action.desiredAcceleration = 0.2
    out.append(e)
  path.mkdir(parents=True, exist_ok=True)
  (path / "rlog.zst").write_bytes(b"".join(ev.to_bytes() for ev in out))
