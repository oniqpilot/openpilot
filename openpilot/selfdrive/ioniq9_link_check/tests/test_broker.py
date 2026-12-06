import copy
import json
import threading
import time
import unittest  # noqa: TID251 - stdlib-only Mac verification
from tempfile import TemporaryDirectory

from openpilot.selfdrive.ioniq9_link_check.broker import Broker, RESULT_KEY, serve, validate_result
from openpilot.selfdrive.ioniq9_link_check.client import request


def result():
  return {"schemaVersion": 1, "rulesVersion": 1, "capture": {}, "context": {"settings": {}}, "health": {},
          "evidence": {}, "status": "incomplete", "findings": []}


class Params:
  def __init__(self):
    self.values = {}
    self.writes = 0

  def remove(self, key):
    self.values.pop(key, None)

  def put(self, key, value):
    self.values[key] = value
    self.writes += 1


class TestBroker(unittest.TestCase):
  def test_completion_expiry_and_cooldown(self):
    now = [100.0]
    p = Params()
    broker = Broker(p, lambda ctx, progress: result(), dict, clock=lambda: now[0])
    broker.start()
    for _ in range(100):
      if broker.status()["state"] == "complete":
        break
      time.sleep(.005)
    self.assertEqual(broker.status()["state"], "complete")
    self.assertEqual(p.writes, 1)
    broker.start()
    self.assertEqual(p.writes, 1)
    self.assertEqual(p.values[RESULT_KEY]["expiresAtUnixMs"] - p.values[RESULT_KEY]["capturedAtUnixMs"], 300000)
    now[0] += 301
    self.assertEqual(broker.status()["state"], "stale")
    self.assertNotIn(RESULT_KEY, p.values)

  def test_pending_capture_keeps_latest_until_replacement(self):
    clock = [100.]
    gate = threading.Event()
    p = Params()

    def capture(ctx, progress):
      if clock[0] > 100:
        gate.wait(1)
      return result()

    broker = Broker(p, capture, dict, clock=lambda: clock[0])
    broker.start()
    for _ in range(100):
      if broker.status()["state"] == "complete":
        break
      time.sleep(.005)
    previous = p.values[RESULT_KEY]["resultId"]
    clock[0] += 31
    waiting = broker.start()
    self.assertEqual(waiting["state"], "waiting")
    self.assertEqual(waiting["result"]["resultId"], previous)
    self.assertEqual(p.values[RESULT_KEY]["resultId"], previous)
    gate.set()
    for _ in range(100):
      if broker.status()["state"] == "complete":
        break
      time.sleep(.005)
    self.assertEqual(p.writes, 2)
    self.assertNotEqual(p.values[RESULT_KEY]["resultId"], previous)

  def test_context_change_discards_capture(self):
    gate = threading.Event()
    context = {"session": "a"}
    p = Params()
    def capture(ctx, progress):
      gate.wait(1)
      return result()
    broker = Broker(p, capture, lambda: copy.deepcopy(context))
    broker.start()
    context["session"] = "b"
    gate.set()
    for _ in range(100):
      if broker.status()["state"] == "stale":
        break
      time.sleep(.005)
    self.assertEqual(broker.status()["state"], "stale")
    self.assertEqual(p.writes, 0)

  def assert_capture_start_context_change_is_stale(self, before, after):
    context = {"selectedConnection": "adas", "settings": {"HyundaiCameraSCC": 1}, **before}
    p = Params()

    def capture(snapshot, progress):
      context.update(after)
      progress({"state": "capturing", "elapsedMs": 0})
      captured = result()
      captured["context"]["recognition"] = snapshot["recognition"]
      return captured

    broker = Broker(p, capture, lambda: copy.deepcopy(context))
    broker.start()
    for _ in range(100):
      if broker.status()["state"] in ("stale", "complete", "error"):
        break
      time.sleep(.005)
    self.assertEqual(broker.status()["state"], "stale")
    self.assertIsNone(broker.status()["result"])
    self.assertNotIn(RESULT_KEY, p.values)
    self.assertEqual(p.writes, 0)

  def test_ignition_wait_discards_capture_when_recognized_cp_appears(self):
    self.assert_capture_start_context_change_is_stale(
      {"session": "offroad", "recognition": "unrecognized", "safety": []},
      {"session": "onroad", "recognition": "recognized", "safety": [["hyundaiCanfd", 0, 0]]},
    )

  def test_first_capturing_progress_keeps_recognized_capture_in_launch_session(self):
    self.assert_capture_start_context_change_is_stale(
      {"session": "original", "recognition": "recognized", "safety": [["hyundaiCanfd", 0, 0]]},
      {"session": "replacement"},
    )

  def test_first_capturing_progress_marks_raw_capture_stale_when_mock_appears(self):
    self.assert_capture_start_context_change_is_stale(
      {"session": "original", "recognition": "unrecognized", "safety": []},
      {"recognition": "mock"},
    )

  def test_clear_after_completed_capture_removes_cached_result(self):
    p = Params()
    broker = Broker(p, lambda ctx, progress: result(), dict)
    broker.start()
    for _ in range(100):
      if broker.status()["state"] == "complete":
        break
      time.sleep(.005)
    self.assertEqual(broker.status()["state"], "complete")
    self.assertIn(RESULT_KEY, p.values)
    cleared = broker.clear()
    self.assertEqual(cleared["state"], "idle")
    self.assertIsNone(cleared["result"])
    self.assertNotIn(RESULT_KEY, p.values)
    self.assertIsNone(broker.status()["result"])

  def test_ignition_wait_rebases_session(self):
    context = {"session": "offroad", "settings": {"HyundaiCameraSCC": 1}}
    p = Params()
    def capture(ctx, progress):
      context["session"] = "ignition_on"
      progress({"state": "capturing", "elapsedMs": 0})
      return result()
    broker = Broker(p, capture, lambda: copy.deepcopy(context))
    broker.start()
    for _ in range(100):
      if broker.status()["state"] == "complete":
        break
      time.sleep(.005)
    self.assertEqual(broker.status()["state"], "complete")
    self.assertEqual(p.writes, 1)

  def test_privacy_and_action_validation(self):
    for key in ("VIN", "payload", "routeId"):
      value = result()
      value["evidence"][key] = "private"
      with self.assertRaises(ValueError):
        validate_result(value)
    value = result()
    value["findings"] = [{"recommended": 1}]
    with self.assertRaises(ValueError):
      validate_result(value)
    value = result()
    value["capture"]["durationMs"] = float("nan")
    with self.assertRaises(ValueError):
      validate_result(value)

  def test_local_ipc_cleanup(self):
    with TemporaryDirectory() as directory:
      path = directory + "/broker.sock"
      stop = threading.Event()
      broker = Broker(Params(), lambda ctx, progress: result(), dict)
      thread = threading.Thread(target=serve, args=(broker, stop, path))
      thread.start()
      try:
        for _ in range(100):
          try:
            status = request(socket_path=path)
            break
          except (FileNotFoundError, ConnectionRefusedError):
            time.sleep(.005)
        self.assertEqual(status["state"], "idle")
      finally:
        stop.set()
        thread.join(1)
      self.assertFalse(thread.is_alive())

  def test_internal_key_exclusion(self):
    from openpilot.selfdrive.carrot.server.services.params import filter_param_backup_values, set_param_value, secret_param_names
    self.assertIn(RESULT_KEY, secret_param_names())
    self.assertEqual(filter_param_backup_values({RESULT_KEY: json.dumps(result())}), {})
    with self.assertRaises(ValueError):
      set_param_value(RESULT_KEY, "{}")


if __name__ == "__main__":
  unittest.main()
