"""Display-only view of the next turn (oniqNavi.turnPreview): one rule for the Comma's screen and the Hioniq app."""

TURN_SHOW_M = 1000.0
TURN_PAST_M = 10.0  # the navigation counts to the near side of the crossing, the car turns a little later
TURN_MAX_AGE_NS = 1_000_000_000


def direction_name(direction) -> str:
  """"left" or "right". A capnp Direction enum is not an int or a str, but compares equal to its ordinal and its name; plain test objects use the ordinal."""
  return "left" if direction in (0, "left") else "right"


def preview_turn(navi) -> tuple[str, float] | None:
  """(side, metres, never negative): turns from 30 degrees up, distance corrected (turn_preview.py)."""
  if navi is None or not navi.enabled or navi.error:
    return None
  turn = navi.turnPreview
  if not (turn.valid and -TURN_PAST_M <= turn.distance <= TURN_SHOW_M):
    return None
  return direction_name(turn.direction), max(float(turn.distance), 0.0)
