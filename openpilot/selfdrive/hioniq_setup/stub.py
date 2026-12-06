"""A Mac stand-in for the device: the setup app over an in-memory params dict, for the phone screenshots.

  python -m openpilot.selfdrive.hioniq_setup.stub --host 0.0.0.0 --port 8766 --token <t> [--onroad]

The car list is the committed fixture of this fork's opendbc names. Nothing leaves the process; stop it with ^C.
"""
from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any

from aiohttp import web

from openpilot.selfdrive.hioniq_setup.app import make_app
from openpilot.common.params import ParamKeyType
from openpilot.selfdrive.hioniq_setup.cars import SUPPORTED_CARS_KEYS, cached
from openpilot.selfdrive.hioniq_setup.intro import PRESET_NAMES, preset_writes

FIXTURE = Path(__file__).parent / "tests" / "fixtures" / "supported_cars.json"


# The keys put_typed writes, with their params_keys.h type (test_real_params checks these against the real table).
TYPES = {key: ParamKeyType.INT for name in PRESET_NAMES for key, _, _ in preset_writes(name)}


class MemoryParams:
  """The Params calls the app makes, over a dict."""

  def __init__(self, values: dict[str, Any] | None = None) -> None:
    self.values: dict[str, Any] = dict(values or {})

  def get(self, key: str) -> Any:
    return self.values.get(key)

  def remove(self, key: str) -> None:
    self.values.pop(key, None)

  def get_type(self, key: str) -> ParamKeyType:
    return TYPES[key]

  def get_param_path(self, key: str) -> str:
    """A path that exists exactly when the key is set, which is all the app asks of it."""
    return os.devnull if key in self.values else os.path.join(os.devnull, key)

  def get_bool(self, key: str) -> bool:
    return bool(self.values.get(key))

  def put(self, key: str, value: Any) -> None:
    self.values[key] = value

  def put_int(self, key: str, value: int) -> None:
    self.values[key] = int(value)

  def put_bool(self, key: str, value: bool) -> None:
    self.values[key] = bool(value)


class MemoryRecord:
  """The done record, in memory."""

  def __init__(self, done: bool = False) -> None:
    self.is_done = done

  def done(self) -> bool:
    return self.is_done

  def mark(self) -> None:
    self.is_done = True


def seeded_params(names: list[str], onroad: bool = False) -> MemoryParams:
  """Params as a fresh device has them: the car lists written, no car chosen, English, the window open."""
  values: dict[str, Any] = dict.fromkeys(SUPPORTED_CARS_KEYS, "")
  values["SupportedCars"] = "\n".join(names) + "\n"
  values.update(CarSelected3="MOCK", CanfdHDA2=0, LanguageSetting="en", IsOnroad=onroad, HioniqSetupOpen=True)
  return MemoryParams(values)


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
  parser.add_argument("--host", default="127.0.0.1")
  parser.add_argument("--port", type=int, default=8766)
  parser.add_argument("--token", required=True)
  parser.add_argument("--onroad", action="store_true", help="simulate an onroad device")
  parser.add_argument("--done", action="store_true", help="answer as a device already set up (410)")
  args = parser.parse_args()
  params = seeded_params(json.loads(FIXTURE.read_text()), args.onroad)
  app = make_app(params, cached(params), time.monotonic,
                 lambda reason: print(f"stub: window closed ({reason}); state {params.values}"), args.token,
                 MemoryRecord(args.done))
  web.run_app(app, host=args.host, port=args.port, access_log=None)


if __name__ == "__main__":
  main()
