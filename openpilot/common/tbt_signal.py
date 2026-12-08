"""Short native TBT / overtake lamp permissions; the persistent lamp-isolation mask remains."""
import math


def lane_request(journal, now):
  stamp = journal.get('time')
  request = journal.get('tbt_lane_request')
  mask = journal.get('mask', 0)
  if (type(stamp) in (int, float) and math.isfinite(stamp) and 0 <= now-stamp < .2 and
      journal.get('direction') == 2 and type(mask) is int and mask in (2, 3) and
      isinstance(request, str) and 0 < len(request) <= 100):
    return request
  return None


def overtake_request(journal, now):
  """Left-lamp mirror of lane_request: written only by the Kick process after its own left frames were sent.
  overtake_sent is the time of the last send that went out; a journal rewrite alone never extends the permission."""
  stamp = journal.get('time')
  sent = journal.get('overtake_sent')
  request = journal.get('overtake_lane_request')
  mask = journal.get('mask', 0)
  if (type(stamp) in (int, float) and math.isfinite(stamp) and 0 <= now-stamp < .2 and
      type(sent) in (int, float) and math.isfinite(sent) and 0 <= now-sent < .2 and
      journal.get('direction') == 1 and type(mask) is int and mask in (1, 3) and
      isinstance(request, str) and 0 < len(request) <= 100):
    return request
  return None
