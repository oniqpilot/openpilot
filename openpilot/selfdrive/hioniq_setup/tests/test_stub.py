import asyncio
import json
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from openpilot.selfdrive.carrot.server.services import link_check, param_changes
from openpilot.selfdrive.hioniq_setup import stub


def test_standalone_stub_apply_uses_temporary_lock_and_history(monkeypatch, tmp_path):
  monkeypatch.delenv("CARROT_DATA_DIR", raising=False)
  # The default Mac data path cannot be created. A regular file also makes this
  # deterministic on test hosts whose user can write /data.
  blocked = tmp_path / "unwritable-state"
  blocked.write_text("not a directory")
  monkeypatch.setattr(link_check, "CARROT_STATE_DIR", str(blocked))
  monkeypatch.setattr(param_changes, "CARROT_PARAM_CHANGES_PATH", str(blocked / "history.jsonl"))
  monkeypatch.setattr("sys.argv", ["stub", "--token", "stub-test-token"])
  used_directories = []

  def run_app(app, **kwargs):
    assert kwargs == {"host": "127.0.0.1", "port": 8766, "access_log": None}
    directory = Path(link_check.CARROT_STATE_DIR)
    used_directories.append(directory)
    assert directory != blocked and directory.is_dir()

    async def apply():
      async with TestClient(TestServer(app)) as client:
        response = await client.post("/setup/apply", headers={"Authorization": "Bearer stub-test-token"}, json={
          "language": "main_ko", "car": "Hyundai Ioniq 9", "hda": 1, "preset": "radar_long",
        })
        assert response.status == 200, await response.text()
        assert (await response.json())["ok"]

    asyncio.run(apply())
    assert (directory / ".connection_settings.lock").is_file()
    records = [json.loads(line) for line in Path(param_changes.CARROT_PARAM_CHANGES_PATH).read_text().splitlines()]
    assert any(record["name"] == "CarSelected3" and record["next"] == "Hyundai Ioniq 9" for record in records)
    assert param_changes.verify_param_changes()["valid"]

  monkeypatch.setattr(stub.web, "run_app", run_app)
  stub.main()

  assert len(used_directories) == 1
  assert not used_directories[0].exists()
  assert link_check.CARROT_STATE_DIR == str(blocked)
  assert param_changes.CARROT_PARAM_CHANGES_PATH == str(blocked / "history.jsonl")
