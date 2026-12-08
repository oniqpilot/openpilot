from types import SimpleNamespace

import pytest

from opendbc.car.hyundai.rear_gap import (REAR_INPUT_MAX_AGE_NS, adrv_hda_inputs, rear_distance_blocks,
                                         rear_lane_change_blocks, rear_zone_inputs)


def inputs(distance=20.0, status=1):
  now = 1_000_000_000
  values = {f"{side}_{field}": value for side in ("LR", "RR")
            for field, value in (("DETECT", status), ("DETECT_DISTANCE", distance))}
  camera = SimpleNamespace(_last_update_nanos=now, bus_timeout=False,
                           ts_nanos={name: {"COUNTER": now} for name in ("ADRV_0x1ea", "CCNC_0x162")},
                           dat={0x1EA: bytes(32), 0x162: bytes(32)},
                           vl={name: dict(values) for name in ("ADRV_0x1ea", "CCNC_0x162")})
  bsm = SimpleNamespace(_last_update_nanos=now, bus_timeout=False,
                        ts_nanos={"BLINDSPOTS_REAR_CORNERS": {"COUNTER": now}}, dat={0x1BA: bytes(24)},
                        vl={"BLINDSPOTS_REAR_CORNERS": dict.fromkeys((
                          "FL_INDICATOR", "INDICATOR_LEFT_TWO", "INDICATOR_LEFT_FOUR",
                          "FR_INDICATOR", "INDICATOR_RIGHT_TWO", "INDICATOR_RIGHT_FOUR"), 0)})
  return camera, bsm, ("ADRV_0x1ea", "CCNC_0x162")


@pytest.mark.parametrize('distance,blocked', [
  (0.0, True), (5.0, True), (19.9, True), (20.0, False), (20.1, False), (24.8, False),
  (24.9, True), (25.0, True), (25.5, True), (50.0, True), (-1.0, True), (float('nan'), True), (float('inf'), True),
])
def test_threshold_and_unknown_distance(distance, blocked):
  assert rear_lane_change_blocks(*inputs(distance)) == (blocked, blocked)


@pytest.mark.parametrize('field', ['FL_INDICATOR', 'INDICATOR_LEFT_TWO', 'INDICATOR_LEFT_FOUR',
                                  'FR_INDICATOR', 'INDICATOR_RIGHT_TWO', 'INDICATOR_RIGHT_FOUR'])
def test_bsd_always_vetoes_twenty_metre_gap(field):
  camera, bsm, sources = inputs()
  bsm.vl['BLINDSPOTS_REAR_CORNERS'][field] = 1
  left = field.startswith('FL') or 'LEFT' in field
  assert rear_lane_change_blocks(camera, bsm, sources) == (left, not left)


@pytest.mark.parametrize('name,state', [('ADRV_0x1ea', 4), ('CCNC_0x162', 30), ('CCNC_0x162', 31)])
def test_hidden_slot_is_not_clear(name, state):
  camera, bsm, sources = inputs()
  camera.vl[name]['RR_DETECT'] = state
  assert rear_lane_change_blocks(camera, bsm, sources) == (False, True)


def test_no_detection_is_not_a_positive_distance_measurement():
  assert rear_lane_change_blocks(*inputs(0, 0)) == (False, False)
  assert rear_lane_change_blocks(*inputs(20, 0)) == (True, True)


def test_disagreement_keeps_near_obstacle_instead_of_max_distance():
  camera, bsm, sources = inputs(23)
  camera.vl['CCNC_0x162']['RR_DETECT_DISTANCE'] = 3
  assert rear_lane_change_blocks(camera, bsm, sources) == (False, True)


@pytest.mark.parametrize('which,name,address', [('camera', 'ADRV_0x1ea', 0x1EA),
                                              ('camera', 'CCNC_0x162', 0x162),
                                              ('bsm', 'BLINDSPOTS_REAR_CORNERS', 0x1BA)])
@pytest.mark.parametrize('fault', ['old', 'future', 'missing_stamp', 'short_frame', 'bus_timeout'])
def test_stale_or_invalid_source_cannot_clear(which, name, address, fault):
  camera, bsm, sources = inputs()
  parser = camera if which == 'camera' else bsm
  if fault == 'old':
    parser.ts_nanos[name]['COUNTER'] -= REAR_INPUT_MAX_AGE_NS + 1
  elif fault == 'future':
    parser.ts_nanos[name]['COUNTER'] += 1
  elif fault == 'missing_stamp':
    parser.ts_nanos[name] = {}
  elif fault == 'short_frame':
    parser.dat[address] = b''
  else:
    parser.bus_timeout = True
  assert rear_lane_change_blocks(camera, bsm, sources) == (True, True)


def test_missing_bsd_and_missing_decoded_fields():
  camera, bsm, sources = inputs()
  assert rear_lane_change_blocks(camera, None, sources) == (True, True)
  del bsm.vl['BLINDSPOTS_REAR_CORNERS']['FR_INDICATOR']
  assert rear_lane_change_blocks(camera, bsm, sources) == (False, True)
  assert rear_distance_blocks({}, 'RR', {1})


def test_unobserved_optional_sources_do_not_claim_support():
  assert rear_lane_change_blocks(None, None, ()) == (False, False)
  camera, bsm, _ = inputs()
  assert rear_lane_change_blocks(camera, bsm, ('CCNC_0x162',)) == (False, False)


def test_schema_roundtrip_and_legacy_defaults():
  from opendbc.car import structs
  msg = structs.CarState.new_message()
  assert not msg.tbtRearInputsAvailable and msg.tbtRightRearBlocked
  msg.tbtRearInputsAvailable = True
  msg.tbtRightRearBlocked = False
  with structs.CarState.from_bytes(msg.to_bytes()) as decoded:
    assert decoded.tbtRearInputsAvailable and not decoded.tbtRightRearBlocked



def test_tbt_bsd_only_does_not_need_any_corner_message_or_gap():
  from opendbc.car.hyundai.rear_gap import tbt_bsd_inputs
  camera, bsm, _ = inputs(25.0)
  assert tbt_bsd_inputs(bsm, camera._last_update_nanos) == (True, False)
  camera.vl.clear()
  camera.dat.clear()
  assert tbt_bsd_inputs(bsm, camera._last_update_nanos) == (True, False)


@pytest.mark.parametrize('field', ['FR_INDICATOR', 'INDICATOR_RIGHT_TWO', 'INDICATOR_RIGHT_FOUR'])
def test_each_oem_right_warning_blocks_tbt(field):
  from opendbc.car.hyundai.rear_gap import tbt_bsd_inputs
  camera, bsm, _ = inputs()
  bsm.vl['BLINDSPOTS_REAR_CORNERS'][field] = 1
  assert tbt_bsd_inputs(bsm, camera._last_update_nanos) == (True, True)


@pytest.mark.parametrize('fault', ['old', 'future', 'missing_stamp', 'short_frame', 'bus_timeout', 'missing_field', 'absent'])
def test_tbt_bsd_missing_is_not_clear(fault):
  from opendbc.car.hyundai.rear_gap import tbt_bsd_inputs
  camera, bsm, _ = inputs()
  name = 'BLINDSPOTS_REAR_CORNERS'
  now = camera._last_update_nanos
  if fault == 'old':
    now += REAR_INPUT_MAX_AGE_NS + 1
  elif fault == 'future':
    bsm.ts_nanos[name]['COUNTER'] += 1
  elif fault == 'missing_stamp':
    bsm.ts_nanos[name] = {}
  elif fault == 'short_frame':
    bsm.dat[0x1BA] = bytes(8)
  elif fault == 'bus_timeout':
    bsm.bus_timeout = True
  elif fault == 'missing_field':
    del bsm.vl[name]['FR_INDICATOR']
  else:
    bsm = None
  assert tbt_bsd_inputs(bsm, now) == (False, True)


@pytest.mark.parametrize('field,expected', [
  ('INDICATOR_LEFT', (True, False)),
  ('INDICATOR_RIGHT', (False, True)),
])
def test_front_corner_1e5_bsd_blocks_when_1ba_indicators_are_zero(field, expected):
  from opendbc.car.hyundai.rear_gap import tbt_bsd_inputs
  camera, bsm, sources = inputs()
  now = camera._last_update_nanos
  bsm.ts_nanos['BLINDSPOTS_FRONT_CORNER_1'] = {'COUNTER': now}
  bsm.dat[0x1E5] = bytes(16)
  bsm.vl['BLINDSPOTS_FRONT_CORNER_1'] = {'INDICATOR_LEFT': 0, 'INDICATOR_RIGHT': 0, field: 1}
  assert rear_lane_change_blocks(camera, bsm, sources) == expected
  assert tbt_bsd_inputs(bsm, now) == (True, expected[1])


# --- overtake assist: rear_zone_inputs / adrv_hda_inputs (silence is never clear)


def zones(camera, sources):
  return rear_zone_inputs(camera, sources, camera._last_update_nanos)


def test_fresh_zero_is_clear_on_both_sides():
  camera, _, sources = inputs(0, 0)
  assert zones(camera, sources) == ((True, True), (True, True))


@pytest.mark.parametrize('distance,status', [
  (20.0, 1), (24.9, 1), (25.0, 1), (25.0, 0), (5.0, 0), (0.0, 1), (0.0, 30),
])
def test_any_reading_is_valid_but_not_clear(distance, status):
  camera, _, sources = inputs(distance, status)
  assert zones(camera, sources) == ((True, True), (False, False))


@pytest.mark.parametrize('fault', ['no_sources', 'stale', 'bus_timeout', 'short', 'missing_parser'])
def test_silence_is_invalid_not_clear(fault):
  camera, _, sources = inputs(0, 0)
  if fault == 'no_sources':
    sources = ()
  if fault == 'stale':
    camera.ts_nanos['CCNC_0x162'] = {"COUNTER": camera._last_update_nanos - REAR_INPUT_MAX_AGE_NS - 1}
  if fault == 'bus_timeout':
    camera.bus_timeout = True
  if fault == 'short':
    camera.dat[0x1EA] = bytes(8)
  if fault == 'missing_parser':
    assert rear_zone_inputs(None, sources, 0) == ((False, False), (False, False))
    return
  assert zones(camera, sources) == ((False, False), (False, False))


@pytest.mark.parametrize('value', [float('nan'), float('inf'), None, 'x'])
def test_unreadable_side_is_invalid_only_on_that_side(value):
  camera, _, sources = inputs(0, 0)
  camera.vl['ADRV_0x1ea']['LR_DETECT_DISTANCE'] = value
  assert zones(camera, sources) == ((False, True), (False, True))


def test_one_source_reading_spoils_clear_even_if_the_other_is_zero():
  camera, _, sources = inputs(0, 0)
  camera.vl['CCNC_0x162']['LR_DETECT_DISTANCE'] = 25.0  # raw 250: present, no distance
  assert zones(camera, sources) == ((True, True), (False, True))


def test_adrv_hda_inputs_fresh_only():
  camera, _, _ = inputs(0, 0)
  camera.vl['ADRV_0x1ea'].update(HDA_MODE2=2, AUTOLANECHANGE_MSG=3)
  now = camera._last_update_nanos
  assert adrv_hda_inputs(camera, now) == (2, 3)
  assert adrv_hda_inputs(camera, now + REAR_INPUT_MAX_AGE_NS + 1) == (0, 0)
  camera.vl['ADRV_0x1ea'].pop('HDA_MODE2')
  assert adrv_hda_inputs(camera, now) == (0, 0)
  assert adrv_hda_inputs(None, now) == (0, 0)
