"""The crossings where we came out on a line, kept on the device only: /data/oniq/place/crossings.json.

Positions of the user's own roads. They stay out of Params (loggerd copies every param into each log's first message),
out of the qlog, out of the app bridge. Nothing steers by this: it answers "had we seen this place before, and what
would we have asked for".
"""
import json
import math
import os
from dataclasses import asdict, dataclass
from pathlib import Path

from openpilot.oniq.place.position import Point, offset, turned

PATH = Path("/data/oniq/place/crossings.json")
VERSION = 1
NEAR_M = 40.0                  # the start of the line gap moves 2 to 22 m between passes
SAME_WAY = math.radians(35)
MAX_PLACES = 300


@dataclass
class Place:
  latitude: float
  longitude: float
  heading: float      # rad
  side: int           # -1 left, 1 right
  bad: int = 1        # passes that came out wrong
  good: int = 0       # later passes that came out fine: there the request would have been wrong


class Memory:
  def __init__(self, path: Path = PATH) -> None:
    self.path = path
    self.places: list[Place] = []

  def load(self) -> None:
    """A missing file is an empty memory. A damaged one raises: the caller keeps it and does not write over it."""
    try:
      data = json.loads(self.path.read_text())
    except FileNotFoundError:
      return
    if not isinstance(data, dict) or data.get("version") != VERSION:
      raise ValueError("unknown place memory")
    places = [Place(**p) for p in data["places"]]
    for p in places:
      if p.side not in (-1, 1) or not all(math.isfinite(x) for x in (p.latitude, p.longitude, p.heading)):
        raise ValueError("bad place in memory")
    self.places = places[-MAX_PLACES:]

  def text(self) -> str:
    return json.dumps({"version": VERSION, "places": [asdict(p) for p in self.places]})

  def write(self, text: str) -> None:
    self.path.parent.mkdir(parents=True, exist_ok=True)
    tmp = self.path.with_suffix(".tmp")
    with open(tmp, "w") as f:
      f.write(text)
      f.flush()
      os.fsync(f.fileno())
    os.replace(tmp, self.path)

  def save(self) -> None:
    self.write(self.text())

  def find(self, point: Point, heading: float) -> Place | None:
    best = None
    for p in self.places:
      d = math.hypot(*offset(Point(p.latitude, p.longitude), point))
      if d <= NEAR_M and turned(p.heading, heading) <= SAME_WAY and (best is None or d < best[0]):
        best = (d, p)
    return best[1] if best else None

  def note(self, point: Point, heading: float, outcome: str, side: int) -> bool:
    """After a crossing. True when the memory changed."""
    known = self.find(point, heading)
    if side != 0:
      if known is None:
        self.places = (self.places + [Place(point.latitude, point.longitude, heading, side)])[-MAX_PLACES:]
      elif known.side == side:
        known.bad += 1
      else:
        known.side, known.bad, known.good = side, 1, 0   # the road changed, or the first reading was wrong
      return True
    if known is not None and outcome == "fine":
      known.good += 1
      return True
    return False
