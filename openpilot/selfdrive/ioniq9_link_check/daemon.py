"""Manager entry point and trusted Params boundary."""

import json
import os
from pathlib import Path
import selectors
import subprocess
import sys
import threading
import time

import capnp

from openpilot.selfdrive.hioniq_setup.cars import IONIQ9, IONIQ9_PLATFORM, connection_method
from openpilot.selfdrive.ioniq9_link_check.broker import Broker, serve
from openpilot.selfdrive.ioniq9_link_check.ring_paths import publisher_epoch

PLATFORM = IONIQ9_PLATFORM
SETTINGS = ("HyundaiCameraSCC", "CanfdHDA2", "SpeedFromPCM", "EnableRadarTracks",
            "EnableCornerRadar", "CcncClusterDisplay", "CcncTrafficBackground", "HDPuse")


class RuntimeContext:
  def __init__(self, params):
    self.params = params
    self.previous_generation = None
    self.vehicle = {"platform": None, "recognition": "unrecognized", "activeCameraScc": None, "safety": []}

  def __call__(self):
    from openpilot.cereal import car
    from opendbc.car.hyundai.values import HyundaiFlags

    selected = self.params.get("CarSelected3") == IONIQ9
    onroad = self.params.get_bool("IsOnroad")
    path = Path(self.params.get_param_path("CarParams"))
    try:
      info = path.stat()
      generation = (info.st_ino, info.st_mtime_ns)
    except FileNotFoundError:
      generation = None
    generation = (onroad, generation)
    settings = {key: self.params.get_int(key) for key in SETTINGS}
    if generation != self.previous_generation:
      raw = self.params.get("CarParams") if onroad else None
      self.previous_generation = generation
      self.vehicle = {"platform": None, "recognition": "unrecognized", "activeCameraScc": None, "safety": []}
      if raw:
        try:
          with car.CarParams.from_bytes(raw) as cp:
            if cp.carFingerprint == PLATFORM and cp.brand == "hyundai":
              self.vehicle = {"platform": PLATFORM, "recognition": "recognized",
                              "activeCameraScc": bool(cp.flags & HyundaiFlags.CANFD_CAMERA_SCC),
                              "hda2": bool(cp.flags & HyundaiFlags.CANFD_HDA2),
                              "openpilotLongitudinal": cp.openpilotLongitudinalControl,
                              "safety": [[str(config.safetyModel), config.safetyParam, cp.alternativeExperience]
                                         for config in cp.safetyConfigs][:4]}
            elif cp.brand == "mock":
              self.vehicle["recognition"] = "mock"
        except capnp.KjException:
          pass
    topology = None
    if (self.vehicle.get("hda2") == bool(settings["CanfdHDA2"]) and
        self.vehicle["activeCameraScc"] == bool(settings["HyundaiCameraSCC"])):
      stock_hda2 = self.vehicle["hda2"] and not self.vehicle["activeCameraScc"]
      topology = {"ecan": 1 if stock_hda2 else 0, "acan": 0 if stock_hda2 else 1, "cam": 2}
    return {**self.vehicle, "platform": PLATFORM if selected else self.vehicle["platform"],
            "selectedConnection": connection_method(self.params), "pandaOffset": 0,
            "session": (generation, publisher_epoch("pandaStates"), publisher_epoch("can")),
            "settings": settings, "cpTopology": topology}


def run_worker(stop, context, progress):
  worker_context = {k: v for k, v in context.items() if k != "session"}
  with subprocess.Popen([sys.executable, "-m", "openpilot.selfdrive.ioniq9_link_check.capture", str(os.getpid())],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as worker:
    try:
      worker.stdin.write(json.dumps(worker_context, allow_nan=False).encode() + b"\n")
      worker.stdin.close()
      with selectors.DefaultSelector() as selector:
        selector.register(worker.stdout, selectors.EVENT_READ)
        buffered = bytearray()
        deadline = time.monotonic() + 43
        while time.monotonic() < deadline and not stop.is_set():
          if not selector.select(.1):
            continue
          chunk = os.read(worker.stdout.fileno(), 4096)
          if not chunk:
            break
          buffered.extend(chunk)
          while (newline := buffered.find(b"\n")) >= 0:
            message = json.loads(buffered[:newline])
            del buffered[:newline + 1]
            if "result" in message:
              if worker.wait(timeout=1) != 0:
                raise RuntimeError("capture exited unsuccessfully")
              return message["result"]
            progress(message["progress"])
          if len(buffered) > 16384:
            break
      raise RuntimeError("capture did not produce a result")
    finally:
      if worker.poll() is None:
        worker.kill()
        worker.wait()


def main():
  from openpilot.common.params import Params

  stop = threading.Event()
  params = Params()
  broker = Broker(params, lambda snapshot, progress: run_worker(stop, snapshot, progress), RuntimeContext(params))
  try:
    serve(broker, stop)
  finally:
    stop.set()
