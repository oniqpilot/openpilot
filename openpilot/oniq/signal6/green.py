"""Does the light ahead of us show green? From the boxes the observer already has, for the log only: nothing may start the car on it.

It does not know lanes. "pair" means two green heads side by side in our direction, all green heads there of one
class, and no red, yellow or red-with-arrow box anywhere in the picture. A green further on, behind a red that was not recognised, looks the same."""
import time
from pathlib import Path
from typing import NamedTuple

from .detect import SIDE_MAX

PATH = Path('/dev/shm/oniq-signal6-light')

# The model's classes. 5 is a dark head, 6 a pedestrian light.
RED, YELLOW, GREEN, RED_LEFT, GREEN_LEFT = range(5)
WIDTH_MIN = 10  # px, a head some 130 m away
STREAK_GAP_NS = 2_500_000_000  # between two pictures; after a longer pause of the observer the older one proves nothing
STATES = NOTHING, STOP, ONE, PAIR = 'nothing', 'stop', 'one', 'pair'


class Reading(NamedTuple):
  capture_ns: int
  state: str
  streak: int  # results in a row with this state, none more than STREAK_GAP_NS after the one before


def read_light(boxes, center):
  if any(state in (RED, YELLOW, RED_LEFT) for *_, state, _score in boxes):
    return STOP
  heads: list[tuple[float, float, float]] = []
  classes = set()
  for x, y, u, v, state, _score in sorted(boxes, key=lambda b: -b[5]):
    a, b, w = (x + u) / 2, (y + v) / 2, u - x
    if state not in (GREEN, GREEN_LEFT) or not abs(a - center) <= SIDE_MAX or w < max(WIDTH_MIN, 1.8 * (v - y)):
      continue
    if all(abs(a - c) >= .6 * max(w, z) or abs(b - d) >= .6 * max(w, z) for c, d, z in heads):  # the model gives several boxes per head
      heads.append((a, b, w))
      classes.add(state)
  pair = any(abs(b - d) <= .6 * max(w, z) and max(w, z) < 1.5 * min(w, z) for i, (a, b, w) in enumerate(heads) for c, d, z in heads[:i])
  # A lone left arrow flickered to "green with arrow" on one head and "green" on the next (2026-12-20 13:47): classes that disagree are no pair.
  return PAIR if pair and len(classes) == 1 else ONE if heads else NOTHING


class Publisher:
  def __init__(self):
    self.last = Reading(0, NOTHING, 0)

  def update(self, capture_ns, boxes, center):
    state = read_light(boxes, center)
    goes_on = state == self.last.state and capture_ns - self.last.capture_ns <= STREAK_GAP_NS
    self.last = Reading(capture_ns, state, self.last.streak + 1 if goes_on else 1)
    tmp = PATH.with_suffix('.tmp')
    tmp.write_text(' '.join(map(str, self.last)))
    tmp.replace(PATH)


def latest():
  """The observer's last result and its age in seconds, or None: observer off, or no result yet."""
  try:
    capture_ns, state, streak = PATH.read_text().split()
    light = Reading(int(capture_ns), state, int(streak))
  except (ValueError, OSError):
    return None
  age = (time.monotonic_ns() - light.capture_ns) * 1e-9
  return (light, age) if state in STATES and age >= 0 else None
