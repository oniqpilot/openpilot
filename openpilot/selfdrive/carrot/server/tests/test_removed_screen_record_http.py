import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from openpilot.selfdrive.carrot.server.features import register_all
from openpilot.selfdrive.carrot.server.features.tools import routes as tools_routes


# Full feature registration starts the existing device-network refresh task.
pytestmark = [
  pytest.mark.filterwarnings("ignore:It is recommended to use web.AppKey instances for keys"),
  pytest.mark.filterwarnings("ignore:Changing state of started or joined application is deprecated:DeprecationWarning"),
]


@pytest.fixture
def app():
  application = web.Application()
  register_all(application)
  return application


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path"), [
  ("GET", "videos"),
  ("GET", "thumbnail/old-video"),
  ("GET", "video/old-video"),
  ("GET", "download/old-video"),
  ("GET", "info/old-video"),
  ("DELETE", "video/old-video"),
])
async def test_retired_screen_record_routes_return_not_found(app, method, path):
  assert all(not route.resource.canonical.startswith("/api/screenrecord/") for route in app.router.routes())
  async with TestClient(TestServer(app)) as client:
    async with client.request(method, f"/api/screenrecord/{path}") as response:
      assert response.status == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["record_start", "record_stop", "delete_all_videos"])
async def test_tools_start_rejects_legacy_record_actions_before_queueing(app, monkeypatch, action):
  queued = []
  monkeypatch.setattr(tools_routes, "start_job", queued.append)
  async with TestClient(TestServer(app)) as client:
    async with client.post("/api/tools/start", json={"action": action}) as response:
      assert response.status == 400
  assert queued == []
