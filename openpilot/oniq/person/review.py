"""Review the record-only pedestrian observer on logs. Run: python -m openpilot.oniq.person.review ROUTE_OR_RLOG [...]

Prints the time really observed with openpilot on the pedals, every gap with its reason, each time the rule would have slowed the
car (to be labelled right or wrong by eye), the scenes where the driver braked, and the delays on the device."""
import argparse
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass, field
import json

from .observer import FRAMES, OBSERVE_MIN, TAG
from .rule import SCORE, V_MAX, V_MIN

PERIOD = FRAMES*.05
JOIN = 3.  # seconds without a request that end one reaction
BRAKE_AFTER_PEDALS = .5  # the driver's brake ends openpilot's control, so look this far back
APPROACH = 2.  # seconds before the driver's brake that decide whether the scene was observed
RANGE = f'{V_MIN*3.6:.1f}-{V_MAX*3.6:.1f} km/h'  # where the rule can act


@dataclass
class Drive:
  results: list = field(default_factory=list)
  others: list = field(default_factory=list)  # start, state, total, late, off
  car: list = field(default_factory=list)  # t, v, brake, gas, openpilot on the pedals, wall clock offset
  exits: list = field(default_factory=list)


def read(events) -> Drive:
  """One drive's events in time order. Unknown event types from other builds are skipped."""
  drive, active, control, wall = Drive(), False, -1e9, 0.
  for event in events:
    try:
      which = event.which()
    except Exception:
      continue
    t = event.logMonoTime/1e9
    if which == 'clocks':
      wall = event.clocks.wallTimeNanos/1e9 - t
    elif which == 'carControl':
      active, control = event.carControl.longActive and event.valid, t
    elif which == 'carState' and event.valid:
      c = event.carState
      drive.car.append((t, c.vEgo, c.brakePressed, c.gasPressed, active and t-control < .2, wall))
    elif which == 'logMessage':
      if TAG not in event.logMessage and 'persond ' not in event.logMessage:
        continue
      message = json.loads(event.logMessage).get('msg', '')
      if isinstance(message, str) and message.startswith(TAG):
        record = json.loads(message[len(TAG):])
        (drive.results if record['kind'] == 'result' else drive.others).append(record)
      elif str(message).startswith(('persond exited', 'persond start failed')):
        drive.exits.append((t, message))
  return drive


CAR_GAP = .1  # seconds between car samples; a longer hole is unknown time


def counts(sample, after):
  """The one definition of counted time, for the hours and for the reactions: openpilot on the pedals, in the rule's speed range."""
  return sample[4] and not sample[2] and V_MIN <= sample[1] <= V_MAX and after[0]-sample[0] <= CAR_GAP


def timeline(drive):
  """[(t, state)]: 'observing' or the reason for the gap.

  A state line is written only on a change, so a later segment read alone, or a lost line, lacks it. The 10 s line and
  each result show the state too, but not when it began: a gap found that way starts right after the last sure moment."""
  lines = [(r['t'], 0, r['state'], None) for r in drive.others if r['kind'] == 'state']
  lines += [(r['t'], 0, 'off', None) for r in drive.others if r['kind'] == 'off'] + [(t, 0, 'off', None) for t, _ in drive.exits]
  lines += [(r['t'], 1, r['state'], None) for r in drive.others if r['kind'] == 'total']
  lines += [(r['t'], 2, 'observing', r) for r in drive.results]
  marks, sure = [], None
  for t, kind, state, r in sorted(lines, key=lambda x: x[:2]):
    if not marks or marks[-1][1] != state:
      if kind == 2:  # nothing known before it: its whole frame counts. After a gap: from the start of its inference
        begin = r['capture'] if not marks else max(marks[-1][0], t-r['infer_ms']/1000)
      else:
        begin = sure if kind == 1 and sure is not None else t
      marks.append((begin, state))
    sure = t
  return marks


def coverage(drive):
  """[(start, end, result)]: what each result saw, from its capture for one period, never past the next result or into a gap."""
  marks, spans = timeline(drive), []
  times = [t for t, _ in marks]
  for r, after in zip(drive.results, [*drive.results[1:], None], strict=False):
    i = bisect_right(times, r['t']) - 1  # the state in which the result was made
    if i < 0 or marks[i][1] != 'observing':
      continue
    end = min([r['capture']+PERIOD+.05] + ([after['capture']] if after else []) + times[i+1:i+2])
    spans.append((max(r['capture'], times[i]), end, r))
  return spans


def inside(spans, t):
  i = bisect_right(spans, t, key=lambda s: s[0]) - 1
  return i >= 0 and t < spans[i][1]


def exposure(drive):
  """Counted seconds: observed, or the reason for the gap."""
  marks, spans, spent = timeline(drive), coverage(drive), Counter()
  times = [t for t, _ in marks]
  for sample, after in zip(drive.car, drive.car[1:], strict=False):
    t = sample[0]
    if not counts(sample, after):
      continue
    i = bisect_right(times, t) - 1
    state = marks[i][1] if i >= 0 else 'not_known_yet' if marks else 'not_running'
    # observed only when a result covers the moment; the state alone is not proof
    spent['observed' if inside(spans, t) else 'no_result' if state == 'observing' else state] += after[0]-t
  return spent


def reactions(drive):
  """Requests that would have been stronger than the plan, ready in counted time, from results that count as observed. Joined within 3 s."""
  groups, times = [], [c[0] for c in drive.car]
  counted = [counts(a, b) for a, b in zip(drive.car, drive.car[1:], strict=False)]
  for start, end, r in coverage(drive):
    i = bisect_right(times, r['t']) - 1
    ready = 0 <= i < len(counted) and counted[i]
    if not r['would_slow'] or not ready or not any(counted[bisect_left(times, start):bisect_left(times, end)]):
      continue
    if groups and r['capture']-groups[-1][-1]['capture'] <= JOIN:
      groups[-1].append(r)
    else:
      groups.append([r])
  return groups


def brakes(drive):
  """Driver brake onsets that took over from openpilot, with what the observer had before them. Later results are context only."""
  found, last_active, spans = [], -1e9, coverage(drive)
  for before, now in zip(drive.car, drive.car[1:], strict=False):
    if before[4]:
      last_active = before[0]
    t = now[0]
    if not now[2] or before[2] or t-last_active > BRAKE_AFTER_PEDALS or not OBSERVE_MIN <= before[1] <= V_MAX:
      continue
    seen = sum(max(0., min(b, t)-max(a, t-APPROACH)) for a, b, _ in spans)/APPROACH
    ready = [r for _, b, r in spans if b > t-APPROACH and r['t'] < t]
    later = [r for r in drive.results if t <= r['t'] <= t+1.5]
    approach = [r for a, b, r in spans if b > t-APPROACH and a < t]  # frames from before the brake, whenever their result was ready
    people = [p for r in approach for p in r['people'] if not p['rider'] and p['score'] >= SCORE and p['z'] < 25 and abs(p['offset']) < 4]
    first, late = (next((r for r in q if r['rule']), None) for q in (ready, later))
    found.append({'t': t, 'v': before[1], 'observed': seen, 'people': len(people), 'closest_offset': min((abs(p['offset']) for p in people), default=None),
                  'rule_before_brake': None if first is None else t-first['t'], 'rule_after_brake': None if late is None else late['t']-t})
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
    delays += [(r['infer_ms'], r['age_ms'], r['behind']) for r in drive.results+[r for r in drive.others if r['kind'] == 'late']]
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
      if b['observed'] < .1:
        what = 'NOT OBSERVED'
      else:
        rule = 'MISSED' if b['rule_before_brake'] is None else f"fired {b['rule_before_brake']:.2f} s before the brake"
        if b['rule_before_brake'] is None and b['rule_after_brake'] is not None:
          rule += f" (fired {b['rule_after_brake']:.2f} s after it)"
        if b['v'] < V_MIN:
          rule += ' (too slow for the rule)'
        what = f"person {b['closest_offset']} m from path, rule {rule}" if b['people'] else 'no person seen'
        if b['observed'] < .7:
          what = f"only {b['observed']*100:.0f} % of the last {APPROACH:.0f} s observed, {what}"
      lines.append(f"  driver braked {clock(b['t']+wall)} {b['v']*3.6:.0f} km/h: {what}")
  observed = total.pop('observed', 0.)
  head = [f'observed with openpilot on the pedals, {RANGE}: {observed/3600:.2f} h',
          'gaps in the same conditions: ' + (', '.join(f'{k} {v/60:.1f} min' for k, v in total.most_common()) or 'none')]
  rate = f', {count/observed*3600:.1f} per observed hour. Label each by eye for the wrong ones.' if observed else ''
  head.append(f'would have slowed {count} times{rate}')
  if delays:
    infer, age, behind = zip(*delays, strict=True)
    head.append(f'device: inference p50 {percentile(infer, .5)} p95 {percentile(infer, .95)} max {max(infer)} ms, ' +
                f'result age p50 {percentile(age, .5)} p95 {percentile(age, .95)} max {max(age)} ms, ' +
                f'{sum(behind)} camera frames behind over {len(behind)} results')
  return '\n'.join(head+lines)


if __name__ == '__main__':
  from datetime import datetime
  from openpilot.tools.lib.logreader import LogReader
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument('logs', nargs='+', help='one drive each: a route. Give whole drives: a segment alone starts without the last state')
  print(report([(log, read(LogReader(log, sort_by_time=True))) for log in parser.parse_args().logs],
               clock=lambda t: datetime.fromtimestamp(t).strftime('%m-%d %H:%M:%S.%f')[:-5]))
