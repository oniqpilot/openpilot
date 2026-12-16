"""Every message field the hioniq bridge and the lab's tools/eval read, and what each becomes on stock v1.0.

Inventory taken by hand from the fork release b5f3039c (openpilot/selfdrive/hioniq/{hioniq_bridge/*,diagnostics,
frame_log,ignition}.py) and openpilot-lab tools/eval/reader.py. Paths use fork names, as that code does.

Each bridge row says how the code reads the field and what happens on stock when view.py reports it absent:
  hidden   the code's own fallback leaves the value out of the frame (getattr(x, f, None), a 0 timestamp, _pick)
  crash    a direct read: AbsentField is raised. Slice 5 must read it some other way before the bridge runs on stock.
  default  getattr's fallback yields a value that looks real. Slice 5 must change the read; until then the frame lies.
`expect` is what view.resolve must say ("mapped:<stock name>" or "absent"); tests/test_fieldmap.py holds it to that,
so a stock or fork schema change that moves a field shows up as a failing row.
"""
from __future__ import annotations

from dataclasses import dataclass

from openpilot.oniq.compat import view


@dataclass(frozen=True)
class Read:
  path: str  # Event member, then fields by fork name: "carState.tpms"
  expect: str  # "mapped:<stock name of the last hop>" or "absent"
  if_absent: str = ""  # hidden | crash | default (bridge rows that are absent)
  where: str = ""  # reading code, for whoever fixes a crash/default row


BRIDGE = (
  # carState: frame.py build_frame / _car_status, diagnostics.py, frame_log.py CAR_FIELDS
  Read("carState.vEgo", "mapped:vEgo"),
  Read("carState.aEgo", "mapped:aEgo"),
  Read("carState.gearShifter", "mapped:gearShifter"),
  Read("carState.vCruiseCluster", "mapped:vCruiseCluster"),
  Read("carState.fuelGauge", "mapped:fuelGauge"),
  Read("carState.brakeLights", "absent", "crash", "frame.py _car_status (hyundai, tesla)"),
  Read("carState.parkingBrake", "mapped:parkingBrake"),
  Read("carState.brakeHoldActive", "mapped:brakeHoldActive"),
  Read("carState.leftBlinker", "mapped:leftBlinker"),
  Read("carState.rightBlinker", "mapped:rightBlinker"),
  Read("carState.leftBlindspot", "mapped:leftBlindspot"),
  Read("carState.rightBlindspot", "mapped:rightBlindspot"),
  Read("carState.doorOpen", "mapped:doorOpen"),
  Read("carState.seatbeltUnlatched", "mapped:seatbeltUnlatched"),
  Read("carState.steeringAngleDeg", "mapped:steeringAngleDeg"),
  Read("carState.tpms", "absent", "hidden", "frame.py _tpms getattr None"),
  Read("carState.bodyState", "absent", "hidden", "frame.py body_status / body_doors getattr None"),
  Read("carState.laneLineInfoMonoTime", "absent", "hidden", "frame.py _lane_line_codes getattr 0 -> no lane-line codes"),
  Read("carState.leftLaneLine", "absent", "hidden", "read only after a nonzero laneLineInfoMonoTime"),
  Read("carState.rightLaneLine", "absent", "hidden", "read only after a nonzero laneLineInfoMonoTime"),
  Read("carState.speedLimit", "absent", "crash", "frame.py build_frame _finite(carState.speedLimit)"),
  Read("carState.softHoldActive", "absent", "crash", "diagnostics.py _soft_hold"),
  Read("carState.vEgoRaw", "mapped:vEgoRaw"),
  Read("carState.standstill", "mapped:standstill"),
  Read("carState.brakePressed", "mapped:brakePressed"),
  Read("carState.gasPressed", "mapped:gasPressed"),
  Read("carState.steeringPressed", "mapped:steeringPressed"),
  # modelV2: frame.py lines, lane change, overtake; frame_log.py meta
  Read("modelV2.laneLines", "mapped:laneLines"),
  Read("modelV2.laneLineProbs", "mapped:laneLineProbs"),
  Read("modelV2.roadEdges", "mapped:roadEdges"),
  Read("modelV2.position", "mapped:position"),
  Read("modelV2.position.x", "mapped:x"),
  Read("modelV2.meta", "mapped:meta"),
  Read("modelV2.meta.laneChangeState", "mapped:laneChangeState"),
  Read("modelV2.meta.laneChangeDirection", "mapped:laneChangeDirection"),
  Read("modelV2.meta.desireState", "mapped:desireState"),
  Read("modelV2.meta.overtakeState", "absent", "hidden", "frame.py _overtake getattr 'off'"),
  Read("modelV2.meta.overtakeReason", "absent", "hidden", "read only when overtakeState is shown"),
  Read("modelV2.meta.laneChangeProb", "absent", "hidden", "frame_log.py getattr nan"),
  # radarState: frame.py leads and lead cars, diagnostics.py, frame_log.py LEAD_FIELDS (_pick)
  Read("radarState.leadOne", "mapped:leadOne"),
  Read("radarState.leadTwo", "mapped:leadTwo"),
  Read("radarState.leadOne.dRel", "mapped:dRel"),
  Read("radarState.leadOne.yRel", "mapped:yRel"),
  Read("radarState.leadOne.vRel", "mapped:vRel"),
  Read("radarState.leadOne.vLead", "mapped:vLead"),
  Read("radarState.leadOne.aLeadK", "mapped:aLeadK"),
  Read("radarState.leadOne.radarTrackId", "mapped:radarTrackId"),
  Read("radarState.leadOne.status", "mapped:present"),
  Read("radarState.leadOne.modelProb", "mapped:modelProb"),
  Read("radarState.leadOne.radar", "mapped:radar"),
  Read("radarState.leadOne.aRel", "absent", "hidden", "frame_log.py _pick"),
  # liveTracks (stock radarTracks): frame.py cars and front-slot copies
  Read("liveTracks", "mapped:radarTracks"),
  Read("liveTracks.points", "mapped:points"),
  Read("liveTracks.points.dRel", "mapped:dRel"),
  Read("liveTracks.points.yRel", "mapped:yRel"),
  Read("liveTracks.points.vRel", "mapped:vRel"),
  Read("liveTracks.points.trackId", "mapped:trackId"),
  Read("liveTracks.points.aRel", "absent", "crash", "frame.py _track_cars _optional(p.aRel)"),
  Read("liveTracks.points.radarSource", "absent", "crash", "frame.py _track_source / _front_slot str(p.radarSource)"),
  # carParams: frame.py brand tables and radar layout
  Read("carParams.brand", "mapped:brand"),
  Read("carParams.flags", "mapped:flags"),
  Read("carParams.extFlags", "absent", "default",
       "frame.py copies_front_slots: extFlags 0 makes every CAN-FD Hyundai look like radar group 2"),
  Read("carParams.enableBsm", "absent", "hidden", "frame.py getattr False -> blindspot never shown on stock"),
  # selfdriveState: frame.py _openpilot, frame_log.py SELFDRIVE_FIELDS
  Read("selfdriveState.state", "mapped:state"),
  Read("selfdriveState.alertText1", "mapped:alertText1"),
  Read("selfdriveState.alertText2", "mapped:alertText2"),
  Read("selfdriveState.alertStatus", "mapped:alertStatus"),
  Read("selfdriveState.enabled", "mapped:enabled"),
  Read("selfdriveState.active", "mapped:active"),
  Read("selfdriveState.alertType", "mapped:alertType"),
  Read("selfdriveState.experimentalMode", "absent", "hidden", "frame.py getattr None"),
  # navInstruction: nav.py (same names in stock; speedLimit units handled by nav_instruction_speed_limit_kph)
  Read("navInstruction.maneuverDistance", "mapped:maneuverDistance"),
  Read("navInstruction.maneuverType", "mapped:maneuverType"),
  Read("navInstruction.maneuverModifier", "mapped:maneuverModifier"),
  Read("navInstruction.maneuverPrimaryText", "mapped:maneuverPrimaryText"),
  Read("navInstruction.speedLimit", "mapped:speedLimit"),
  Read("navInstruction.distanceRemaining", "mapped:distanceRemaining"),
  Read("navInstruction.timeRemaining", "mapped:timeRemaining"),
  # carrotNavi / carrotMan: services stock does not have; nav.py falls back to navInstruction
  Read("carrotNavi", "absent", "hidden", "nav.py build_nav: carrotNavi never arrives"),
  Read("carrotMan", "absent", "hidden", "diagnostics.py: carrotMan never arrives"),
  # can: can.py keep_latest
  Read("can.address", "mapped:address"),
  Read("can.dat", "mapped:dat"),
  Read("can.src", "mapped:src"),
  # longitudinalPlan / carControl: diagnostics.py intent and signal
  Read("longitudinalPlan.hasLead", "mapped:hasLead"),
  Read("longitudinalPlan.xState", "absent", "crash", "diagnostics.py intent"),
  Read("longitudinalPlan.trafficState", "absent", "crash", "diagnostics.py signal / intent"),
  Read("longitudinalPlan.signalObservationColor", "absent", "crash", "diagnostics.py signal"),
  Read("longitudinalPlan.signalDetectionSuspended", "absent", "crash", "diagnostics.py signal"),
  Read("carControl.longActive", "mapped:longActive"),
  Read("carControl.latActive", "mapped:latActive"),
  # liveCalibration (stock extrinsicsCalibration): frame_log.py
  Read("liveCalibration", "mapped:extrinsicsCalibration"),
  Read("liveCalibration.calStatus", "mapped:calStatus"),
  Read("liveCalibration.calPerc", "mapped:calPerc"),
  Read("liveCalibration.validBlocks", "mapped:validBlocks"),
  Read("liveCalibration.height", "mapped:height"),
  Read("liveCalibration.rpyCalib", "mapped:rpyCalib"),
  # pandaStates: ignition.py
  Read("pandaStates.pandaType", "mapped:pandaType"),
  Read("pandaStates.ignitionLine", "mapped:ignitionLine"),
  Read("pandaStates.ignitionCan", "mapped:ignitionCan"),
)

# openpilot-lab tools/eval/reader.py on a stock log (old fork logs go through logs.read_log(dialect fork) instead)
EVAL = (
  Read("carState.vCruise", "mapped:vCruise"),
  Read("carState.yawRate", "mapped:yawRate"),
  Read("carState.vCluRatio", "absent"),
  Read("carControl.actuators.accel", "mapped:accel"),
  Read("carControl.actuators.longControlState", "mapped:longControlState"),
  Read("longitudinalPlan.aTarget", "mapped:aTarget"),
  Read("longitudinalPlan.shouldStop", "mapped:shouldStop"),
  Read("longitudinalPlan.fcw", "mapped:fcw"),
  Read("longitudinalPlan.longitudinalPlanSource", "mapped:longitudinalPlanSource"),
  Read("longitudinalPlan.aTargetBase", "absent"),
  Read("longitudinalPlan.vTargetNow", "absent"),
  Read("radarState.leadsCutIn", "absent"),
  Read("radarState.leadOne.dPath", "absent"),
  Read("selfdriveState.experimentalMode", "absent"),
  Read("onroadEvents.name", "mapped:name"),
  Read("carOutput.actuatorsOutput.stopObjectActive", "absent"),
  Read("modelV2.action.desiredVelocity", "absent"),
  Read("livePose", "mapped:deviceMotion"),
  Read("livePose.angularVelocityDevice.z", "mapped:z"),
  Read("gpsLocationExternal.speed", "mapped:speed"),
  Read("gpsLocationExternal.bearingDeg", "mapped:bearingDeg"),
  Read("initData.gitCommit", "mapped:gitCommit"),
  Read("sendcan.address", "mapped:address"),
)


def resolve_path(path: str) -> str:
  """'mapped:<stock name>' or 'absent' for a fork-named path, hop by hop through the fork types."""
  fork_members, _ = view._members()
  space = "Event"
  status, detail = "mapped", ""
  for hop in path.split("."):
    status, detail = view.resolve(space, hop)
    if status == "unknown":
      raise KeyError(f"{path}: {detail}")
    if status == "absent":
      return "absent"
    typ = fork_members[space][hop]
    space = typ[5:-1] if typ.startswith("List(") else typ
  return f"mapped:{detail}"


def to_fix(rows: tuple[Read, ...] = BRIDGE) -> list[Read]:
  """Bridge reads that break (crash) or lie (default) on stock: slice 5's list."""
  return [r for r in rows if r.if_absent in ("crash", "default")]
