"""Verified selection writes with rollback of every attempted key."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

Write = tuple[str, Any, Callable[[Any, str, Any], None]]


def write_selection(params: Any, writes: list[Write]) -> dict[str, Any]:
  previous = {}
  for key, _, _ in writes:
    value = params.get(key)
    if value is None or value == "":
      # Native Params returns None for a zero-byte value as well as a missing key.
      try:
        if Path(params.get_param_path(key)).stat().st_size:
          raise ValueError(f"Cannot snapshot {key}")
      except (FileNotFoundError, NotADirectoryError):
        pass
      value = None
    previous[key] = value

  attempted = []
  try:
    for key, value, write in writes:
      attempted.append((key, write))
      write(params, key, value)
      if params.get(key) != value:
        raise OSError(f"Could not save {key}")
  except Exception as exc:
    rollback_failed = []
    for key, write in reversed(attempted):
      value = previous[key]
      try:
        if params.get(key) != value:
          if value is None:
            params.remove(key)
          else:
            write(params, key, value)
          if params.get(key) != value:
            raise OSError(f"Could not restore {key}")
      except Exception:
        rollback_failed.append(key)
    if rollback_failed:
      raise OSError(f"{exc}; rollback failed: {', '.join(rollback_failed)}") from exc
    raise

  return previous
