"""The settings sync over a real socket: what a phone sees, how fast, who wins, and that old phones notice nothing."""
import asyncio
import json
import os
import time
import unittest
from unittest.mock import patch

from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.oniq import owner
from openpilot.oniq.settings import store
from openpilot.oniq.settings.registry import SETTINGS
from openpilot.oniq.settings.tests.test_store import car_params
from openpilot.selfdrive.hioniq import bridged
from openpilot.selfdrive.hioniq.bridged import Bridge
from openpilot.selfdrive.hioniq.tests.phone import connect, identity
from openpilot.selfdrive.hioniq.tests.test_bridge_e2e import FreshBus, free_port

SMOOTH = "SpeedCameraSlowdown"


class Phone:
  """The app's side: one connection, the list as the messages build it."""

  def __init__(self, port, subscribe=True):
    self.ws = connect(port, identity())
    self.capabilities = self.ws.getheaders().get("hioniq-capabilities", "")
    self.items, self.acks, self.messages = {}, {}, []
    if subscribe:
      self.send({"type": "subscribeSettings"})
      self.until(lambda: self.items)

  def send(self, message):
    self.ws.send(json.dumps(message))

  def set(self, key, value, base=..., ident="1"):
    self.acks.pop(ident, None)
    self.send({"type": "setSetting", "id": ident, "key": key, "value": value, "base": self.items[key]["value"] if base is ... else base})
    self.until(lambda: ident in self.acks)
    return self.acks[ident]

  def until(self, done, limit_s=3.0):
    start = time.monotonic()
    while not done():
      assert time.monotonic() - start < limit_s, "nothing came"
      self.receive()
    return time.monotonic() - start

  def receive(self):
    message = json.loads(self.ws.recv())
    if message.get("type") != "settings":
      return
    self.messages.append(message)
    if message["full"]:
      self.items = {}
    self.items.update({item["key"]: item for item in message["items"]})
    self.acks.update({ack["id"]: ack for ack in message["acks"]})

  def close(self):
    self.ws.close()


class TestSettingsHub(unittest.TestCase):
  def setUp(self):
    self.enterContext(OpenpilotPrefix())
    self.enterContext(patch.dict(os.environ, {owner.ENV: '["monitoring_off", "developer_items"]'}))
    self.params = Params()
    self.params.put("CarParamsPersistent", car_params(), block=True)
    self.params.put_bool("HioniqFrame", True, block=True)
    self.params.put_bool("IsEngaged", False, block=True)
    self.params.put_bool("IsOffroad", True, block=True)
    port = free_port()
    self.port = port
    bus = bridged.SharedBus(lambda _: FreshBus())
    with patch.object(bridged, "SharedBus", lambda on_open: bus):  # all else as the bridge builds it
      self.bridge = Bridge(self.params, None, lookup=lambda _: "127.0.0.1", port=port, plain_port=free_port(),
                           link_directory=identity().directory)
    self.hub = self.bridge.settings

  def run_with(self, phone_side):
    """The bridge on this loop, the phone's blocking code in a thread. phone_side may return a coroutine function's work through `step`."""
    async def scenario():
      loop = asyncio.get_running_loop()
      await self.bridge.step()
      try:
        await asyncio.to_thread(phone_side, lambda: asyncio.run_coroutine_threadsafe(self.bridge.step(), loop).result(5))
        await asyncio.sleep(0.1)
        self.assertEqual(self.hub._clients, {})
        self.assertIsNone(self.hub._watching)  # nobody listens: nothing runs
      finally:
        await self.bridge.session.stop()
    asyncio.run(scenario())

  def test_the_list_carries_everything_the_app_draws_in_korean(self):
    def side(_step):
      phone = Phone(self.port)
      self.assertIn("settings.v1", phone.capabilities)
      self.assertTrue(phone.messages[0]["full"])
      shown = [s for s in SETTINGS if s.visible(self.hub._reader.ctx)]
      self.assertEqual(list(phone.items), [s.key for s in shown])
      for setting in shown:
        item = phone.items[setting.key]
        self.assertRegex(item["title"] + item["description"], "[가-힣]", setting.key)
        self.assertEqual("blocked" in item, setting.phone_blocked(self.hub._reader.ctx) is not None, setting.key)
      self.assertEqual({key for key, item in phone.items.items() if "blocked" in item}, {"HioniqFrame"})
      self.assertEqual(phone.items["HioniqFrame"]["blocked"], "Comma에서만 바꿀 수 있습니다.")
      told = json.dumps(phone.messages)
      self.assertNotIn(identity().secret, told)
      self.assertNotIn(identity().pin, told)
      phone.close()
    self.run_with(side)

  def test_changes_go_both_ways_within_a_second(self):
    def side(_step):
      one, two = Phone(self.port), Phone(self.port)
      slowest = 0.0
      for value in (True, False, True, False):
        self.params.put_bool(SMOOTH, value, block=True)  # the comma
        slowest = max(slowest, one.until(lambda value=value: one.items[SMOOTH]["value"] is value))
      self.assertLess(slowest, 0.6)
      two.until(lambda: two.items[SMOOTH]["value"] is False)
      self.assertEqual(one.set(SMOOTH, True), {"id": "1", "ok": True, "reason": ""})
      self.assertTrue(self.params.get_bool(SMOOTH))
      self.assertIs(one.items[SMOOTH]["value"], True)  # the ack never comes before the value
      self.assertLess(two.until(lambda: two.items[SMOOTH]["value"] is True), 0.6)
      one.close()
      two.close()
    self.run_with(side)

  def test_a_change_from_an_old_value_is_refused_and_brings_the_current_one(self):
    def side(_step):
      phone = Phone(self.port)
      self.params.put("LongitudinalPersonality", 2, block=True)
      ack = phone.set("LongitudinalPersonality", 0, base=1)
      self.assertFalse(ack["ok"])
      self.assertTrue(ack["reason"])
      self.assertEqual(phone.items["LongitudinalPersonality"]["value"], 2)
      self.assertEqual(self.params.get("LongitudinalPersonality"), 2)
      phone.close()
    self.run_with(side)

  def test_what_is_not_allowed_is_refused_and_bad_messages_are_dropped(self):
    def side(_step):
      phone = Phone(self.port)
      for key, value in (("HioniqFrame", False), ("GithubSshKeys", "x"), ("DoReboot", True),
                         ("HioniqBridgeToken", "x"), (SMOOTH, 1), ([], True)):
        base = phone.items[key]["value"] if isinstance(key, str) and key in phone.items else None
        self.assertFalse(phone.set(key, value, base=base)["ok"], key)
      for text in ('{"type":"setSetting"', '{"type":"setSetting","id":"9","key":"SpeedCameraSlowdown","value":true}', '["setSetting"]',
                   '{"type":"setSetting","id":"\\ud800","key":"SpeedCameraSlowdown","value":true,"base":false}',
                   '{"type":"setSetting","id":[],"key":"SpeedCameraSlowdown","value":true,"base":false}'):
        phone.ws.send(text)
      self.assertTrue(phone.set(SMOOTH, True)["ok"])  # still served
      self.params.put_bool("HioniqFrame", False, block=True)
      self.assertFalse(phone.set(SMOOTH, False)["ok"])
      self.assertIsNone(self.params.get("DoReboot"))
      phone.close()
    self.run_with(side)

  def test_starting_the_car_locks_settings_and_a_reconnect_gets_everything_again(self):
    def side(step):
      phone = Phone(self.port)
      self.assertNotIn("blocked", phone.items["OniqLightNotice"])
      self.params.put_bool("IsOffroad", False, block=True)
      step()  # the session is rebuilt with every drive, so the phone is cut off
      self.params.put_bool(SMOOTH, True, block=True)
      phone.close()
      phone = Phone(self.port)
      self.assertIs(phone.items[SMOOTH]["value"], True)
      self.assertTrue(phone.items["OniqLightNotice"]["blocked"])
      self.assertFalse(phone.set("OniqLightNotice", True)["ok"])
      self.assertTrue(phone.set("RecordFront", True)["ok"])  # driving by hand: as on the comma, the drive restarts
      self.assertTrue(self.params.get_bool("OnroadCycleRequested"))
      self.params.put_bool("IsEngaged", True, block=True)
      phone.until(lambda: "blocked" in phone.items["RecordFront"])
      self.assertFalse(phone.set("RecordFront", False)["ok"])
      self.assertTrue(phone.set(SMOOTH, False)["ok"])
      phone.close()
    self.run_with(side)

  def test_ssh_and_adb_follow_the_commas_rule(self):
    def side(_step):
      phone = Phone(self.port)
      for key in ("SshEnabled", "AdbEnabled"):
        self.assertTrue(phone.set(key, True)["ok"], key)
        self.assertTrue(self.params.get_bool(key))
      self.params.put_bool("IsOffroad", False, block=True)
      self.assertFalse(phone.set("AdbEnabled", False)["ok"])  # with the car off only, as on the comma
      self.assertTrue(self.params.get_bool("AdbEnabled"))
      self.assertTrue(phone.set("SshEnabled", False)["ok"])
      self.assertFalse(self.params.get_bool("SshEnabled"))
      phone.close()
    self.run_with(side)

  def test_a_mode_shows_the_others_off_with_its_answer(self):
    self.params.put_bool("LateralManeuverMode", True, block=True)
    def side(_step):
      phone = Phone(self.port)
      self.assertTrue(phone.set("JoystickDebugMode", True)["ok"])
      self.assertEqual([phone.items[k]["value"] for k in ("JoystickDebugMode", "LateralManeuverMode")], [True, False])
      phone.close()
    self.run_with(side)

  def test_the_older_video_request_does_not_turn_it_on_when_the_car_comes_on_before_the_write(self):
    commit = store.commit
    def late(*args):
      self.params.put_bool("IsOffroad", False, block=True)
      return commit(*args)
    def side(_step):
      old, new = Phone(self.port, subscribe=False), Phone(self.port)
      def ask(value):
        old.send({"type": "setRoadVideo", "value": value})
        return json.loads(old.ws.recv())
      self.assertEqual(ask(1), {"type": "roadVideoAck", "ok": True, "value": 1})
      new.until(lambda: new.items["HioniqRoadVideo"]["value"] is True)
      self.assertEqual(ask(0), {"type": "roadVideoAck", "ok": True, "value": 0})
      with patch.object(store, "commit", late):
        self.assertEqual(ask(1), {"type": "roadVideoAck", "ok": False, "value": 0})
      self.assertFalse(self.params.get_bool("HioniqRoadVideo"))
      self.params.put_bool("HioniqRoadVideo", True, block=True)
      for _ in range(2):
        self.assertEqual(ask(0), {"type": "roadVideoAck", "ok": True, "value": 0})  # off works while driving
      with patch.object(self.hub, "_refresh", side_effect=OSError("disk")):
        self.assertEqual(ask(1), {"type": "roadVideoAck", "ok": False, "value": 0})  # an answer all the same
      self.params.put_bool("HioniqRoadVideo", True, block=True)
      change = store.change
      def then_fails(*args):
        reason = change(*args)
        self.hub._refresh = broken  # the read after the write; the hub's own lock keeps the watcher out until then
        return reason
      def broken():
        del self.hub._refresh
        raise OSError("disk")
      with patch.object(store, "change", then_fails):
        self.assertEqual(ask(0), {"type": "roadVideoAck", "ok": True, "value": 0})  # it is stored
      old.close()
      new.close()
    self.run_with(side)

  def test_an_app_that_does_not_ask_gets_nothing_new_and_its_own_requests_still_work(self):
    def side(_step):
      phone, new = Phone(self.port, subscribe=False), Phone(self.port)
      self.assertTrue(new.set("LongitudinalPersonality", 0)["ok"])
      phone.send({"type": "setSetting", "id": "1", "key": SMOOTH, "value": True, "base": False})  # not subscribed: dropped
      phone.send({"type": "setPersonality", "value": 2})
      self.assertEqual(json.loads(phone.ws.recv()), {"type": "personalityAck", "ok": True, "stored": 2})
      self.assertFalse(self.params.get_bool(SMOOTH))
      new.until(lambda: new.items["LongitudinalPersonality"]["value"] == 2)  # the old message too
      phone.close()
      new.close()
    self.run_with(side)


if __name__ == "__main__":
  unittest.main()
