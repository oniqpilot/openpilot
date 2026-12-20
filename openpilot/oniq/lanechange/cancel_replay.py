"""Offline Ioniq 9 cancellation audit. Each rlog starts cold. Set --hold to keep an unlogged
maneuver active for the cancellation check, --ignore-lever to isolate the recorded BSM."""
import argparse

from openpilot.cereal import log
from openpilot.oniq.lanechange.cancel import LeverVeto
from openpilot.oniq.lanechange.lever import DEFAULT_MIN_KPH, LeverDesireHelper
from openpilot.oniq.lanechange.replay import OFF, STARTING, events, segment_files, side


def audit(path, hold=False, ignore_lever=False):
  dh = LeverDesireHelper(need_torque=0, lever_min_kph=DEFAULT_MIN_KPH)
  veto = LeverVeto()
  cs = lat = start = None
  print(path.parent.name)
  for e in sorted((ev for ev in events(path) if ev.which() in ('can', 'carState', 'carControl', 'modelV2')), key=lambda ev: ev.logMonoTime):
    ns = e.logMonoTime
    if start is None:
      start = ns
    t = (ns - start) / 1e9
    if e.which() == 'can':
      frames = [(f.address, f.dat, f.src) for f in e.can if f.address == 0x3C1]
      if frames:
        veto.observe([(ns, frames)])
    elif e.which() == 'carState':
      cs = e.carState
    elif e.which() == 'carControl':
      lat = e.carControl.latActive
    elif cs is not None and lat is not None:
      m = e.modelV2
      d = m.meta.desireState
      prob = 1.0 if hold else d[log.Desire.laneChangeLeft] + d[log.Desire.laneChangeRight]
      prev, direction = dh.lane_change_state, side(dh.lane_change_direction)
      dh.before_inference(cs, None if ignore_lever else veto.state, ns, lateral_active=lat)
      if prev != OFF and dh.lane_change_state == OFF:
        assert dh.desire == log.Desire.none
        cancel = veto.state.cancelLeftNs if direction == 'left' else veto.state.cancelRightNs
        print(f'{t:.3f} veto {direction} from={prev} lamps={int(cs.leftBlinker)}/{int(cs.rightBlinker)}',
              f'bsd={int(cs.leftBlindspot)}/{int(cs.rightBlindspot)} age_ms={(ns - veto.state.sampleNs)/1e6:.1f}',
              f'lever_delta_ms={(ns - cancel)/1e6:.1f}')
      dh.update(cs, lat, prob, m, now_ns=ns)
      if dh.lane_change_state == STARTING and prev != STARTING:
        print(f'{t:.3f} start {side(dh.lane_change_direction)} {cs.vEgo * 3.6:.1f} km/h')


if __name__ == '__main__':
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('paths', nargs='+')
  parser.add_argument('--hold', action='store_true')
  parser.add_argument('--ignore-lever', action='store_true')
  args = parser.parse_args()
  for file in segment_files(args.paths):
    audit(file, args.hold, args.ignore_lever)
