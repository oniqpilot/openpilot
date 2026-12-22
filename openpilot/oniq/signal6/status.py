"""Short-lived observation for the optional HUD. No control messages."""
from pathlib import Path
import time

PATH = Path('/dev/shm/oniq-signal6')


def visible_red() -> bool:
  try:
    stamp = int(PATH.read_text())
    return stamp > 0 and 0 <= time.monotonic_ns() - stamp <= 650_000_000
  except (ValueError, OSError):
    return False


def publish(capture_ns: int) -> None:
  tmp = PATH.with_suffix('.tmp')
  tmp.write_text(str(capture_ns))
  tmp.replace(PATH)
