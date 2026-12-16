"""Every message field the hioniq bridge and the lab's tools/eval read, and what each becomes on stock v1.0.

Inventory taken from the fork release b5f3039c (openpilot/selfdrive/hioniq/{hioniq_bridge/*,diagnostics,frame_log,
ignition}.py), openpilot-lab tools/eval/reader.py and tools/scarab_compare/logdata.py. Paths use fork names, as that
code does.

Each absent row says what the reading code does on stock when view.py reports the field absent:
  hidden       the code's own fallback leaves the value out (getattr(x, f, None), a 0 timestamp, _pick)
  crash        a direct read: AbsentField is raised. Fix the read before the code runs on stock.
  default      getattr's fallback yields a value that looks real. Fix the read; until then the output lies.
  row dropped  tools/eval's per-message try/except swallows the AbsentField with the whole message row.
Rows under an absent parent (bodyState.*, carrotNavi.*) are absent with it. Coverage was cross-checked by grepping every
fork-only name (guard.fork_only_names) in the release bridge and in the lab's tools/eval, scarab_compare and replay:
each hit is a row here, under an absent parent, a Python name of its own (overtake reasons in frame.py), or ordinary
English (route, mode). Names stock also uses elsewhere (aRel, speedLimit) were checked by reading the code.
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
  *(Read(f"carState.bodyState.{f}", "absent", "hidden", "under bodyState") for f in (
    "lowBeam", "highBeam", "locked", "windowsKnown", "windowOpenFlags", "seatPosition", "frontLeftDoorOpen",
    "frontRightDoorOpen", "rearLeftDoorOpen", "rearRightDoorOpen", "trunkOpen")),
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
  *(Read(f"carrotNavi.{f}", "absent", "hidden", "under carrotNavi") for f in (
    "connected", "guidanceCurrent.meta.present", "guidanceCurrent.distanceM", "guidanceCurrent.turnType",
    "guidanceCurrent.roadName", "guidanceCurrent.mainText", "speed.meta.present", "speed.roadLimitValid",
    "speed.roadLimitKph", "route.meta.present", "route.remainingDistanceM", "route.remainingTimeSec",
    "route.movedDistanceM", "navigationStatus.routePresent", "navigationStatus.offRoute")),
  Read("carrotMan", "absent", "hidden", "diagnostics.py: carrotMan never arrives"),
  Read("carrotMan.desiredSpeed", "absent", "hidden", "under carrotMan"),
  Read("carrotMan.desiredSource", "absent", "hidden", "under carrotMan"),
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

# openpilot-lab tools/eval/reader.py on a stock log (old fork logs go through logs.read_log(dialect fork) instead).
# reader.read_segment wraps each message in one try/except: one absent field drops that message's whole row and only
# leaves a decode_errors note, so "row dropped" empties the table on stock (lp, ss, co, mv, cm here).
_DROP = "row dropped"
EVAL = (
  Read("carState.vEgo", "mapped:vEgo"),
  Read("carState.vCruise", "mapped:vCruise"),
  Read("carState.yawRate", "mapped:yawRate"),
  Read("carState.standstill", "mapped:standstill"),
  Read("carState.vCluRatio", "absent", "default", "reader.py getattr 1.0: looks like a real cluster ratio"),
  Read("carControl.longActive", "mapped:longActive"),
  Read("carControl.actuators.accel", "mapped:accel"),
  Read("carControl.actuators.longControlState", "mapped:longControlState"),
  Read("clocks.wallTimeNanos", "mapped:wallTimeNanos"),
  Read("longitudinalPlan.aTarget", "mapped:aTarget"),
  Read("longitudinalPlan.shouldStop", "mapped:shouldStop"),
  Read("longitudinalPlan.hasLead", "mapped:hasLead"),
  Read("longitudinalPlan.fcw", "mapped:fcw"),
  Read("longitudinalPlan.longitudinalPlanSource", "mapped:longitudinalPlanSource"),
  *(Read(f"longitudinalPlan.{f}", "absent", _DROP, "reader.py lp row") for f in (
    "aTargetBase", "xState", "trafficState", "signalAssistAction", "vTargetNow", "cruiseTarget", "desiredDistance",
    "leadPreviewSeconds", "cruiseCoastingTarget")),
  Read("radarState.leadOne.status", "mapped:present"),
  Read("radarState.leadOne.modelProb", "mapped:modelProb"),
  Read("radarState.leadOne.dPath", "absent", "hidden", "reader.py getattr nan"),
  Read("radarState.leadsCutIn", "absent", _DROP, "reader.py rs1/rsx row"),
  Read("radarState.leadCutInRisk", "absent", _DROP, "reader.py rs1/rsx row"),
  *(Read(f"carrotMan.{f}", "absent", _DROP, "reader.py cm row: carrotMan never arrives") for f in (
    "desiredSpeed", "desiredSource", "xTurnInfo", "xDistToTurn", "atcType", "activeCarrot")),
  Read("selfdriveState.enabled", "mapped:enabled"),
  Read("selfdriveState.alertStatus", "mapped:alertStatus"),
  Read("selfdriveState.experimentalMode", "absent", _DROP, "reader.py ss row and its alerts"),
  Read("onroadEvents.name", "mapped:name"),
  Read("carOutput.actuatorsOutput.stopObjectActive", "absent", _DROP, "reader.py co row"),
  Read("modelV2.action.desiredVelocity", "absent", _DROP, "reader.py mv row"),
  Read("livePose", "mapped:deviceMotion"),
  Read("livePose.angularVelocityDevice.z", "mapped:z"),
  Read("gpsLocationExternal.hasFix", "mapped:hasFix"),
  Read("gpsLocationExternal.speed", "mapped:speed"),
  Read("gpsLocationExternal.bearingDeg", "mapped:bearingDeg"),
  Read("initData.gitCommit", "mapped:gitCommit"),
  Read("initData.gitBranch", "mapped:gitBranch"),
  Read("sendcan.address", "mapped:address"),
)

# openpilot-lab tools/scarab_compare/logdata.py parse_messages on a stock log: every read it makes, in its order (no
# try/except, so an absent field raises).
SCARAB = (
  Read("roadEncodeIdx", "mapped:narrowRoadEncodeIdx"),
  Read("roadEncodeIdx.frameId", "mapped:frameId"),
  Read("roadEncodeIdx.segmentId", "mapped:segmentId"),
  Read("roadEncodeIdx.timestampSof", "mapped:timestampSof"),
  Read("wideRoadEncodeIdx.frameId", "mapped:frameId"),
  Read("wideRoadEncodeIdx.segmentId", "mapped:segmentId"),
  Read("modelV2.frameId", "mapped:frameId"),
  Read("modelV2.frameIdExtra", "mapped:frameIdExtra"),
  Read("modelV2.position.x", "mapped:x"),
  Read("modelV2.position.y", "mapped:y"),
  Read("modelV2.velocity.x", "mapped:x"),
  Read("modelV2.acceleration.x", "mapped:x"),
  Read("modelV2.orientation.z", "mapped:z"),
  Read("modelV2.orientationRate.z", "mapped:z"),
  Read("modelV2.leadsV3.x", "mapped:x"),
  Read("modelV2.leadsV3.v", "mapped:v"),
  Read("modelV2.leadsV3.prob", "mapped:prob"),
  Read("modelV2.laneLines.y", "mapped:y"),
  Read("modelV2.action.desiredAcceleration", "mapped:desiredAcceleration"),
  Read("modelV2.action.desiredCurvature", "mapped:desiredCurvature"),
  Read("modelV2.action.shouldStop", "mapped:shouldStop"),
  Read("modelV2.meta.desire", "absent", "crash", "logdata.py 'desire': mv.meta.desire.raw (stock keeps only desireState)"),
  Read("modelV2.modelExecutionTime", "mapped:modelExecutionTime"),
  Read("liveCalibration.rpyCalib", "mapped:rpyCalib"),
  Read("carState.vEgo", "mapped:vEgo"),
  Read("carState.aEgo", "mapped:aEgo"),
  Read("carState.steeringAngleDeg", "mapped:steeringAngleDeg"),
  Read("carState.brakePressed", "mapped:brakePressed"),
  Read("carState.gasPressed", "mapped:gasPressed"),
  Read("radarState.leadOne.status", "mapped:present"),
  Read("radarState.leadOne.dRel", "mapped:dRel"),
  Read("radarState.leadOne.vLead", "mapped:vLead"),
  Read("radarState.leadOne.yRel", "mapped:yRel"),
  Read("longitudinalPlan.aTarget", "mapped:aTarget"),
  Read("longitudinalPlan.shouldStop", "mapped:shouldStop"),
  Read("carControl.longActive", "mapped:longActive"),
  Read("carControl.latActive", "mapped:latActive"),
  Read("livePose.angularVelocityDevice.z", "mapped:z"),
  Read("liveDelay", "mapped:lateralDelay"),
  Read("liveDelay.lateralDelay", "mapped:lateralDelay"),
  Read("carParams.steerActuatorDelay", "mapped:steerActuatorDelay"),
  Read("carParams.longitudinalActuatorDelay", "mapped:longitudinalActuatorDelay"),
  Read("carParams.carFingerprint", "mapped:carFingerprint"),
  Read("initData.params.entries.key", "mapped:key"),
  Read("initData.params.entries.value", "mapped:value"),
  Read("initData.gitCommit", "mapped:gitCommit"),
  Read("initData.deviceType", "mapped:deviceType"),
  Read("driverMonitoringState.isRHD", "mapped:isRHD"),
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


def _leaf_space(path: str) -> str:
  fork_members, _ = view._members()
  space = "Event"
  for hop in path.split("."):
    typ = fork_members[space][hop]
    space = typ[5:-1] if typ.startswith("List(") else typ
  return space


def enum_gaps(rows: tuple[Read, ...]) -> dict[str, tuple[list[str], list[str]]]:
  """{fork enum: (fork-only enumerants, stock-only enumerants)} for the mapped rows that end in an enum.

  resolve() maps an enum field by its type name alone. A stock reader returns stock enumerant names, so a fork-only
  name (trafficSignGreen) never compares equal on stock, and a stock-only name (bigModelLoading) is one fork code
  has never seen. Ordinals do not matter here: the value is read through the stock schema, never across dialects."""
  fork_members, stock_members = view._members()
  out: dict[str, tuple[list[str], list[str]]] = {}
  for row in rows:
    if not row.expect.startswith("mapped:"):
      continue
    space = _leaf_space(row.path)
    members = fork_members.get(space, {})
    if not members or any(t != "enumerant" for t in members.values()) or space in out:
      continue
    fork_names, stock_names = set(members), set(stock_members[view.stock_space(space)])
    if fork_names != stock_names:
      out[space] = (sorted(fork_names - stock_names), sorted(stock_names - fork_names))
  return out


def to_fix(rows: tuple[Read, ...] = BRIDGE) -> list[Read]:
  """Reads that break (crash, row dropped) or lie (default) on stock: slice 5's list for the bridge, the lab's for EVAL
  and SCARAB."""
  return [r for r in rows if r.if_absent in ("crash", "default", "row dropped")]
