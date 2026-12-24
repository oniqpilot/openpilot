"""The stock-navi receiver: raw `can` in, one NaviOutput per carState frame out. No I/O; navid and replay drive it.

It is the 12.16 carstate navi path (oniqpilot b5f3039cd opendbc_repo/opendbc/car/hyundai/carstate.py, cited as
12.16 :line) cut down to what the Ioniq 9 sends, run beside the stock car code instead of inside it:
  - the parsers are stock CANParsers over oniq_navi.dbc (the 12.16 message definitions), one per bus, so nothing is
    added to the car's own parsers and canValid cannot change;
  - the turn is navi_turn.py unchanged (Carrot 34c677ef6, byte-identical in 12.16 and Carrot a8506841a);
  - the odometer is 12.16's totalDistance, vEgo integrated after the navi update (:2820, :2435). 12.16 added
    vEgo * DT_CTRL inside card, which saw every frame; navid's SubMaster conflates carState, so it passes the time
    since the carState it last saw (MAX_DT_S at most) instead.
Left out on purpose: everything that turned these into control (speed-camera policy, VehicleNaviCanControl route
gating, the section and school-zone latches, curve target speeds), and the other cars' frame families.

Two changes from 12.16, both from current Carrot:
  - a 0x4B9 of all 0xFF is padding and is skipped (Carrot a8506841a carstate.py:2975-2978); 12.16 read it as an invalid
    route and dropped its curves;
  - the curve path state lives 600 s after a 0x4B9 frame (Carrot :168), not 2 s.
And one of ours: every 0x4B9 / 0x4BA / 0x4BE sample in a frame is used, in receipt order (navi_turn's own
accepted_navigation_batch), where 12.16 read only the newest of each per 10 ms frame; frames sharing one CAN event's
time are all used, since each batch is compared with the newest time of the batch before. A school zone (0x4BE value 9) is
kept as an event; 12.16 kept it only on the GV80 frame family.
"""
import math
from dataclasses import dataclass, field
from pathlib import Path

from opendbc.can.parser import CANParser
from openpilot.common.realtime import DT_CTRL
from openpilot.common.swaglog import cloudlog
from openpilot.oniq.navi import decoders as d
from openpilot.oniq.navi.navi_turn import NaviTurn, accepted_navigation_batch
from openpilot.oniq.navi.turn_preview import TurnPreview, TurnPreviewer

DBC_PATH = str(Path(__file__).with_name("oniq_navi.dbc"))
BUS_PT, BUS_STATUS = 0, 1
PT_MESSAGES = ("HDA_INFO_4A3", "NEW_MSG_4B4", "NEW_MSG_4B9", "NEW_MSG_4BF", "NEW_MSG_4BE", "NEW_MSG_4BA",
               "CLUSTER_SPEED_LIMIT")
STATUS_MESSAGES = ("CANFD_NAVI_STATUS_380",)
# addresses navid hands to the parsers; every other frame is dropped before parsing
ADDRESSES = {BUS_PT: (0x4A3, 0x4B4, 0x4B9, 0x4BF, 0x4BE, 0x4BA, 0x1FA), BUS_STATUS: (0x380,)}
SIGN_TIMEOUT_NS = 1_000_000_000  # 0x1FA runs at 10 Hz and 0x380 at 20 Hz: ten periods or more
MAX_DT_S = 1.0  # a longer gap between carState frames is not integrated: the speed over it is unknown


@dataclass
class Spot:
  distance: float
  kph: int
  kind: int
  on_path: bool


@dataclass
class Curve:
  distance: float
  curvature: float
  ref_kph: float
  road_allowed: bool


@dataclass
class NaviOutput:
  odometer: float = 0.0
  hda_valid: bool = False
  link_class: int = 0
  frw_info: int = 0
  hda_limit_kph: int = 0
  map_source: int = 0
  tunnel: bool = False
  segment_valid: bool = False
  segment_state: int = 3
  path_index: int = 0
  turn: tuple[int, float] | None = None  # (1 left / 2 right, m), navi_turn.py's own return value
  turn_preview: TurnPreview | None = None  # display only
  cluster_kph: int | None = None
  status_kph: int | None = None
  section_kph: int = 0
  control_stamp: int = 0
  control_camera: Spot | None = None
  camera: Spot | None = None
  bump: Spot | None = None
  school_zone: Spot | None = None
  curve: Curve | None = None
  events: list = field(default_factory=list)


def _stamp(cp: CANParser, name: str) -> int:
  """12.16 :1740-1742 _vehicle_navi_message_timestamp."""
  return max(cp.ts_nanos.get(name, {}).values(), default=0)


def _fresh_stamp(cp: CANParser, name: str, size: int, timeout: int) -> int:
  """12.16 :1726-1739 _vehicle_navi_curve_timestamp: the newest receipt when its frame has the expected length and is
  recent, else 0. A stock MessageState keeps the frame bytes as `.dat` (12.16 kept them in cp.dat)."""
  state = cp.message_states[cp.dbc.name_to_msg[name].address]
  if len(state.dat) != size:
    return 0
  stamp = _stamp(cp, name)
  now = cp._last_update_nanos
  return stamp if stamp > 0 and 0 <= now - stamp <= timeout else 0


class NaviReceiver:
  def __init__(self):
    self.cp = CANParser(DBC_PATH, [(name, math.nan) for name in PT_MESSAGES], BUS_PT)
    self.cp_status = CANParser(DBC_PATH, [(name, math.nan) for name in STATUS_MESSAGES], BUS_STATUS)
    self.navi_turn = NaviTurn(False)
    self.turn_previewer = TurnPreviewer()
    self.turn_preview_failed = False
    self.total_distance = 0.0
    # 12.16 :295-304, :390, :412-415
    self.segment_timestamp = 0
    self.curve_segment_timestamp = 0
    self.curve_route_state = 3
    self.curve_path_index: int | None = None
    self.route_reset_timestamp = 0
    self.road_class = 7
    self.proshort_timestamp = 0
    self.profile_timestamp = 0
    self.curves: list[dict] = []
    self.section_kph = 0
    self.confirmed_camera = None
    self.events: list[dict] = []

  def feed(self, strings: list) -> None:
    """One carState frame's CAN: [(logMonoTime ns, [(address, dat, src), ...]), ...]. Call it every frame, even with
    an empty list: the parsers' per-frame sample lists (vl_all) must be cleared, as card did each frame."""
    self.cp.update(strings)
    self.cp_status.update(strings)

  def step(self, v_ego: float, dt: float = DT_CTRL) -> NaviOutput:
    """After feed(): the 12.16 navi update (:2814), then the odometer (:2820 update_speed_limit, :2435) over dt s."""
    out = self._update()
    if 0.0 < dt <= MAX_DT_S:
      self.total_distance += v_ego * dt
    return out

  # ---------------------------------------------------------------- 12.16 pieces

  def _hda_state(self) -> tuple[int, int, bool]:
    """12.16 :1454-1461 _vehicle_navi_hda_state."""
    if not _fresh_stamp(self.cp, "HDA_INFO_4A3", 8, d.VEHICLE_NAVI_HDA_TIMEOUT_NS):
      return 0, 0, False
    hda = self.cp.vl["HDA_INFO_4A3"]
    return int(hda["LinkClass"]), int(hda["Frwinfo"]), True

  def _is_controlled_access_road(self) -> bool:
    """12.16 :1753-1756. LinkClass is the newest 0x4A3 seen, fresh or not, as 12.16 read it."""
    link_class = int(self.cp.vl["HDA_INFO_4A3"]["LinkClass"]) if _stamp(self.cp, "HDA_INFO_4A3") else 0
    return (link_class in d.VEHICLE_NAVI_CONTROLLED_ACCESS_LINK_CLASSES or
            self.road_class in d.VEHICLE_NAVI_CONTROLLED_ACCESS_ROAD_CLASSES)

  def _clear_curves(self) -> None:
    self.curves = []

  def _apply_curve_segment(self, segment, timestamp) -> None:
    """12.16 :1336-1366 _apply_vehicle_navi_curve_segment."""
    self.curve_segment_timestamp = timestamp
    route = segment["calculated_route"]
    path_index = segment["path_index"]
    if path_index in (0, 63) and route in (0, 1):
      route = 3
    if route in (0, 1):
      if self.curve_route_state != route or self.curve_path_index != path_index:
        self._clear_curves()
      self.curve_route_state = route
      self.curve_path_index = path_index
    else:  # 2 reset, 3 invalid
      self.route_reset_timestamp = timestamp
      self.curve_route_state = route
      self.curve_path_index = None
      self._clear_curves()

  def _segments(self) -> None:
    """12.16 :2097-2125, legacy 0x4B9 only, every sample in receipt order (12.16 read the newest per frame)."""
    since = self.segment_timestamp  # frames of one CAN event share its time: compare against the previous batch
    for timestamp, values in accepted_navigation_batch(self.cp, 0x4B9, "BYTE_1"):
      if timestamp <= since or d.is_padding(values):
        continue
      self.segment_timestamp = timestamp
      segment = d.decode_segment(values)
      self._apply_curve_segment(segment, timestamp)
      if segment["functional_road_class"] != 7:
        self.road_class = segment["functional_road_class"]
      if segment["calculated_route"] == 2:
        self.route_reset_timestamp = timestamp
        self.events = []  # 12.16 :2117-2118 _clear_vehicle_navi_events
    # 12.16 :2262-2268, with Carrot's 600 s
    age = self.cp._last_update_nanos - self.curve_segment_timestamp
    if self.curve_route_state in (0, 1) and not 0 <= age <= d.VEHICLE_NAVI_CURVE_SEGMENT_TIMEOUT_NS:
      self.curve_route_state = 3
      self.curve_path_index = None
      self._clear_curves()

  def _proshort(self) -> None:
    """12.16 :1381-1393 _consume_vehicle_navi_proshort_values, profile 1 (curves) from 0x4BA."""
    since = self.proshort_timestamp
    for timestamp, values in accepted_navigation_batch(self.cp, 0x4BA, "PROSHORT_OFFSET"):
      if timestamp <= since:
        continue
      self.proshort_timestamp = timestamp
      if timestamp <= self.route_reset_timestamp:
        continue
      curve = d.decode_curve(values)
      if curve is not None and (self.curve_path_index is None or curve["path_index"] == self.curve_path_index):
        d.add_curve(self.curves, curve, self.total_distance, is_ramp=False)

  def _profiles(self) -> None:
    """12.16 :1813-1844 _handle_vehicle_navi_profile without its control gates (VehicleNaviCanControl, section and
    school latches): camera, bump and school-zone events with the controlled-access filter 12.16 applied to all."""
    on_controlled_access_road = self._is_controlled_access_road()
    since = self.profile_timestamp
    for timestamp, values in accepted_navigation_batch(self.cp, 0x4BE, "PROLONG_OFFSET"):
      if timestamp <= since:
        continue
      self.profile_timestamp = timestamp
      if timestamp <= self.route_reset_timestamp:
        continue
      profile = d.decode_profile(values)
      event = d.classify_profile(profile)
      if event is None or event[0] == "speed_limit_zone":
        continue
      if on_controlled_access_road and (event[0] in ("bump", "school_zone") or (event[0] == "camera" and event[1] == 30)):
        continue
      d.add_event(self.events, *event, profile["offset"], self.total_distance, profile["path_index"])
    # 12.16 :2315-2318
    self.events = [event for event in self.events
                   if event["target"] >= self.total_distance - d.VEHICLE_NAVI_PASSED_EVENT_DISTANCE and
                   (not on_controlled_access_road or
                    (event["type"] != "bump" and not (event["type"] == "camera" and event["speed"] == 30)))]

  # ---------------------------------------------------------------- output

  def _spot(self, event_type: str) -> Spot | None:
    """The nearest event of this type still ahead (12.16 :2357 `upcoming`; passed ones stay listed 30 m for
    de-duplication only)."""
    event = next((e for e in self.events if e["type"] == event_type and e["target"] > self.total_distance), None)
    if event is None:
      return None
    on_path = self.curve_route_state == 1 and event["path_index"] == self.curve_path_index
    return Spot(event["target"] - self.total_distance, int(event["speed"]), int(event["kind"]), on_path)

  def _sign(self, cp: CANParser, name: str, size: int, signal: str) -> int | None:
    if not _fresh_stamp(cp, name, size, SIGN_TIMEOUT_NS):
      return None
    kph = int(cp.vl[name][signal])
    return kph if 0 < kph < 255 else None

  def _turn_preview(self, hda_fresh: bool, link_class: int) -> TurnPreview | None:
    """A display must not take the camera slowdown down with it: navid starts a fresh receiver on any error."""
    try:
      return self.turn_previewer.update(self.cp, self.total_distance, hda_fresh=hda_fresh, link_class=link_class)
    except Exception:
      if not self.turn_preview_failed:
        cloudlog.exception("navid: turn preview failed")
      self.turn_preview_failed = True
      self.turn_previewer = TurnPreviewer()
      return None

  def _update(self) -> NaviOutput:
    self._segments()
    self._proshort()
    self._profiles()
    link_class, frw_info, hda_fresh = self._hda_state()
    turn = self.navi_turn.update(self.cp, self.total_distance, hda_fresh=hda_fresh, link_class=link_class,
                                 tbt_present=False)  # 0x2A3 TBT never reaches the Ioniq 9's buses

    out = NaviOutput(odometer=self.total_distance, turn=turn, turn_preview=self._turn_preview(hda_fresh, link_class))
    if hda_fresh:
      hda = self.cp.vl["HDA_INFO_4A3"]
      out.hda_valid, out.link_class, out.frw_info = True, link_class, frw_info
      limit = int(hda["SPEED_LIMIT"])
      out.hda_limit_kph = limit if limit < 255 else 0  # 12.16 :2717-2721 (metric car)
      out.map_source = int(hda["MapSource"])
      out.tunnel = int(hda["TunnelExist"]) != 0
    # Legacy Hyundai POSITION reports an average only inside a section.
    # Hold across a blank HDA limit, never across missing POSITION or its end sentinel.
    out.control_stamp = _fresh_stamp(self.cp, "NEW_MSG_4B4", 8, 1_000_000_000)
    avg = int(self.cp.vl["NEW_MSG_4B4"]["POS_RANGE_AVG_SPEED"])
    # Both 510 (seen in Dec 19 logs) and 511 are implausible as km/h.
    if not out.control_stamp or not 0 < avg <= 200 or not hda_fresh:
      self.section_kph = 0
    elif out.hda_limit_kph:
      self.section_kph = out.hda_limit_kph if 30 < out.hda_limit_kph <= 130 else 0
    out.section_kph = self.section_kph
    segment_age = self.cp._last_update_nanos - self.segment_timestamp
    out.segment_valid = self.segment_timestamp > 0 and 0 <= segment_age <= d.VEHICLE_NAVI_CURVE_SEGMENT_TIMEOUT_NS
    out.segment_state = self.curve_route_state
    out.path_index = self.curve_path_index or 0
    out.cluster_kph = self._sign(self.cp, "CLUSTER_SPEED_LIMIT", 32, "SPEED_LIMIT_1")
    out.status_kph = self._sign(self.cp_status, "CANFD_NAVI_STATUS_380", 24, "SPEED_LIMIT")
    out.camera, out.bump, out.school_zone = self._spot("camera"), self._spot("bump"), self._spot("school_zone")

    # With no destination (state 0), require the matching HDA warning.
    # It can clear just before passage. Keep only that same queued event.
    confirmed = self.confirmed_camera
    self.confirmed_camera = None
    if out.segment_valid and hda_fresh and out.control_stamp:
      for event in self.events:
        distance = event["target"] - self.total_distance
        if event["type"] != "camera" or distance <= 0:
          continue
        guided = out.segment_state == 1 and event["path_index"] == out.path_index
        warning = out.segment_state == 0 and (event["speed"] == out.hda_limit_kph or
                                             (event is confirmed and not out.hda_limit_kph and distance <= 100))
        if guided or warning:
          self.confirmed_camera = event
          out.control_camera = Spot(distance, int(event["speed"]), int(event["kind"]), guided)
          break

    self.curves = [c for c in self.curves if c["target"] >= self.total_distance]  # 12.16 :1488
    curve = next((c for c in self.curves if c["speed"] < 250.0), None)
    if curve is not None:
      out.curve = Curve(curve["target"] - self.total_distance, curve["curvature"], curve["speed"],
                        hda_fresh and link_class in d.VEHICLE_NAVI_CURVE_ALLOWED_LINK_CLASSES)
    out.events = list(self.events)
    return out
