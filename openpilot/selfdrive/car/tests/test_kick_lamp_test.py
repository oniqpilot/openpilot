from types import SimpleNamespace as NS

import pytest

from openpilot.selfdrive.car import hyundai_kick as kick
from openpilot.selfdrive.car import kick_lamp_test as lamp_test


def lamp(started=10., ident='kick-test:parked_left:1', direction='left'):
  return {'id': ident, 'direction': direction, 'started': started}


class Files:
  def __init__(self):
    self.request = None
    self.reads = 0
    self.written = []

  def read(self, path, default=None):
    self.reads += 1
    return self.request if self.request is not None else default

  def write(self, path, value):
    self.written.append(value)

  def source(self):
    return lamp_test.LampTestSource(read=self.read, write=self.write)


def test_parse_accepts_live_watch_and_lamp():
  assert lamp_test.parse_request(lamp_test.request_payload(10.), 10.3) == {'renewed': 10., 'lamp': None}
  parsed = lamp_test.parse_request(lamp_test.request_payload(10.2, lamp()), 10.3)
  assert parsed['lamp'] == lamp()


@pytest.mark.parametrize('payload, now', [
  (lamp_test.request_payload(10., lamp()), 10.01 + lamp_test.LEASE),       # lease expired: page gone
  (lamp_test.request_payload(10.5, lamp()), 10.4),                         # renewal from the future
  ({'renewed': float('nan'), 'lamp': None}, 10.),
  ({'renewed': True, 'lamp': None}, 1.),
  ('not a dict', 10.),
])
def test_parse_rejects_dead_requests(payload, now):
  assert lamp_test.parse_request(payload, now) is None


@pytest.mark.parametrize('bad', [
  lamp(ident='lane:1'),                       # not a test id: never admitted as a test lamp
  lamp(ident='kick-test:' + 'x' * 100),
  lamp(direction='both'),
  lamp(started=10.25),                        # started after the renewal
  lamp(started=10.2 - lamp_test.MAX_LAMP),    # outlived the cap
])
def test_parse_drops_invalid_lamp_but_keeps_watch(bad):
  assert lamp_test.parse_request(lamp_test.request_payload(10.2, bad), 10.3) == {'renewed': 10.2, 'lamp': None}


def test_source_reads_at_most_ten_times_a_second_but_expires_on_time():
  files = Files()
  files.request = lamp_test.request_payload(10., lamp(started=10.))
  source = files.source()
  assert source.hold(10.05)['direction'] == 'left'
  for now in (10.06, 10.09, 10.12):
    source.hold(now)
  assert files.reads == 1
  # The cached body is re-judged with the current clock, so the lease still ends the lamp.
  assert source.hold(10.149) is not None
  assert source.hold(10.01 + lamp_test.LEASE) is None
  assert files.reads == 2


def test_hold_is_not_a_lane_source_and_uses_renewal_time():
  files = Files()
  files.request = lamp_test.request_payload(12.4, lamp(started=10.))
  hold = files.source().hold(12.5)
  assert hold == {'id': 'kick-test:parked_left:1', 'direction': 'left', 'time': 12.4, 'source': 'kick_test'}


def test_status_is_written_only_while_the_page_watches():
  files = Files()
  source = files.source()
  state = NS(configured=True, owner=NS(held=True), contract_admitted=True, ready=True, request_id=None, request_side=0,
             accepted_id=None, first_sent=None, request_started=0., driver_direction=0, driver_stamp=10.)
  source.publish(10.1, state)
  assert files.written == []
  files.request = lamp_test.request_payload(10.1)
  source.read_at = -1.
  source.publish(10.2, state)
  source.publish(10.25, state)
  assert len(files.written) == 1
  assert files.written[0]['driver_valid'] is True and files.written[0]['driver_direction'] == 0
  state.driver_stamp = 9.
  source.publish(10.31, state)
  assert files.written[-1]['driver_valid'] is False and files.written[-1]['driver_direction'] is None


@pytest.fixture
def harness(monkeypatch):
  values = {'CanfdBlinkerKick': True, 'IsOnroad': True}
  params = NS(get_bool=lambda key: values.get(key, False))
  cp = NS(brand='hyundai', flags=0, passive=False, safetyConfigs=[NS(safetyParam=32768)])
  owner = NS(held=False, renewed=10., acquire=lambda ready: setattr(owner, 'held', ready))
  monkeypatch.setattr(kick, 'Owner', lambda name: owner)
  record = {}
  worker = NS(process=NS(poll=lambda: None), latest=lambda: record, send=lambda value: None, close=lambda **kw: None)
  monkeypatch.setattr(kick, 'Process', lambda *args: worker)
  output = kick.KickOutput(cp, params)
  files = Files()
  output.lamp_test = files.source()
  cs = NS(canValid=True, gearShifter='drive', blinkerLever=False, leftBlinker=False, rightBlinker=False)
  return output, record, files, cs


def idle(record, now):
  record.update(stamp=now, ok=True, events=[], hold=None)


def renew(files, now, ident='kick-test:parked_left:1', direction='left', started=10.):
  # The card source reads at most every 0.1 s; these tests step by >= 0.1 s.
  files.request = lamp_test.request_payload(now, lamp(started, ident, direction))


def test_test_lamp_is_a_hold_not_a_tap_and_releases_with_the_lease(harness):
  output, record, files, cs = harness
  idle(record, 10.)
  renew(files, 10.)
  assert output.request(cs, 10., True, True) == 3
  assert output.request_id == 'kick-test:parked_left:1' and not output.tapping
  assert output.tbt_lane_id is None
  now = 10.
  while now < 26.:
    now = round(now + .2, 2)
    idle(record, now)
    renew(files, now)
    assert output.request(cs, now, True, True) == 3
  # The page stops renewing: the lamp ends inside the lease, then the id never restarts.
  for now in (26.3, 26.5, 26.75):
    idle(record, now)
    output.request(cs, now, True, True)
  assert output.request_id is None
  renew(files, 26.8)
  idle(record, 26.9)
  assert output.request(cs, 26.9, True, True) == 0


def test_right_test_lamp_never_gains_tbt_lane_permission(harness):
  output, record, files, cs = harness
  idle(record, 10.)
  renew(files, 10., ident='kick-test:parked_right:1', direction='right')
  assert output.request(cs, 10., True, True) == 4
  assert output.tbt_lane_id is None


def test_common_source_wins_and_ends_the_test_lamp(harness):
  output, record, files, cs = harness
  idle(record, 10.)
  renew(files, 10.)
  assert output.request(cs, 10., True, True) == 3
  record.update(stamp=10.2, ok=True, events=[], hold={'id': 'lane-1', 'direction': 'right', 'time': 10.2, 'source': 'lane'})
  renew(files, 10.2)
  output.request(cs, 10.2, True, True)
  assert output.request_id != 'kick-test:parked_left:1'


def test_lever_ends_the_test_lamp_without_restart(harness):
  output, record, files, cs = harness
  idle(record, 10.)
  renew(files, 10.)
  assert output.request(cs, 10., True, True) == 3
  cs.blinkerLever = True
  idle(record, 10.2)
  renew(files, 10.2)
  assert output.request(cs, 10.2, True, True) == 0
  assert output.request_id is None
  cs.blinkerLever = False
  idle(record, 10.4)
  renew(files, 10.4)
  assert output.request(cs, 10.4, True, True) == 0


@pytest.mark.parametrize('fault', ['gear', 'hazard', 'not_ready', 'stale_worker'])
def test_existing_kick_gates_still_block_the_test_lamp(harness, fault):
  output, record, files, cs = harness
  idle(record, 9.0 if fault == 'stale_worker' else 10.)
  renew(files, 10.)
  ready = fault != 'not_ready'
  if fault == 'gear':
    cs.gearShifter = 'park'
  if fault == 'hazard':
    cs.leftBlinker = cs.rightBlinker = True
  assert output.request(cs, 10., True, ready) == 0
  assert output.request_id is None


def test_unconfigured_car_never_reads_the_test_request(harness):
  output, record, files, cs = harness
  output.configured = False
  idle(record, 10.)
  renew(files, 10.)
  assert output.request(cs, 10., True, True) == 0
  assert files.reads == 0
