"""Synthetic stock-navi frames packed with oniq_navi.dbc, and a small clock that feeds a receiver like navid."""
from opendbc.can.packer import CANPacker
from openpilot.cereal import log, messaging
from openpilot.oniq.navi.receiver import DBC_PATH, NaviReceiver

PACKER = CANPacker(DBC_PATH)
NS = 1_000_000_000


def frame(name: str, values: dict, bus: int = 0, size: int | None = None) -> tuple[int, bytes, int]:
  address, dat, _ = PACKER.make_can_msg(name, bus, values)
  dat = bytes(dat)
  if size is not None:
    dat = (dat + b"\x00" * size)[:size]
  return address, dat, bus


def segment(route: int, path: int, road_class: int = 5) -> tuple[int, bytes, int]:
  """0x4B9: route bits 22-23, path bits 13-18, functional road class bits 24-26 (offset 0)."""
  raw = (path << 13) | (route << 22) | (road_class << 24)
  return frame("NEW_MSG_4B9", {f"BYTE_{i + 1}": (raw >> (8 * i)) & 0xff for i in range(8)})


def padding() -> tuple[int, bytes, int]:
  return frame("NEW_MSG_4B9", {f"BYTE_{i + 1}": 0xff for i in range(8)})


def position(offset: int = 100, avg: int = 0) -> tuple[int, bytes, int]:
  return frame("NEW_MSG_4B4", {"POS_OFFSET": offset, "POS_RANGE_AVG_SPEED": avg})


def hda(link_class: int = 0, limit: int = 50, map_source: int = 2) -> tuple[int, bytes, int]:
  return frame("HDA_INFO_4A3", {"LinkClass": link_class, "SPEED_LIMIT": limit, "MapSource": map_source})


def stub(path: int, offset: int, angle_deg: float, branch: int = 0xA9, attr: int = 8) -> tuple[int, bytes, int]:
  return frame("NEW_MSG_4BF", {"STUB_OFFSET": offset, "STUB_PATH_INDEX": path, "STUB_BRANCH_TYPE": branch,
                               "STUB_ROAD_ATTR": attr, "STUB_TURN_ANGLE": angle_deg, "STUB_SUB_PATH_FLAGS": 0})


def profile(value: int, offset: int, path: int, ptype: int = 16) -> tuple[int, bytes, int]:
  return frame("NEW_MSG_4BE", {"PROLONG_VALUE": value, "PROLONG_OFFSET": offset, "PROLONG_PATH_INDEX": path,
                               "PROLONG_PROFILE_TYPE": ptype})


def camera_value(kph: int, kind: int = 1) -> int:
  return ((kph // 5 + 1) << 4) | kind


def proshort_curve(offset: int, path: int, raw_curvature: int, span_code: int = 20) -> tuple[int, bytes, int]:
  return frame("NEW_MSG_4BA", {"PROSHORT_OFFSET": offset, "PROSHORT_PATH_INDEX": path, "PROSHORT_PROFILE_TYPE": 1,
                               "PROSHORT_VALUE_0": raw_curvature, "PROSHORT_DISTANCE": span_code})


def cluster_sign(kph: int) -> tuple[int, bytes, int]:
  return frame("CLUSTER_SPEED_LIMIT", {"SPEED_LIMIT_1": kph}, size=32)


def status_sign(kph: int, bus: int = 1, size: int = 24) -> tuple[int, bytes, int]:
  return frame("CANFD_NAVI_STATUS_380", {"SPEED_LIMIT": kph}, bus=bus, size=size)


def can_event(t_ns: int, frames) -> log.Event:
  ev = messaging.new_message("can", len(frames))
  ev.logMonoTime = t_ns
  for i, (address, dat, src) in enumerate(frames):
    ev.can[i].address, ev.can[i].dat, ev.can[i].src = address, dat, src
  return messaging.log_from_bytes(ev.to_bytes())


def car_state_event(t_ns: int, v_ego: float = 0.0) -> log.Event:
  ev = messaging.new_message("carState")
  ev.logMonoTime = t_ns
  ev.carState.vEgo = v_ego
  return messaging.log_from_bytes(ev.to_bytes())


class Clock:
  """Drives a receiver at 100 Hz: each frame gets its CAN stamped 5 ms before the carState frame, as card sees it."""

  def __init__(self, receiver: NaviReceiver | None = None, t: float = 100.0):
    self.rx = receiver or NaviReceiver()
    self.t = t
    self.out = None

  def tick(self, frames=(), v_ego: float = 0.0):
    t_ns = int((self.t - 0.005) * NS)
    self.rx.feed([(t_ns, list(frames))] if frames else [(t_ns, [])])
    self.out = self.rx.step(v_ego)
    self.t += 0.01
    return self.out

  def run(self, seconds: float, frames_every_s: float = 0.0, frames=(), v_ego: float = 0.0):
    """Tick for `seconds`, sending `frames` every `frames_every_s` (0: only on the first tick)."""
    n = round(seconds / 0.01)
    every = max(1, round(frames_every_s / 0.01)) if frames_every_s else n + 1
    for i in range(n):
      self.tick(frames if i % every == 0 else (), v_ego)
    return self.out
