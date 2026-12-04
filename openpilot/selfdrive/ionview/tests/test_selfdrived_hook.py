"""A dead bridge must never disengage openpilot.

selfdrived adds processNotRunning (NO_ENTRY + SOFT_DISABLE) for every managed process that managerState reports as
running=False, shouldBeRunning=True, except self.ignored_processes. A hard crash of the display-only bridge (a
segfault, an OOM kill) reads exactly like that until the manager reaps it, so selfdrived always ignores it.
"""
import pytest

from openpilot.cereal import car, log, messaging
from openpilot.selfdrive.selfdrived import selfdrived as sd

EventName = log.OnroadEvent.EventName


def make_selfdrive(mocker):
  real_params = sd.Params
  # ImpactDashcam and its /dev/shm/params are device-only; everything else is the real SelfdriveD.
  mocker.patch.object(sd, "ImpactDashcam")
  mocker.patch.object(sd, "Params", lambda path="": real_params() if path == "/dev/shm/params" else real_params(path))
  return sd.SelfdriveD(car.CarParams.new_message(brand="hyundai"))


@pytest.fixture
def selfdrive(mocker):
  s = make_selfdrive(mocker)
  s.initialized = True
  return s


def not_running_event(s, name: str) -> bool:
  msg = messaging.new_message("managerState", valid=True)
  msg.managerState.processes = [{"name": name, "running": False, "shouldBeRunning": True}]
  s.sm.data["managerState"] = msg.managerState
  s.sm.recv_frame["managerState"] += 1
  s.update_events(car.CarState.new_message())
  return EventName.processNotRunning in s.events.names


def test_a_dead_bridge_does_not_raise_process_not_running(selfdrive):
  assert not not_running_event(selfdrive, "ionview_bridged")


def test_any_other_dead_process_still_does(selfdrive):
  assert not_running_event(selfdrive, "card")


# ids without "tici": the root conftest skips any test whose id says tici on a PC.
@pytest.mark.parametrize("device", ["tici", "tizi", "mici", "pc"], ids=["comma3-nvme", "comma3x", "comma4", "pc"])
def test_the_bridge_is_ignored_on_every_device_type(mocker, device):
  real_exists = sd.os.path.exists
  mocker.patch.object(sd.os.path, "exists", lambda p: p == "/dev/nvme0" or real_exists(p))
  mocker.patch.object(sd.HARDWARE, "get_device_type", return_value=device)
  s = make_selfdrive(mocker)
  assert "ionview_bridged" in s.ignored_processes
  assert ("loggerd" in s.ignored_processes) == (device == "tici"), "the NVMe rule is untouched"
