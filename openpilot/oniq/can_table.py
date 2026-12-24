"""The few frames a daemon wants from a raw `can` message, without touching the other ~90 in Python.

A `can` message is a table: every CanData is one word of numbers (address, busTime, src) and one pointer to its bytes.
numpy compares the whole address column at once and only the wanted rows are read. The layout below is the one pandad
writes; a message that differs from it in any way is read by capnp instead, with the same result or the same error.
"""
from collections.abc import Iterable
from typing import NamedTuple

import numpy as np

from openpilot.cereal import messaging

# capnp's encoding, https://capnproto.org/encoding.html, of log.capnp's Event and CanData (checked in tests/test_can_table.py)
EVENT_POINTER = 0 | 2 << 32 | 1 << 48  # struct right behind the pointer: 2 data words, 1 pointer
CAN_WHICH = 4            # Event's union member `can`: the low 16 bits of its second word
INVALID_BIT = 1 << 16    # Event.valid defaults to true, and capnp stores a value xor its default
ROW = 1 << 32 | 1 << 48  # CanData: 1 data word, 1 pointer
LIST_AT = 5              # word of the list's tag: segment table 0, root pointer 1, Event 2-3, its pointer 4
OTHER = 0xffff           # stands for every address from here up: none of them can be wanted


class Frame(NamedTuple):
  """Reads like a CanData."""
  address: int
  dat: bytes
  src: int


class CanBatch(NamedTuple):
  """Reads like a `can` Event, holding only the wanted frames, in the message's order."""
  logMonoTime: int
  valid: bool
  can: list[Frame]


class CanTable:
  def __init__(self, addresses: Iterable[int]):
    self.wanted = np.zeros(OTHER + 1, bool)
    for address in addresses:
      if not 0 <= address < OTHER:
        raise ValueError(f"address {address:#x} is out of the table's range")
      self.wanted[address] = True

  def read(self, raw: bytes) -> CanBatch:
    batch = self._read_table(raw)
    return batch if batch is not None else self._read_capnp(raw)

  def _read_capnp(self, raw: bytes) -> CanBatch:
    event = messaging.log_from_bytes(raw)
    frames = [Frame(c.address, c.dat, c.src) for c in event.can if c.address < OTHER and self.wanted[c.address]]
    return CanBatch(event.logMonoTime, event.valid, frames)

  def _read_table(self, raw: bytes) -> CanBatch | None:
    """None when the message is not laid out exactly as expected."""
    if len(raw) % 8 or len(raw) < 8 * (LIST_AT + 1):
      return None
    words = np.frombuffer(raw, "<u8")
    head, root, t, state, pointer, tag = words[:LIST_AT + 1].tolist()
    # one segment, as long as the message; low half of the first word is the segment count minus one
    if head != (len(words) - 1) << 32 or root != EVENT_POINTER or state & 0xffff != CAN_WHICH:
      return None
    count = (tag & 0xffffffff) >> 2
    # list pointer: kind 1, offset 0, element size 7 (structs behind a tag), then the length in words without the tag
    if pointer != 1 | 7 << 32 | (2 * count) << 35 or tag != count << 2 | ROW or LIST_AT + 1 + 2 * count > len(words):
      return None

    first = LIST_AT + 1
    numbers = words[first:first + 2 * count:2]
    hits = np.flatnonzero(self.wanted[np.minimum(numbers & 0xffffffff, OTHER)])
    frames = []
    for i in hits.tolist():
      at = first + 2 * i + 1
      data = int(words[at])
      # bytes pointer: kind 1, 30-bit offset forward from the word behind it, element size 2 (bytes), length
      low, length = data & 0xffffffff, data >> 35
      start = 8 * (at + 1 + (low >> 2))
      if low & 3 != 1 or low >> 31 or data >> 32 & 7 != 2 or start + length > len(raw):
        return None
      number = int(numbers[i])
      frames.append(Frame(number & 0xffffffff, raw[start:start + length], number >> 48 & 0xff))
    return CanBatch(t, not state & INVALID_BIT, frames)
