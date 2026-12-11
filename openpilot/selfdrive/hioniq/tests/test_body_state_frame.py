"""The Ioniq 9 body state reaches the phone: recorded CAN frames -> carstate's parser and decoder -> this repo's real
cereal carState -> the vendored bridge's frame JSON."""
import json
from types import SimpleNamespace as NS

from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.hyundai.body_state import decode_body_state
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


def _wire(*frames):
  Params().put_int("HyundaiCameraSCC", 1)
  Params().put_int("CanfdHDA2", 1)
  CP = CarInterface.get_params(CAR.HYUNDAI_IONIQ_9, gen_empty_fingerprint(), [], False, False, False)
  cp = CarState.get_can_parsers_canfd(None, CP)[Bus.pt]
  cp._add_message("DOORS_SEATBELTS")  # carstate registers it once seen
  cp.update([1_000_000_000, [(addr, bytes.fromhex(payload), cp.bus) for addr, payload in frames]])
  car_state = structs.CarState()
  car_state.gearShifter = "park"
  decode_body_state(cp, car_state.bodyState)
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
