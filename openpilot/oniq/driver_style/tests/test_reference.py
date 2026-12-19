import json
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

from openpilot.oniq.driver_style.observations import Observation, compare, fit
from openpilot.oniq.driver_style.reference import KEY, DriverReference, decode, load_reference, parse_reference
from openpilot.oniq.driver_style.store import save


class TestReference(unittest.TestCase):
  def setUp(self):
    self.rows = [Observation(trip, "stop", True, True, True, "stop", sec, dist)
                 for trip, sec, dist in [("a", .7, .11), ("b", 1.1, .21)]]
    self.ref = DriverReference(2, 0, 2, 0, 0, None, .9, 16., None, None)

  def test_road_only_with_no_assistance_and_no_repeated_events(self):
    extra = self.rows[:1] * 30
    for key, bad in [("manual", False), ("manual", 1), ("reviewed_road", False), ("continuous", False), ("kind", "park"),
                     ("seconds", float("nan")), ("seconds", -1.), ("distance_m", float("inf")), ("distance_m", None)]:
      extra.append(replace(self.rows[0], trip=key + str(bad), **{key: bad}))
    self.assertEqual(fit(self.rows + extra), self.ref)
    with self.assertRaises(ValueError):
      fit(self.rows + [replace(self.rows[0], seconds=1.)])
    with self.assertRaises(ValueError):
      fit([self.rows[0]] * 10)

  def test_numeric_fields_reject_bool_text_and_nonfinite_values(self):
    for field in ("seconds", "distance_m", "speed_kph", "offset_m"):
      for value in (True, False, "1", float("nan"), float("inf"), 10**500):
        with self.subTest(field=field, value=value):
          self.assertFalse(replace(self.rows[0], **{field: value}).usable())

  def test_no_estimate_from_one_trip(self):
    notes = [replace(self.rows[0], event="one", kind="coast", seconds=4.0)]
    self.assertEqual(fit(self.rows + notes), self.ref)

  def test_steady_travel_units_and_unseen_deviation(self):
    records = [Observation(t, "gap", True, True, True, "follow", 6., 20., 36.) for t in ("a", "b")]
    driver = fit(records)
    self.assertEqual(driver.following_s, 2.)
    delta = compare(driver, [replace(records[0], trip="c", distance_m=23.)])
    self.assertAlmostEqual(delta["headway_s"]["median_delta"], .3)
    self.assertFalse(compare(driver, self.rows))

  def test_mask_malformed_or_overbroad_data(self):
    ok = self.ref.as_record()
    self.assertEqual(decode(json.dumps(ok).encode()), self.ref)
    self.assertEqual(parse_reference(ok), self.ref)
    for value in (None, [], b"bad", {}, {**ok, "gps": 37}, {**ok, "stop_s": -3},
                  {**ok, "stop_count": True}, {**ok, "stop_count": 0}, {**ok, "trip_count": 1},
                  {**ok, "stop_cm": float("nan")}, {**ok, "schema": 2}, {**ok, "offset_cm": .1}):
      self.assertIsNone(parse_reference(value))
    for raw in [b'\xff', b'[]', b'X'*1025, b'{"stop_s":1}', b'{"test":Infinity}']:
      self.assertIsNone(decode(raw))
      self.assertIsNone(load_reference(SimpleNamespace(get=lambda _, raw=raw: raw)))

  def test_onroad_does_not_write(self):
    store = Mock()
    store.get_bool.return_value = False
    for value in (self.ref, None):
      with self.assertRaises(RuntimeError):
        save(store, value)
    store.put.assert_not_called()
    store.remove.assert_not_called()

  def test_persistence_must_succeed(self):
    store = Mock()
    store.get_bool.return_value = True
    store.get.return_value = None
    with self.assertRaises(OSError):
      save(store, self.ref)
    store.put.assert_called_once()
    self.assertEqual(store.put.call_args[0][0], KEY)

  def test_isolated_private_params_roundtrip(self):
    from openpilot.common.params import Params
    from openpilot.common.prefix import OpenpilotPrefix
    with OpenpilotPrefix():
      params = Params()
      self.assertIsNone(load_reference(params))
      params.put_bool("IsOffroad", True, block=True)
      params.put_bool("SmoothStop", False, block=True)
      params.put("LaneChangeNeedTorque", 1, block=True)
      save(params, self.ref)
      self.assertEqual(load_reference(params), self.ref)
      self.assertNotIn(b'route', params.get(KEY))
      save(params, None)
      self.assertIsNone(load_reference(params))
      self.assertFalse(params.get_bool("SmoothStop"))
      self.assertEqual(params.get("LaneChangeNeedTorque"), 1)
