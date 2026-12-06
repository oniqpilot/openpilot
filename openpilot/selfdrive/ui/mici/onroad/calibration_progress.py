import pyray as rl

from openpilot.cereal import log, messaging
from openpilot.system.ui.lib.application import FontWeight, TextAlignment
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets.label import gui_label

BACKGROUND = rl.Color(12, 19, 31, 255)
FILL = rl.Color(20, 40, 74, 255)
INK = rl.Color(238, 242, 247, 255)
DIM_PIXEL = rl.Color(107, 129, 155, 255)
BLUE_PIXEL = rl.Color(59, 130, 246, 255)

# The Pixel Horizon symbol's 13 × 9 grid, from assets/ionpilot/symbol.svg.
MARK = (
  "...#######...",
  "..##.....##..",
  ".##.......##.",
  ".#.........#.",
  "####.....####",
  "#bbb#...#bbb#",
  "##.........##",
  ".##..###..##.",
  "..####.####..",
)
PIXELS = tuple((x, y, BLUE_PIXEL if cell == "b" else INK)
               for y, row in reversed(tuple(enumerate(MARK)))
               for x, cell in enumerate(row) if cell != ".")
CALIBRATION_ADVISORIES = {"calibrationIncomplete/permanent", "calibrationRecalibrating/permanent"}
CalStatus = log.LiveCalibrationData.Status


def calibration_percent(sm: messaging.SubMaster, started_frame: int) -> int | None:
  service = "liveCalibration"
  if sm.recv_frame[service] < started_frame or not (sm.alive[service] and sm.valid[service]):
    return None
  calibration = sm[service]
  if calibration.calStatus in (CalStatus.uncalibrated, CalStatus.recalibrating) and 0 <= calibration.calPerc <= 100:
    return calibration.calPerc
  return None


def draw_calibration_progress(rect: rl.Rectangle, percent: int) -> None:
  rl.draw_rectangle_rec(rect, BACKGROUND)
  fill_height = round(rect.height * percent / 100)
  if fill_height:
    feather = min(12, fill_height) if percent < 100 else 0
    boundary = rect.y + rect.height - fill_height
    if feather:
      rl.draw_rectangle_gradient_v(round(rect.x), round(boundary), round(rect.width), feather, BACKGROUND, FILL)
    rl.draw_rectangle_rec(rl.Rectangle(rect.x, boundary + feather, rect.width, fill_height - feather), FILL)

  x_start = rect.x + (rect.width - 96) / 2
  lit = len(PIXELS) * percent // 100
  for index, (x, y, color) in enumerate(PIXELS):
    rl.draw_rectangle_rec(rl.Rectangle(x_start + x * 7.5, rect.y + 23 + y * 7.5, 6, 6),
                          color if index < lit else DIM_PIXEL)

  gui_label(rl.Rectangle(rect.x + 16, rect.y + 94, rect.width - 32, 73), f"{percent}%", 70, INK,
            font_weight=FontWeight.DISPLAY, alignment=TextAlignment.CENTER)
  gui_label(rl.Rectangle(rect.x + 16, rect.y + 173, rect.width - 32, 29), tr("Camera calibration in progress"), 24, INK,
            font_weight=FontWeight.SEMI_BOLD, alignment=TextAlignment.CENTER)
