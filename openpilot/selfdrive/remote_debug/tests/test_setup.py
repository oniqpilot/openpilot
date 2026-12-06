import asyncio
import ssl
import subprocess

from aiohttp import CookieJar
from aiohttp.test_utils import TestClient, TestServer

from openpilot.selfdrive.remote_debug.setup import create_app, COOKIE, CSRF


def test_origin_pairing_and_key(tmp_path):
  cert, key = tmp_path / 'cert.pem', tmp_path / 'key.pem'
  subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', str(key), '-out', str(cert),
                  '-days', '1', '-subj', '/CN=localhost'], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
  context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
  context.load_cert_chain(cert, key)
  calls = []

  def command(name, **data):
    calls.append((name, data))
    if name == 'challenge':
      return {'ok': True, 'challenge': 'opaque', 'code': '123456'}
    if name == 'claim':
      return {'ok': True, 'token': 'private-token'}
    return {'ok': True, 'state': 'connected'}

  async def run():
    app = create_app('localhost', command)
    server = TestServer(app, scheme='https')
    await server.start_server(ssl=context)
    async with TestClient(server, cookie_jar=CookieJar(unsafe=True)) as client:
      host = {'Host': 'localhost'}
      for site in ('cross-site', 'same-site', 'none'):
        navigation = {**host, 'Sec-Fetch-Site': site, 'Sec-Fetch-Mode': 'navigate', 'Sec-Fetch-Dest': 'document'}
        result = await client.get('/', headers=navigation, ssl=False)
        assert result.status == 200
        result = await client.get('/bootstrap', headers={**navigation, 'Sec-Fetch-Site': 'cross-site'}, ssl=False)
        assert result.status == 403
      bootstrap = await client.get('/bootstrap', headers=host, ssl=False)
      csrf = (await bootstrap.json())['csrf']
      cookie = f'{CSRF}={csrf}'
      headers = {**host, 'Origin': 'https://localhost', 'X-CSRF-Token': csrf, 'Cookie': cookie}
      for override in ({'Host':'attacker'}, {'Origin':'https://attacker'}, {'X-CSRF-Token':'wrong'}):
        result = await client.post('/api/remote_debug/challenge', json={}, headers={**headers, **override}, ssl=False)
        assert result.status == 403
      result = await client.post('/api/remote_debug/connect', json={'key':'sensitive'}, headers=headers, ssl=False)
      assert result.status == 401
      assert not calls
      result = await client.post('/api/remote_debug/challenge', json={}, headers=headers, ssl=False)
      assert (await result.json())['code'] == '123456'
      result = await client.post('/api/remote_debug/challenge', json={}, headers=headers, ssl=False)
      assert result.status == 429
      result = await client.post('/api/remote_debug/claim', json={'challenge':'opaque'}, headers=headers, ssl=False)
      assert 'token' not in await result.json()
      assert result.cookies[COOKIE]['secure'] and result.cookies[COOKIE]['httponly']
      assert result.cookies[COOKIE]['samesite'] == 'Strict'
      headers['Cookie'] += f'; {COOKIE}=private-token'
      result = await client.post('/api/remote_debug/connect', json={'key':'one-use'}, headers=headers, ssl=False)
      assert result.status == 200
      assert calls[-1] == ('connect', {'token':'private-token','key':'one-use'})
      assert result.headers['Cache-Control'] == 'no-store'
      assert 'one-use' not in await result.text()
      second_tab = await client.get('/bootstrap', headers={**host, 'Cookie': headers['Cookie']}, ssl=False)
      assert (await second_tab.json())['csrf'] == csrf
      assert CSRF not in second_tab.cookies
      result = await client.post('/api/remote_debug/stop', json={}, headers=headers, ssl=False)
      assert result.status == 200 and calls[-1][0] == 'stop'
      result = await client.post('/api/remote_debug/stop', json={}, ssl=False, headers={
        **headers, 'Sec-Fetch-Site': 'cross-site', 'Sec-Fetch-Mode': 'navigate', 'Sec-Fetch-Dest': 'document',
      })
      assert result.status == 403
      result = await client.post('/api/remote_debug/connect', data='x' * 4096, headers=headers, ssl=False)
      assert result.status == 415
  asyncio.run(run())


def test_http_rejected():
  async def run():
    async with TestClient(TestServer(create_app('localhost', lambda *a, **k: {}))) as client:
      response = await client.get('/bootstrap', headers={'Host':'localhost'})
      assert response.status == 403
  asyncio.run(run())
