"""Counts, for the log only, the moments where the driving model holds us although we could probably go: the lead has left, the light ahead
is green and nothing nearer than the lead is seen. It starts nothing and shows nothing. The log is there to find out how often this is wrong.

It does not see people, a crossing or a stop line, and "green" is not proven to be for our lane (see signal6/green.py)."""
from dataclasses import dataclass

from openpilot.oniq.signal6.green import PAIR, Reading

LIGHT_AGE_MAX = 2.5  # s since the picture. The observer pauses whenever the model's wish touches 0 while it still holds us.
STREAK_MIN = 2  # results in a row
NEARER = 1.0  # m; a second radar object this much nearer than the lead


@dataclass(frozen=True)
class Seen:
  """What was known when a radarState arrived, while the lead is leaving."""
  lead_gap: float | None  # radar and camera both still follow the car that left, else None
  lead_still: bool
  second_gap: float | None  # the other radar object in our path
  model_stop: bool
  plan_stop: bool
  force_decel: bool
  blinker: bool
  light: tuple[Reading, float] | None  # with its age in seconds


def missing(s: Seen) -> list[str]:
  """The conditions that do not hold; none: we could probably go."""
  out = []
  if s.lead_gap is None or s.lead_still:
    out.append("lead")
  elif s.second_gap is not None and s.second_gap < s.lead_gap - NEARER:
    out.append("lane")
  if not (s.model_stop and s.plan_stop) or s.force_decel:
    out.append("holder")
  if s.light is None or s.light[1] > LIGHT_AGE_MAX:
    out.append("no_light")
  elif s.light[0].state != PAIR or s.light[0].streak < STREAK_MIN:
    out.append("light")
  if s.blinker:
    out.append("blinker")
  return out


def light_fields(light: tuple[Reading, float] | None) -> dict:
  """For the log. "light_lane" says that nobody checked whether the light is for our lane: no data we have can tell."""
  state, age, streak = ("none", -1.0, 0) if light is None else (light[0].state, light[1], light[0].streak)
  return {"light": state, "light_age": age, "light_streak": streak, "light_lane": "not_tied"}
