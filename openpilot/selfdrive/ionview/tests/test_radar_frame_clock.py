import json

import pytest
from opendbc.car.hyundai.values import HyundaiFlags

from openpilot.cereal import car, messaging
from openpilot.selfdrive.ionview.ionview_bridge.sources import FrameClock

START_NS = 1_000_000_000
COPY_NS = START_NS + 10_000_000
SLOT = 6
TRACK_ID = 32 + SLOT


def feed_speed(clock, at_ns, speed, *, valid=True):
  msg = messaging.new_message("carState", logMonoTime=at_ns, valid=valid)
  msg.carState.vEgo = speed
  clock.feed(msg)


def feed_slots(clock, at_ns, *counts):
  msg = messaging.new_message("can", size=len(counts), logMonoTime=at_ns, valid=True)
  # LONG_DIST=40 m, LAT_DIST=4 m, REL_SPEED=-20 m/s, encoded as on bus 0.
  word = (800 << 63) | (80 << 76) | ((-2000 & 0x3FFF) << 88)
  for frame, count in zip(msg.can, counts, strict=True):
    data = bytearray(word.to_bytes(24, "little") if count else bytes(24))
    data[5] = count
    frame.address, frame.src, frame.dat = 0x3A5 + SLOT, 0, bytes(data)
  clock.feed(msg)


def feed_track(clock, at_ns):
  msg = messaging.new_message("liveTracks", logMonoTime=at_ns, valid=True)
  point = msg.liveTracks.init("points", 1)[0]
  point.trackId, point.dRel, point.yRel, point.vRel = TRACK_ID, 40.0, 4.0, -20.0
  clock.feed(msg)


@pytest.fixture
def clock():
  clock = FrameClock(car.CarParams.new_message(brand="hyundai", flags=int(HyundaiFlags.CANFD)))
  feed_speed(clock, START_NS, 10.0)
  clock.feed(messaging.new_message("modelV2", logMonoTime=START_NS, valid=True))
  clock.start(START_NS)
  return clock


def test_fresh_radar_slot_and_live_track_share_wire_metadata(clock):
  feed_slots(clock, START_NS, 20)
  feed_track(clock, COPY_NS)

  wire = json.loads(clock.frame(COPY_NS).to_json())
  assert wire["oncoming"] == [{"id": SLOT, "dRel": 40.0, "yRel": 4.0, "vRel": -20.0,
                               "sample": 1_000_000, "life": 1_000_000}]
  copy = next(point for point in wire["cars"] if point["id"] == TRACK_ID)
  assert (copy["frontSlot"], copy["frontLife"], copy["frontSample"]) == (SLOT, 1_000_000, 1_000_000)


@pytest.mark.parametrize(("valid", "speed"), [(False, 10.0), (True, float("nan"))], ids=["invalid", "nan"])
def test_invalid_ego_speed_suppresses_oncoming(clock, valid, speed):
  feed_speed(clock, START_NS, 20.0)
  feed_slots(clock, START_NS, 20)
  assert "oncoming" not in json.loads(clock.frame(START_NS).to_json())

  feed_speed(clock, COPY_NS, speed, valid=valid)
  assert "oncoming" not in json.loads(clock.frame(COPY_NS).to_json())


@pytest.mark.parametrize("counts", [(20, 11), (20, 0, 11)], ids=["drop", "empty-then-refill"])
def test_objects_in_same_can_batch_have_distinct_lives(clock, counts):
  feed_slots(clock, START_NS, *counts)
  feed_track(clock, COPY_NS)

  first, *_, last = clock.latest.radar_history[SLOT]
  assert last.life > first.life
  wire = json.loads(clock.frame(COPY_NS).to_json())
  copy = next(point for point in wire["cars"] if point["id"] == TRACK_ID)
  assert wire["oncoming"][0]["life"] == copy["frontLife"] == last.life
  assert copy["frontSample"] == 1_000_000


@pytest.mark.parametrize(("age_ns", "fresh"), [(200_000_000, True), (200_000_001, False), (5_000_000_000, False)])
def test_matching_live_track_cannot_inherit_an_expired_radar_frame(clock, age_ns, fresh):
  feed_slots(clock, START_NS, 20)
  at_ns = START_NS + age_ns
  feed_speed(clock, at_ns, 10.0)
  feed_track(clock, at_ns)

  wire = json.loads(clock.frame(at_ns).to_json())
  assert ("oncoming" in wire) is fresh
  copy = next(point for point in wire["cars"] if point["id"] == TRACK_ID)
  assert copy["frontSlot"] == SLOT
  assert ("frontLife" in copy) is fresh
  assert ("frontSample" in copy) is fresh
  if fresh:
    assert (copy["frontLife"], copy["frontSample"]) == (1_000_000, 1_000_000)
