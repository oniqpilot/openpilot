"""MICI's 24-hour flip clock, drawn in the 536 × 240 design coordinates."""
from datetime import datetime
import math
import time

import pyray as rl

from openpilot.common.time_helpers import MAX_DATE, min_date
from openpilot.system.ui.lib.application import FontWeight, TextAlignment
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.widgets.label import gui_label

SHOW_DATE = "MiciClockShowDate"
SHOW_SECONDS = "MiciClockShowSeconds"
FLIP_DURATION = 0.560
FLIP_STEPS = 7
WEEKDAYS = (tr_noop("Mon"), tr_noop("Tue"), tr_noop("Wed"), tr_noop("Thu"), tr_noop("Fri"), tr_noop("Sat"), tr_noop("Sun"))
MONTHS = (
  tr_noop("Jan"), tr_noop("Feb"), tr_noop("Mar"), tr_noop("Apr"), tr_noop("May"), tr_noop("Jun"),
  tr_noop("Jul"), tr_noop("Aug"), tr_noop("Sep"), tr_noop("Oct"), tr_noop("Nov"), tr_noop("Dec"),
)

BACKGROUND = rl.Color(5, 7, 11, 255)
UPPER = rl.Color(21, 30, 43, 255)
LOWER = rl.Color(16, 23, 34, 255)
HINGE = rl.Color(32, 43, 58, 255)
INK = rl.Color(203, 216, 235, 255)
SEPARATOR = rl.Color(166, 185, 210, 255)
DIGITS = (
  ("01110", "11011", "11011", "11011", "11011", "11011", "01110"),
  ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
  ("01110", "11011", "00011", "00110", "01100", "11000", "11111"),
  ("11110", "00011", "00011", "01110", "00011", "00011", "11110"),
  ("00010", "00110", "01110", "11010", "11111", "00010", "00010"),
  ("11111", "11000", "11000", "11110", "00011", "11011", "01110"),
  ("01110", "11000", "11000", "11110", "11011", "11011", "01110"),
  ("11111", "00011", "00010", "00110", "00100", "01100", "01100"),
  ("01110", "11011", "11011", "01110", "11011", "11011", "01110"),
  ("01110", "11011", "11011", "01111", "00011", "00011", "01110"),
)
DIGIT_PIXELS = tuple(tuple((x, y) for y, row in enumerate(rows) for x, pixel in enumerate(row) if pixel == "1") for rows in DIGITS)


def clock_geometry(show_seconds: bool) -> tuple[int, tuple[int, ...]]:
  count, width = (6, 62) if show_seconds else (4, 80)
  total = count * width + count // 2 * 8 + (count // 2 - 1) * 24
  start = (536 - total) // 2
  return width, tuple(start + i // 2 * (2 * width + 32) + i % 2 * (width + 8) for i in range(count))


def clock_date(local: time.struct_time, earliest: datetime) -> str:
  if not earliest < datetime(*local[:6]) < MAX_DATE:
    return ""
  return tr("{weekday}, {month} {day}").format(
    weekday=tr(WEEKDAYS[local.tm_wday]), month=tr(MONTHS[local.tm_mon - 1]), day=local.tm_mday)


class FlipClock:
  def __init__(self):
    self._earliest_date = min_date()
    self._local: time.struct_time | None = None
    self._wall_second: int | None = None
    self._show_seconds = False
    self._last_frame: float | None = None
    self.digits = ""
    self.previous = ""
    self.changed_at = 0.0

  def update(self, now: float, wall_second: int, show_seconds: bool):
    resumed = self._last_frame is None or now - self._last_frame >= FLIP_DURATION
    self._last_frame = now
    relayout = self._show_seconds != show_seconds
    if wall_second == self._wall_second and not relayout:
      return
    self._wall_second = wall_second
    self._show_seconds = show_seconds
    self._local = time.localtime(wall_second)
    digits = time.strftime("%H%M%S" if show_seconds else "%H%M", self._local)
    if digits != self.digits:
      self.previous = digits if resumed or relayout else self.digits
      self.digits = digits
      self.changed_at = now

  def draw(self, rect: rl.Rectangle, now: float, show_seconds: bool, show_date: bool):
    self.update(now, int(time.time()), show_seconds)  # noqa: TID251 (local wall-clock display)
    date_text = clock_date(self._local, self._earliest_date) if show_date and self._local is not None else ""
    card_top = 64 if date_text else 59
    hinge = card_top + 58
    width, slots = clock_geometry(show_seconds)
    scale = min(rect.width / 536, rect.height / 240)
    origin_x = rect.x + (rect.width - 536 * scale) / 2
    origin_y = rect.y + (rect.height - 240 * scale) / 2
    rl.draw_rectangle_rec(rect, BACKGROUND)

    def fill(x, y, w, h, color):
      rl.draw_rectangle_rec(rl.Rectangle(origin_x + x * scale, origin_y + y * scale, w * scale, h * scale), color)

    def half_card(digit, x, y, upper, height):
      fill(x, y, width, height, UPPER if upper else LOWER)
      pixel_width = 8 if show_seconds else 10
      left = x + (width - 5 * pixel_width) // 2
      source_top = 0 if upper else 58
      for column, row in DIGIT_PIXELS[int(digit)]:
        top = max(0, 16 + row * 12 - source_top)
        bottom = min(58, 28 + row * 12 - source_top)
        if bottom > top:
          fill(left + column * pixel_width, y + top * height / 58, pixel_width, (bottom - top) * height / 58, INK)

    step = min(FLIP_STEPS, int((now - self.changed_at) * FLIP_STEPS / FLIP_DURATION + 1e-9))
    progress = step / FLIP_STEPS
    for i, (x, old, new) in enumerate(zip(slots, self.previous, self.digits, strict=True)):
      flipping = old != new and step < FLIP_STEPS
      half_card(new, x, card_top, True, 58)
      half_card(old if flipping else new, x, hinge, False, 58)
      if flipping:
        height = round(58 * abs(math.cos(math.pi * progress)))
        if progress < 0.5:
          half_card(old, x, hinge - height, True, height)
        else:
          half_card(new, x, hinge, False, height)
      fill(x, hinge - 1, width, 2, BACKGROUND)
      fill(x + 2, hinge - 3, 3, 6, HINGE)
      fill(x + width - 5, hinge - 3, 3, 6, HINGE)
      if i % 2 == 1 and i < len(slots) - 1:
        fill(x + width + 10, hinge - 17, 4, 4, SEPARATOR)
        fill(x + width + 10, hinge + 16, 4, 4, SEPARATOR)

    if date_text:
      date_height = min(60 * scale, 31)
      date_rect = rl.Rectangle(origin_x, origin_y + (card_top - 2) * scale - date_height, 536 * scale, date_height)
      gui_label(date_rect, date_text, max(1, min(32, round(51 * scale))), SEPARATOR,
                font_weight=FontWeight.SEMI_BOLD, alignment=TextAlignment.CENTER)
