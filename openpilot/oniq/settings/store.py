"""Reading, watching and changing the registered settings. The only place a phone's change is written.

change() refuses anything outside the registry, its rules, its values, or based on a value that is no longer stored.
"""
from __future__ import annotations

import fcntl
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openpilot.common.swaglog import cloudlog
from openpilot.oniq.settings.live import Watch
from openpilot.oniq.settings.registry import (ALSO, BAD_VALUE, BRIDGE_OFF, BY_KEY, FLAGS, NOT_AVAILABLE, SETTINGS, STALE, Context, Setting, Value,
                                              offset_label)
from openpilot.oniq.long.road_speed_limit import OFFSET_PARAM

MAX_TEXT = 100
KEYS = tuple(BY_KEY) + ALSO


def same(a: Any, b: Any) -> bool:
  return type(a) is type(b) and a == b  # True is not 1


def read(params: Any, setting: Setting) -> Value | None:
  """The stored value, the default when unset, None when it is not a value this setting can have. A switch over several
  params is on while any of them is, so nothing acts behind a switch that shows off."""
  value = params.get(setting.key, return_default=True)
  if setting.kind == "text":
    return value if isinstance(value, str) else "" if value is None else None
  if setting.kind == "choice":
    return value if type(value) is int else None
  if any(params.get(key, return_default=True) is True for key in setting.also):
    return True
  return value if type(value) is bool else False if value is None else None


def valid(setting: Setting, ctx: Context, value: Any) -> bool:
  if setting.kind == "bool":
    return type(value) is bool
  if setting.kind == "choice":
    return setting.options is not None and any(same(value, option) for option, _ in setting.options(ctx))
  return type(value) is str and len(value) <= MAX_TEXT and value.isascii() and (value == "" or value.isprintable()) and value == value.strip()


def drive_state(params: Any) -> tuple[bool, bool]:
  """(offroad, engaged). Unknown reads as driving and engaged."""
  offroad = params.get("IsOffroad") is True
  return offroad, not offroad and params.get("IsEngaged") is not False


def refused(setting: Setting, ctx: Context, value: Any) -> str | None:
  """Why a phone may not store this value, None when it may."""
  if not ctx.flag("HioniqFrame"):  # the phone's link itself
    return BRIDGE_OFF
  if not setting.visible(ctx):
    return NOT_AVAILABLE
  if (blocked := setting.phone_blocked(ctx)) is not None:
    return blocked
  return None if valid(setting, ctx, value) else BAD_VALUE


def change(params: Any, ctx: Context, key: Any, value: Any, base: Any) -> str | None:
  """A phone's change: None when stored, else the reason for the user. Raises OSError when the disk refused it.

  base is the value the phone last got from the car.
  """
  setting = BY_KEY.get(key) if isinstance(key, str) else None
  if setting is None:
    return NOT_AVAILABLE
  if (reason := refused(setting, ctx, value)) is not None:
    return reason
  if same(value, base) and same(read(params, setting), value):
    return None  # nothing to write
  return commit(params, setting, value, base)


def commit(params: Any, setting: Setting, value: Value, base: Any) -> str | None:
  """Store the value, what it clears and the restart it asks for, if the rules and the base hold now.

  Params.put (common/params.cc) with those checks under its lock, on values read again there. Every Params write takes the
  same lock, so neither the car turning on, openpilot engaging nor a tap on the comma can come in between. No Params write
  inside the lock: it would wait for itself. The value goes after what it clears, so a failure never leaves two modes on.
  The restart is asked for once the value is stored; when that fails the old value comes back, so the phone can try again.
  """
  directory = Path(params.get_param_path())
  writes: list[tuple[str, Value]] = [(key, False) for key in setting.clears] + [(key, value) for key in setting.also]
  writes.append((setting.key, value))
  if setting.restart:  # as the comma page does; hardwared drops it when engaged
    writes.append(("OnroadCycleRequested", True))
  files: list[tuple[str, str]] = []  # temporary file, key
  try:
    for key, new in writes:
      fd, temporary = tempfile.mkstemp(prefix=".tmp_value_", dir=directory.parent)
      files.append((temporary, key))
      with os.fdopen(fd, "wb") as f:
        f.write(params.python2cpp(type(new), params.get_type(key), new, key).encode())
        f.flush()
        os.fsync(f.fileno())
    lock = os.open(directory.parent / ".lock", os.O_RDONLY | os.O_CREAT, 0o775)
    try:
      fcntl.flock(lock, fcntl.LOCK_EX)
      now = ParamsReader(params)
      now.refresh()
      if (reason := refused(setting, now.ctx, value)) is not None:
        return reason
      stored = now.values[setting.key]
      if not same(stored, base):
        return STALE
      if same(stored, value):
        return None
      path, old = directory / setting.key, directory.parent / f"{Path(files[-1][0]).name}_old"
      if setting.restart and path.exists():
        files.append((str(old), ""))  # removed below
        os.link(path, old)
      for temporary, key in files[:len(writes)]:
        try:
          if key == setting.key and value == "":  # no text: the param is unset
            path.unlink(missing_ok=True)
          else:
            os.replace(temporary, directory / key)
        except OSError:
          if key == "OnroadCycleRequested":
            if old.exists():
              os.replace(old, path)
            else:
              path.unlink(missing_ok=True)
          raise
      try:  # every reader has the value now: a failure here may lose it at a power cut, but does not take it back
        entries = os.open(directory, os.O_RDONLY)
        try:
          os.fsync(entries)
        finally:
          os.close(entries)
      except OSError:
        cloudlog.exception(f"{setting.key}: stored, but the directory could not be synced")
    finally:
      os.close(lock)
    return None
  finally:
    for temporary, _ in files:
      try:
        Path(temporary).unlink(missing_ok=True)
      except OSError:  # a file left over changes nothing: the answer is what was stored
        cloudlog.exception(f"{setting.key}: temporary file could not be removed")


CONTEXT_KEYS = ("IsOffroad", "OniqParked", "IsEngaged", "CarParamsPersistent", "IsReleaseBranch", "PrimeType")


@dataclass
class ParamsContext:
  """The rules' inputs from params alone, for a process without the UI's state. Unknown reads as driving, not as parked."""
  offroad: bool = False
  parked: bool = False
  engaged: bool = False
  CP: Any = None
  has_long: bool = False
  release: bool = False
  full_prime: bool = False
  flags: dict[str, bool] = field(default_factory=dict)

  def flag(self, key: str) -> bool:
    return self.flags.get(key, False)


class ParamsReader:
  """Values and context for the bridge, re-read only when their files changed. Not thread safe."""

  def __init__(self, params: Any) -> None:
    self.params = params
    self.ctx = ParamsContext()
    self.values: dict[str, Value | None] = {}
    self._watch = Watch(params, KEYS + FLAGS + CONTEXT_KEYS)

  def refresh(self) -> bool:
    """True when anything the settings or their rules depend on changed."""
    changed = self._watch.poll()
    changed |= {s.key for s in SETTINGS if changed.intersection(s.also)}
    params, ctx = self.params, self.ctx
    for key in changed:
      if key in BY_KEY:
        self.values[key] = read(params, BY_KEY[key])
        if type(self.values[key]) is bool:
          ctx.flags[key] = bool(self.values[key])
        else:
          ctx.flags.pop(key, None)
      elif key in FLAGS:
        ctx.flags[key] = params.get_bool(key)
    if "CarParamsPersistent" in changed:
      ctx.CP = self._car_params()
    if changed:
      ctx.offroad, ctx.engaged = drive_state(params)
      ctx.parked = params.get("OniqParked") is True  # parked.py
      ctx.release = params.get_bool("IsReleaseBranch")
      prime = params.get("PrimeType")
      ctx.full_prime = isinstance(prime, int) and prime > 0 and prime != 2  # ui/lib/prime_state.py is_full_prime
      ctx.has_long = ctx.CP is not None and (ctx.flag("AlphaLongitudinalEnabled") if ctx.CP.alphaLongitudinalAvailable
                                             else ctx.CP.openpilotLongitudinalControl)  # ui_state.update_params
    return bool(changed)

  def _car_params(self) -> Any:
    from opendbc.car.structs import car
    from openpilot.cereal import messaging
    raw = self.params.get("CarParamsPersistent")
    try:
      return messaging.log_from_bytes(raw, car.CarParams) if raw else None
    except Exception:
      return None


def item(setting: Setting, ctx: Context, value: Value | None, tr=lambda text: text) -> dict[str, Any]:
  """What the app needs to draw one setting, in the language tr gives."""
  description, applies = tr(setting.phone_description or setting.description), tr(setting.applies)
  out: dict[str, Any] = {"key": setting.key, "kind": setting.kind, "section": tr(setting.section), "title": tr(setting.title).replace("\n", " "),
                         "description": description, "value": value, "applies": "" if applies in description else applies}
  if setting.kind == "choice" and setting.options is not None:
    options = setting.options(ctx)
    out["options"] = [{"value": option, "label": tr(label).replace("\n", " ")} for option, label in options]
    if value is not None and not any(same(value, option) for option, _ in options):
      nearest = min(out["options"], key=lambda option: abs(option["value"] - value))["label"]  # what the comma shows for a speed
      out["valueText"] = offset_label(value) if setting.key == OFFSET_PARAM else nearest
  if setting.confirm:
    out["confirm"] = tr(setting.confirm)
  if (blocked := setting.phone_blocked(ctx)) is not None:
    out["blocked"] = tr(blocked)
  return out


def items(reader: ParamsReader, tr=lambda text: text) -> list[dict[str, Any]]:
  return [item(s, reader.ctx, reader.values.get(s.key), tr) for s in SETTINGS if s.visible(reader.ctx)]
