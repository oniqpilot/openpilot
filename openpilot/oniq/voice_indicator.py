import time
from pathlib import Path

STATUS_PATH = Path("/dev/shm/oniq-voice-relay")
POLL_NS = 100_000_000
STALE_NS = 6_000_000_000
PULSE_NS = 1_500_000_000


class VoiceIndicator:
  def __init__(self, path: Path = STATUS_PATH):
    self._path = path
    self._poll_at = 0
    self._state = ""
    self._heartbeat = self._sent = 0

  def status(self, now: int | None = None) -> tuple[str, float]:
    now = time.monotonic_ns() if now is None else now
    if now >= self._poll_at:
      self._poll_at = now + POLL_NS
      try:
        with self._path.open("rb") as file:
          state, heartbeat, sent = file.read(64).split()
        self._state = {b"L": "listening", b"W": "awake", b"P": "paused"}[state]
        self._heartbeat, self._sent = int(heartbeat), int(sent)
      except (OSError, ValueError, KeyError):
        self._state = ""

    if not self._state or not 0 <= now - self._heartbeat < STALE_NS:
      return "", 0.0
    age = now - self._sent
    pulse = 1 - age / PULSE_NS if 0 < self._sent <= self._heartbeat and 0 <= age < PULSE_NS else 0.0
    return self._state, pulse
