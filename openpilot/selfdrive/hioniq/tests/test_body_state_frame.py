"""The Ioniq 9 body state reaches the phone: recorded CAN frames -> carstate's parsers and CarState.update_canfd -> this
repo's real cereal carState -> the vendored bridge's frame JSON."""
import json

import pytest
from types import SimpleNamespace as NS

from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.hyundai.carstate import CarState
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import CAR
from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.selfdrive.hioniq.hioniq_bridge.frame import LatestMessages, build_frame

# bus-0 payloads from route 0000000d--82604e0041 (2026-12-12, parked)
LOCKED_411 = "5c62100000200000"
REAR_RIGHT_DOOR_411 = "7082505000200001"  # unlocked, rear right door open
TAILGATE_OPEN_3A6 = "e50141010e500006"
LAMP_LOW_41A = "c330120050410000"
WINDOWS_CLOSED_442 = "3170000100303000"  # live frame read 2026-12-12
WINDOWS_TWO_OPEN_442 = "3170000141303000"  # synthesized: b4 0x41, the driver's and one other window open
SEAT_MID_388 = "1a01313230010020"  # b7 0x20
SEAT_REAR_388 = "1d01313230010000"  # b7 0x00


def _wire(*frames):
  Params().put_int("HyundaiCameraSCC", 1)
  Params().put_int("CanfdHDA2", 1)
  Params().put("FingerPrints", repr(gen_empty_fingerprint()))
  CP = CarInterface.get_params(CAR.HYUNDAI_IONIQ_9, gen_empty_fingerprint(), [], False, False, False)
  parsers = CarState.get_can_parsers_canfd(None, CP)
  parsers[Bus.pt]._add_message("DOORS_SEATBELTS")  # carstate registers it once seen
  for cp in parsers.values():
    cp.update([1_000_000_000, [(addr, bytes.fromhex(payload), cp.bus) for addr, payload in frames]])
  car_state = CarState(CP).update_canfd(parsers)
  car_state.gearShifter = structs.CarState.GearShifter.park
  model = messaging.new_message("modelV2").modelV2.as_reader()
  latest = LatestMessages(carState=car_state.as_reader(), modelV2=model, carParams=NS(brand="hyundai"))
  return json.loads(build_frame(0.0, latest).to_json())


def test_locked_closed_car_with_low_beams():
  wire = _wire((0x411, LOCKED_411), (0x41A, LAMP_LOW_41A))
  assert wire["car"]["locked"] is True
  assert wire["car"]["headlights"] is True and wire["car"]["highBeam"] is False
  assert wire["car"]["doorOpen"] is False
  assert wire["carDoors"] == {"frontLeft": False, "frontRight": False, "rearLeft": False, "rearRight": False}


def test_unlocked_with_a_rear_door_and_the_tailgate_open():
  wire = _wire((0x411, REAR_RIGHT_DOOR_411), (0x3A6, TAILGATE_OPEN_3A6))
  assert wire["car"]["locked"] is False
  assert wire["car"]["doorOpen"] is False  # the driver's door only (carState.doorOpen); the app's P scene swings it
  assert wire["carDoors"]["rearRight"] is True and wire["carDoors"]["tailgate"] is True
  assert "headlights" not in wire["car"]


def test_nothing_heard_sends_no_body_fields():
  wire = _wire()
  assert "carDoors" not in wire
  assert not {"locked", "headlights", "highBeam", "windowOpenFlags", "seatPosition"} & wire["car"].keys()


def test_window_flags_and_seat_reach_the_wire():
  wire = _wire((0x442, WINDOWS_TWO_OPEN_442), (0x388, SEAT_MID_388))
  assert wire["car"]["windowOpenFlags"] == 0x41
  assert wire["car"]["seatPosition"] == round(0x20 / 127, 3)
  closed = _wire((0x442, WINDOWS_CLOSED_442), (0x388, SEAT_REAR_388))
  assert closed["car"]["windowOpenFlags"] == 0 and closed["car"]["seatPosition"] == 0.0


def _wire_of(body_fields):
  """A carState whose bodyState is set field by field (states the one 0x41A byte never splits), through build_frame."""
  car_state = structs.CarState()
  car_state.gearShifter = structs.CarState.GearShifter.park
  for name, value in body_fields.items():
    setattr(car_state.bodyState, name, value)
  model = messaging.new_message("modelV2").modelV2.as_reader()
  latest = LatestMessages(carState=car_state.as_reader(), modelV2=model, carParams=NS(brand="hyundai"))
  return json.loads(build_frame(0.0, latest).to_json())["car"]


@pytest.mark.parametrize(("low", "high", "headlights"), [
  ("no", "unknown", None), ("unknown", "no", None), ("no", "no", False), ("yes", "unknown", True), ("unknown", "yes", True),
])
def test_headlights_are_off_only_when_both_beams_are_known_off(low, high, headlights):
  car = _wire_of({"lowBeam": low, "highBeam": high})
  assert car.get("headlights") is headlights
  if headlights is None:
    assert "headlights" not in car
