#!/usr/bin/env python3
"""navid: the stock-navi receiver, live. Publishes oniqNavi (10 Hz) for display; nothing drives control from it.

Runs only when Params OniqNavi is set (process_config.oniq_navi, default off):
  Params().put_bool("OniqNavi", True)
and starts at the next onroad transition. It reads `can` and carState and sends nothing on CAN.

Like lanecenterd it is an OptionalProcess (oniq/lanecenter/process.py): never required, so its exit cannot raise
processNotRunning, and restarted after a death. A failed frame publishes the exception with valid = False and starts
a fresh receiver; a failed setup idles instead of exiting.
"""
import time
import traceback

from openpilot.cereal import messaging
from openpilot.common.swaglog import cloudlog
from openpilot.oniq.navi.messages import SERVICE, fill
from openpilot.oniq.navi.receiver import ADDRESSES, NaviOutput, NaviReceiver

PUBLISH_EVERY = 10  # carState frames (100 Hz) per message
WANTED = {(address, bus) for bus, addresses in ADDRESSES.items() for address in addresses}


def can_strings(events) -> list:
  """`can` events -> the parsers' [(t, [(address, dat, src), ...])], keeping only the frames navid decodes."""
  out = []
  for ev in events:
    frames = [(c.address, c.dat, c.src) for c in ev.can if (c.address, c.src) in WANTED]
    out.append((ev.logMonoTime, frames))
  return out


class Daemon:
  def __init__(self, sm, can_sock, pm):
    self.sm, self.can_sock, self.pm = sm, can_sock, pm
    self.receiver = NaviReceiver()
    self.frames = 0
    self.errors = 0

  def tick(self) -> None:
    """One carState frame. Never raises an Exception."""
    error = ""
    try:
      self.receiver.feed(can_strings(messaging.drain_sock(self.can_sock)))
      out = self.receiver.step(self.sm["carState"].vEgo)
    except Exception as e:
      self.errors += 1
      if self.errors <= 10 or self.errors % 1000 == 0:
        cloudlog.exception("navid: frame failed")
      error = "".join(traceback.format_exception_only(type(e), e)).strip()[:200]
      self.receiver = NaviReceiver()
      out = NaviOutput()
    self.frames += 1
    if error or self.frames % PUBLISH_EVERY == 0:
      try:
        msg = messaging.new_message(SERVICE, valid=error == "")
        fill(getattr(msg, SERVICE), out, time.monotonic_ns(), error)
        self.pm.send(SERVICE, msg)
      except Exception:
        cloudlog.exception("navid: publish failed")

  def run(self) -> None:
    while True:
      try:
        self.sm.update()
      except Exception:
        cloudlog.exception("navid: receive failed")
        time.sleep(0.05)
        continue
      if self.sm.updated["carState"]:
        self.tick()


def idle() -> None:
  """Setup failed: stay alive until the manager stops us rather than exit into its restart loop."""
  while True:
    time.sleep(1.0)


def main() -> None:
  try:
    sm = messaging.SubMaster(["carState"], poll="carState")
    can_sock = messaging.sub_sock("can", timeout=0)
    pm = messaging.PubMaster([SERVICE])
    daemon = Daemon(sm, can_sock, pm)
  except Exception:
    cloudlog.exception("navid: setup failed, idling")
    idle()
    return
  daemon.run()


if __name__ == "__main__":
  main()
