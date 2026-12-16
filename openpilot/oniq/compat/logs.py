"""Read a log in the schema it was written with: old fork logs with the vendored fork schema, new ones with stock.

The fork (release b5f3039c and everything before it) and stock v1.0 disagree on 170 ordinals
(schema/clash_fork_vs_stock.tsv). Read with the wrong schema, a fork carState says `blockPcmEnable` where the car wrote
`softHoldActive`, and a stock chestnutState reads as a fork youtube encode. Nothing raises. So the dialect is decided
per file, before any event is decoded, and an undecidable file is refused:

  1. The file's initData.version (initData has the same layout in both schemas). Fork builds say 0.x ("0.11.1" at the
     release), stock and our stock-based builds say 1.x or later.
  2. No initData among the first events, or a version that does not parse: UnknownDialect. Pass dialect= to read
     such a file, and say why at the call site (an explicit dialect is then taken as given).
  3. A caller's dialect that contradicts initData: DialectMismatch.
  4. Read as stock, an event whose union member stock does not have (the fork's Event @154): DialectMismatch.

Every segment's rlog / qlog starts with initData (loggerd writes it at each rotation), so detection is per file.
Upstream comma logs from before 1.0 also read as "fork" (the bridge's DEMO_ROUTE is one). The fork schema is upstream's
of its time plus our fields, so such a log reads right except where a later upstream field took an ordinal the fork
had used: best effort, never an acceptance input.
"""
from __future__ import annotations

import bz2
import functools
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

FORK = "fork"
STOCK = "stock"
DIALECTS = (FORK, STOCK)
INIT_SCAN = 64  # initData is the first event loggerd writes; allow a few before it
_VERSION = re.compile(r"(\d+)\.(\d+)")


class DialectError(ValueError):
  pass


class UnknownDialect(DialectError):
  pass


class DialectMismatch(DialectError):
  pass


@functools.cache
def fork_schema() -> Any:
  """The fork's log.capnp module (its Event, CarState, ...), parsed apart from stock's so both coexist."""
  from openpilot.oniq.schema.table import FORK_DIRS, load_modules
  return load_modules(*FORK_DIRS)["log.capnp"]


def stock_schema() -> Any:
  from openpilot.cereal import log
  return log


def schema(dialect: str) -> Any:
  if dialect == FORK:
    return fork_schema()
  if dialect == STOCK:
    return stock_schema()
  raise ValueError(f"dialect must be one of {DIALECTS}, not {dialect!r}")


ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


def is_zstd(data: bytes) -> bool:
  """A Zstandard frame, or a skippable frame (magic 0x184D2A50-5F, little endian) that may precede one."""
  return data.startswith(ZSTD_MAGIC) or (len(data) >= 4 and data[0] & 0xF0 == 0x50 and data[1:4] == b"\x2a\x4d\x18")


def decompress(data: bytes) -> bytes:
  if data.startswith(b"BZh"):
    return bz2.decompress(data)
  if is_zstd(data):
    import zstandard
    with zstandard.ZstdDecompressor().stream_reader(data, read_across_frames=True) as reader:
      return reader.read()
  return data


def dialect_of_version(version: str) -> str:
  match = _VERSION.match(version.strip())
  if match is None:
    raise UnknownDialect(f"initData.version {version!r} does not parse")
  return STOCK if int(match[1]) >= 1 else FORK


def init_version(data: bytes) -> str | None:
  """initData.version of the first initData event, read with the stock schema (same layout in both); None if absent."""
  import capnp
  for i, event in enumerate(stock_schema().Event.read_multiple_bytes(data)):
    if i >= INIT_SCAN:
      break
    try:
      which = event.which()
    except capnp.KjException:
      continue  # a fork-only union member: skip it, initData decides
    if which == "initData":
      return str(event.initData.version)
  return None


def detect(data: bytes) -> str:
  version = init_version(data)
  if version is None:
    raise UnknownDialect(f"no initData in the first {INIT_SCAN} events: pass dialect= explicitly")
  return dialect_of_version(version)


@dataclass(frozen=True)
class Log:
  dialect: str
  version: str | None  # initData.version, when the file has one
  events: list[Any]  # capnp readers of schema(dialect).Event

  def __iter__(self) -> Iterator[Any]:
    return iter(self.events)


def read_log(source: str | Path | bytes, dialect: str = "auto") -> Log:
  """All events of one rlog / qlog (raw, .bz2 or .zst), decoded with the schema that wrote them."""
  import capnp
  raw = source if isinstance(source, bytes) else Path(source).read_bytes()
  data = decompress(raw)
  version = init_version(data)
  if dialect == "auto":
    if version is None:
      raise UnknownDialect(f"no initData in the first {INIT_SCAN} events: pass dialect= explicitly")
    dialect = dialect_of_version(version)
  else:
    schema(dialect)  # validates the name
    try:
      written = None if version is None else dialect_of_version(version)
    except UnknownDialect:
      written = None  # an empty or unparseable version: the caller's dialect decides, as with no initData
    if written is not None and written != dialect:
      raise DialectMismatch(f"initData.version {version!r} is a {written} log, not {dialect}")
  events = list(schema(dialect).Event.read_multiple_bytes(data))
  if dialect == STOCK:
    for i, event in enumerate(events):
      try:
        event.which()
      except capnp.KjException as e:
        raise DialectMismatch(f"event {i} has a union member stock v1.0 does not have (a fork log?)") from e
  return Log(dialect, version, events)
