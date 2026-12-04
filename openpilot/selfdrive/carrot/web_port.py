"""Carrot web ports, read from web_port.env (the same file the launch scripts source)."""
import re
from pathlib import Path

ENV_PATH = Path(__file__).with_name("web_port.env")
_LINE = re.compile(r"^(CARROT_WEB_PORT|CARROT_WEB_LEGACY_PORT)=([0-9]{1,5})$")


def load(path: Path = ENV_PATH) -> tuple[int, int]:
  values = {}
  for line in path.read_text(encoding="utf-8").splitlines():
    match = _LINE.match(line.strip())
    if match:
      values[match.group(1)] = int(match.group(2))
  if set(values) != {"CARROT_WEB_PORT", "CARROT_WEB_LEGACY_PORT"} or not all(0 < v < 65536 for v in values.values()):
    raise ValueError(f"{path} must define CARROT_WEB_PORT and CARROT_WEB_LEGACY_PORT as ports")
  return values["CARROT_WEB_PORT"], values["CARROT_WEB_LEGACY_PORT"]


WEB_PORT, LEGACY_WEB_PORT = load()


def serving_port(requested: int) -> int:
  """A watchdog that survived an update still asks for the old port; serve the new one and let the hint take the old."""
  return WEB_PORT if requested == LEGACY_WEB_PORT else requested
