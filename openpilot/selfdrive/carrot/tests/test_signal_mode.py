import ast
import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from openpilot.selfdrive.carrot import signal_mode as policy
from openpilot.selfdrive.carrot.signal_start_guard import SignalStartRuntime
from openpilot.selfdrive.carrot.signal_stop_prepare import SignalStopPrepare, PrepareAccel
from openpilot.selfdrive.carrot.tests.test_signal_assist_runtime import SM
from openpilot.selfdrive.carrot.tests.test_signal_stop_prepare import observation
from tools.signal_analysis.replay_signal_assist import planner_class, REPO
from tools.signal_analysis.test_signal_assist_planner import inputs


@pytest.mark.parametrize('value,expected', [(0,0),(1,1),(2,2),(3,3),(-1,0),(4,0),(None,0),('bad',0)])
def test_mode_values_fail_closed(value,expected):
  assert policy.read_mode(NS(get_int=lambda k:value))==expected


def test_missing_native_key_is_off_until_rebuild():
  class OldParams:
    def get_int(self,key):raise RuntimeError('unknown native key')
  assert policy.read_mode(OldParams())==0


@pytest.mark.parametrize('mode', [0,1,2,3])
def test_mode_owns_all_production_flags(monkeypatch,mode):
  from openpilot.selfdrive.modeld.signal_color_shadow import requested as observer
  from openpilot.selfdrive.modeld.signal_tracking_shadow import tracking_requested
  from openpilot.selfdrive.carrot.signal_display import display_requested
  from openpilot.selfdrive.carrot.signal_assist_runtime import requested
  monkeypatch.setattr(policy,'signal_mode',lambda:mode)
  assert observer()==tracking_requested()==display_requested()==(mode>0)
  for name in ('start_guard_enabled','stop_prepare_enabled'):
    assert requested(policy.DIRECTORY/name)==(mode in (1,2))
  assert not requested(policy.DIRECTORY/'assist_enabled')


def test_off_on_ignores_pre_enable_observation_and_clears_red(monkeypatch,tmp_path):
  state=[0];monkeypatch.setattr(policy,'signal_mode',lambda:state[0])
  path=tmp_path/'observation'
  runtime=SignalStartRuntime(observation_path=path)
  sm=SM();obs,ctx=runtime.read(sm,10.)
  assert not ctx['enabled'] and runtime.guard is not None
  state[0]=1
  def packet(t,fid):
    return dict(version=1,stream='road',size=[1344,760],session='mode',timestamp=t,frame_id=fid,
                tracks=[dict(box=[640,250,680,270],raw='red')])
  path.write_text(json.dumps(packet(10.1,1)))
  assert runtime.read(sm,10.6)[0] is None
  for t,fid in [(10.7,2),(10.9,3)]:
    sm.recv_time=dict.fromkeys(sm.recv_time,t);path.write_text(json.dumps(packet(t,fid)))
    obs,ctx=runtime.read(sm,t);ctx.pop('now')
    dec=runtime.guard.update(t,obs,**ctx,gas=False,speed=0.,departure=True)
  assert dec.hold and dec.warn
  state[0]=0
  obs,ctx=runtime.read(sm,11.7);ctx.pop('now')
  dec=runtime.guard.update(11.7,obs,**ctx,gas=False,speed=0.,departure=True)
  assert not dec.hold and not dec.warn


@pytest.mark.parametrize('mode', [0,1,2])
def test_mode_one_notifies_without_moving_deceleration(monkeypatch,mode):
  monkeypatch.setattr(policy,'signal_mode',lambda:0)  # unrelated real transports OFF
  cls,_=planner_class((REPO/'openpilot/selfdrive/carrot/carrot_functions.py').read_text(encoding='utf-8'))
  p=cls(stop_prepare=SignalStopPrepare());sm=inputs(speed=15.,distance=160.);sounds=[]
  for i in range(25):
    t=i*.05
    p.update(sm,80.,'acc',prepare_observation=observation(t),prepare_context=dict(now=t,enabled=mode>0,
      valid=True,drive=True,turning=False,geometry=lambda b:(30.,70.),actuate=mode==2))
    sounds+=p.events.events
  assert p.prepare_decision.active==(mode>0)
  assert sounds.count('trafficSignChanged')==int(mode>0)
  assert p.prepare_control_active==(mode==2)
  assert (p.xState.name=='e2eStopPrepare')==(mode==2)
  source=REPO/'openpilot/selfdrive/controls/lib/longitudinal_planner.py'
  tree=ast.parse(source.read_text(encoding='utf-8'));klass=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='LongitudinalPlanner')
  method=next(n for n in klass.body if isinstance(n,ast.FunctionDef) and n.name=='apply_signal_stop_prepare')
  ns={};exec(compile(ast.Module([method],type_ignores=[]),str(source),'exec'),ns)
  target=NS(output_a_target=1.,output_v_target_now=20.,output_j_target_now=1.,output_should_stop=False,
    mpc=NS(mode='acc'),dt=.05,a_desired=1.,coasting_target=70.)
  target._signal_prepare_accel = PrepareAccel()
  target._signal_prepare_time = target._signal_prepare_previous = None
  sm['carState'].aEgo=0.
  sm['radarState'].leadTwo=NS(status=False)
  ns['apply_signal_stop_prepare'](target,sm,p,False,now=1.3)
  assert (target.output_a_target<0)==(mode==2)
  if mode!=2:assert target.output_a_target==1. and target.coasting_target==70.
  else:
    for next_mode in (1,0):
      t=1.4+(1-next_mode)*.1
      p.update(sm,80.,'acc',prepare_observation=observation(t),prepare_context=dict(now=t,enabled=next_mode>0,
        valid=True,drive=True,turning=False,geometry=lambda b:(30.,70.),actuate=False))
      target.output_a_target=1.
      ns['apply_signal_stop_prepare'](target,sm,p,False,now=t)
      assert target.output_a_target==1. and p.xState.name!='e2eStopPrepare'


def test_prepare_mode_change_requires_new_observation(monkeypatch):
  from openpilot.selfdrive.carrot.signal_assist_runtime import SignalAssistRuntime
  from openpilot.selfdrive.carrot.signal_stop_prepare_runtime import SignalPrepareRuntime
  state=[1];monkeypatch.setattr(policy,'signal_mode',lambda:state[0])
  runtime=SignalPrepareRuntime();runtime.enabled=False
  # Isolate transport/mode boundary from camera validity, which has real-message tests.
  monkeypatch.setattr(SignalAssistRuntime,'read',lambda *a:(observation(10.),dict(now=10.,enabled=True,valid=True,drive=True)))
  obs,ctx=runtime.read({});assert obs is not None and not ctx['actuate']
  runtime.prepare.active=True;state[0]=2
  monkeypatch.setattr(SignalAssistRuntime,'read',lambda *a:(observation(10.),dict(now=10.1,enabled=True,valid=True,drive=True)))
  obs,ctx=runtime.read({})
  assert obs is None and ctx['actuate'] and not runtime.prepare.active


def test_mode_two_uses_measured_housing_backend_with_egpu():
  from openpilot.selfdrive.modeld.signal_neural_shadow import automatic_backend
  params=NS(get_int=lambda k:2,get_bool=lambda k:k=='UsbGpuActive')
  assert automatic_backend(params)=='tracking_cpu'


@pytest.mark.parametrize('catalog_path', ['openpilot/selfdrive/carrot_settings.json', 'tools/carrot_assistant/catalog.json'])
def test_catalog_menu_default_and_registration(catalog_path):
  # Both settings catalogs (device menu and assistant) must offer display-only mode 3.
  catalog=json.loads((REPO/catalog_path).read_text(encoding='utf-8'))
  def find(obj):
    if isinstance(obj,dict):
      if obj.get('name')==policy.PARAM:return obj
      for v in obj.values():
        result=find(v)
        if result:return result
    if isinstance(obj,list):
      for v in obj:
        result=find(v)
        if result:return result
  item=find(catalog)
  assert (item['min'],item['max'],item['default'])==(0,3,0)
  assert (REPO/catalog_path).read_text(encoding='utf-8').count('"SignalAssistMode"')==2
  assert '{"SignalAssistMode", {PERSISTENT, INT, "0"}}' in (REPO/'openpilot/common/params_keys.h').read_text()


def red_packet(t, fid, session='mode'):
  return dict(version=1, stream='road', size=[1344,760], session=session, timestamp=t, frame_id=fid,
              tracks=[dict(box=[640,250,680,270], raw='red')])


def write_red(path, t, fid):
  path.write_text(json.dumps(red_packet(t, fid)))


def test_display_only_runs_observer_and_display_but_no_control_flag(monkeypatch):
  from openpilot.selfdrive.carrot.signal_assist_runtime import requested
  monkeypatch.setattr(policy,'signal_mode',lambda:policy.DISPLAY_ONLY)
  assert all(requested(policy.DIRECTORY/name) for name in policy.OBSERVER_FLAGS)
  assert not any(requested(policy.DIRECTORY/name) for name in policy.CONTROL_FLAGS | {'assist_enabled'})
  assert policy.observer_enabled(3) and not policy.control_enabled(3)
  # Every production name is classified; a future flag cannot default to control-on.
  assert policy.OBSERVER_FLAGS.isdisjoint(policy.CONTROL_FLAGS)


def test_display_only_publishes_no_control_observation(monkeypatch,tmp_path):
  from openpilot.selfdrive.carrot.signal_start_guard import publish_start_observation
  from openpilot.selfdrive.carrot.signal_stop_prepare_runtime import publish_prepare_observation
  monkeypatch.setattr(policy,'signal_mode',lambda:policy.DISPLAY_ONLY)
  record = dict(session='s', frame_id=1, timestamp_eof=10_000_000_000,
                tracks=[dict(box=[640,250,680,270], evidence={'raw':'red'}, observations=5, age=0)])
  publish_start_observation(record, policy.DIRECTORY, tmp_path/'start.json')
  publish_prepare_observation(record, policy.DIRECTORY, tmp_path/'prepare.json')
  assert not (tmp_path/'start.json').exists() and not (tmp_path/'prepare.json').exists()


@pytest.mark.parametrize('before', [1, 2])
def test_switching_to_display_only_clears_latched_red(monkeypatch,tmp_path,before):
  state=[before];monkeypatch.setattr(policy,'signal_mode',lambda:state[0])
  path=tmp_path/'observation'
  runtime=SignalStartRuntime(observation_path=path)
  sm=SM();runtime.read(sm,10.)
  for t,fid in [(10.1,1),(10.3,2),(10.5,3)]:
    sm.recv_time=dict.fromkeys(sm.recv_time,t);write_red(path,t,fid)
    obs,ctx=runtime.read(sm,t);ctx.pop('now')
    dec=runtime.guard.update(t,obs,**ctx,gas=False,speed=0.,departure=True)
  assert dec.hold
  state[0]=policy.DISPLAY_ONLY
  t=11.1;sm.recv_time=dict.fromkeys(sm.recv_time,t);write_red(path,t,4)
  obs,ctx=runtime.read(sm,t);ctx.pop('now')
  assert obs is None and not ctx['enabled']
  dec=runtime.guard.update(t,obs,**ctx,gas=False,speed=0.,departure=True)
  assert not dec.hold and not dec.warn


def test_switching_prepare_to_display_only_stops_actuation(monkeypatch,tmp_path):
  from openpilot.selfdrive.carrot.signal_stop_prepare_runtime import SignalPrepareRuntime
  state=[2];monkeypatch.setattr(policy,'signal_mode',lambda:state[0])
  runtime=SignalPrepareRuntime();runtime.observation_path=tmp_path/'prepare'
  runtime.read(SM(),10.)
  runtime.prepare.active=True
  state[0]=policy.DISPLAY_ONLY
  write_red(runtime.observation_path,10.5,2)
  obs,ctx=runtime.read(SM(),10.6)
  assert obs is None and not ctx['enabled'] and not ctx['actuate'] and not runtime.prepare.active


def display_only_planner_inputs():
  sm=SM();sm.update(inputs(speed=0.,distance=3.))
  sm['carState'].canValid=True;sm['carState'].gearShifter='drive'
  sm['selfdriveState'].enabled=True;sm['carControl']=NS(longActive=True)
  sm['modelV2'].velocity.x=[0.]*33
  return sm


@pytest.mark.parametrize('mode', [1, policy.DISPLAY_ONLY])
def test_display_only_planner_never_acts_on_red(monkeypatch,tmp_path,mode):
  """Red on the start and prepare transports the planner reads: mode 1 acts on it, mode 3 changes nothing.

  The display endpoint is outside the planner entirely (see the static test below)."""
  from openpilot.selfdrive.carrot.signal_stop_prepare_runtime import SignalPrepareRuntime
  from openpilot.selfdrive.carrot.signal_display import DISPLAY_PATH
  monkeypatch.setattr(policy,'signal_mode',lambda:mode)
  start=SignalStartRuntime(observation_path=tmp_path/'start')
  prepare=SignalPrepareRuntime();prepare.observation_path=tmp_path/'prepare'
  assert DISPLAY_PATH not in (start.observation_path, prepare.observation_path)
  cls,_=planner_class((REPO/'openpilot/selfdrive/carrot/carrot_functions.py').read_text(encoding='utf-8'))
  p=cls(start_guard=start.guard,stop_prepare=prepare.prepare);sm=display_only_planner_inputs();events=[]
  for i in range(12):
    t=10.+i*.1;sm.recv_time=dict.fromkeys(sm.recv_time,t)
    write_red(start.observation_path,t,i+1);write_red(prepare.observation_path,t,i+1)
    obs,ctx=start.read(sm,t)
    p.update(sm,80.,'acc',start_observation=obs,start_context=ctx,
             prepare_observation=None,prepare_context=dict(now=t,enabled=False,valid=False,drive=False))
    events+=p.events.events
    if mode==policy.DISPLAY_ONLY:
      pobs,pctx=prepare.read(sm,t)
      assert pobs is None and not pctx['enabled'] and not pctx['actuate']
  if mode==policy.DISPLAY_ONLY:
    assert p.signal_observation_color==0 and not p.start_decision.hold and not p.prepare_control_active
    assert not p.signal_green_active and 'audioRefuse' not in events and 'trafficSignChanged' not in events
  else:  # the same inputs do reach the planner in mode 1, so the mode-3 result is not vacuous
    assert p.signal_observation_color==1 and p.start_decision.hold


def test_planner_and_control_never_read_the_display_transport():
  control=[REPO/'openpilot/selfdrive/carrot'/n for n in ('carrot_functions.py','signal_start_guard.py','signal_assist.py',
           'signal_assist_runtime.py','signal_stop_prepare.py','signal_stop_prepare_runtime.py','signal_road_policy.py')]
  control+=sorted((REPO/'openpilot/selfdrive/controls').rglob('*.py'))
  for path in control:
    text=path.read_bytes()  # some control sources are not UTF-8
    assert b'signal_display' not in text, path
