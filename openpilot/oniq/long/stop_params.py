"""Read optional longitudinal settings once per planner, without enabling them on a bad read."""
from pathlib import Path

from openpilot.common.swaglog import cloudlog


def stop_feature_enabled(key: str, params=None) -> bool:
  try:
    if params is None:
      from openpilot.common.params import Params
      params = Params()
    params.check_key(key)
    # get_bool maps corrupt data, missing files and read failures to False. Read one
    # atomic Params file snapshot and check for trailing bytes as well.
    with Path(params.get_param_path(key)).open("rb") as f:
      raw = f.read(2)
    if raw not in (b"0", b"1"):
      raise ValueError("invalid boolean encoding")
    return raw == b"1"
  except Exception as exc:
    cloudlog.warning(f"{key} disabled for this drive, Params read failed ({type(exc).__name__}): {exc}")
    return False
