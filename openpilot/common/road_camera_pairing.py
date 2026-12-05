"""Device-issued permission for the web road camera."""

from dataclasses import dataclass, replace
import os
import secrets
import time

PAIRING_PARAM = "WebRoadCameraPairing"
FAILURES_PARAM = "WebRoadCameraPairingFailures"
PARAMS_PATH = "/dev/shm/params"
PAIRING_TTL_NS = 600_000_000_000


def pairing_time_ns():
  if hasattr(time, "CLOCK_BOOTTIME"):
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)
  return time.monotonic_ns()


@dataclass(frozen=True)
class RoadCameraPairing:
  pin: str
  generation: str
  expires_ns: int
  ignition: bool
  owner_pid: int

  @classmethod
  def issue(cls, now_ns, ignition):
    return cls(f"{secrets.randbelow(10_000):04d}", secrets.token_hex(16), now_ns + PAIRING_TTL_NS, ignition, os.getpid())

  def after_session(self, params):
    session = pairing_attempts(params, self)
    if session.get("session") != "finished":
      return self
    # Draw from the other 9,999 values, preserving the original consent deadline.
    previous = int(self.pin)
    candidate = secrets.randbelow(9999)
    pin = f"{candidate + (candidate >= previous):04d}"
    return replace(self, pin=pin, generation=secrets.token_hex(16))

  @classmethod
  def read(cls, params):
    if not params:
      return None
    try:
      data = params.get(PAIRING_PARAM)
      return cls(**data) if data else None
    except (TypeError, ValueError):
      return None

  def valid(self, now_ns, ignition):
    return (type(self.expires_ns) is int and now_ns < self.expires_ns <= now_ns + PAIRING_TTL_NS
            and self.ignition is ignition and isinstance(self.pin, str) and len(self.pin) == 4
            and self.pin.isascii() and self.pin.isdecimal())

  def owner_alive(self):
    if type(self.owner_pid) is not int or self.owner_pid <= 0:
      return False
    try:
      os.kill(self.owner_pid, 0)
    except OSError:
      return False
    return True


def pairing_attempts(params, pairing):
  record = params.get(FAILURES_PARAM) or {}
  return record if record.get("generation") == pairing.generation else {}
