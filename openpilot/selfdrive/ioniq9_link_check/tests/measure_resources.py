"""Mac/Linux synthetic feed benchmark. Build link_check_ring.so before running."""

import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import tempfile
import time

from openpilot.cereal import log
from openpilot.cereal.services import SERVICE_LIST
from openpilot.selfdrive.ioniq9_link_check import capture
from openpilot.selfdrive.ioniq9_link_check.tests.test_capture import Publisher, sample_context

MODULE = "openpilot.selfdrive.ioniq9_link_check.capture"


def templates(moving):
  events = {name: log.Event.new_message(valid=True) for name in capture.SERVICES}
  can = events["can"].init("can", 32)
  for idx, frame in enumerate(can):
    frame.address, frame.src, frame.dat = (0x1A0 if idx == 0 else 0x600 + idx), idx % 3, b"\x00" * 32
  car = events["carState"].init("carState")
  car.canValid = True
  car.gearShifter = "drive" if moving else "park"
  car.vEgo = 10 if moving else 0
  device = events["deviceState"].init("deviceState")
  device.started = True
  device.startedMonoTime = time.monotonic_ns() - 11_000_000_000
  events["selfdriveState"].init("selfdriveState")
  panda = events["pandaStates"].init("pandaStates", 1)[0]
  panda.ignitionLine = True
  return events


def trial(mode):
  moving = mode == "moving"
  usage_before = resource.getrusage(resource.RUSAGE_CHILDREN)
  directory = "/tmp" if sys.platform == "darwin" else "/dev/shm"
  with tempfile.TemporaryDirectory(prefix="msgq_link-check-", dir=directory) as tmp:
    folder = Path(tmp)
    publishers = {name: Publisher(folder / name, SERVICE_LIST[name].queue_size) for name in capture.SERVICES}
    events = templates(moving)
    worker = None
    if mode != "baseline":
      worker = subprocess.Popen([sys.executable, "-m", MODULE, str(os.getpid())],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                env={**os.environ, "OPENPILOT_PREFIX": folder.name.removeprefix("msgq_")})
      worker.stdin.write(json.dumps(sample_context()) + "\n")
      worker.stdin.close()
    producer_cpu = time.process_time()
    start = time.monotonic()
    for tick in range(1050):
      wait = start + tick / 100 - time.monotonic()
      if wait > 0:
        time.sleep(wait)
      stamp = time.monotonic_ns()
      for name, event in events.items():
        if tick % (50 if name == "deviceState" else 10 if name == "pandaStates" else 1):
          continue
        event.logMonoTime = stamp
        event.clear_write_flag()
        publishers[name].send(event.to_bytes())
    print(json.dumps({"mode": mode, "producerCpuMs": round((time.process_time() - producer_cpu) * 1000, 2),
                      "producerPeakRssBytes": capture.peak_rss()}))
    for publisher in publishers.values():
      publisher.map.close()
    if worker is not None:
      if worker.wait(timeout=4):
        raise RuntimeError(f"capture benchmark exited {worker.returncode}")
      frames = [json.loads(line) for line in worker.stdout]
      result = frames[-1]["result"]
      usage = resource.getrusage(resource.RUSAGE_CHILDREN)
      print(json.dumps({"capture": result["capture"], "status": result["status"],
                        "codes": [f["code"] for f in result["findings"]],
                        "childCpuMsIncludingStartup": round((usage.ru_utime + usage.ru_stime -
                                                              usage_before.ru_utime - usage_before.ru_stime) * 1000, 2),
                        "childPeakRssMaxSoFarBytes": usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024)}))


if __name__ == "__main__":
  for scenario in ("baseline", "parked", "moving"):
    trial(scenario)
