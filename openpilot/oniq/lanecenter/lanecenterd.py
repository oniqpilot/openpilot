#!/usr/bin/env python3
"""lanecenterd: the lane-centre shadow estimator, live. Publishes laneCenterShadow, a log; nothing steers from it.

Runs only when Params LaneCenterShadow is set (process_config.lane_center_shadow, default off). Turn it on with
  Params().put_bool("LaneCenterShadow", True)
and it starts at the next onroad transition.

It must never die: stock selfdrived raises processNotRunning (a soft disable while engaged) when any managed process
that should run is not running, and the manager does not restart a process that exited (ManagerProcess.start returns
while proc is set). So every frame's work is caught: a failed frame publishes reason=error with the exception text,
the in-progress window is dropped, and the next frame starts clean. A failed setup idles instead of exiting. Only the
manager's stop signal ends it.
"""
import time
import traceback

from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.oniq.lanecenter.estimator import Gate, LaneCenterShadow, Learner, Output, Windows
from openpilot.oniq.lanecenter.messages import SERVICE, build_frame, fill
from openpilot.oniq.lanecenter.oem import OemDecoder

PARAM_ON = "LaneCenterShadow"
PARAM_STATE = "LaneCenterShadowState"
SAVE_EVERY_S = 60.0
NS = 1e-9


def load(params: Params) -> Learner:
  try:
    return Learner.from_dict(params.get(PARAM_STATE), time.time())  # noqa: TID251  wall clock: the record ages across reboots
  except Exception:
    cloudlog.exception("lanecenterd: stored state unreadable, starting from zero")
    return Learner()


def save(params: Params, core: LaneCenterShadow, block: bool = False) -> None:
  """Periodic saves do not block the 20 Hz loop; the last one, as the process stops, waits for the disk."""
  try:
    params.put(PARAM_STATE, core.learner.to_dict(time.time()), block=block)  # noqa: TID251  (see load)  # the last save runs as the process stops
    core.dirty = False
  except Exception:
    cloudlog.exception("lanecenterd: could not save state")


class Daemon:
  def __init__(self, sm, can_sock, pm, params: Params):
    self.sm, self.can_sock, self.pm, self.params = sm, can_sock, pm, params
    self.core = LaneCenterShadow(load(params))
    self.decoder = OemDecoder()
    self.last_save = time.monotonic()
    self.errors = 0

  def _step(self) -> Output:
    for ev in messaging.drain_sock(self.can_sock):
      t = ev.logMonoTime * NS
      for c in ev.can:
        if c.address == 0x1B5:
          self.decoder.feed(c.address, c.dat, c.src, t)
    sm = self.sm
    seen = sm.recv_frame

    def t_of(name):
      return sm.logMonoTime[name] * NS if seen[name] > 0 else None

    frame = build_frame(sm["modelV2"], sm.logMonoTime["modelV2"] * NS,
                        sm["carState"] if seen["carState"] else None, t_of("carState"),
                        sm["carControl"] if seen["carControl"] else None, t_of("carControl"),
                        sm["extrinsicsCalibration"] if seen["extrinsicsCalibration"] else None, t_of("extrinsicsCalibration"),
                        self.decoder.latest)
    return self.core.step(frame)

  def tick(self) -> None:
    """One model frame. Never raises an Exception."""
    error = ""
    try:
      out = self._step()
    except Exception as e:
      self.errors += 1
      if self.errors <= 10 or self.errors % 1000 == 0:
        cloudlog.exception("lanecenterd: frame failed")
      error = "".join(traceback.format_exception_only(type(e), e)).strip()[:200]
      self.core.gate, self.core.windows = Gate(), Windows()
      self.core.learner.end_run()
      L = self.core.learner
      out = Output(reason="error", estimate=L.mean, estimate_oem=L.mean_oem, estimate_se=L.se, windows=L.n, runs=L.runs,
                   valid_seconds=L.valid_seconds, proposed_trim=L.trim, resets=L.resets)
    try:
      msg = messaging.new_message(SERVICE, valid=error == "")
      fill(getattr(msg, SERVICE), out, error)
      self.pm.send(SERVICE, msg)
    except Exception:
      cloudlog.exception("lanecenterd: publish failed")
    if self.core.dirty and time.monotonic() - self.last_save > SAVE_EVERY_S:
      save(self.params, self.core)
      self.last_save = time.monotonic()

  def run(self) -> None:
    try:
      while True:
        try:
          self.sm.update()
        except Exception:
          cloudlog.exception("lanecenterd: receive failed")
          time.sleep(0.05)
          continue
        if self.sm.updated["modelV2"]:
          self.tick()
    finally:
      if self.core.dirty:
        save(self.params, self.core, block=True)


def idle() -> None:
  """Setup failed: stay alive (the manager does not restart a dead process, and a dead one soft-disables) until the
  manager stops us."""
  while True:
    time.sleep(1.0)


def main() -> None:
  try:
    sm = messaging.SubMaster(["modelV2", "carState", "carControl", "extrinsicsCalibration"], poll="modelV2")
    can_sock = messaging.sub_sock("can", timeout=0)
    pm = messaging.PubMaster([SERVICE])
    daemon = Daemon(sm, can_sock, pm, Params())
  except Exception:
    cloudlog.exception("lanecenterd: setup failed, idling")
    idle()
    return
  daemon.run()


if __name__ == "__main__":
  main()
