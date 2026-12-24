#!/usr/bin/env python3
"""lanecenterd: the lane-centre shadow estimator, live. Publishes laneCenterShadow, a log; nothing steers from it.

Runs only when Params LaneCenterShadow is set (process_config.lane_center_shadow, default off). Turn it on with
  Params().put_bool("LaneCenterShadow", True)
and it starts at the next onroad transition.

Its exit cannot disable openpilot: the manager runs it as an OptionalProcess (oniq/lanecenter/process.py), which
never reports shouldBeRunning, so selfdrived's processNotRunning never names it, and which restarts it after a death.
It still keeps itself up: every frame's work is caught (a failed frame publishes reason=error with the exception
text, the in-progress window is dropped, the next frame starts clean) and a failed setup idles instead of exiting.

It also carries the place log (oniq/place/recorder.py), which has no process of its own to save the Comma a second reader
of the same messages. That log guards itself: a fault there switches it off for the drive and is not seen here.

Inputs a producer marked invalid (Event.valid) count as absent. The learned record has one writer, Saver.
"""
import json
import threading
import time
import traceback

from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.oniq.can_table import CanTable
from openpilot.oniq.lanecenter.estimator import Gate, LaneCenterShadow, Learner, Output, Windows
from openpilot.oniq.lanecenter.messages import SERVICE, build_frame, fill
from openpilot.oniq.lanecenter.oem import ADDR, OemDecoder
from openpilot.oniq.place import recorder

PARAM_ON = "LaneCenterShadow"
PARAM_STATE = "LaneCenterShadowState"
SAVE_EVERY_S = 60.0
FLUSH_RETRY_S = 0.05    # pause between final-save attempts on a failing volume
FLUSH_TIMEOUT_S = 4.5   # the last save as the process stops; the manager's blocking stop sends SIGKILL after 5 s
NS = 1e-9
INPUTS = ("carState", "carControl", "extrinsicsCalibration")
TABLE = CanTable((ADDR, *recorder.ADDRESSES))


def load(params: Params) -> Learner:
  try:
    return Learner.from_dict(params.get(PARAM_STATE), time.time())  # noqa: TID251  wall clock: the record ages across reboots
  except Exception:
    cloudlog.exception("lanecenterd: stored state unreadable, starting from zero")
    return Learner()


def _same(a, b) -> bool:
  return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


class Saver:
  """The one writer of LaneCenterShadowState, on its own thread so the 20 Hz loop never waits for the disk.

  Writes are serialised and newest-wins: a request replaces any snapshot not yet written, so an older snapshot can
  never land after a newer one (Params' own async queue would let a periodic write overtake the final one). A write
  counts only when it is read back: Params.put drops the native write status, so a full or read-only volume would
  otherwise pass for saved. `saved` is the newest learner generation known to be on disk."""

  def __init__(self, params: Params, saved: int = 0):
    self.params = params
    self.saved = saved
    self._cv = threading.Condition()
    self._pending: tuple[int, dict] | None = None
    self._writing: int | None = None  # generation being written
    self.attempts = 0
    self.failures = 0
    self._last_failed = False
    threading.Thread(target=self._loop, name="lanecenterd-saver", daemon=True).start()

  def request(self, generation: int, record: dict) -> None:
    with self._cv:
      if generation <= self.saved or generation == self._writing:
        return  # already on disk, or being written
      if self._pending is None or generation >= self._pending[0]:
        self._pending = (generation, record)
      self._cv.notify_all()

  def idle(self) -> bool:
    with self._cv:
      return self._pending is None and self._writing is None

  def flush(self, generation: int, record: dict, timeout: float) -> bool:
    """Write only this snapshot, the newest, and keep writing it until it reads back or the deadline passes; True once
    it is on disk. An older snapshot still queued is dropped (it would spend the deadline on stale data); one already
    in flight cannot be stopped and is waited out. Whatever was in flight (this generation included) may have
    failed, so being idle without it on disk means write again, not give up."""
    deadline = time.monotonic() + timeout
    with self._cv:
      while self.saved < generation:
        left = deadline - time.monotonic()
        if left <= 0:
          break
        if self._pending is not None and self._pending[0] < generation:
          self._pending = (generation, record)
        if self._pending is None and self._writing is None:
          if self.attempts > 0 and self._last_failed:
            self._cv.wait(min(left, FLUSH_RETRY_S))  # a failing volume is retried, not spun on
            if self.saved >= generation or self._pending is not None or self._writing is not None:
              continue
          self._pending = (generation, record)
          self._cv.notify_all()
        self._cv.wait(max(min(deadline - time.monotonic(), 0.5), 0.0))
      return self.saved >= generation

  def _write(self, record: dict) -> bool:
    try:
      self.params.put(PARAM_STATE, record, block=True)
      if _same(self.params.get(PARAM_STATE), record):
        return True
      cloudlog.error("lanecenterd: state write did not persist")
    except Exception:
      cloudlog.exception("lanecenterd: could not save state")
    return False

  def _loop(self) -> None:
    while True:
      with self._cv:
        while self._pending is None:
          self._cv.wait()
        generation, record = self._pending
        self._pending = None
        self._writing = generation
        self.attempts += 1
      ok = self._write(record)
      with self._cv:
        self._writing = None
        self._last_failed = not ok
        if ok:
          self.saved = max(self.saved, generation)
        else:
          self.failures += 1
        self._cv.notify_all()


class Daemon:
  def __init__(self, sm, can_sock, pm, params: Params):
    self.sm, self.can_sock, self.pm, self.params = sm, can_sock, pm, params
    self.core = LaneCenterShadow(load(params))
    self.saver = Saver(params)
    self.decoder = OemDecoder()
    self.last_save = time.monotonic()
    self.saved_resets = self.core.learner.resets
    self.errors = 0
    self.place = recorder.Recorder(pm, params)
    self.batches: list = []   # this frame's `can` messages, for the place log

  def record(self) -> dict:
    return self.core.learner.to_dict(time.time())  # noqa: TID251  (see load)

  def _step(self) -> Output:
    self.batches = []
    self.batches = [ev for ev in [TABLE.read(raw) for raw in messaging.drain_sock_raw(self.can_sock)] if ev.valid]
    for ev in self.batches:
      t = ev.logMonoTime * NS
      for c in ev.can:
        if c.address == ADDR:
          self.decoder.feed(c.address, c.dat, c.src, t)
    sm = self.sm
    # the newest message of each input, or nothing when there is none yet or its producer marked it invalid
    usable = {k: sm.recv_frame[k] > 0 and sm.valid[k] for k in INPUTS}
    args = []
    for k in INPUTS:
      args += [sm[k], sm.logMonoTime[k] * NS] if usable[k] else [None, None]
    frame = build_frame(sm["modelV2"], sm.logMonoTime["modelV2"] * NS, *args, self.decoder.latest,
                        model_valid=sm.valid["modelV2"])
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
    # a calibration reset is saved at once: the stored estimate it wipes must not outlive it
    reset = self.core.learner.resets != self.saved_resets
    if self.core.generation > self.saver.saved and (reset or time.monotonic() - self.last_save > SAVE_EVERY_S):
      self.last_save = time.monotonic()
      self.saved_resets = self.core.learner.resets
      try:
        self.saver.request(self.core.generation, self.record())
      except Exception:
        cloudlog.exception("lanecenterd: could not snapshot state")
    self.place.tick(self.sm, self.batches)

  def stop(self) -> None:
    """The last save, after any periodic one still in flight; a failed periodic save is retried here."""
    try:
      if self.core.generation > self.saver.saved and not self.saver.flush(self.core.generation, self.record(), FLUSH_TIMEOUT_S):
        cloudlog.error("lanecenterd: final state save failed")
    except Exception:
      cloudlog.exception("lanecenterd: final state save failed")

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
      self.stop()


def idle() -> None:
  """Setup failed: stay alive until the manager stops us rather than exit into its restart loop."""
  while True:
    time.sleep(1.0)


def main() -> None:
  try:
    params = Params()
    place = params.get_bool(recorder.PARAM_ON)
    sm = messaging.SubMaster(["modelV2", *INPUTS] + ([recorder.EXTRA_INPUT] if place else []), poll="modelV2")
    can_sock = messaging.sub_sock("can", timeout=0)
    pm = messaging.PubMaster([SERVICE] + ([recorder.SERVICE] if place else []))
    daemon = Daemon(sm, can_sock, pm, params)
  except Exception:
    cloudlog.exception("lanecenterd: setup failed, idling")
    idle()
    return
  daemon.run()


if __name__ == "__main__":
  main()
