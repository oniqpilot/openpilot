"""The encrypted link through the real daemon: who gets in, what the plain link still gives, and when it ends."""
import asyncio
import json
import os
import shutil
import socket
import ssl
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import websocket

from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.oniq.settings.tests.test_store import car_params
from openpilot.selfdrive.hioniq import bridged, link_identity, ws
from openpilot.selfdrive.hioniq.bridged import Bridge
from openpilot.selfdrive.hioniq.tests.phone import client_context, connect
from openpilot.selfdrive.hioniq.tests.test_bridge_e2e import FreshBus, connect_plain, free_port, status_of

OLD = "an-old-token-1234"


def http(port: int, request: bytes, tls: bool = False) -> bytes:
  with socket.create_connection(("127.0.0.1", port), timeout=3) as sock:
    s = client_context().wrap_socket(sock) if tls else sock
    s.sendall(request)
    got = b""
    while part := s.recv(4096):
      got += part
    return got


class TestIdentity(unittest.TestCase):
  def setUp(self):
    self.dir = Path(self.enterContext(tempfile.TemporaryDirectory())) / "data" / "link"

  def test_only_the_owner_can_read_it_and_it_is_kept(self):
    old_umask = os.umask(0)
    self.addCleanup(os.umask, old_umask)
    made = link_identity.ensure(self.dir, had_token=True)
    self.assertEqual(stat.S_IMODE(self.dir.stat().st_mode), 0o700)
    self.assertEqual({p.name: stat.S_IMODE(p.stat().st_mode) for p in self.dir.iterdir()}, {"comma.pem": 0o600, "link.json": 0o600})
    self.assertEqual(link_identity.ensure(self.dir, had_token=False), made)
    changed = link_identity.new_secret(self.dir)
    self.assertEqual({stat.S_IMODE(p.stat().st_mode) for p in self.dir.iterdir()}, {0o600})
    self.assertEqual((changed.pin, changed.legacy), (made.pin, False))
    self.assertNotEqual(changed.secret, made.secret)
    self.assertEqual(link_identity.load(self.dir), changed)
    self.assertNotIn(made.secret, repr(made))

  def test_the_certificate_is_valid_at_any_clock(self):
    from cryptography import x509
    certificate = x509.load_pem_x509_certificate(link_identity.ensure(self.dir, False).pem.read_bytes())
    self.assertEqual((certificate.not_valid_before_utc.year, certificate.not_valid_after_utc.year), (1970, 9999))

  def test_a_damaged_one_is_replaced_and_never_brings_the_plain_link_back(self):
    def break_json(d): (d / "link.json").write_text("{")
    def break_pem(d): (d / "comma.pem").write_text("x")
    def lose_pem(d): (d / "comma.pem").unlink()
    def other_pin(d): (d / "link.json").write_text((d / "link.json").read_text().replace('"pin": "', '"pin": "A')[:-1])
    for damage in (break_json, break_pem, lose_pem, other_pin):
      with self.subTest(damage=damage.__name__):
        shutil.rmtree(self.dir, ignore_errors=True)
        before = link_identity.ensure(self.dir, had_token=True)
        damage(self.dir)
        with self.assertRaises(link_identity.Damaged):
          link_identity.load(self.dir)
        after = link_identity.ensure(self.dir, had_token=True)
        self.assertNotEqual(after.pin, before.pin)
        self.assertFalse(after.legacy)

  def test_a_key_that_is_gone_or_not_the_certificates_is_replaced_too(self):
    def certificate(pem): return pem[pem.index("-----BEGIN CERTIFICATE-----"):]
    other = link_identity.ensure(self.dir.with_name("other"), False).pem.read_text()
    for damage in (certificate, lambda pem: other[:other.index("-----BEGIN CERTIFICATE-----")] + certificate(pem)):
      before = link_identity.ensure(self.dir, had_token=True)
      before.pem.write_text(damage(before.pem.read_text()))
      after = link_identity.ensure(self.dir, had_token=True)
      self.assertNotEqual(after.pin, before.pin)
      self.assertFalse(after.legacy)
      link_identity.server_context(after)

  def test_a_replacement_that_fails_never_brings_the_plain_link_back(self):
    link_identity.ensure(self.dir, had_token=True)
    (self.dir / "comma.pem").write_text("x")
    for broken in ("_make", "_write", "_make"):  # full disk, more than once
      with patch.object(link_identity, broken, side_effect=OSError(28, "full")), self.assertRaises(OSError):
        link_identity.ensure(self.dir, had_token=True)
      self.assertFalse(link_identity.never_made(self.dir))
    self.assertFalse(link_identity.ensure(self.dir, had_token=True).legacy)
    self.assertEqual(sorted(p.name for p in self.dir.parent.iterdir()), ["link", "link.lock"])

  def test_the_lock_outlives_a_replaced_directory(self):
    import threading
    link_identity.ensure(self.dir, had_token=True)
    changed = []
    with link_identity._locked(self.dir):
      waiting = threading.Thread(target=lambda: changed.append(link_identity.new_secret(self.dir)))
      waiting.start()
      self.dir.rename(self.dir.with_name("gone"))
      made = link_identity._make(self.dir, False)
      waiting.join(0.2)
      self.assertEqual(changed, [])
    waiting.join(5)
    self.assertEqual(link_identity.load(self.dir), changed[0])
    self.assertEqual((changed[0].pin, changed[0].legacy), (made.pin, False))
    self.assertNotEqual(changed[0].secret, made.secret)

  def test_a_replacement_whose_sync_failed_is_synced_before_the_proof_goes(self):
    link_identity.ensure(self.dir, had_token=True)
    (self.dir / "comma.pem").write_text("x")
    sync = link_identity._sync

    def fails_for_the_parent(d):
      if d == self.dir.parent and self.dir.exists():
        raise OSError(5, "io")
      sync(d)
    with patch.object(link_identity, "_sync", fails_for_the_parent):
      for _ in range(2):
        with self.assertRaises(OSError):
          link_identity.ensure(self.dir, had_token=True)
        self.assertTrue(self.dir.with_name("link.damaged").exists())
    self.assertFalse(link_identity.ensure(self.dir, had_token=True).legacy)
    self.assertFalse(self.dir.with_name("link.damaged").exists())

  def test_a_secret_that_is_a_number_is_damage(self):
    link_identity.ensure(self.dir, had_token=True)
    state = json.loads((self.dir / "link.json").read_text())
    (self.dir / "link.json").write_text(json.dumps({**state, "secret": int("1" * 22)}))
    with self.assertRaises(link_identity.Damaged):
      link_identity.load(self.dir)

  def test_a_change_that_was_not_synced_says_so_and_can_be_repeated(self):
    link_identity.ensure(self.dir, had_token=True)
    with patch.object(link_identity, "_sync", side_effect=OSError(5, "io")):
      for _ in range(2):  # the second one changes nothing and must still not claim success
        with self.assertRaises(link_identity.NotSynced):
          link_identity.end_legacy(self.dir)
    self.assertFalse(link_identity.end_legacy(self.dir).legacy)

  def test_a_change_also_confirms_the_directory_itself(self):
    link_identity.ensure(self.dir, had_token=True)
    sync = link_identity._sync

    def fails_for_the_parent(d):
      if d == self.dir.parent:
        raise OSError(5, "io")
      sync(d)
    with patch.object(link_identity, "_sync", fails_for_the_parent), self.assertRaises(link_identity.NotSynced):
      link_identity.end_legacy(self.dir)

  def test_a_read_that_fails_this_time_does_not_replace_it(self):
    link_identity.ensure(self.dir, had_token=True)
    with patch.object(Path, "read_text", side_effect=PermissionError), self.assertRaises(PermissionError):
      link_identity.ensure(self.dir, had_token=True)
    self.assertIsNotNone(link_identity.load(self.dir))

  def test_a_power_cut_while_making_it_leaves_nothing_half_done(self):
    with patch.object(link_identity.Path, "rename", side_effect=OSError), self.assertRaises(OSError):
      link_identity.ensure(self.dir, had_token=True)
    self.assertIsNone(link_identity.load(self.dir))
    self.assertTrue(link_identity.ensure(self.dir, had_token=True).legacy)


class TestHandshakeLimit(unittest.TestCase):
  def test_one_address_cannot_use_up_the_others_share_and_the_total_is_bounded(self):
    limit = ws.HandshakeLimit()
    self.assertEqual(sum(limit.allow("10.0.0.9", 100.0) for _ in range(50)), limit.ONE[0])
    self.assertTrue(limit.allow("10.0.0.2", 100.0))
    limit = ws.HandshakeLimit()
    started = sum(limit.allow(f"10.0.{i % 250}.{i // 250}", 100.0 + i / 1000) for i in range(30_000))
    self.assertLessEqual(started, limit.TOTAL[0] + limit.TOTAL[1] * 30 + 1)
    self.assertLessEqual(len(limit.each), limit.MAX_ADDRESSES)

  def test_a_flood_neither_starves_the_loop_nor_takes_the_other_phones_places(self):
    """The accept loop with its listener always ready, on a scripted socket: no timing of this computer decides."""
    async def scenario():
      server = ws.WsServer(lambda _request: ws.Reject(401, "no", ""), tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER))
      loop = asyncio.get_running_loop()
      taken, closed = [], []
      hold = asyncio.Event()

      class Peer:
        def __init__(self, address): self.address = address
        def close(self): closed.append(self.address)

      queue = ["10.0.0.9"] * 500 + ["10.0.0.2"]

      async def sock_accept(_listening):
        while not queue:  # noqa: ASYNC110  turns of the loop are what is counted here
          await asyncio.sleep(0)
        address = queue.pop(0)
        taken.append(address)
        return Peer(address), (address, 1)

      async def secure(sock, address, _tls):
        await hold.wait()
        server.waiting[address] -= 1
        server.connections -= 1

      with patch.object(loop, "sock_accept", sock_accept), patch.object(server, "_secure", secure), patch.object(ws, "REFUSED_PAUSE_S", 0):
        accepting = asyncio.create_task(server._accept_tls(None, server.tls))
        turns = 0
        while queue:
          before = len(taken)
          await asyncio.sleep(0)
          self.assertLessEqual(len(taken) - before, 1, "one connection a turn")
          turns += 1
        await asyncio.sleep(0)
        self.assertGreaterEqual(turns, 500)
        self.assertEqual(+server.waiting, {"10.0.0.9": ws.MAX_PENDING_ONE, "10.0.0.2": 1})
        self.assertEqual(len(closed), 500 - ws.MAX_PENDING_ONE)
        for i in range(20):
          queue.append(f"10.0.1.{i}")
        while queue:  # noqa: ASYNC110
          await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual(server.waiting.total(), server.max_pending)
        hold.set()
        accepting.cancel()
        await asyncio.gather(accepting, *server._tasks, return_exceptions=True)
    asyncio.run(scenario())

  def test_handshakes_alone_at_the_limit_stay_far_below_the_cpu_guard(self):
    """The bridge stops for the drive over CPU_LIMIT. Handshakes only, on a core ten times slower than this one; the scene comes on top."""
    d = Path(self.enterContext(tempfile.TemporaryDirectory())) / "link"
    context = link_identity.server_context(link_identity.ensure(d, False))
    n = 50
    start = time.process_time()
    for _ in range(n):
      a, b = ssl.MemoryBIO(), ssl.MemoryBIO()
      server, client = context.wrap_bio(a, b, server_side=True), client_context().wrap_bio(b, a)
      finished = set()
      for name, side in (("phone", client), ("comma", server), ("phone", client), ("comma", server)):
        try:
          side.do_handshake()
          finished.add(name)
        except ssl.SSLWantReadError:
          pass
      self.assertEqual(finished, {"phone", "comma"})
    both_sides = (time.process_time() - start) / n
    self.assertLess(both_sides * 10 * ws.HandshakeLimit.TOTAL[1], bridged.CPU_LIMIT / 2)


class TestLink(unittest.TestCase):
  def setUp(self):
    self.enterContext(OpenpilotPrefix())
    self.params = Params()
    self.params.put("CarParamsPersistent", car_params(), block=True)
    self.params.put_bool("HioniqFrame", True, block=True)
    self.params.put_bool("IsEngaged", False, block=True)
    self.params.put_bool("IsOffroad", False, block=True)

  def bridge(self, token=OLD):
    if token:
      self.params.put("HioniqBridgeToken", token, block=True)
    self.port, self.plain = free_port(), free_port()
    bridge = Bridge(self.params, token, lookup=lambda _: "127.0.0.1", port=self.port, plain_port=self.plain, check_s=0.05)
    bridge.make_session = bridged.live_session(bridge.params_dir, bridged.SharedBus(lambda _: FreshBus()), lambda: bridge.recorder, bridge.on_message,
                                               offroad=bridge.is_offroad, settings=bridge.settings, link=lambda: bridge.link,
                                               plain_port=self.plain, on_secure=bridge.phone_is_secure)
    self.plain_url = f"ws://127.0.0.1:{self.plain}/?token={OLD}"
    return bridge

  def directory(self) -> Path:
    return link_identity.default_directory()

  def run_with(self, bridge, phone_side):
    async def scenario():
      await bridge.step()
      stepping = asyncio.create_task(steps())
      try:
        await asyncio.to_thread(phone_side)
      finally:
        stepping.cancel()
        await asyncio.gather(stepping, return_exceptions=True)
        if bridge.session is not None:
          await bridge.session.stop()

    async def steps():
      while True:
        await bridge.step()
        await asyncio.sleep(0.02)
    asyncio.run(scenario())

  def until(self, done, limit_s=4.0):
    end = time.monotonic() + limit_s
    while not done():
      self.assertLess(time.monotonic(), end, "timed out")
      time.sleep(0.02)

  def test_only_the_secret_inside_tls_gets_in(self):
    bridge = self.bridge()

    def side():
      for wrong in ("", "x", OLD, bridge.link.pin):
        with self.assertRaises(websocket.WebSocketBadStatusException) as e:
          connect(self.port, bridge.link, secret=wrong)
        self.assertEqual(e.exception.status_code, 401)
      self.assertTrue(bridge.link.legacy, "a handshake alone ends nothing")
      # in the query it is worth nothing either
      raw = client_context().wrap_socket(socket.create_connection(("127.0.0.1", self.port), timeout=3))
      with self.assertRaises(websocket.WebSocketBadStatusException):
        websocket.create_connection(f"wss://127.0.0.1:{self.port}/?token={bridge.link.secret}", socket=raw)
      # nor on the plain port
      self.assertEqual(status_of(f"ws://127.0.0.1:{self.plain}/?token={bridge.link.secret}"), 401)
      phone = connect(self.port, bridge.link)
      self.assertEqual(json.loads(phone.recv())["version"], 2)
      phone.close()
    self.run_with(bridge, side)

  def test_plain_bytes_old_tls_and_silence_get_nothing(self):
    bridge = self.bridge()

    def side():
      with patch.object(ws, "HANDSHAKE_TIMEOUT_S", 0.3):
        request = f"GET /?token={OLD} HTTP/1.1\r\nHost: x\r\n\r\n".encode()
        try:
          self.assertNotIn(b"HTTP", http(self.port, request))
        except ConnectionError:
          pass
        context = client_context()
        context.maximum_version = ssl.TLSVersion.TLSv1_2
        with self.assertRaises((ssl.SSLError, ConnectionError)), socket.create_connection(("127.0.0.1", self.port), timeout=3) as sock:
          context.wrap_socket(sock)
        with socket.create_connection(("127.0.0.1", self.port), timeout=3) as sock:
          try:
            self.assertEqual(sock.recv(1), b"")
          except ConnectionResetError:
            pass
      connect(self.port, bridge.link).close()
    self.run_with(bridge, side)

  def test_a_recorded_session_played_back_gets_nothing(self):
    """Everything the phone sent in one good session, sent again byte for byte."""
    bridge = self.bridge()

    def side():
      sent = []
      with socket.create_server(("127.0.0.1", 0)) as middle:
        import threading

        def copy(source, target, keep):
          try:
            while data := source.recv(65536):
              if keep:
                sent.append(data)
              target.sendall(data)
          except OSError:
            pass

        def forward():
          phone, _ = middle.accept()
          comma = socket.create_connection(("127.0.0.1", self.port))
          for args in ((phone, comma, True), (comma, phone, False)):
            threading.Thread(target=copy, args=args, daemon=True).start()

        threading.Thread(target=forward, daemon=True).start()
        phone = connect(middle.getsockname()[1], bridge.link)
        phone.send(json.dumps({"type": "setPersonality", "value": 0}))
        self.until(lambda: self.params.get("LongitudinalPersonality") == 0)
        phone.close()
      stream = b"".join(sent)
      self.assertNotIn(bridge.link.secret.encode(), stream)
      self.assertNotIn(b"setPersonality", stream)
      self.params.put("LongitudinalPersonality", 2, block=True)
      with socket.create_connection(("127.0.0.1", self.port), timeout=3) as sock:
        try:
          sock.sendall(stream)
          answer = b""
          while part := sock.recv(65536):
            answer += part
        except ConnectionError:
          pass
      self.assertNotIn(b"HTTP", answer)
      time.sleep(0.2)
      self.assertEqual(self.params.get("LongitudinalPersonality"), 2)
    self.run_with(bridge, side)

  def test_the_plain_link_shows_the_scene_and_nothing_else(self):
    bridge = self.bridge()
    self.params.put("LongitudinalPersonality", 1, block=True)
    self.params.put_bool("HioniqRoadVideo", True, block=True)
    self.params.put_bool("SpeedCameraSlowdown", False, block=True)

    def side():
      from openpilot.selfdrive.hioniq.bookmark import MESSAGE
      phone = websocket.create_connection(self.plain_url, timeout=3, header=["Hioniq-Protocol-Min: 1", "Hioniq-Protocol-Max: 2", "Hioniq-Road: 1"])
      told = json.dumps(phone.getheaders())
      self.assertNotRegex(told, "(?i)setting|bookmark|road|video|personality")
      self.assertIn("secureLink.v1", told)
      for message in (MESSAGE, '{"type":"setPersonality","value":0}', '{"type":"getPersonality"}', '{"type":"setRoadVideo","value":0}',
                      '{"type":"setSpeedLimit","follow":false,"offsetKph":-30}', '{"type":"subscribeSettings"}',
                      '{"type":"setSetting","id":"1","key":"SpeedCameraSlowdown","value":true,"base":false}',
                      '{"type":"setSetting","id":"2","key":"SshEnabled","value":true,"base":false}',
                      '{"type":"setSetting","id":"3","key":"AdbEnabled","value":true,"base":false}'):
        phone.send(message)
      for _ in range(12):
        opcode, data = phone.recv_data()
        self.assertEqual(opcode, websocket.ABNF.OPCODE_TEXT)
        text = data.decode()
        self.assertIn("version", json.loads(text), "only frames")
        told += text
      told += http(self.plain, b"GET /?hioniq_discovery=" + b"a" * 64 + b" HTTP/1.1\r\nHost: x\r\n\r\n").decode()
      told += http(self.plain, b"GET / HTTP/1.1\r\nHost: x\r\n\r\n").decode()
      told += json.dumps(self.params.get("HioniqBridgeStatus"))
      for private in (bridge.link.secret, bridge.link.pin):  # the old link is no way to the new one
        self.assertNotIn(private, told)
      phone.close()
    self.run_with(bridge, side)
    self.assertEqual(self.params.get("LongitudinalPersonality"), 1)
    self.assertTrue(self.params.get_bool("HioniqRoadVideo"))
    self.assertFalse(self.params.get_bool("SpeedCameraSlowdown"))
    self.assertFalse(self.params.get_bool("SshEnabled"))
    self.assertFalse(self.params.get_bool("AdbEnabled"))
    self.assertEqual(self.params.get("HioniqBookmarkRequest"), None)

  def test_the_first_new_pairing_ends_the_plain_link_for_good_without_a_break_for_itself(self):
    bridge = self.bridge()

    def side():
      old = connect_plain(self.plain_url)
      old.recv()
      session = bridge.session
      new = connect(self.port, bridge.link)

      def closed():
        try:
          return not old.recv()
        except (websocket.WebSocketException, ConnectionError):
          return True
      self.until(closed)
      self.until(lambda: not link_identity.load(bridge.link_directory).legacy)
      self.assertEqual(status_of(self.plain_url), 410)
      self.assertEqual(status_of(f"ws://127.0.0.1:{self.plain}/"), 410)
      self.until(lambda: not bridge.link.legacy)
      new.recv()
      self.assertIs(bridge.session, session, "the new phone stays connected")
      new.close()
    self.run_with(bridge, side)
    self.assertEqual(self.params.get("HioniqBridgeToken"), OLD, "a rollback still knows the phones of 1.0.25")

    again = self.bridge()  # the next start
    self.run_with(again, lambda: self.assertEqual(status_of(self.plain_url), 410))

  def test_a_new_qr_ends_the_plain_link_too_when_only_an_old_phone_is_there(self):
    bridge = self.bridge()

    def side():
      session, old = bridge.session, connect_plain(self.plain_url)
      old.recv()
      link_identity.new_secret(bridge.link_directory)
      self.until(lambda: bridge.session not in (None, session))
      with self.assertRaises((websocket.WebSocketException, ConnectionError)):
        while old.recv():
          pass
        raise ConnectionError
      self.assertEqual(status_of(self.plain_url), 410)
    self.run_with(bridge, side)

  def test_the_end_of_the_plain_link_is_stored_before_the_first_phone_is_let_in(self):
    bridge = self.bridge()
    end_legacy = link_identity.end_legacy

    def side():
      old = connect_plain(self.plain_url)
      for error in (OSError(28, "full"), link_identity.NotSynced(5, "io")):
        with patch.object(link_identity, "end_legacy", side_effect=error), self.assertRaises(websocket.WebSocketBadStatusException) as e:
          connect(self.port, bridge.link)
        self.assertEqual(e.exception.status_code, 503)
        self.assertTrue(bridge.link.legacy)
        old.recv()  # nothing has changed for it
      with patch.object(link_identity, "_sync", side_effect=OSError(5, "io")):  # renamed, but not for sure on the disk
        for _ in range(2):
          with self.assertRaises(websocket.WebSocketBadStatusException):
            connect(self.port, bridge.link)
          self.until(lambda: not bridge.link.legacy)  # the next check reads it as ended
      stored = []

      def slowly(directory):
        stored.append("begin")
        time.sleep(0.2)
        made = end_legacy(directory)
        stored.append("end")
        return made
      with patch.object(link_identity, "end_legacy", slowly):
        phone = connect(self.port, bridge.link)  # returns with the 101
        self.assertEqual(stored, ["begin", "end"])
      self.assertFalse(link_identity.load(bridge.link_directory).legacy)
      self.assertEqual(status_of(self.plain_url), 410)
      self.params.put_bool("IsOffroad", True, block=True)  # the session is rebuilt
      self.until(lambda: bridge.session is not None and bridge.session.offroad and bridge.session.listening)
      self.assertEqual(status_of(self.plain_url), 410)
      phone.close()
    self.run_with(bridge, side)

  def test_while_the_identity_cannot_be_read_nobody_gets_in_and_the_frame_log_goes_on(self):
    from unittest.mock import Mock
    link_identity.end_legacy(link_identity.ensure(self.directory(), had_token=True).directory)
    bridge = self.bridge()
    recorder = Mock(cpu_s=0.0)
    bridge.recorder = recorder
    unreadable = patch.object(link_identity, "load", side_effect=OSError(5, "io"))
    unreadable.start()
    self.addCleanup(patch.stopall)

    def nothing_open():
      for port in (self.port, self.plain):
        with self.assertRaises(ConnectionRefusedError):
          socket.create_connection(("127.0.0.1", port), timeout=1)

    def side():
      nothing_open()  # from the start: the old token alone proves nothing
      self.assertEqual(bridge.status.state, "retry")
      logged = recorder.offer.call_count
      self.until(lambda: recorder.offer.call_count > logged)
      unreadable.stop()
      self.until(lambda: bridge.status.state == "serving")
      self.assertEqual(status_of(self.plain_url), 410)
      phone = connect(self.port, bridge.link)
      unreadable.start()  # and while it runs
      self.until(lambda: bridge.status.state == "retry" and bridge.session is not None)
      with self.assertRaises((websocket.WebSocketException, ConnectionError)):
        while phone.recv():
          pass
        raise ConnectionError
      nothing_open()
    self.run_with(bridge, side)

  def test_a_check_that_read_before_the_end_does_not_bring_the_plain_link_back(self):
    bridge = self.bridge()
    ensure = link_identity.ensure

    async def scenario():
      await bridge.step()
      reading = asyncio.Event()
      loop = asyncio.get_running_loop()

      def slowly(*args):
        found = ensure(*args)
        loop.call_soon_threadsafe(reading.set)
        time.sleep(0.2)
        return found
      with patch.object(link_identity, "ensure", slowly):
        checking = asyncio.create_task(bridge._follow_link())
        await reading.wait()
        self.assertTrue(await bridge.phone_is_secure())
        await checking
      self.assertFalse(bridge.link.legacy)
      await bridge.session.stop()
    asyncio.run(scenario())

  def test_a_port_that_is_taken_costs_only_itself(self):
    from unittest.mock import Mock
    bridge = self.bridge()
    recorder = bridge.recorder = Mock(cpu_s=0.0)
    with socket.create_server(("127.0.0.1", self.plain)) as taken:
      def without_plain():
        self.assertEqual(bridge.status.state, "serving")
        connect(self.port, bridge.link).close()
        taken.close()
        self.until(lambda: self.plain in bridge.session._servers)
        self.assertEqual(status_of(self.plain_url), 410)
      self.run_with(bridge, without_plain)

    bridge = self.bridge()
    bridge.recorder = recorder
    taken = socket.create_server(("127.0.0.1", self.port))

    def without_tls():
      self.assertEqual(bridge.status.state, "retry")
      logged = recorder.offer.call_count
      self.until(lambda: recorder.offer.call_count > logged)
      session = bridge.session
      taken.close()
      self.until(lambda: bridge.status.state == "serving")
      self.assertIs(bridge.session, session)
      connect(self.port, bridge.link).close()
    self.run_with(bridge, without_tls)

  def test_the_plain_link_does_not_tell_about_voice(self):
    bridge = self.bridge()

    def side():
      old = connect_plain(self.plain_url)
      told = [old.recv() for _ in range(4)]
      self.assertNotIn("voice", "".join(told))
      new = connect(self.port, bridge.link)
      self.until(lambda: "voiceRelay" in json.loads(new.recv()))
      new.close()
    with patch("openpilot.oniq.voice_indicator.VoiceIndicator.status", return_value=("listening", 1)):
      self.run_with(bridge, side)

  def test_ending_closes_the_door_first_and_every_phone_at_once(self):
    """Phones that never answer the close each take until the deadline; together they take one."""
    bridge = self.bridge()

    async def scenario():
      await bridge.step()
      phones = [await asyncio.to_thread(connect, self.port, bridge.link) for _ in range(3)]
      for _ in range(100):
        if bridge.session.clients == 3:
          break
        await asyncio.sleep(0.02)
      self.assertEqual(bridge.session.clients, 3)
      stopping = asyncio.create_task(bridge.session.stop())
      start = time.monotonic()
      await asyncio.sleep(0.05)
      with self.assertRaises(ConnectionError):
        await asyncio.to_thread(connect, self.port, bridge.link)
      await stopping
      self.assertLess(time.monotonic() - start, 2 * ws.CLOSE_S)
      for phone in phones:
        phone.close()
    asyncio.run(scenario())

  def test_a_cancelled_end_still_ends_everything(self):
    bridge = self.bridge()

    async def scenario():
      await bridge.step()
      session = bridge.session
      dropping = asyncio.create_task(bridge._drop())
      for _ in range(3):
        await asyncio.sleep(0)
        dropping.cancel()
      with self.assertRaises(asyncio.CancelledError):
        await dropping
      self.assertTrue(session.failed, "the reader has ended")
      for port in (self.port, self.plain):
        with self.assertRaises(ConnectionRefusedError):
          socket.create_connection(("127.0.0.1", port), timeout=1)
    asyncio.run(scenario())

  def test_a_plain_phone_gets_nothing_from_the_moment_the_first_secure_one_is_let_in(self):
    """Its close may take until the deadline; no scene goes out meanwhile, on neither wire version."""
    bridge = self.bridge()
    sent = []

    class Plain(ws.WebSocket):
      def __init__(self):
        self.secure = False

      async def send_str(self, text):
        sent.append(text)

      async def close(self, code=1000):
        await asyncio.sleep(0.3)

    async def scenario():
      await bridge.step()
      out = bridge.session._out
      for clients in (out, out.v2):
        clients.add(Plain())
      for _ in range(100):
        if len(sent) >= 2:
          break
        await asyncio.sleep(0.02)
      self.assertGreaterEqual(len(sent), 2)
      self.assertTrue(await bridge.phone_is_secure())
      before = len(sent)
      await asyncio.sleep(0.2)
      self.assertEqual(len(sent), before)
      self.assertEqual(out.count, 0)
      await bridge.session.stop()
    asyncio.run(scenario())

  def test_a_comma_without_an_old_token_has_no_plain_link(self):
    bridge = self.bridge(token=None)

    def side():
      self.assertEqual(status_of(self.plain_url), 410)
      connect(self.port, bridge.link).close()
    self.run_with(bridge, side)
    self.assertIsNone(self.params.get("HioniqBridgeToken"))

  def test_a_new_qr_turns_every_phone_away(self):
    bridge = self.bridge()

    def side():
      before, session = bridge.link, bridge.session
      old, phone = connect_plain(self.plain_url), connect(self.port, before)
      link_identity.new_secret(bridge.link_directory)  # the comma's page
      self.until(lambda: bridge.session not in (None, session))
      for lost in (old, phone):
        with self.assertRaises((websocket.WebSocketException, ConnectionError)):
          while lost.recv():
            pass
          raise ConnectionError
      with self.assertRaises(websocket.WebSocketBadStatusException):
        connect(self.port, before)
      self.assertEqual(status_of(self.plain_url), 410)
      connect(self.port, bridge.link).close()
    self.run_with(bridge, side)

  def test_without_an_identity_the_scene_goes_on_and_nothing_else_opens(self):
    bridge = self.bridge()
    with patch.object(link_identity, "_make", side_effect=ImportError("cryptography")):
      def side():
        phone = connect_plain(self.plain_url)
        phone.recv()
        self.assertNotIn("secureLink", phone.getheaders()["hioniq-capabilities"])
        with self.assertRaises(ConnectionRefusedError):
          socket.create_connection(("127.0.0.1", self.port), timeout=1)
        phone.close()
      self.run_with(bridge, side)
    self.assertEqual(bridge.status.state, "retry")

  def test_nothing_private_is_logged(self):
    bridge = self.bridge()
    lines = []

    def side():
      connect(self.port, bridge.link).close()
      for call in (lambda: connect(self.port, bridge.link, secret="wrong-secret-000"), lambda: connect_plain(self.plain_url + "x")):
        with self.assertRaises(websocket.WebSocketBadStatusException):
          call()
    with (patch.object(ws.log, "info", side_effect=lambda *a: lines.append(a[0] % a[1:])),
          patch.object(ws.log, "warning", side_effect=lambda *a: lines.append(a[0] % a[1:])),
          patch.object(bridged.cloudlog, "warning", side_effect=lines.append)):
      self.run_with(bridge, side)
    text = "\n".join(lines)
    self.assertIn("client connected", text)
    for private in (bridge.link.secret, bridge.link.pin, "wrong-secret-000", OLD):
      self.assertNotIn(private, text)


if __name__ == "__main__":
  unittest.main()
