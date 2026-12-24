"""CanTable gives what capnp gives: from the table when the layout is pandad's, through capnp for everything else."""
import struct
from unittest import mock

import capnp
import pytest

from openpilot.cereal import log, messaging
from openpilot.oniq import can_table
from openpilot.oniq.can_table import CanTable
from openpilot.selfdrive.pandad import can_list_to_can_capnp

WANTED = (0x162, 0x1B5, 0x4B9)
FRAMES = [(0x10, b"\x01" * 8, 0), (0x1B5, bytes(range(32)), 0), (0x162, bytes(range(32, 64)), 2), (0x1B5, bytes(range(64)), 130),
          (0x4B9, b"\x07" * 5, 1), (0x162, b"", 0), (0x18DA0162, b"\x02" * 8, 0), (0xFFFF, b"\x03" * 8, 0), (0x1EA, b"\x04" * 24, 255)]


def by_capnp(raw):
  event = messaging.log_from_bytes(raw)
  return event.logMonoTime, event.valid, [(c.address, c.dat, c.src) for c in event.can if c.address in WANTED]


def read(raw, table):
  """What read() gives, and that it came by the expected way."""
  t = CanTable(WANTED)
  with mock.patch.object(t, "_read_capnp", wraps=t._read_capnp) as fallback:
    try:
      return tuple(t.read(raw))
    finally:
      assert fallback.called != table


def words(raw):
  return list(struct.unpack(f"<{len(raw) // 8}Q", raw))


def pack(values):
  return struct.pack(f"<{len(values)}Q", *values)


@pytest.mark.parametrize("valid", [True, False])
@pytest.mark.parametrize("frames", [FRAMES, FRAMES[:1], FRAMES[1:2] * 3, []])
def test_same_as_capnp(frames, valid):
  raw = can_list_to_can_capnp(frames, valid=valid)
  got = read(raw, table=True)
  assert got == by_capnp(raw)
  assert got[1:] == (valid, [f for f in frames if f[0] in WANTED])


@pytest.mark.parametrize("size", [0, 1, 7, 8, 9, 12, 16, 20, 24, 32, 48, 64])
def test_data_lengths(size):
  raw = can_list_to_can_capnp([(0x1B5, bytes(range(size)), 0), (0x162, b"\xff" * 64, 1)])
  assert read(raw, table=True)[2] == [(0x1B5, bytes(range(size)), 0), (0x162, b"\xff" * 64, 1)]


def test_multi_segment_goes_to_capnp():
  event = log.Event.new_message(logMonoTime=5)
  can = event.init("can", 200)
  for i in range(200):
    can[i].address, can[i].dat, can[i].src = 0x1B5, bytes([i]) * 64, 0
  raw = event.to_bytes()
  assert raw[:4] != bytes(4), "capnp no longer splits this message: make it larger"
  got = read(raw, table=False)
  assert got == by_capnp(raw) and len(got[2]) == 200


def outcome(f, raw):
  try:
    return f(raw)
  except (capnp.KjException, ValueError) as e:
    return type(e)


def test_truncated_anywhere_ends_as_capnp_ends():
  raw = can_list_to_can_capnp(FRAMES)
  for n in range(len(raw)):
    assert outcome(lambda r: read(r, table=False), raw[:n]) == outcome(by_capnp, raw[:n]), n
  assert outcome(by_capnp, raw[:-8]) is capnp.KjException


def test_another_message_type_ends_as_capnp_ends():
  raw = can_list_to_can_capnp(FRAMES, msgtype="sendcan")
  assert outcome(lambda r: read(r, table=False), raw) is outcome(by_capnp, raw) is capnp.KjException


@pytest.mark.parametrize(("word", "change"), [
  (1, lambda w: w + (1 << 32)),                       # Event with another data word
  (4, 0),                                             # no list at all
  (4, lambda w: w ^ (1 << 32)),                       # another element size
  (4, lambda w: w + (2 << 35)),                       # longer than its tag says
  (5, lambda w: w + (1 << 32)),                       # CanData with another data word
  (5, lambda w: w + (1 << 2)),                        # one frame more than the list has room for
  (9, 0),                                             # a wanted frame without data
  (9, lambda w: w | 1 << 31),                         # its data behind it
  (9, lambda w: w + (1 << 20)),                       # its data past the end
  (9, lambda w: w | 7 << 32),                         # its data as structs
  (9, lambda w: (w & ~3) | 2),                        # its data in another segment
])
def test_unknown_layout_ends_as_capnp_ends(word, change):
  values = words(can_list_to_can_capnp(FRAMES))
  values[word] = change(values[word]) & (1 << 64) - 1 if callable(change) else change
  raw = pack(values)
  assert outcome(lambda r: read(r, table=False), raw) == outcome(by_capnp, raw)


def test_layout_is_the_schemas():
  event, row = log.Event.schema.node.struct, log.CanData.schema.node.struct
  assert can_table.EVENT_POINTER == event.dataWordCount << 32 | event.pointerCount << 48
  assert can_table.ROW == row.dataWordCount << 32 | row.pointerCount << 48
  assert event.discriminantOffset == 4  # in 16-bit units: the second word
  fields = {f.name: f for f in event.fields}
  assert fields["can"].discriminantValue == can_table.CAN_WHICH and fields["can"].slot.offset == 0
  assert fields["logMonoTime"].slot.offset == 0
  assert fields["valid"].slot.defaultValue.bool and can_table.INVALID_BIT == 1 << fields["valid"].slot.offset - 64
  fields = {f.name: f.slot.offset for f in row.fields if f.which() == "slot"}
  assert (fields["address"], fields["dat"], fields["src"]) == (0, 0, 6)


def test_a_wrong_table_entry_is_caught():
  """The equality above really depends on each constant."""
  raw = can_list_to_can_capnp(FRAMES)
  for name, value in (("EVENT_POINTER", 3 << 32 | 1 << 48), ("CAN_WHICH", 17), ("ROW", 2 << 32 | 1 << 48)):
    with mock.patch.object(can_table, name, value), pytest.raises(AssertionError):
      read(raw, table=True)
  with mock.patch.object(can_table, "INVALID_BIT", 1 << 17):
    invalid = can_list_to_can_capnp(FRAMES, valid=False)
    assert read(invalid, table=True) != by_capnp(invalid)


@pytest.mark.parametrize("address", [-1, 0xFFFF, 0x18DA0162])
def test_an_address_the_table_cannot_hold_is_refused(address):
  with pytest.raises(ValueError):
    CanTable([address])


def test_call_sites_ask_for_every_address_they_use():
  from openpilot.oniq.lanecenter import lanecenterd, oem
  from openpilot.oniq.navi import navid
  from openpilot.oniq.place import lane, position
  assert {(a, b) for b, addresses in navid.ADDRESSES.items() for a in addresses if navid.TABLE.wanted[a]} == navid.WANTED
  assert lanecenterd.TABLE.wanted.nonzero()[0].tolist() == sorted((oem.ADDR, position.ADDRESS, lane.PAINT_ADDRESS))
