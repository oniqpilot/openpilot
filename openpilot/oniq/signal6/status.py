"""Short-lived observation for the optional HUD. No control messages."""
from pathlib import Path
import time

PATH = Path('/dev/shm/oniq-signal6')
# After the picture. The next result comes 0.75 s after it (p50), 1.36 s (p99): sooner, the text would go out in between.
SHOWN_NS = 1_400_000_000


def visible_red() -> bool:
  try:
    stamp = int(PATH.read_text())
    return stamp > 0 and 0 <= time.monotonic_ns() - stamp <= SHOWN_NS
  except (ValueError, OSError):
    return False


def publish(capture_ns: int) -> None:
  tmp = PATH.with_suffix('.tmp')
  tmp.write_text(str(capture_ns))
  tmp.replace(PATH)
