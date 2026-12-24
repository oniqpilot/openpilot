"""NaviOutput -> the oniqNavi message. A part that is absent stays valid = False with its values at zero."""
from openpilot.common.swaglog import cloudlog
from openpilot.oniq.navi.receiver import NaviOutput, Spot
from openpilot.oniq.navi.turn_preview import TurnPreview

SERVICE = "oniqNavi"
VERSION = 1
DIRECTIONS = {1: "left", 2: "right"}  # navi_turn.py sides
_preview_failed = False  # logged once per process


def _spot(msg, spot: Spot | None) -> None:
  if spot is None:
    return
  msg.valid = True
  msg.distance = float(spot.distance)
  msg.kph = spot.kph
  msg.kind = spot.kind
  msg.onPath = spot.on_path


def _turn_preview(msg, preview: TurnPreview | None) -> None:
  """Display only: an error here must not cost the message its camera, which the slowdown reads. valid is written last."""
  global _preview_failed
  if preview is None:
    return
  try:
    msg.direction = DIRECTIONS[preview.side]
    msg.distance = float(preview.distance)
    msg.rawDistance = float(preview.raw_distance)
    msg.angle = float(preview.angle)
    msg.announcedAt = float(preview.announced_at)
    msg.valid = True
  except Exception:
    if not _preview_failed:
      cloudlog.exception("navid: turn preview could not be written")
    _preview_failed = True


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

  _turn_preview(msg.turnPreview, out.turn_preview)
