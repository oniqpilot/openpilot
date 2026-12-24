"""NaviOutput -> the oniqNavi message. A part that is absent stays valid = False with its values at zero."""
from openpilot.oniq.navi.receiver import NaviOutput, Spot

SERVICE = "oniqNavi"
VERSION = 1
DIRECTIONS = {1: "left", 2: "right"}  # navi_turn.py sides


def _spot(msg, spot: Spot | None) -> None:
  if spot is None:
    return
  msg.valid = True
  msg.distance = float(spot.distance)
  msg.kph = spot.kph
  msg.kind = spot.kind
  msg.onPath = spot.on_path


def fill(msg, out: NaviOutput, ts: int, error: str = "") -> None:
  msg.version = VERSION
  msg.enabled = True
  msg.ts = ts
  msg.odometer = float(out.odometer)
  msg.error = error
  msg.sectionKph = out.section_kph
  msg.controlStamp = out.control_stamp

  if out.hda_valid:
    msg.hda.valid = True
    msg.hda.linkClass = out.link_class
    msg.hda.frwInfo = out.frw_info
    msg.hda.limitKph = out.hda_limit_kph
    msg.hda.mapSource = out.map_source
    msg.hda.tunnel = out.tunnel

  if out.segment_valid:
    msg.guidance.valid = True
    msg.guidance.state = out.segment_state
    msg.guidance.pathIndex = out.path_index

  if out.turn is not None and out.turn[0] in DIRECTIONS:
    msg.nextTurn.valid = True
    msg.nextTurn.direction = DIRECTIONS[out.turn[0]]
    msg.nextTurn.distance = float(out.turn[1])

  if out.turn_preview is not None:
    preview = msg.turnPreview
    preview.valid = True
    preview.direction = DIRECTIONS[out.turn_preview.side]
    preview.distance = float(out.turn_preview.distance)
    preview.rawDistance = float(out.turn_preview.raw_distance)
    preview.angle = float(out.turn_preview.angle)
    preview.announcedAt = float(out.turn_preview.announced_at)

  for sign, kph in ((msg.clusterSign, out.cluster_kph), (msg.statusSign, out.status_kph)):
    if kph is not None:
      sign.valid = True
      sign.kph = kph

  _spot(msg.camera, out.camera)
  _spot(msg.controlCamera, out.control_camera)
  _spot(msg.bump, out.bump)
  _spot(msg.schoolZone, out.school_zone)

  if out.curve is not None:
    msg.curve.valid = True
    msg.curve.distance = float(out.curve.distance)
    msg.curve.curvature = float(out.curve.curvature)
    msg.curve.refKph = float(out.curve.ref_kph)
    msg.curve.roadAllowed = out.curve.road_allowed
