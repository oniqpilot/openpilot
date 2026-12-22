"""Offline two-stage red hold experiment. No vehicle interface."""
from dataclasses import dataclass
from math import isfinite


@dataclass
class Hold:
  cap: float | None = None
  start: float = 0.
  first: float = 0.
  last: float = float('-inf')
  count: int = 0
  confirmed: bool = False
  releasing: bool = False
  previous: float = 0.
  blocked: bool = False

  def update(self, now, base, *, enabled=False, stopping=False, direction=None, gas=False, stopped=False,
             capture=None, aspect=None, slow=False, connected=True):
    """Call at planner rate. Supply each assigned head observation once, with capture time in seconds."""
    fresh = capture is not None and 0 <= now - capture <= .25 and capture > self.last
    if (not enabled or not connected or gas or stopped or direction != 'straight' or (fresh and aspect == 'green')
        or not isfinite(now) or not isfinite(base) or now < self.previous):
      self.__init__()
      return base
    dt = now - self.previous
    self.previous = now
    red = fresh and aspect in ('red', 'red_left')
    if not stopping:
      self.blocked = False
    if self.cap is None:
      if not (red and stopping and base < 0 and not self.blocked):
        return base
      self.cap, self.start, self.first = base, now, capture
      self.count = 0
    if self.confirmed and fresh:
      self.last = capture
    if not self.confirmed and not self.releasing:
      if now - self.start > .6 or (fresh and not red):
        self.releasing = True
      elif red:
        if self.count and capture - self.last > (.46 if slow else .26):
          self.releasing = True
        self.last = capture
        self.count += 1
        self.confirmed = not self.releasing and self.count >= (2 if slow else 3) and capture - self.first >= .39
    if self.releasing:
      self.blocked = True
      self.cap += 1.0 * dt
      if self.cap >= base:
        self.cap = None
        self.releasing = False
        return base
    return min(base, self.cap)
