"""Session clock shared with the vehicle gate."""
from openpilot.selfdrive.remote_debug.vehicle_gate import boot_time_ns


def boot_time() -> float:
  return boot_time_ns() / 1e9
