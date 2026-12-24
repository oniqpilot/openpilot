#!/usr/bin/env python3
"""blinkerd: runs the turn-lamp triggers (triggers.py) on every model frame and publishes oniqBlinker. It only asks: card's
owner (drive.py) decides the lamp. Runs only onroad in drive mode (OniqLaneChangeLamp, or OniqBlinkerPiggyback 2; process_config.oniq_blinker), as an
OptionalProcess (never required, restarted after a death). Each trigger has its own Params toggle, all off by default;
they are read again every PARAMS_PERIOD_S. A failed frame publishes the exception with no wants and valid False.
"""
import math
import time
import traceback

from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.cereal import custom
from openpilot.oniq.blinker.piggyback import PARAM_LANE_CHANGE_LAMP
from openpilot.oniq.blinker.triggers import LEFT, NONE, RIGHT, SOURCES, Frame, Reason, Triggers, avoid_offset, navi_distance, turn_probs

SERVICE = "oniqBlinker"
VERSION = 1
PARAMS_PERIOD_S = 5.0
NAVI_FRESH_NS = 500_000_000  # oniqNavi comes at 10 Hz
REASON_NAMES = {v: k for k, v in custom.OniqBlinker.Reason.schema.enumerants.items()}


def read_enabled(params) -> set[int]:
  """each source's own toggle; the laneChange source is also on with OniqLaneChangeLamp (its default)"""
  out = set()
  for s in SOURCES:
    keys = (s.param, PARAM_LANE_CHANGE_LAMP) if s.reason == Reason.laneChange else (s.param,)
    for key in keys:
      try:
        if params.get_bool(key):
          out.add(s.reason)
      except Exception:
        pass  # unreadable: off
  return out


def fill(msg, frame: Frame | None, triggers: Triggers, wants, error: str = "") -> None:
  msg.version = VERSION
  msg.ts = time.monotonic_ns()
  msg.engaged = bool(frame and frame.engaged)
  msg.enabled = [REASON_NAMES[r] for r in sorted(triggers.enabled)]
  out = msg.init("wants", len(wants))
  for w, (side, reason) in zip(out, wants, strict=True):
    w.side = side - 1  # triggers LEFT 1 / RIGHT 2 -> Side left 0 / right 1
    w.reason = reason
  left, right = turn_probs(frame.model) if frame else (math.nan, math.nan)
  msg.avoidOffset = avoid_offset(frame.model) if frame else math.nan
  msg.turnLeftProb, msg.turnRightProb = left, right
  msg.naviDistance = navi_distance(frame.navi)[1] if frame else math.nan
  msg.error = error


class Daemon:
  def __init__(self, sm, pm, params):
    self.sm, self.pm, self.params = sm, pm, params
    self.triggers = Triggers(read_enabled(params))
    self.params_t = time.monotonic()
    self.errors = 0

  def frame(self) -> Frame:
    navi = None
    if self.sm.seen["oniqNavi"] and self.sm.logMonoTime["modelV2"] - self.sm.logMonoTime["oniqNavi"] <= NAVI_FRESH_NS:
      navi = self.sm["oniqNavi"]
    known = self.sm.alive["oniqLaneGate"] and self.sm.valid["oniqLaneGate"]
    wait_side = self.sm["oniqLaneGate"].waitSide if known else None
    return Frame(self.sm["modelV2"], self.sm["carState"].vEgo, self.sm["carControl"].enabled, navi,
                 wait_side if wait_side in (None, LEFT, RIGHT) else NONE)

  def tick(self) -> None:
    if time.monotonic() - self.params_t > PARAMS_PERIOD_S:
      self.params_t = time.monotonic()
      self.triggers.enabled = read_enabled(self.params)
    frame, wants, error = None, [], ""
    try:
      frame = self.frame()
      wants = self.triggers.step(frame)
    except Exception as e:
      self.errors += 1
      if self.errors <= 10 or self.errors % 1000 == 0:
        cloudlog.exception("blinkerd: frame failed")
      error = "".join(traceback.format_exception_only(type(e), e)).strip()[:200]
      self.triggers = Triggers(self.triggers.enabled)
      frame, wants = None, []
    msg = messaging.new_message(SERVICE, valid=error == "")
    try:
      fill(getattr(msg, SERVICE), frame, self.triggers, wants, error)
    except Exception:
      cloudlog.exception("blinkerd: fill failed")
      msg = messaging.new_message(SERVICE, valid=False)
    self.pm.send(SERVICE, msg)

  def run(self) -> None:
    while True:
      self.sm.update()
      if self.sm.updated["modelV2"]:
        self.tick()


def main() -> None:
  sm = messaging.SubMaster(["modelV2", "carState", "carControl", "oniqNavi", "oniqLaneGate"], poll="modelV2", ignore_alive=["oniqNavi"],
                           ignore_valid=["oniqNavi"], ignore_avg_freq=["oniqNavi"])
  Daemon(sm, messaging.PubMaster([SERVICE]), Params()).run()


if __name__ == "__main__":
  main()
