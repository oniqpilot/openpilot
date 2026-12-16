"""Synthetic golden logs for compat's tests: one written with the fork schema, one with stock v1.0.

Every value is made up (no plates, places or drive data). The bytes are committed under tests/data/ so the tests
decode frozen bytes, and `build_*()` must still reproduce them, which catches a schema edit either way.

  python -m openpilot.oniq.compat.fixtures   # rewrite tests/data/*.rlog and the golden JSON
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from openpilot.oniq.compat import logs
from openpilot.oniq.compat.fieldmap import BRIDGE
from openpilot.oniq.compat.view import AbsentField, StructView, fork_view

DATA = Path(__file__).resolve().parent / "tests" / "data"
FORK_RLOG = DATA / "fork_synthetic.events"
STOCK_RLOG = DATA / "stock_synthetic.events"
FORK_GOLDEN = DATA / "fork_golden.json"
STOCK_GOLDEN = DATA / "stock_view_golden.json"
ABSENT = "<absent>"


def _event(schema: Any, mono: int, which: str) -> tuple[Any, Any]:
  event = schema.Event.new_message()
  event.logMonoTime = mono
  event.valid = True
  return event, (None if which == "customReservedRawData1" else event.init(which))


def build_fork_log() -> bytes:
  log = logs.fork_schema()
  out = []

  e, init = _event(log, 1_000, "initData")
  init.version = "0.11.1"
  init.gitBranch = "synthetic"
  init.gitCommit = "0" * 40
  out.append(e)

  e, cs = _event(log, 2_000, "carState")  # every fork-only field the bridge or eval reads, set
  cs.vEgo, cs.aEgo, cs.vCruiseCluster = 12.5, -0.25, 80.0
  cs.gearShifter = "drive"
  cs.leftBlinker = True
  cs.brakeLights = True
  cs.vCluRatio = 0.96875  # CarState @58: stock steeringDisengage
  cs.logCarrot = "synthetic"  # @59: stock stockLkas
  cs.softHoldActive = 1  # @60: stock blockPcmEnable
  cs.activateCruise = 1  # @61: stock carNotReady
  cs.speedLimit = 60.0
  cs.laneLineInfoMonoTime = 1_500
  cs.leftLaneLine, cs.rightLaneLine = 12, 21
  cs.tpms.fl = 2.5
  cs.bodyState.frontLeftDoorOpen = "yes"
  cs.bodyState.locked = "no"
  out.append(e)

  e, cs = _event(log, 3_000, "carState")  # an older-fork carState: no body, tpms or lane-line data written
  cs.vEgo = 3.0
  out.append(e)

  e, rs = _event(log, 4_000, "radarState")
  rs.leadOne.status, rs.leadOne.dRel, rs.leadOne.yRel, rs.leadOne.vRel = True, 31.5, -0.5, -2.0
  rs.leadOne.radarTrackId = 7
  rs.leadOne.aRel = 0.5
  out.append(e)

  e, lt = _event(log, 5_000, "liveTracks")
  points = lt.init("points", 2)
  for p, (track, d, y, v, source) in zip(points, ((33, 40.0, 3.5, -30.0, "frontRadar"), (2, -12.0, -3.5, 1.0, "corner235")), strict=True):
    p.trackId, p.dRel, p.yRel, p.vRel, p.aRel = track, d, y, v, 0.25
    p.radarSource = source
  out.append(e)

  e, model = _event(log, 6_000, "modelV2")
  model.meta.laneChangeState = "preLaneChange"
  model.meta.laneChangeDirection = "left"
  model.meta.overtakeState = "signal"
  out.append(e)

  e, sd = _event(log, 7_000, "selfdriveState")
  sd.state = "enabled"
  sd.experimentalMode = True
  sd.alertText1 = "synthetic"
  out.append(e)

  e, plan = _event(log, 8_000, "longitudinalPlan")
  plan.xState, plan.trafficState, plan.hasLead = 3, 1, True
  out.append(e)

  e, navi = _event(log, 9_000, "carrotNavi")
  navi.connected = True
  navi.guidanceCurrent.meta.present = True
  navi.guidanceCurrent.turnType = 12
  navi.guidanceCurrent.distanceM = 300.0
  out.append(e)

  e, idx = _event(log, 10_000, "youtubeRoadEncodeIdx")  # Event @153: stock chestnutGpuState
  idx.segmentNum = 4
  out.append(e)

  e, _ = _event(log, 11_000, "customReservedRawData1")  # Event @154: stock has no such member
  e.customReservedRawData1 = b"\x01\x02"
  out.append(e)
  return b"".join(m.to_bytes() for m in out)


def build_stock_log() -> bytes:
  log = logs.stock_schema()
  out = []

  e, init = _event(log, 1_000, "initData")
  init.version = "1.0"
  init.gitBranch = "synthetic"
  init.gitCommit = "1" * 40
  out.append(e)

  e, cs = _event(log, 2_000, "carState")
  cs.vEgo, cs.aEgo, cs.vCruiseCluster = 12.5, -0.25, 80.0
  cs.gearShifter = "drive"
  cs.parkingBrake = True
  cs.deprecated.brakeLights = True  # same bits as the fork's brakeLights @19: must still read as absent
  cs.blockPcmEnable = True  # @60: the fork's softHoldActive slot
  out.append(e)

  e, rs = _event(log, 4_000, "radarState")
  rs.leadOne.present, rs.leadOne.dRel, rs.leadOne.yRel, rs.leadOne.vRel = True, 31.5, -0.5, -2.0
  rs.leadOne.radarTrackId = 7
  out.append(e)

  e, rt = _event(log, 5_000, "radarTracks")
  points = rt.init("points", 1)
  points[0].trackId, points[0].dRel, points[0].yRel, points[0].vRel = 33, 40.0, 3.5, -30.0
  out.append(e)

  e, model = _event(log, 6_000, "modelV2")
  model.meta.laneChangeState = "laneChangeStarting"
  model.meta.laneChangeDirection = "right"
  pos = model.position
  pos.x, pos.y = [0.0, 10.0], [0.0, 0.5]
  out.append(e)

  e, sd = _event(log, 7_000, "selfdriveState")
  sd.state = "enabled"
  sd.alertText1 = "synthetic"
  out.append(e)

  e, nav = _event(log, 8_000, "navInstruction")
  nav.maneuverDistance, nav.maneuverType, nav.maneuverModifier = 300.0, "turn", "left"
  out.append(e)

  e, cal = _event(log, 9_000, "extrinsicsCalibration")
  cal.calStatus = "calibrated"
  cal.calPerc = 100
  out.append(e)

  e, _ = _event(log, 10_000, "chestnutState")  # Event @152: a fork reader would see youtubeRoadEncodeData
  out.append(e)

  e, _ = _event(log, 11_000, "sensorEventDEPRECATED")  # a name the fork has too, never written by stock: dropped
  out.append(e)

  e, idx = _event(log, 12_000, "wideRoadEncodeIdx")  # mapped, and read by scarab_compare: kept
  idx.frameId, idx.segmentId = 5, 1
  out.append(e)
  return b"".join(m.to_bytes() for m in out)


# ---------------------------------------------------------------- golden snapshots

def plain(value: Any) -> Any:
  """JSON-stable form of a capnp value read from a fork reader or a view."""
  if isinstance(value, bool | int | str) or value is None:
    return value
  if isinstance(value, float):
    return round(value, 5) if math.isfinite(value) else str(value)
  if isinstance(value, bytes):
    return value.hex()
  if isinstance(value, StructView):
    return "<struct>"
  if isinstance(value, list):
    return [plain(v) for v in value]
  if hasattr(value, "raw") and hasattr(value, "__str__") and type(value).__name__ == "_DynamicEnum":
    return str(value)
  if type(value).__name__.startswith("_DynamicList"):
    return [plain(v) for v in value]
  if type(value).__name__.startswith("_DynamicStruct"):
    return "<struct>"
  return str(value)


# What fork_golden.json records per fork event: the fields that collide with stock or are fork-only, and the
# pointer fields whose presence matters (None = not written).
FORK_PICK = {
  "initData": ("version", "gitBranch"),
  "carState": ("vEgo", "aEgo", "vCruiseCluster", "gearShifter", "leftBlinker", "brakeLights", "vCluRatio", "logCarrot",
               "softHoldActive", "activateCruise", "speedLimit", "laneLineInfoMonoTime", "leftLaneLine", "rightLaneLine",
               "tpms", "bodyState", "tpms.fl", "bodyState.frontLeftDoorOpen", "bodyState.locked"),
  "radarState": ("leadOne.status", "leadOne.dRel", "leadOne.yRel", "leadOne.vRel", "leadOne.radarTrackId", "leadOne.aRel",
                 "leadTwo.status"),
  "liveTracks": ("points",),
  "modelV2": ("meta.laneChangeState", "meta.laneChangeDirection", "meta.overtakeState", "meta.overtakeReason"),
  "selfdriveState": ("state", "experimentalMode", "alertText1"),
  "longitudinalPlan": ("xState", "trafficState", "hasLead"),
  "carrotNavi": ("connected", "guidanceCurrent.meta.present", "guidanceCurrent.turnType", "guidanceCurrent.distanceM"),
  "youtubeRoadEncodeIdx": ("segmentNum",),
  "customReservedRawData1": (),
}
POINTERS = {"tpms", "bodyState"}


def _get(reader: Any, path: str) -> Any:
  for hop in path.split("."):
    if hop in POINTERS and not reader._has(hop):
      return None
    reader = getattr(reader, hop)
  return reader


def fork_snapshot(log: logs.Log) -> list[dict[str, Any]]:
  rows = []
  for event in log:
    which = event.which()
    body = getattr(event, which)
    fields: dict[str, Any] = {}
    if which == "liveTracks":
      fields["points"] = [{k: plain(getattr(p, k)) for k in ("trackId", "dRel", "yRel", "vRel", "aRel", "radarSource")}
                          for p in body.points]
    elif which == "customReservedRawData1":
      fields["data"] = plain(bytes(body))
    else:
      for path in FORK_PICK[which]:
        value = _get(body, path)
        fields[path] = None if value is None else plain(value)
    rows.append({"which": which, "logMonoTime": event.logMonoTime, "fields": fields})
  return rows


def _view_get(event_view: Any, path: str) -> Any:
  value: Any = event_view
  for hop in path.split("."):
    if isinstance(value, list):
      value = value[0] if value else None
      if value is None:
        return None
    try:
      value = getattr(value, hop)
    except AbsentField:
      return ABSENT
  return plain(value)


def stock_view_snapshot(log: logs.Log) -> list[dict[str, Any]]:
  """Each stock event through fork_view, read at every BRIDGE path that starts with its fork service name."""
  rows = []
  for event in log:
    v = fork_view(event)
    which = v.which()
    reads = {r.path: _view_get(v, r.path) for r in BRIDGE if r.path.split(".")[0] == which}
    rows.append({"stockWhich": event.which(), "which": which, "logMonoTime": v.logMonoTime, "reads": reads})
  return rows


def write() -> None:
  DATA.mkdir(parents=True, exist_ok=True)
  FORK_RLOG.write_bytes(build_fork_log())
  STOCK_RLOG.write_bytes(build_stock_log())
  FORK_GOLDEN.write_text(json.dumps(fork_snapshot(logs.read_log(FORK_RLOG)), indent=1) + "\n")
  STOCK_GOLDEN.write_text(json.dumps(stock_view_snapshot(logs.read_log(STOCK_RLOG)), indent=1) + "\n")


if __name__ == "__main__":
  write()
