import json
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from openpilot.common.basedir import BASEDIR


STOCK_MANIFEST = "openpilot/system/hardware/comma/agnos.json"
MODEL_PATH = "/sys/firmware/devicetree/base/model"


def copy_launch_env(tmp_path, model):
  model_file = tmp_path / "model"
  model_file.write_bytes(model)
  source = (Path(BASEDIR) / "launch_env.sh").read_text()
  (tmp_path / "launch_env.sh").write_text(source.replace(MODEL_PATH, str(model_file)))
  return model_file


@pytest.mark.parametrize(("model", "version", "manifest"), [
  (b"comma mici\0", "19.9", STOCK_MANIFEST),
  (b"comma c3\0", "19.8-carrot-bt1", ""),
  (b"comma tici\0", "19.8-carrot-bt1", ""),
  (b"comma tizi\0", "19.8-carrot-bt1", ""),
])
def test_launch_selects_expected_agnos(tmp_path, model, version, manifest):
  copy_launch_env(tmp_path, model)
  config = subprocess.check_output([
    "bash", "-c", 'unset AGNOS_VERSION; source launch_env.sh; printf "%s\n%s" "$AGNOS_VERSION" "$AGNOS_MANIFEST_PATH"',
  ], cwd=tmp_path, text=True)
  assert config == f"{version}\n{manifest}"


def test_mici_stock_manifest_loads(tmp_path):
  from openpilot.system.hardware.tici.agnos import manifest_download_urls

  copy_launch_env(tmp_path, b"comma mici\0")
  selected = subprocess.check_output(
    ["bash", "-c", 'source launch_env.sh && printf "%s" "$AGNOS_MANIFEST_PATH"'],
    cwd=tmp_path, text=True,
  )
  repo = Path(BASEDIR).resolve()
  manifest = repo / selected
  assert manifest.resolve() == repo / "openpilot/common/hardware/comma/agnos.json"
  assert manifest_download_urls(manifest)

  partitions = json.loads(manifest.read_text(encoding="utf-8"))
  for partition in partitions:
    assets = [partition]
    if "alt" in partition:
      assets.append(partition["alt"])
    for asset in assets:
      assert asset["url"].startswith("https://")
      assert re.fullmatch(r"[0-9a-f]{64}", asset["hash"])
      assert isinstance(asset["size"], int) and asset["size"] > 0


@pytest.mark.parametrize("version", ["19.9", "19.8"])
def test_mici_first_boot_uses_stock_agnos(tmp_path, version):
  model_file = copy_launch_env(tmp_path, b"comma mici\0")
  installed_version = tmp_path / "VERSION"
  installed_version.write_text(version)
  launcher = (Path(BASEDIR) / "launch_chffrplus.sh").read_text()
  agnos_init = launcher.split("function agnos_init {", 1)[1].split("function start_carrot_recovery", 1)[0]
  agnos_init = agnos_init.replace(MODEL_PATH, str(model_file)).replace("/VERSION", str(installed_version))
  timing = (Path(BASEDIR) / "scripts/launch_timing.sh").read_text()
  result = subprocess.run(["bash", "-c", timing + f"""
source launch_env.sh
DIR="$PWD"
export AGNOS_UPDATE_CONFIRMATION_FILE="$PWD/update-confirmed"
sudo() {{ :; }}
python3() {{ printf '%s\n' "$3"; exit 17; }}
function agnos_init {{{agnos_init}
agnos_init
"""], cwd=tmp_path, capture_output=True, text=True)
  if version == "19.9":
    assert result.returncode == 0
    assert result.stdout == ""
  else:
    assert result.returncode == 17
    assert result.stdout.splitlines()[-1] == str(tmp_path / STOCK_MANIFEST)


@pytest.mark.parametrize("version", ["19.9", "19.8"])
def test_staged_mici_update_uses_stock_agnos(tmp_path, monkeypatch, mocker, version):
  from openpilot.system.hardware.tici import agnos
  from openpilot.system.updated import updated

  copy_launch_env(tmp_path, b"comma mici\0")
  monkeypatch.setattr(updated, "OVERLAY_MERGED", str(tmp_path))
  monkeypatch.setattr(updated, "HARDWARE", SimpleNamespace(get_os_version=lambda: version))
  mocker.patch.object(updated, "set_consistent_flag")
  mocker.patch.object(updated, "set_offroad_alert")
  monkeypatch.setattr(agnos, "get_target_slot_number", lambda: 1)
  flash = mocker.patch.object(agnos, "flash_agnos_update")

  updated.handle_agnos_update()

  if version == "19.9":
    flash.assert_not_called()
    updated.set_consistent_flag.assert_not_called()
  else:
    flash.assert_called_once_with(str(tmp_path / STOCK_MANIFEST), 1, updated.cloudlog)
