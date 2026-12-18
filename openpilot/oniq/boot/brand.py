"""ONIQPILOT Pixel Horizon geometry, DRL sweep and dark-screen colours."""
import numpy as np

RGB = tuple[int, int, int]

BG: RGB = (0x0B, 0x12, 0x1E)
INK: RGB = (0xEE, 0xF2, 0xF7)
INK_2: RGB = (0xA3, 0xB0, 0xC2)
LINE: RGB = (0x2A, 0x37, 0x52)
ACCENT: RGB = (0x3B, 0x82, 0xF6)
OK: RGB = (0x6F, 0xCF, 0x97)
WARN: RGB = (0xE8, 0xB0, 0x4A)
ERROR: RGB = (0xF2, 0x8B, 0x7D)


def wheel_tint(lat_active: bool, torque: float, critical: bool) -> RGB:
  """The steering mark's colour: what the green / orange / grey carrot wheel showed, in brand colours.

  Steering engaged is OK green, turning to WARN amber as the steering torque nears its limit
  (0.75 -> 1.0, as before); not engaged is INK; a critical steering alert is WARN.
  """
  if critical:
    return WARN
  if not lat_active:
    return INK
  blend = float(np.clip((torque - 0.75) * 4.0, 0.0, 1.0))
  return tuple(round(a + (b - a) * blend) for a, b in zip(OK, WARN, strict=True))  # type: ignore[return-value]

# Approved 13 x 9 silhouette. Each pixel occupies 80% of its 7.5-unit pitch.
PIXEL_ROWS = (
  "...#######...", "..##.....##..", ".##.......##.", ".#.........#.",
  "####.....####", "#BBB#...#BBB#", "##.........##", ".##..###..##.", "..####.####..",
)
PIXEL_CANVAS = 136.0
PIXEL_ORIGIN = (20.0, 35.0)
PIXEL_PITCH = 7.5
PIXEL_SIZE = 6.0
PEAK: RGB = (0x83, 0xAE, 0xFF)
DRL_FRAMES = (
  (120, (0.0, 0.0, 0.0)), (100, (.45, 0.0, 0.0)), (100, (1.0, .25, 0.0)),
  (100, (.55, .65, 0.0)), (100, (.18, 1.0, .25)), (100, (0.0, .55, .65)),
  (100, (0.0, .18, 1.0)), (100, (0.0, 0.0, .55)), (100, (0.0, 0.0, .20)),
  (180, (0.0, 0.0, 0.0)),
)


def drl_levels(seconds: float, *, animate: bool = True) -> tuple[float, float, float]:
  """The kit's ten held frames, sweeping both lamps from the middle outward."""
  if not animate:
    return DRL_FRAMES[0][1]
  elapsed = round(seconds * 1000) % sum(duration for duration, _ in DRL_FRAMES)
  for duration, levels in DRL_FRAMES:
    if elapsed < duration:
      return levels
    elapsed -= duration
  return DRL_FRAMES[0][1]


def pixel_cells(seconds: float = 0.0, *, animate: bool = False):
  """Local canvas rectangles and colours for the fixed upright silhouette."""
  levels = drl_levels(seconds, animate=animate)
  for row, cells in enumerate(PIXEL_ROWS):
    for column, cell in enumerate(cells):
      if cell == ".":
        continue
      color = INK
      if cell == "B":
        rank = (2, 1, 0, 0, 1, 2)[(1, 2, 3, 9, 10, 11).index(column)]
        color = tuple(round(a + (b - a) * levels[rank]) for a, b in zip(ACCENT, PEAK, strict=True))
      yield PIXEL_ORIGIN[0] + column * PIXEL_PITCH, PIXEL_ORIGIN[1] + row * PIXEL_PITCH, color
