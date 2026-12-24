"""SmoothStop changed while driving (card.py): the next stop follows it, a stop that has started is never switched."""
import threading
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import pytest

from opendbc.car.hyundai.smooth_stop import Phase, SmoothStop
from openpilot.common.params import Params
from openpilot.oniq.settings.live import LiveSettings, parse_bool
from openpilot.selfdrive.car import card


@pytest.fixture
def car(tmp_path):
  params = Params(str(tmp_path))
  params.put_bool("SmoothStop", True, block=True)
  c = card.Car.__new__(card.Car)
  c.params = params
  c.live = LiveSettings(params, {"SmoothStop": (lambda: params.get_bool("SmoothStop"), parse_bool)})
  c.smooth_stop = SmoothStop()
  c.standstill_steer = None
  c.steady_hand = None
  c.initialized_prev = True
  c.sm = Mock(all_alive=lambda names: True)
  c.pm = Mock()
  c.blinker_piggyback = Mock(update=lambda CS, CC, now: CC)
  c.stopping = False
  c.sent = []

  def apply(CC, now):  # what the car controller does with one 50 Hz frame
    c.sent.append(c.smooth_stop.update(True, c.stopping, -0.25, -0.25, 0.3, 0.3, -0.25, False, False))
    return None, []
  c.CI = NS(apply=apply, CC=NS())
  return c


def frame(c):
  with patch.object(card, "can_list_to_can_capnp", return_value=b""):
    c.controls_update(NS(canValid=True), NS())


def write(c, value):
  c.params.put_bool("SmoothStop", value, block=True)
  c.live.poll()


def test_off_during_the_glide_waits_for_the_stop_to_end(car):
  frame(car)
  car.stopping = True
  frame(car)
  assert car.smooth_stop.phase == Phase.glide
  write(car, False)
  for _ in range(5):
    frame(car)
    assert car.smooth_stop.phase == Phase.glide and car.smooth_stop.enabled
    assert car.sent[-1][0] is False  # StopReq stays down
  car.stopping = False
  frame(car)  # the stop ends
  frame(car)
  assert not car.smooth_stop.enabled
  car.stopping = True
  frame(car)
  assert car.smooth_stop.phase == Phase.stock and car.sent[-1] == (True, -0.25)


def test_on_applies_to_the_next_stop(car):
  write(car, False)
  car.stopping = True
  frame(car)
  assert car.smooth_stop.phase == Phase.stock
  write(car, True)
  frame(car)
  assert car.smooth_stop.phase == Phase.stock and not car.smooth_stop.enabled
  car.stopping = False
  frame(car)
  frame(car)
  car.stopping = True
  frame(car)
  assert car.smooth_stop.phase == Phase.glide


def test_the_params_thread_only_reads(car):
  car.params.put_bool("SmoothStop", False, block=True)
  stop = threading.Event()
  with patch.object(card.time, "sleep", side_effect=lambda s: stop.set()):
    car.params_thread(stop)
  assert car.live.values == {"SmoothStop": False} and car.smooth_stop.enabled
  frame(car)
  assert not car.smooth_stop.enabled


def test_a_car_without_smooth_stop(car):
  car.smooth_stop, car.CI = None, NS(apply=lambda CC, now: (None, []), CC=NS())
  frame(car)
