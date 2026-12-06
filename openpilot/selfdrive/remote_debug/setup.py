"""Local owner setup origin. Provision TLS and hostname before starting this service."""
from __future__ import annotations

import asyncio
import hmac
from pathlib import Path
import re
import resource
import secrets
import ssl
import time

from aiohttp import web

from openpilot.selfdrive.remote_debug.config import SETUP as ROOT, load_setup
ASSETS = Path(__file__).parent
COOKIE = '__Host-remote_debug'
CSRF = '__Host-remote_debug_csrf'
CSRF_FORMAT = re.compile(r'[A-Za-z0-9_-]{43}')


def manager_request(command, **data):
  from openpilot.selfdrive.remote_debug.protocol import request
  return request(command, **data)


def create_app(authority: str, command=manager_request) -> web.Application:
  if not re.fullmatch(r'[a-z0-9][a-z0-9.-]*(?::[0-9]{1,5})?', authority):
    raise ValueError('invalid provisioned authority')
  origin = 'https://' + authority
  last_challenge = -float('inf')

  def response(payload, status=200):
    return web.json_response(payload, status=status)

  @web.middleware
  async def guard(request, handler):
    headers = {'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
               'X-Content-Type-Options': 'nosniff', 'Strict-Transport-Security': 'max-age=31536000',
               'Content-Security-Policy': ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; " +
                                            "frame-ancestors 'none'; form-action 'self'; base-uri 'none'")}
    navigation = (request.method == 'GET' and request.path == '/'
                  and request.headers.get('Sec-Fetch-Mode') == 'navigate'
                  and request.headers.get('Sec-Fetch-Dest') == 'document')
    if request.scheme != 'https' or request.headers.getall('Host', []) != [authority]:
      result = response({'ok': False, 'reason': 'origin'}, 403)
    elif not navigation and request.headers.get('Sec-Fetch-Site') in ('cross-site', 'same-site'):
      result = response({'ok': False, 'reason': 'origin'}, 403)
    elif request.method == 'POST' and (
      request.headers.getall('Origin', []) != [origin] or not request.cookies.get(CSRF)
      or not request.cookies[CSRF].isascii()
      or len(request.headers.getall('X-CSRF-Token', [])) != 1
      or not request.headers['X-CSRF-Token'].isascii()
      or not hmac.compare_digest(request.cookies[CSRF], request.headers['X-CSRF-Token'])
    ):
      result = response({'ok': False, 'reason': 'csrf'}, 403)
    else:
      try:
        result = await handler(request)
      except (OSError, RuntimeError, TimeoutError):
        result = response({'ok': False, 'reason': 'unavailable'}, 503)
    result.headers.update(headers)
    return result

  async def page(request):
    return web.FileResponse(ASSETS / 'setup.html')

  async def bootstrap(request):
    csrf = request.cookies.get(CSRF, '')
    if CSRF_FORMAT.fullmatch(csrf):
      return response({'csrf': csrf})
    csrf = secrets.token_urlsafe(32)
    result = response({'csrf': csrf})
    result.set_cookie(CSRF, csrf, secure=True, httponly=True, samesite='Strict', path='/')
    return result

  async def status(request):
    token = request.cookies.get(COOKIE)
    if not token:
      return response({'ok': False, 'reason': 'approval'}, 401)
    return response(await asyncio.to_thread(command, 'status', token=token))

  async def api(request):
    nonlocal last_challenge
    action = request.match_info.route.name
    if request.content_type != 'application/json':
      return response({'ok': False, 'reason': 'json'}, 415)
    try:
      body = await request.json()
      if not isinstance(body, dict):
        raise ValueError
    except (ValueError, web.HTTPRequestEntityTooLarge):
      return response({'ok': False, 'reason': 'body'}, 400)
    if action == 'challenge':
      if time.monotonic() - last_challenge < 10:
        return response({'ok': False, 'reason': 'rate'}, 429)
      last_challenge = time.monotonic()
      return response(await asyncio.to_thread(command, 'challenge'))
    if action == 'claim':
      challenge = body.get('challenge')
      if not isinstance(challenge, str) or not 1 <= len(challenge) <= 256:
        return response({'ok': False, 'reason': 'challenge'}, 400)
      value = await asyncio.to_thread(command, 'claim', challenge=challenge)
      token = value.pop('token', None)
      result = response(value)
      if token and value.get('ok'):
        result.set_cookie(COOKIE, token, secure=True, httponly=True, samesite='Strict', path='/')
      return result
    token = request.cookies.get(COOKIE)
    if not token:
      return response({'ok': False, 'reason': 'approval'}, 401)
    data = {'token': token}
    if action == 'connect':
      key = body.pop('key', None)
      if not isinstance(key, str) or not 1 <= len(key) <= 512 or any(c.isspace() for c in key):
        return response({'ok': False, 'reason': 'key'}, 400)
      data['key'] = key
    try:
      value = await asyncio.to_thread(command, action, **data)
    finally:
      data.clear()
      body.clear()
    return response(value)

  app = web.Application(middlewares=[guard], client_max_size=2048)
  app.router.add_get('/', page)
  app.router.add_get('/bootstrap', bootstrap)
  app.router.add_get('/api/remote_debug/status', status)
  for name in ('setup.js', 'setup.css'):
    async def asset(request, name=name):
      return web.FileResponse(ASSETS / name)
    app.router.add_get('/' + name, asset)
  for action in ('challenge', 'claim', 'status', 'install', 'cancel', 'connect', 'stop', 'remove'):
    app.router.add_post('/api/remote_debug/' + action, api, name=action)
  return app


def main():
  resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
  try:
    config = load_setup()
  except (OSError, ValueError, KeyError, AttributeError, TypeError):
    return
  context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
  context.minimum_version = ssl.TLSVersion.TLSv1_2
  context.load_cert_chain(ROOT / 'cert.pem', ROOT / 'key.pem')
  # No access logger can record credential submission metadata.
  web.run_app(create_app(config['authority']), host=config['bind'], port=config['port'],
              ssl_context=context, access_log=None, print=None)


if __name__ == '__main__':
  main()
