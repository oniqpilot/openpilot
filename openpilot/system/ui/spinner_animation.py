"""Clock-driven welcome light, independent of work progress and raylib."""
import math
from enum import Enum, auto

from openpilot.system.ui.lib.ionpilot_brand import PIXEL_ROWS

WIDTH, HEIGHT = 536, 240
BACKGROUND = (5, 7, 11)
BODY_COLOR = (174, 189, 211)
SCAN_COLOR = (153, 190, 250)
FADE_COLORS = (
  (15, 34, 64), (24, 49, 90), (35, 66, 116), (48, 84, 143),
  (62, 102, 169), (77, 122, 195), (95, 143, 222), (114, 165, 249),
)
SCAN_PAIRS = ((0, 5), (1, 4), (2, 3), (1, 4), (0, 5))
INTRO_MS, SCAN_STEP_MS, SOLID_MS = 2000, 175, 1050
INTRO_TICK_MS, TICK_MS = 40, 80
FINALE_MS = 780
BOOT_LIT_MS = 640
BOOT_FADE_MS = 240
# Timestamp, scale, background, body, eyes, rim.
ZOOM_FRAMES = (
  (0, 1, BACKGROUND, BODY_COLOR, FADE_COLORS[-1], None),
  (115, 1.5, BACKGROUND, (186, 203, 227), (133, 178, 249), (57, 110, 197)),
  (225, 2.5, BACKGROUND, (209, 220, 242), (157, 193, 251), (84, 146, 247)),
  (350, 4, BACKGROUND, (158, 175, 202), (177, 205, 251), (110, 163, 248)),
  (485, 7, (3, 5, 9), (69, 81, 100), (64, 92, 139), (35, 69, 123)),
  (635, 7, (1, 2, 4), (25, 33, 49), (30, 43, 65), None),
)


def _body_rank(cell: tuple[int, int]) -> float:
  row, col = cell
  mask = 0xffffffff
  n = ((row * 13 + col + 19) * 0x45d9f3b) & mask
  m = ((n ^ (n >> 16)) * 0x45d9f3b) & mask
  return math.hypot((col - 6) / 6, (row - 4) / 4) + 0.62 * (m ^ (m >> 16)) / 2**32


def _tiles(marker: str) -> list[tuple[int, int]]:
  cells = [(r, c) for r, row in enumerate(PIXEL_ROWS) for c, cell in enumerate(row) if cell == marker]
  if marker == "#":
    cells.sort(key=_body_rank)
  return [(178 + 14 * c, 51 + 14 * r) for r, c in cells]


BODY = _tiles("#")
EYES = _tiles("B")


class Stage(Enum):
  INTRO = auto()
  SCAN = auto()
  SOLID = auto()
  FINALE = auto()
  FADE = auto()
  BLACK = auto()


class WelcomeLight:
  def __init__(self, *, boot: bool = False):
    self.boot = boot
    self.stage = Stage.SCAN if boot else Stage.INTRO
    self.level = 0
    self.finish_ms: int | None = None
    self._entered = 0
    self._updated = 0
    self._scan_presented = False

  def finish(self, now: int) -> None:
    if self.finish_ms is None:
      self.finish_ms = now
      if self.boot and not self._scan_presented:
        self._enter(Stage.SOLID, now)

  def _enter(self, stage: Stage, now: int) -> None:
    self.stage = stage
    self.level = 0
    self._entered = self._updated = now

  def advance(self, now: int) -> None:
    if self.stage is Stage.BLACK:
      return
    elapsed = now - self._entered
    tick = INTRO_TICK_MS if self.stage is Stage.INTRO else TICK_MS
    if self.stage is Stage.FINALE and elapsed >= FINALE_MS:
      self._enter(Stage.BLACK, now)
    elif self.stage is Stage.FADE and elapsed >= BOOT_FADE_MS:
      self._enter(Stage.BLACK, now)
    elif self.boot and self.stage is Stage.SCAN and not self._scan_presented:
      self._enter(Stage.SCAN, now)
      self._scan_presented = True
    elif now - self._updated >= tick:
      self._updated = now
      match self.stage:
        case Stage.INTRO:
          if self.level == len(BODY):
            self._enter(Stage.SCAN, now)
          else:
            self.level = min(elapsed * len(BODY) // INTRO_MS, self.level + 1)
        case Stage.SCAN:
          step = elapsed // SCAN_STEP_MS
          if step >= len(SCAN_PAIRS):
            next_stage = Stage.SCAN if self.boot and self.finish_ms is None else Stage.SOLID
            self._enter(next_stage, now)
          else:
            self.level = step
        case Stage.SOLID:
          if self.boot and elapsed >= BOOT_LIT_MS:
            self._enter(Stage.FADE, now)
          elif elapsed >= SOLID_MS:
            self._enter(Stage.INTRO if self.finish_ms is None else Stage.FINALE, now)
          else:
            self.level = min(len(FADE_COLORS) - 1, elapsed // TICK_MS)
        case Stage.FADE:
          self.level = elapsed // TICK_MS
        case Stage.FINALE:
          self.level = sum(elapsed >= frame[0] for frame in ZOOM_FRAMES) - 1

  def eyes(self) -> tuple[tuple[int, int, int], ...]:
    match self.stage:
      case Stage.SCAN:
        active = SCAN_PAIRS[self.level]
        return tuple(SCAN_COLOR if i in active else FADE_COLORS[0] for i in range(len(EYES)))
      case Stage.FADE:
        return (FADE_COLORS[-1],) * len(EYES)
      case Stage.SOLID:
        return (FADE_COLORS[self.level],) * len(EYES)
      case _:
        return (BACKGROUND,) * len(EYES)
