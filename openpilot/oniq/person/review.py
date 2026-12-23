"""Review the record-only pedestrian observer on logs. Run: python -m openpilot.oniq.person.review ROUTE_OR_RLOG [...]

Prints the time really observed with openpilot on the pedals, every gap with its reason, each time the rule would have slowed the
car (to be labelled right or wrong by eye), the scenes where the driver braked, and the delays on the device."""
import argparse
from collections import Counter
from dataclasses import dataclass, field
import json

from .observer import FRAMES, OBSERVE_MIN, TAG
from .rule import V_MAX, V_MIN

PERIOD = FRAMES*.05
JOIN = 3.  # seconds without a request that end one reaction
BRAKE_AFTER_PEDALS = .5  # the driver's brake ends openpilot's control, so look this far back


@dataclass
class Drive:
  results: list = field(default_factory=list)
  others: list = field(default_factory=list)  # start, state, total, off
  car: list = field(default_factory=list)  # t, v, brake, gas, long_active, wall clock offset
  exits: list = field(default_factory=list)


def read(events) -> Drive:
  """One drive's events in time order. Unknown event types from other builds are skipped."""
  drive, active, wall = Drive(), False, 0.
  for event in events:
    try:
      which = event.which()
    except Exception:
      continue
    t = event.logMonoTime/1e9
    if which == 'clocks':
      wall = event.clocks.wallTimeNanos/1e9 - t
    elif which == 'carControl':
      active = event.carControl.longActive
    elif which == 'carState':
      c = event.carState
      drive.car.append((t, c.vEgo, c.brakePressed, c.gasPressed, active, wall))
    elif which == 'logMessage':
      if TAG not in event.logMessage and 'persond exited' not in event.logMessage:
        continue
      message = json.loads(event.logMessage).get('msg', '')
      if isinstance(message, str) and message.startswith(TAG):
        record = json.loads(message[len(TAG):])
        (drive.results if record['kind'] == 'result' else drive.others).append(record)
      elif 'persond exited' in str(message):
        drive.exits.append((t, message))
  return drive


def exposure(drive):
  """Seconds with openpilot on the pedals in the rule's speed range: observed, or the reason for the gap."""
  marks = sorted([(r['t'], r['state']) for r in drive.others if r['kind'] == 'state'] +
                 [(r['t'], 'off') for r in drive.others if r['kind'] == 'off'] + [(t, 'off') for t, _ in drive.exits])
  spent, i, state = Counter(), 0, 'not_running'
  captures, j = [r['capture'] for r in drive.results], 0
  for (t, v, _, _, active, _), (after, *_) in zip(drive.car, drive.car[1:], strict=False):
    while i < len(marks) and marks[i][0] <= t:
      state = marks[i][1]
      i += 1
    while j < len(captures) and captures[j] < t-PERIOD*1.5:  # a result covers its own period and half of the next
      j += 1
    if not active or not V_MIN <= v <= V_MAX or after-t > .5:
      continue
    seen = j < len(captures) and captures[j] <= t
    # observed only when a result covers the moment; the state alone is not proof
    spent['observed' if seen else 'no_result' if state == 'observing' else state] += after-t
  return spent


def reactions(drive):
  """Requests that would have been stronger than the plan while openpilot had the pedals, joined within 3 s."""
  groups = []
  for r in drive.results:
    if not (r['would_slow'] and r['long_active']):
      continue
    if groups and r['capture']-groups[-1][-1]['capture'] <= JOIN:
      groups[-1].append(r)
    else:
      groups.append([r])
  return groups


def brakes(drive):
  """Driver brake onsets that took over from openpilot while the observer could see, with what it had."""
  found, last_active = [], -1e9
  for before, now in zip(drive.car, drive.car[1:], strict=False):
    if before[4]:
      last_active = before[0]
    t = now[0]
    if not now[2] or before[2] or t-last_active > BRAKE_AFTER_PEDALS or not OBSERVE_MIN <= now[1] <= V_MAX:
      continue
    near = [r for r in drive.results if t-3 <= r['t'] <= t+1.5]
    people = [p for r in near for p in r['people'] if not p['rider'] and p['score'] >= .45 and p['z'] < 25 and abs(p['offset']) < 4]
    first = next((r for r in near if r['rule']), None)
    found.append({'t': t, 'v': now[1], 'covered': len(near), 'people': len(people), 'closest_offset': min((abs(p['offset']) for p in people), default=None),
                  'rule_before_brake': None if first is None else round(t-first['t'], 2)})
  return found


def percentile(values, q):
  values = sorted(values)
  return values[min(len(values)-1, int(q*len(values)))] if values else None


def report(drives, clock=lambda t: f'{t:.1f}'):
  """Text report over any number of (name, Drive)."""
  total, lines, count, delays = Counter(), [], 0, []
  for name, drive in drives:
    spent = exposure(drive)
    total.update(spent)
    delays += [(r['infer_ms'], r['age_ms'], r['missed']) for r in drive.results]
    lines.append(f'== {name}')
    wall = drive.car[-1][5] if drive.car else 0.
    for r in drive.others:
      if r['kind'] in ('start', 'off'):
        lines.append(f"  {r['kind']} {clock(r['t']+wall)} {r.get('reason', '')}")
    lines += [f'  {message}' for _, message in drive.exits]
    for group in reactions(drive):
      count += 1
      a = group[0]
      strongest = min(r['request'] for r in group)
      lines.append(f"  would slow {clock(a['t']+wall)} frame {a['frame']} {a['v']*3.6:.0f} km/h rule {a['rule']} at {a['distance']} m " +
                   f"radar {'yes' if a['radar'] else 'no'} request {strongest} plan {a['plan']} for {group[-1]['t']-a['t']+PERIOD:.1f} s")
    for b in brakes(drive):
      if not b['covered']:
        what = 'NOT OBSERVED'
      elif not b['people']:
        what = 'no person seen'
      else:
        rule = 'MISSED' if b['rule_before_brake'] is None else f"{b['rule_before_brake']:+.2f} s before the brake"
        if b['v'] < V_MIN:
          rule += ' (too slow for the rule)'
        what = f"person {b['closest_offset']} m from path, rule {rule}"
      lines.append(f"  driver braked {clock(b['t']+wall)} {b['v']*3.6:.0f} km/h: {what}")
  observed = total.pop('observed', 0.)
  head = [f'observed with openpilot on the pedals, 5-40 km/h: {observed/3600:.2f} h',
          'gaps in the same conditions: ' + (', '.join(f'{k} {v/60:.1f} min' for k, v in total.most_common()) or 'none')]
  rate = f', {count/observed*3600:.1f} per observed hour. Label each by eye for the wrong ones.' if observed else ''
  head.append(f'would have slowed {count} times{rate}')
  if delays:
    infer, age, missed = zip(*delays, strict=True)
    head.append(f'device: inference p50 {percentile(infer, .5)} p95 {percentile(infer, .95)} max {max(infer)} ms, ' +
                f'result age p50 {percentile(age, .5)} p95 {percentile(age, .95)} max {max(age)} ms, missed periods {sum(missed)} of {len(missed)+sum(missed)}')
  return '\n'.join(head+lines)


if __name__ == '__main__':
  from datetime import datetime
  from openpilot.tools.lib.logreader import LogReader
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument('logs', nargs='+', help='one drive each: route, or rlog path')
  print(report([(log, read(LogReader(log, sort_by_time=True))) for log in parser.parse_args().logs],
               clock=lambda t: datetime.fromtimestamp(t).strftime('%m-%d %H:%M:%S.%f')[:-5]))
