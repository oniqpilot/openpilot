"""Reading, watching and changing the registered settings. The only place a phone's change is written.

change() refuses anything outside the registry, its rules, its values, or based on a value that is no longer stored.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

from openpilot.oniq.settings.registry import (BAD_VALUE, BY_KEY, FLAGS, NOT_AVAILABLE, NOT_SAVED, SETTINGS, STALE, Context, Setting, Value,
                                              offset_label)
from openpilot.oniq.long.road_speed_limit import OFFSET_PARAM

MAX_TEXT = 100
KEYS = tuple(BY_KEY)


def same(a: Any, b: Any) -> bool:
  return type(a) is type(b) and a == b  # True is not 1


def read(params: Any, setting: Setting) -> Value | None:
  """The stored value, the default when unset, None when it is not a value this setting can have."""
  value = params.get(setting.key, return_default=True)
  if setting.kind == "text":
    return value if isinstance(value, str) else "" if value is None else None
  if setting.kind == "choice" and not setting.key.startswith("OniqUpdate"):
    return value if type(value) is int else None
  return value if type(value) is bool else False if value is None else None


def valid(setting: Setting, ctx: Context, value: Any) -> bool:
  if setting.kind == "bool":
    return type(value) is bool
  if setting.kind == "choice":
    return setting.options is not None and any(same(value, option) for option, _ in setting.options(ctx))
  return type(value) is str and len(value) <= MAX_TEXT and value.isascii() and (value == "" or value.isprintable()) and value == value.strip()


def put(params: Any, setting: Setting, value: Value) -> None:
  """Write a value and what it clears, on disk before this returns. No checks: for the comma's own pages."""
  if setting.kind == "text" and value == "":
    params.remove(setting.key)
  else:
    params.put(setting.key, value, block=True)
  for key in setting.clears:
    params.put_bool(key, False, block=True)


def change(params: Any, ctx: Context, key: Any, value: Any, base: Any) -> str | None:
  """A phone's change: None when stored, else the reason for the user.

  base is the value the phone last got from the car. A comma page in another process can still write between the check
  and the put, a gap of one file read; both sides then show what ended up stored.
  """
  setting = BY_KEY.get(key) if isinstance(key, str) else None
  if setting is None or not setting.visible(ctx):
    return NOT_AVAILABLE
  if (blocked := setting.phone_blocked(ctx)) is not None:
    return blocked
  if not valid(setting, ctx, value):
    return BAD_VALUE
  stored = read(params, setting)
  if not same(stored, base):
    return STALE
  if not same(stored, value):
    put(params, setting, value)
    # The car may have been turned on while the file was being written. Looked at after the write, so none slips through.
    if ctx.offroad and params.get("IsOffroad") is not True and (blocked := setting.phone_blocked(ParamsContext(CP=ctx.CP, flags=ctx.flags))) is not None:
      put(params, setting, stored)
      return blocked
    if not same(read(params, setting), value):  # Params drops a write error
      return NOT_SAVED
  return None


class Watch:
  """Notices changes of param files by their stamps, so an unchanged file is never read. poll() returns the changed keys."""

  def __init__(self, params: Any, keys: tuple[str, ...]) -> None:
    self._paths = {key: params.get_param_path(key) for key in keys}
    self._stamps: dict[str, tuple[int, int, int] | None] = {}

  @staticmethod
  def _stamp(path: str) -> tuple[int, int, int] | None:
    try:
      st = os.stat(path)
    except OSError:
      return None
    return st.st_ino, st.st_mtime_ns, st.st_size

  def poll(self) -> set[str]:
    stamps = {key: self._stamp(path) for key, path in self._paths.items()}
    changed = {key for key, stamp in stamps.items() if key not in self._stamps or self._stamps[key] != stamp}
    self._stamps = stamps
    return changed


CONTEXT_KEYS = ("IsOffroad", "IsEngaged", "CarParamsPersistent", "IsReleaseBranch", "PrimeType")


@dataclass
class ParamsContext:
  """The rules' inputs from params alone, for a process without the UI's state. Unknown reads as driving, not as parked."""
  offroad: bool = False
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
      ctx.offroad = params.get("IsOffroad") is True
      ctx.engaged = not ctx.offroad and params.get("IsEngaged") is not False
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
