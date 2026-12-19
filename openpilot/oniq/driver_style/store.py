"""Import a reviewed profile locally while detached, or remove it. Only the private display key can be changed."""
import argparse
import json
import sys

from openpilot.oniq.driver_style.reference import KEY, DriverReference, decode, load_reference


def save(params, record: DriverReference | None) -> None:
  if record is not None:
    data = json.dumps(record.as_record(), allow_nan=False, separators=(",", ":")).encode()
    if decode(data) != record:
      raise ValueError("invalid private driving reference")
  if params.get_bool("IsOffroad") is not True:
    raise RuntimeError("requires offroad state")
  if record is None:
    params.remove(KEY)
    if params.get(KEY) is not None:
      raise OSError("could not remove reference")
  else:
    params.put(KEY, data, block=True)
    if load_reference(params) != record:
      raise OSError("could not confirm stored reference")


def main():
  from openpilot.common.params import Params
  options = argparse.ArgumentParser(description=__doc__)
  action = options.add_mutually_exclusive_group(required=True)
  action.add_argument("--import-stdin", action="store_true")
  action.add_argument("--remove", action="store_true")
  args = options.parse_args()
  record = None
  if not args.remove:
    record = decode(sys.stdin.buffer.read(1025))
    if record is None:
      options.error("invalid reference")
  save(Params(), record)


if __name__ == "__main__":
  main()
