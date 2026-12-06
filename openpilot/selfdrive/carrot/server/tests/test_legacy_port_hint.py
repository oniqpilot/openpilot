"""The old web port only tells old bookmarks and paired phones that the web moved to the new port."""
import socket

import pytest
from aiohttp import ClientSession, web

from openpilot.selfdrive.carrot.server.legacy_port_hint import hint_app, hint_page, install_legacy_hint
from openpilot.selfdrive.carrot.web_port import LEGACY_WEB_PORT, WEB_PORT


def free_port():
  with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    return s.getsockname()[1]


async def pong(request):
  return web.Response(text="pong")


async def serve(app, port):
  runner = web.AppRunner(app)
  await runner.setup()
  await web.TCPSite(runner, "127.0.0.1", port).start()
  return runner


def test_the_page_is_korean_first_and_points_at_the_new_port():
  text = hint_page().decode("utf-8")
  assert text.index("웹 주소가 바뀌었어요") < text.index("The web address has changed")
  assert f":{WEB_PORT}" in text and "하이오닉에서 다시 연결" in text
  assert "location.hostname" in text  # the link is filled by the browser, never echoed from the Host header
  assert "remove after" not in text  # the note is for maintainers, not drivers
  assert text.count("<script") == 1 and "src=" not in text and "fetch(" not in text


@pytest.mark.asyncio
async def test_every_path_returns_the_same_static_bytes_and_nothing_can_write():
  port = free_port()
  runner = await serve(hint_app(), port)
  try:
    async with ClientSession() as http:
      base = f"http://127.0.0.1:{port}"
      bodies = set()
      for path in ("/", "/index.html", "/api/params/set?x=1", "/xiaoge/", "/../etc/passwd", "/a/b/c?d=e#f", "/%00"):
        async with http.get(base + path) as response:
          assert response.status == 200
          assert response.headers["Content-Type"].startswith("text/html")
          assert response.headers["Cache-Control"] == "no-store"
          bodies.add(await response.read())
      async with http.get(base + "/", headers={"Host": "evil.example:1"}) as response:
        bodies.add(await response.read())
      assert bodies == {hint_page()}
      async with http.head(base + "/anything") as response:
        assert response.status == 200
      for method in ("post", "put", "delete", "patch"):
        async with getattr(http, method)(base + "/api/params", data=b"x") as response:
          assert response.status == 405
      async with http.post(base + "/", data=b"x" * 100000) as response:
        assert response.status in (405, 413)
  finally:
    await runner.cleanup()


@pytest.mark.asyncio
async def test_main_app_serves_beside_the_hint_and_a_busy_hint_port_is_not_fatal():
  main_port, hint_port = free_port(), free_port()
  while hint_port == main_port or hint_port == WEB_PORT:
    hint_port = free_port()
  assert main_port != WEB_PORT
  main = web.Application()
  main.router.add_get("/ping", pong)
  install_legacy_hint(main, "127.0.0.1", main_port, hint_port=hint_port)
  runner = await serve(main, main_port)
  try:
    async with ClientSession() as http:
      async with http.get(f"http://127.0.0.1:{main_port}/ping") as response:
        assert await response.text() == "pong"
      async with http.get(f"http://127.0.0.1:{hint_port}/ping") as response:
        html = await response.text()
        assert html.encode() == hint_page(main_port)
        assert f'location.hostname+":{main_port}/"' in html
        assert f'포트 {main_port}번' in html
  finally:
    await runner.cleanup()
  # the hint port goes away with the server
  with socket.socket() as s:
    assert s.connect_ex(("127.0.0.1", hint_port)) != 0

  busy = socket.socket()
  busy.bind(("127.0.0.1", 0))
  busy.listen()
  main = web.Application()
  main.router.add_get("/ping", pong)
  install_legacy_hint(main, "127.0.0.1", main_port, hint_port=busy.getsockname()[1])
  runner = await serve(main, main_port)
  try:
    async with ClientSession() as http, http.get(f"http://127.0.0.1:{main_port}/ping") as response:
      assert await response.text() == "pong"
  finally:
    await runner.cleanup()
    busy.close()


def test_no_hint_when_the_main_server_already_uses_the_old_port():
  app = web.Application()
  install_legacy_hint(app, "127.0.0.1", LEGACY_WEB_PORT)
  assert not app.cleanup_ctx
