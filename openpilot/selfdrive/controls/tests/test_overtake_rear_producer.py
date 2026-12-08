"""The rear-zone and HDA fields reach overtake.py through the production Hyundai CarState (CarState.update)."""
import pytest

from opendbc.can import CANPacker
from opendbc.car import Bus, gen_empty_fingerprint
from opendbc.car import interfaces as interfaces_module
from opendbc.car.hyundai import carstate, hyundaicanfd, interface
from opendbc.car.hyundai.hyundaicanfd import CanBus
from opendbc.car.hyundai.values import CAR
from openpilot.selfdrive.controls.lib.overtake import OvertakeAssist
from openpilot.selfdrive.controls.tests.test_overtake_io import FakeSM, build, messages

REAR_FIELDS = ('leftRearZoneValid', 'rightRearZoneValid', 'leftRearZoneClear', 'rightRearZoneClear', 'adrvHdaMode',
               'adrvLaneChangeMsg')


@pytest.fixture
def ioniq9(monkeypatch):
  fingerprint = gen_empty_fingerprint()
  values = {"FingerPrints": repr(fingerprint), "ControlsReady": True}

  class Params:
    def get_int(self, key):
      return int(values.get(key, 0))

    def get_bool(self, key):
      return bool(values.get(key, False))

    def get(self, key):
      return values.get(key, "")

    def put_bool(self, key, value):
      pass

    def put_bool_nonblocking(self, key, value):
      pass

  for module in (interface, hyundaicanfd, carstate, interfaces_module):
    monkeypatch.setattr(module, "Params", Params)
  CP = interface.CarInterface.get_params(CAR.HYUNDAI_IONIQ_9, fingerprint, [], False, False, False)
  CS = carstate.CarState(CP)   # startup from zero: parsers record seen frames at 50, camera sources register from 122
  parsers = CS.get_can_parsers(CP)
  return CS, parsers, CANPacker("hyundai_canfd_generated"), CanBus(CP).CAM


class Car:
  """Stock ADRV 0x1EA and CCNC 0x162 frames on the camera bus every 20 ms, through CarState.update."""
  def __init__(self, ioniq9):
    self.CS, self.parsers, self.packer, self.bus = ioniq9
    self.counter, self.t = 0, 1.

  def step(self, *, adrv=None, ccnc=None, send=True):
    self.t += .02
    frames = {bus: [] for bus in self.parsers}
    if send:
      self.counter = (self.counter + 1) % 256
      for name, overrides in (("ADRV_0x1ea", adrv), ("CCNC_0x162", ccnc)):
        sig = {"COUNTER": self.counter, "LR_DETECT": 0, "LR_DETECT_DISTANCE": 0, "RR_DETECT": 0, "RR_DETECT_DISTANCE": 0,
               **({"HDA_MODE2": 2, "AUTOLANECHANGE_MSG": 1} if name == "ADRV_0x1ea" else {}), **(overrides or {})}
        frames[Bus.cam].append(self.packer.make_can_msg(name, self.bus, sig))
    for bus, parser in self.parsers.items():
      parser.update([(int(self.t * 1e9), frames[bus])])
    return self.CS.update(self.parsers)

  def start(self):
    while self.CS.controls_ready_count <= 130:
      ret = self.step()
    return ret

  def warm(self, frames=10, **kw):
    for _ in range(frames):
      ret = self.step(**kw)
    return ret


def overtake_view(ret):
  i = build(FakeSM(100., messages(**{f: getattr(ret, f) for f in REAR_FIELDS})))
  return i, OvertakeAssist().rear_reading(i)


def test_fresh_empty_zones_and_hda_ready_reach_the_overtake_as_clear(ioniq9):
  car = Car(ioniq9)
  ret = car.start()
  assert car.CS.adrv_0x1ea is not None and car.CS.ccnc_0x162 is not None   # discovered as a production run would
  assert (ret.leftRearZoneValid, ret.leftRearZoneClear, ret.rightRearZoneValid, ret.rightRearZoneClear) == (True,) * 4
  assert (ret.adrvHdaMode, ret.adrvLaneChangeMsg) == (2, 1)
  i, reading = overtake_view(ret)
  assert i.left_zone_clear and i.hda_mode == 2 and not reading


@pytest.mark.parametrize('source', ['adrv', 'ccnc'])
def test_a_left_rear_reading_from_either_source_is_not_clear(ioniq9, source):
  car = Car(ioniq9)
  car.start()
  ret = car.warm(5, **{source: {"LR_DETECT": 1, "LR_DETECT_DISTANCE": 120}})
  assert ret.leftRearZoneValid and not ret.leftRearZoneClear and ret.rightRearZoneClear
  i, reading = overtake_view(ret)
  assert not i.left_zone_clear and reading


def test_silence_is_never_clear_through_the_producer(ioniq9):
  car = Car(ioniq9)
  car.start()
  ret = car.warm(10, send=False)   # 200 ms without either frame
  assert not any((ret.leftRearZoneValid, ret.leftRearZoneClear, ret.rightRearZoneValid, ret.rightRearZoneClear))
  assert ret.adrvHdaMode == 0
  _, reading = overtake_view(ret)
  assert reading


def test_hda_not_ready_reads_as_a_rear_reading(ioniq9):
  car = Car(ioniq9)
  car.start()
  ret = car.warm(adrv={"HDA_MODE2": 1})
  assert ret.leftRearZoneClear and ret.adrvHdaMode == 1
  _, reading = overtake_view(ret)
  assert reading
