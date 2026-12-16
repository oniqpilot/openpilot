import bz2
import json
import unittest

import zstandard

from openpilot.oniq.compat import fieldmap, fixtures, logs, view
from openpilot.oniq.compat.view import AbsentField, fork_view
from openpilot.oniq.schema.table import FORK_TSV, STOCK_TSV, read_tsv


def fork_bytes() -> bytes:
  return fixtures.FORK_RLOG.read_bytes()


def stock_bytes() -> bytes:
  return fixtures.STOCK_RLOG.read_bytes()


def without_init(data: bytes, dialect: str) -> bytes:
  schema = logs.schema(dialect)
  return b"".join(e.as_builder().to_bytes() for e in schema.Event.read_multiple_bytes(data) if _which(e) != "initData")


def _which(event):
  import capnp
  try:
    return event.which()
  except capnp.KjException:
    return None


class TestFixtures(unittest.TestCase):
  def test_committed_bytes_are_what_the_schemas_write(self):
    # a schema edit on either side changes the bytes: regenerate on purpose, never by accident
    self.assertEqual(fixtures.build_fork_log(), fork_bytes())
    self.assertEqual(fixtures.build_stock_log(), stock_bytes())


class TestForkLogs(unittest.TestCase):
  def test_fork_log_decodes_to_golden(self):
    log = logs.read_log(fixtures.FORK_RLOG)
    self.assertEqual((log.dialect, log.version), ("fork", "0.11.1"))
    self.assertEqual(fixtures.fork_snapshot(log), json.loads(fixtures.FORK_GOLDEN.read_text()))

  def test_older_fork_fields_read_as_not_written(self):
    golden = json.loads(fixtures.FORK_GOLDEN.read_text())
    old = [row for row in golden if row["which"] == "carState"][1]["fields"]
    self.assertIsNone(old["bodyState"])  # pointer never written: absent, not a default struct
    self.assertIsNone(old["tpms"])
    self.assertEqual(old["laneLineInfoMonoTime"], 0)  # primitives cannot say: 0 is the bridge's "no report"

  def test_compressed(self):
    for packed in (zstandard.ZstdCompressor().compress(fork_bytes()), bz2.compress(fork_bytes())):
      log = logs.read_log(packed)
      self.assertEqual(fixtures.fork_snapshot(log), json.loads(fixtures.FORK_GOLDEN.read_text()))

  def test_zstd_skippable_frame_and_several_frames(self):
    skippable = (0x184D2A50).to_bytes(4, "little") + (3).to_bytes(4, "little") + b"abc"
    raw = fork_bytes()
    zstd = zstandard.ZstdCompressor()
    for packed in (skippable + zstd.compress(raw), zstd.compress(raw[:100]) + zstd.compress(raw[100:])):
      self.assertEqual(logs.decompress(packed), raw)
      self.assertEqual(logs.read_log(packed).dialect, "fork")

  def test_stock_names_would_misread_fork_bytes(self):
    # why read_log exists: the stock schema reads the fork's bytes without complaint, and wrongly
    with logs.stock_schema().Event.from_bytes(_nth(fork_bytes(), 9)) as e:
      self.assertEqual(e.which(), "chestnutGpuState")  # a youtube encode index at @153
    # same ordinal and type, different unit: the fork's absolute inertia arrives as stock's per-kg value
    fork_event = logs.fork_schema().Event.new_message()
    fork_event.init("carParams").rotationalInertia = 2500.0
    with logs.stock_schema().Event.from_bytes(fork_event.to_bytes()) as e:
      self.assertEqual(e.carParams.rotationalInertiaPerMass, 2500.0)
    # different types at CarState @58-61: stock reads its own fields as unset, so the fork's values just vanish
    with logs.stock_schema().Event.from_bytes(_nth(fork_bytes(), 1)) as e:
      self.assertFalse(e.carState.blockPcmEnable or e.carState.carNotReady or e.carState.steeringDisengage)

  def test_fork_log_refused_as_stock(self):
    with self.assertRaisesRegex(logs.DialectMismatch, "0.11.1"):
      logs.read_log(fork_bytes(), dialect="stock")
    # without initData, the fork-only union member @154 still gives it away
    with self.assertRaisesRegex(logs.DialectMismatch, "union member"):
      logs.read_log(without_init(fork_bytes(), "fork"), dialect="stock")


class TestDialect(unittest.TestCase):
  def test_auto(self):
    self.assertEqual(logs.read_log(fork_bytes()).dialect, "fork")
    self.assertEqual(logs.read_log(stock_bytes()).dialect, "stock")

  def test_versions(self):
    for version, dialect in (("0.11.1", "fork"), ("0.9.7", "fork"), ("1.0", "stock"), ("1.2.3-release", "stock"), ("10.0", "stock")):
      self.assertEqual(logs.dialect_of_version(version), dialect)
    for bad in ("", "release", "v1.0", "x.1"):
      with self.assertRaises(logs.UnknownDialect):
        logs.dialect_of_version(bad)

  def test_no_init_data_fails_closed(self):
    data = without_init(stock_bytes(), "stock")
    with self.assertRaises(logs.UnknownDialect):
      logs.read_log(data)
    self.assertEqual(logs.read_log(data, dialect="stock").dialect, "stock")  # the caller decides, explicitly

  def test_unparseable_version_with_explicit_dialect(self):
    for version in ("", "release"):
      init = logs.stock_schema().Event.new_message()
      init.init("initData").version = version
      data = init.to_bytes() + without_init(stock_bytes(), "stock")
      with self.assertRaises(logs.UnknownDialect):
        logs.read_log(data)
      log = logs.read_log(data, dialect="stock")  # the caller decides, as with no initData
      self.assertEqual((log.dialect, log.version), ("stock", version))

  def test_contradicting_caller_fails(self):
    with self.assertRaises(logs.DialectMismatch):
      logs.read_log(stock_bytes(), dialect="fork")
    with self.assertRaises(ValueError):
      logs.read_log(stock_bytes(), dialect="carrot")


class TestStockView(unittest.TestCase):
  @staticmethod
  def events_of(which):
    return next(e for e in logs.read_log(stock_bytes()) if e.which() == which)

  def setUp(self):
    self.events = {e.which(): e for e in logs.read_log(stock_bytes())}

  def test_golden(self):
    self.assertEqual(fixtures.stock_view_snapshot(logs.read_log(stock_bytes())), json.loads(fixtures.STOCK_GOLDEN.read_text()))

  def test_renamed_service(self):
    v = fork_view(self.events["radarTracks"])
    self.assertEqual(v.which(), "liveTracks")
    self.assertEqual(v.liveTracks.points[0].trackId, 33)
    self.assertEqual(fork_view(self.events["extrinsicsCalibration"]).which(), "liveCalibration")

  def test_renamed_field(self):
    lead = fork_view(self.events["radarState"]).radarState.leadOne
    self.assertTrue(lead.status)  # stock LeadData.present @11

  def test_absent_is_never_a_default(self):
    cs = fork_view(self.events["carState"]).carState
    self.assertTrue(cs.parkingBrake)
    # stock wrote deprecated.brakeLights = True at the fork's @19, and blockPcmEnable at the fork's softHoldActive @60
    for name in ("brakeLights", "softHoldActive", "speedLimit", "bodyState", "tpms", "laneLineInfoMonoTime"):
      with self.assertRaises(AbsentField):
        getattr(cs, name)
      self.assertEqual(getattr(cs, name, "fallback"), "fallback")
    with self.assertRaises(AttributeError) as e:
      _ = cs.notAFieldAnywhere
    self.assertNotIsInstance(e.exception, AbsentField)

  def test_inactive_member(self):
    v = fork_view(self.events["carState"])
    with self.assertRaises(AbsentField):
      _ = v.radarState
    self.assertEqual(getattr(v, "radarState", None), None)

  def test_stock_only_member(self):
    v = fork_view(self.events["chestnutState"])
    self.assertEqual(v.which(), "chestnutState")  # never "youtubeRoadEncodeData", the fork's @152


class TestForkNamed(unittest.TestCase):
  def test_both_dialects_read_by_fork_names(self):
    for source, dialect in ((fixtures.FORK_RLOG, "fork"), (fixtures.STOCK_RLOG, "stock")):
      got, events = view.fork_named(source)
      self.assertEqual(got, dialect)
      tracks = next(e for e in events if e.which() == "liveTracks")
      self.assertEqual(tracks.liveTracks.points[0].trackId, 33)
      lead = next(e for e in events if e.which() == "radarState").radarState.leadOne
      self.assertTrue(lead.status)
      cs = next(e for e in events if e.which() == "carState").carState
      # a fork log has the value; a stock log says it has none (never 0)
      self.assertEqual(getattr(cs, "speedLimit", None), 60.0 if dialect == "fork" else None)
      # every event's own member reads, as the bridge's FrameClock.feed does for each event it is given
      for e in events:
        getattr(e, e.which())

  def test_every_kept_stock_service_reads(self):
    # all stock Event members, not only the fixture's: fork_named keeps exactly those whose own member read works
    stock = read_tsv(STOCK_TSV)
    fork_name = {stock_name: fork for fork, stock_name in view.SERVICE_RENAMES.items()}
    kept = []
    for (space, _), (name, _) in stock.items():
      if space != "Event" or name.startswith("deprecated"):
        continue
      status, detail = view.resolve("Event", fork_name.get(name, name))
      if status == "mapped":
        self.assertEqual(detail, name)
        kept.append(name)
    self.assertIn("radarTracks", kept)
    self.assertNotIn("chestnutState", kept)

  def test_stock_only_services_are_left_out(self):
    _, events = view.fork_named(fixtures.STOCK_RLOG)
    whiches = [e.which() for e in events]
    written = [e.which() for e in logs.read_log(fixtures.STOCK_RLOG).events]
    for dropped in ("chestnutState", "sensorEventDEPRECATED"):  # stock-only, and a DEPRECATED slot the fork also names
      self.assertIn(dropped, written)
      self.assertNotIn(dropped, whiches)
    # everything else is kept, renamed to fork names: wideRoadEncodeIdx is outside the bridge's services
    expected = [view._STOCK_TO_FORK_SERVICE.get(w, w) for w in written if w not in ("chestnutState", "sensorEventDEPRECATED")]
    self.assertEqual(whiches, expected)
    wide = next(e for e in events if e.which() == "wideRoadEncodeIdx").wideRoadEncodeIdx
    self.assertEqual((wide.frameId, wide.segmentId), (5, 1))


class TestFieldMap(unittest.TestCase):
  def test_every_read_resolves_as_recorded(self):
    for row in fieldmap.BRIDGE + fieldmap.EVAL + fieldmap.SCARAB:
      with self.subTest(path=row.path):
        self.assertEqual(fieldmap.resolve_path(row.path), row.expect)

  def test_bridge_absent_rows_say_what_happens(self):
    for row in fieldmap.BRIDGE + fieldmap.EVAL + fieldmap.SCARAB:
      with self.subTest(path=row.path):
        if row.expect == "absent":
          self.assertIn(row.if_absent, ("hidden", "crash", "default", "row dropped"))
          self.assertTrue(row.where)
        else:
          self.assertEqual(row.if_absent, "")

  def test_enum_gaps(self):
    # every enum the bridge and the lab read has the same names in both schemas, except onroad event names
    gaps = fieldmap.enum_gaps(fieldmap.BRIDGE + fieldmap.EVAL + fieldmap.SCARAB)
    self.assertEqual(list(gaps), ["OnroadEvent.EventName"])
    fork_only, stock_only = gaps["OnroadEvent.EventName"]
    self.assertEqual(len(fork_only), 45)
    self.assertIn("trafficSignGreen", fork_only)
    self.assertIn("bigModelLoading", stock_only)

  def test_lab_lists(self):
    self.assertEqual([r.path for r in fieldmap.to_fix(fieldmap.SCARAB)], ["modelV2.meta.desire"])
    self.assertEqual(fieldmap.to_fix(fieldmap.EVAL)[0].path, "carState.vCluRatio")
    self.assertEqual(len(fieldmap.to_fix(fieldmap.EVAL)), 21)

  def test_slice5_list(self):
    self.assertEqual([r.path for r in fieldmap.to_fix()], [
      "carState.brakeLights", "carState.speedLimit", "carState.softHoldActive",
      "liveTracks.points.aRel", "liveTracks.points.radarSource", "carParams.extFlags",
      "longitudinalPlan.xState", "longitudinalPlan.trafficState", "longitudinalPlan.signalObservationColor",
      "longitudinalPlan.signalDetectionSuspended",
    ])


class TestRenameTables(unittest.TestCase):
  def test_renames_keep_ordinal_and_type(self):
    fork, stock = read_tsv(FORK_TSV), read_tsv(STOCK_TSV)
    by_name = lambda t: {(s, n): (o, ty) for (s, o), (n, ty) in t.items()}  # noqa: E731
    f, s = by_name(fork), by_name(stock)
    for (space, name), stock_name in view.FIELD_RENAMES.items():
      with self.subTest(field=f"{space}.{name}"):
        fo, ft = f[(space, name)]
        so, st = s[(view.stock_space(space), stock_name)]
        self.assertEqual(fo, so)
        self.assertEqual(view._stock_type(ft), st)

  def test_same_name_other_type_is_absent(self):
    # SelfdriveState.alertSound: the fork's HUD enum @8, stock's own new enum @13. Same name, other meaning.
    self.assertEqual(view.resolve("SelfdriveState", "alertSound")[0], "absent")
    with self.assertRaises(AbsentField):
      _ = fork_view(TestStockView.events_of("selfdriveState")).selfdriveState.alertSound
    # a struct type renamed with its parent still maps: LiveDelayData.Status is stock LateralDelay.Status
    self.assertEqual(view.resolve("LiveDelayData", "status"), ("mapped", "status"))

  def test_struct_renames_exist(self):
    fork_spaces = {s for s, _ in read_tsv(FORK_TSV)}
    stock_spaces = {s for s, _ in read_tsv(STOCK_TSV)}
    for old, new in view.STRUCT_RENAMES.items():
      self.assertIn(old, fork_spaces)
      self.assertNotIn(old, stock_spaces)
      self.assertIn(new, stock_spaces)


def _nth(data: bytes, n: int) -> bytes:
  for i, e in enumerate(logs.fork_schema().Event.read_multiple_bytes(data)):
    if i == n:
      return e.as_builder().to_bytes()
  raise IndexError(n)


if __name__ == "__main__":
  unittest.main()
