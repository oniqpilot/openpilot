import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from aiohttp.test_utils import TestClient, TestServer

from openpilot.selfdrive.ionview_setup.app import WINDOW, make_app
from openpilot.selfdrive.ionview_setup.cars import cached
from openpilot.selfdrive.ionview_setup.stub import MemoryParams, MemoryRecord, seeded_params

TOKEN = "t0ken-for-tests"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
FIXTURE_NAMES: list[str] = json.loads((Path(__file__).parent / "fixtures" / "supported_cars.json").read_text())

HKG = "Hyundai Sonata 2020"
OTHER = "Toyota Corolla 2020"
MODEL_X = "Tesla Model X (with HW4) 2024"
SMALL_LIST = [HKG, "Kia EV6 2022", "Genesis G80 2018", OTHER, MODEL_X]
GOOD = {"language": "main_ko", "car": HKG, "hda": 1, "preset": "camera_long"}
PRESET_KEYS = ["HyundaiCameraSCC", "SpeedFromPCM", "DriverMonitoringMode", "EnableRadarTracks", "EnableCornerRadar",
               "AutoCruiseControl", "AutoEngage"]
WRITTEN = ["LanguageSetting", "CarSelected3", "CanfdHDA2", *PRESET_KEYS]


class Clock:
  def __init__(self) -> None:
    self.now = 1000.0

  def __call__(self) -> float:
    return self.now


class Rig:
  def __init__(self, names: list[str] | None = None, onroad: bool = False, params: MemoryParams | None = None,
               record: MemoryRecord | None = None) -> None:
    self.params = params if params is not None else seeded_params(SMALL_LIST if names is None else names, onroad)
    self.clock = Clock()
    self.closed: list[str] = []
    self.record = record if record is not None else MemoryRecord()
    self.app = make_app(self.params, cached(self.params, lambda name: name != MODEL_X), self.clock, self.closed.append, TOKEN,
                        self.record)
    self.window = self.app[WINDOW]
    self.loop = asyncio.new_event_loop()

  def __del__(self) -> None:
    self.loop.close()

  def snapshot(self) -> dict[str, Any]:
    return dict(self.params.values)

  def run(self, scenario: Callable[[TestClient], Awaitable[Any]]) -> Any:
    async def go() -> Any:
      async with TestClient(TestServer(self.app)) as client:
        return await scenario(client)
    return self.loop.run_until_complete(go())

  def request(self, method: str, path: str, headers: dict[str, str] | None = AUTH, **kwargs: Any) -> tuple[int, Any]:
    async def scenario(client: TestClient) -> tuple[int, Any]:
      async with client.request(method, path, headers=headers, **kwargs) as response:
        text = await response.text()
        return response.status, (json.loads(text) if response.content_type == "application/json" else text)
    return self.run(scenario)

  def apply(self, body: Any = GOOD, **kwargs: Any) -> tuple[int, Any]:
    return self.request("POST", "/setup/apply", json=body, **kwargs)
