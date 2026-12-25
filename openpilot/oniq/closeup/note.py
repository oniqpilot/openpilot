"""Is closing up off right now? For the note on the driving screen: the car then just stays where it stopped, which looks like a fault.

gapviewd says every second that it takes a break. Once it has ended, for the rest of the drive, only the manager can say so."""
from enum import Enum

PROCESS = 'gapviewd'
SAID = 3.  # s since the last message about the break
START = 5.  # s it may take the manager to start it


class Status(Enum):
  rests = 'rests'
  ended = 'ended'


class State:
  def __init__(self):
    self.gone = None  # s, since when it does not run

  def update(self, now, said, processes) -> Status | None:
    """said: when the newest message arrived if that one says it takes a break, else None. processes: of managerState, None when unknown."""
    if any(p.name == PROCESS and not p.running for p in processes or ()):
      self.gone = now if self.gone is None else self.gone
    else:
      self.gone = None
    if self.gone is not None and now - self.gone > START:
      return Status.ended
    return Status.rests if said is not None and now - said < SAID else None
