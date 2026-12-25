"""Which light has come on, for a car standing first in line: the rule frozen on 2026-12-25 for the offline study "start on our own green,
round 2", one picture at a time. It names a light. It does not know our lane, sees no people and starts nothing.

The study asks for one direction, this asks for both on the same pictures. So the window is locked on a head known for either of them;
that is the only difference (test_notice.py runs it on recorded stops)."""
from typing import NamedTuple

RED, YELLOW, GREEN, RED_LEFT, GREEN_LEFT = range(5)  # 5 is a dark head, 6 a pedestrian light
STRAIGHT, LEFT = 'straight', 'left'
GO = {STRAIGHT: (GREEN, GREEN_LEFT), LEFT: (RED_LEFT, GREEN_LEFT)}
STOP = {STRAIGHT: (RED, YELLOW, RED_LEFT), LEFT: (RED, YELLOW, GREEN)}


class Window(NamedTuple):
  wide: bool  # camera
  x: int
  y: int
  scale: int  # camera pixels per pixel the model sees


WINDOWS = {'HM': Window(False, 256, 0, 2), 'WM': Window(True, 464, 130, 1)}
WIDTH_MIN = 16  # camera px
# The model reads red heads this wide, in the pixels it sees, as green more often than not (2026-12-25): such a head may say stop, never go.
BIG = 60
KNOWN = 3  # stop readings at one place before a head counts
IN_A_ROW = 2


class Head(NamedTuple):
  x: float
  y: float
  width: int
  light: int


def heads(boxes):
  """Boxes of the camera picture (x, y, u, v, class, score); the model gives several per head."""
  found: list[Head] = []
  for x, y, u, v, light, _score in sorted(boxes, key=lambda b: -b[5]):
    w = u - x
    if light > GREEN_LEFT or w < max(WIDTH_MIN, 1.8 * (v - y)):
      continue
    h = Head((x + u) / 2, (y + v) / 2, w, light)
    if all(abs(h.x - f.x) > .6 * max(w, f.width) or abs(h.y - f.y) > .6 * max(w, f.width) for f in found):
      found.append(h)
  return found


class Place:
  """Where a head hangs in one window, and how often it said stop to each direction."""
  def __init__(self, window, head):
    self.window, self.head = window, head
    self.stops = dict.fromkeys(STOP, 0)

  def holds(self, window, h):
    reach = max(h.width, self.head.width)
    return self.window == window and abs(self.head.x - h.x) < reach and abs(self.head.y - h.y) < reach * .7


class Reading(NamedTuple):
  go: frozenset  # directions whose light is on, by IN_A_ROW readings
  lights: frozenset  # what the known heads showed in this picture


class Lights:
  def __init__(self):
    self.places: list[Place] = []
    self.row = dict.fromkeys(GO, 0)
    self.locked: str | None = None
    self.pictures = 0

  def window(self):
    """The window to read next."""
    return self.locked or list(WINDOWS)[self.pictures % len(WINDOWS)]

  def update(self, window, boxes):
    self.pictures += 1
    go, stop, lights = set(), set(), set()
    for h in heads(boxes):
      big = h.width / WINDOWS[window].scale >= BIG
      place = next((p for p in self.places if p.holds(window, h)), None)
      if place is None:
        if h.light == GREEN_LEFT:
          continue  # says stop to nobody
        self.places.append(place := Place(window, h))
      for d in GO:
        place.stops[d] += h.light in STOP[d]
        if place.stops[d] < KNOWN:
          continue
        lights.add(h.light)
        if h.light in STOP[d]:
          stop.add(d)
        elif not big:
          go.add(d)
        if not big:
          self.locked = window
    for d in GO:
      self.row[d] = self.row[d] + 1 if d in go and d not in stop else 0
    return Reading(frozenset(d for d in GO if self.row[d] >= IN_A_ROW), frozenset(lights))

  def missed(self):
    """A picture without a usable result: what came before it no longer counts as "in a row"."""
    self.pictures += 1
    self.row = dict.fromkeys(GO, 0)
