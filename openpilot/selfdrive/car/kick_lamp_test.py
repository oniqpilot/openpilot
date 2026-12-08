"""Web-requested Kick lamp test (overtake assist T1).

The Carrot Web test page asks the web server for a lamp. The server writes a
short-lease request file while the page keeps beating; card reads it here and
offers it to KickOutput as the lowest-priority hold. Every existing Kick gate
(D, CAN validity, output lease, stock contract, neutral lever, no hazard,
opposite lamp, driver override) still decides whether a frame is sent.
"""
import math

from openpilot.selfdrive.carrot.bluetooth.model import RUNTIME, atomic_json, read_json

REQUEST_PATH = RUNTIME/'kick-test.json'
STATUS_PATH = RUNTIME/'kick-test-status.json'
PREFIX = 'kick-test:'
SOURCE = 'kick_test'
# The server renews every 0.2 s while the page beats. A request not renewed
# within LEASE is dead, so closing the page releases the lamp.
LEASE = .6
MAX_LAMP = 30.
READ_PERIOD = .1
STATUS_PERIOD = .1


def _stamp(value):
  return type(value) in (int, float) and math.isfinite(value)


def parse_request(value, now):
  """Return {'renewed', 'lamp'} for a live request, else None. lamp is None while only watching."""
  if not isinstance(value, dict) or not _stamp(value.get('renewed')):
    return None
  renewed = value['renewed']
  if not 0 <= now - renewed < LEASE:
    return None
  lamp = value.get('lamp')
  if lamp is not None:
    if not isinstance(lamp, dict):
      return None
    ident, direction, started = lamp.get('id'), lamp.get('direction'), lamp.get('started')
    if (not isinstance(ident, str) or not ident.startswith(PREFIX) or len(ident) > 100 or
        direction not in ('left', 'right') or not _stamp(started) or not started <= renewed or
        now - started >= MAX_LAMP):
      lamp = None
    else:
      lamp = {'id': ident, 'direction': direction, 'started': started}
  return {'renewed': renewed, 'lamp': lamp}


def request_payload(renewed, lamp=None):
  """The file body the web server writes. lamp: {'id', 'direction', 'started'} or None."""
  return {'renewed': renewed, 'lamp': lamp}


class LampTestSource:
  def __init__(self, *, path=REQUEST_PATH, status_path=STATUS_PATH, read=read_json, write=atomic_json):
    self.path, self.status_path = path, status_path
    self.read, self.write = read, write
    self.raw = None
    self.read_at = self.status_at = -math.inf

  def poll(self, now):
    if not 0 <= now - self.read_at < READ_PERIOD:
      self.read_at = now
      try:
        self.raw = self.read(self.path, None)
      except (OSError, ValueError):
        self.raw = None
    return parse_request(self.raw, now)

  def hold(self, now):
    """A KickOutput hold for the live test lamp. Call only when the common source offers nothing."""
    request = self.poll(now)
    lamp = request and request['lamp']
    if lamp is None:
      return None
    # Start freshness is judged on the renewal, so a dead page never starts a lamp.
    return {'id': lamp['id'], 'direction': lamp['direction'], 'time': request['renewed'], 'source': SOURCE}

  def publish(self, now, kick):
    """Expose the Kick gates to the page while it is open. Nothing is written otherwise."""
    if 0 <= now - self.status_at < STATUS_PERIOD or self.poll(now) is None:
      return
    self.status_at = now
    driver_valid = kick.driver_direction is not None and 0 <= now - kick.driver_stamp < .35
    status = {
      'time': now,
      'configured': bool(kick.configured),
      'owner': bool(kick.owner.held),
      'admitted': bool(kick.contract_admitted),
      'ready': bool(kick.ready),
      'request_id': kick.request_id,
      'side': kick.request_side,
      'accepted_id': kick.accepted_id,
      'first_sent': kick.first_sent,
      'request_started': kick.request_started if kick.request_id is not None else None,
      'driver_valid': driver_valid,
      'driver_direction': kick.driver_direction if driver_valid else None,
    }
    try:
      self.write(self.status_path, status)
    except OSError:
      pass
