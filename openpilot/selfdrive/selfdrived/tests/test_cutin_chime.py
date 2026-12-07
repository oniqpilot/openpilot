import ast
from pathlib import Path
from types import SimpleNamespace

from openpilot.cereal import log
from openpilot.selfdrive.controls.lib import cutin_alert
from openpilot.selfdrive.selfdrived import events

EventName = log.OnroadEvent.EventName


def cutin_check():
  # Execute the real SelfdriveD method without importing device-only IPC/runtime modules.
  path = Path(__file__).resolve().parents[1] / 'selfdrived.py'
  tree = ast.parse(path.read_text(encoding='utf-8'))
  cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'SelfdriveD')
  method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == 'update_cutin_alert')
  namespace = {'EventName': EventName, **{name: getattr(cutin_alert, name) for name in dir(cutin_alert)}}
  exec(compile(ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[])), str(path), 'exec'), namespace)
  return namespace['update_cutin_alert']


class Messages(dict):
  def __init__(self, radar_state):
    super().__init__(radarState=radar_state)
    self.valid = {'radarState': True}


def radar_state(track_id, d_rel, y_rel, v_rel):
  rs = log.RadarState.new_message()
  lead = rs.init('leadsCutIn', 1)[0]
  for target in (lead, rs.leadTwo):
    target.radarTrackId = track_id
    target.dRel = d_rel
    target.yRel = y_rel
    target.vRel = v_rel
  rs.leadTwo.status = True
  return rs.as_reader()


def chimes(track_id, d_rel, y_rel, v_rel):
  state = SimpleNamespace(enabled=True, sm=Messages(radar_state(track_id, d_rel, y_rel, v_rel)),
                          cutin_audio_tracker=cutin_alert.CutinAlertTracker(), events=events.Events())
  cutin_check()(state)
  return EventName.radarCutin in state.events.names


def test_fresh_cutin_pulling_away_is_silent():
  # 02:34:18.66 on 2026-12-07: a car merged in 34.8 m ahead, pulling away at +2.18 m/s.
  assert not chimes(3500, 34.8, -2.34, 2.18)


def test_fresh_cutin_closing_fast_chimes():
  # 02:25:46.82 on 2026-12-07: a truck merged in 8.3 m ahead, closing at 3.68 m/s.
  assert chimes(2901, 8.3, -2.29, -3.68)
