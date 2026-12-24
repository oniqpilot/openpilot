#!/usr/bin/env python3
"""bodyd: the Ioniq 9 body state for the hioniq app. Publishes hioniqBody (10 Hz, logged); nothing in control reads it.

Runs onroad on the Ioniq 9 unless Params HioniqBodyOff is set, and on any other car only with Params HioniqBody
(process_config.hioniq_body). It reads the raw
`can` stream and never sends anything on the bus. Its exit cannot disable openpilot: the manager runs it as an
OptionalProcess (oniq/lanecenter/process.py). It still keeps itself up: a failed tick publishes nothing for that tick,
and a failed setup idles instead of exiting, so the manager never restarts it into new msgq reader slots.
"""
import math
import time

from openpilot.cereal import messaging
from openpilot.common.swaglog import cloudlog
from openpilot.oniq.body.decode import WATCHED, BodyDecoder, BodyReading
from openpilot.oniq.can_table import CanTable

SERVICE = "hioniqBody"
VERSION = 1
PUBLISH_HZ = 10
_FLAGS = ("locked", "doorFrontLeft", "doorFrontRight", "doorRearLeft", "doorRearRight", "tailgate",
          "headlampLow", "headlampHigh", "headlampAuto", "brakeLamp")
_RAW = ("driverSeatHeatRaw", "driverSeatVentRaw", "passengerSeatHeatRaw", "steeringWheelHeatRaw")


def _flag(value: bool | None) -> str:
  return "unknown" if value is None else ("yes" if value else "no")


def fill(msg, state: BodyReading, now_ns: int) -> None:
  """hioniqBody from a decoded state. Unknown stays the schema default (Tri unknown, -1, windowFlagsKnown False)."""
  msg.version = VERSION
  msg.enabled = True
  msg.ts = now_ns
  for name in _FLAGS:
    setattr(msg, name, _flag(getattr(state, name)))
  if state.windowFlags is not None:
    msg.windowFlagsKnown = True
    msg.windowFlags = state.windowFlags
  if state.driverSeatSlide is not None and math.isfinite(state.driverSeatSlide):
    msg.driverSeatSlide = state.driverSeatSlide
  for name in _RAW:
    value = getattr(state, name)
    if value is not None:
      setattr(msg, name, value)


def build(state: BodyReading, now_ns: int, valid: bool = True):
  event = messaging.new_message(SERVICE, valid=valid)
  fill(event.hioniqBody, state, now_ns)
  return event


def main() -> None:
  try:
    can = messaging.sub_sock("can")
    pm = messaging.PubMaster([SERVICE])
  except Exception:
    cloudlog.exception("bodyd: setup failed; idling")
    while True:
      time.sleep(60)

  decoder = BodyDecoder()
  table = CanTable(WATCHED)
  period_ns = 1_000_000_000 // PUBLISH_HZ
  next_ns = time.monotonic_ns()
  while True:
    try:
      for raw in messaging.drain_sock_raw(can):
        event = table.read(raw)
        decoder.feed(event.can, event.logMonoTime)
      now_ns = time.monotonic_ns()
      if now_ns >= next_ns:
        next_ns = now_ns + period_ns
        pm.send(SERVICE, build(decoder.state(now_ns), now_ns))
    except Exception:
      cloudlog.exception("bodyd: tick failed")
    time.sleep(0.01)


if __name__ == "__main__":
  main()
