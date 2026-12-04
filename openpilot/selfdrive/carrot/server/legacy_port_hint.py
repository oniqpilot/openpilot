"""Static "the web moved" page on the old web port, for old bookmarks and paired phones.

It reads nothing from the request: every path and query gets the same bytes, only GET/HEAD
are answered, and the link is filled in by the browser from its own address bar.
remove after 2027.03 (≈ two Release builds after 4561 ships) (the release notes carry the same note)
"""
import logging

from aiohttp import web

from openpilot.selfdrive.carrot.web_port import LEGACY_WEB_PORT, WEB_PORT

log = logging.getLogger("carrot_server")

def hint_page(port: int = WEB_PORT) -> bytes:
  return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>오닉파일럿 · 웹 주소가 바뀌었어요</title>
<style>body{{font:18px/1.6 system-ui,sans-serif;margin:0;padding:32px 20px;background:#0f1216;color:#f2f4f7}}
main{{max-width:30em;margin:0 auto}}a{{color:#7cc4ff;word-break:break-all}}h1{{font-size:1.4em}}p.en{{color:#9aa4b0;font-size:.9em}}</style>
</head><body><main>
<h1>웹 주소가 바뀌었어요</h1>
<p>오닉파일럿 웹은 이제 포트 {port}번에서 열려요. 아래 주소로 들어가 주세요.</p>
<p><a id="go" href="#">이 장치의 포트 {port}번 웹 열기</a></p>
<p>휴대폰 아이온뷰를 쓰고 있다면 아이온뷰에서 다시 연결해 주세요. 기기 화면의 QR을 다시 찍으면 돼요.</p>
<p class="en">The web address has changed. ONIQPILOT web now runs on port {port}.
Open the link above, or reconnect from IonView by scanning the QR on the device.</p>
</main><script>
(function(){{var a=document.getElementById("go");a.href="http://"+location.hostname+":{port}/";a.textContent=a.href}})()
</script></body></html>
""".encode()

_HEADERS = {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def hint_app(port: int = WEB_PORT) -> web.Application:
  body = hint_page(port)

  async def hint(_request: web.Request) -> web.Response:
    return web.Response(body=body, headers=_HEADERS)

  app = web.Application()
  app.router.add_get("/{tail:.*}", hint)  # GET and HEAD only; every other method is 405
  return app


def install_legacy_hint(app: web.Application, host: str, port: int, hint_port: int = LEGACY_WEB_PORT) -> None:
  """Serve the hint beside `app` for as long as it runs. A busy hint port never stops the real web."""
  if port == hint_port:
    return

  async def context(_app: web.Application):
    runner = web.AppRunner(hint_app(port), access_log=None)
    await runner.setup()
    try:
      await web.TCPSite(runner, host, hint_port).start()
    except OSError as error:
      log.warning("[carrot_server] legacy port %s hint not started: %s", hint_port, error)
    yield
    await runner.cleanup()

  app.cleanup_ctx.append(context)
