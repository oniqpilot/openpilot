from types import SimpleNamespace

from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner, queue_stop_guard


def test_queue_stop_guard_respects_stronger_braking_and_opening_gap():
  lead = SimpleNamespace(dRel=3.5, vLead=0.0, aLeadK=0.0, vRel=-1.0)
  assert queue_stop_guard(0.2, 1.0, lead, 0.5) == -1.8
  assert queue_stop_guard(-2.5, 1.0, lead, 0.5) == -2.5
  assert queue_stop_guard(0.2, 5.0, lead, 0.5) == 0.2
  lead.vLead = 1.5
  lead.vRel = 0.5
  assert queue_stop_guard(0.2, 1.0, lead, 0.5) == 0.2
  lead.dRel = 20.0
  lead.vLead = 0.0
  lead.vRel = -1.0
  assert queue_stop_guard(0.2, 1.0, lead, 0.5) == 0.2


def test_queue_lead_requires_fresh_frames_from_the_same_track():
  planner = LongitudinalPlanner.__new__(LongitudinalPlanner)
  planner.queue_track = -1
  lead = SimpleNamespace(present=True, radar=True, radarTrackId=7, dRel=5.0, vLead=0.5, aLeadK=0.0, vRel=0.5)

  class Snapshot(dict):
    def __init__(self):
      super().__init__(radarState=SimpleNamespace(leadOne=lead, mdMonoTime=0))
      self.valid = {'radarState': True}
      self.logMonoTime = {}

  sm = Snapshot()

  def frame(model_ms, radar_ms, enabled=True):
    sm.logMonoTime.update(modelV2=model_ms * 1_000_000, radarState=radar_ms * 1_000_000)
    return planner.update_queue_lead(sm, enabled)

  assert not frame(1000, 1000)
  assert not frame(1100, 1100)
  assert not frame(1150, 1150)
  assert not frame(1200, 1150)
  assert frame(1250, 1250)

  sm['radarState'].mdMonoTime = 1_300_000_000
  assert frame(1300, 1304)
  assert not frame(1350, 1354)  # mismatched source model
  sm['radarState'].mdMonoTime = 1_400_000_000
  assert not frame(1400, 1421)
  assert planner.queue_track == -1

  lead.radarTrackId = 8
  assert not frame(1300, 1300)
  assert not frame(1500, 1300)
  assert not frame(1520, 1520)

  assert not frame(1570, 1570, enabled=False)
  assert planner.queue_track == -1
  assert not frame(1620, 1620, enabled=False)


def test_published_acceleration_caps_without_changing_planner_feedback():
  planner = LongitudinalPlanner.__new__(LongitudinalPlanner)
  planner.output_a_target = -0.25
  planner.queue_brake = -0.5
  assert planner.published_a_target == -0.75
  assert planner.output_a_target == -0.25


def test_queue_hold_does_not_restart_on_speed_rebound_or_range_noise():
  planner = LongitudinalPlanner.__new__(LongitudinalPlanner)
  planner.queue_hold_range = None
  lead = SimpleNamespace(dRel=4.15, vLead=0.06, vRel=0.0)
  assert not planner.queue_hold(True, lead, 0.72, False)
  assert planner.queue_hold(True, lead, 0.24, True)
  lead.dRel = 3.8
  assert planner.queue_hold(True, lead, 0.72, True)
  lead.dRel, lead.vLead, lead.vRel = 3.9, 0.55, 0.45
  assert planner.queue_hold(True, lead, 0.1, True)
  lead.dRel = 4.1
  assert not planner.queue_hold(True, lead, 0.0, True)
  assert not planner.queue_hold(True, lead, 0.0, False)


def test_queue_hold_requires_confirmed_radar_and_resets_on_override():
  planner = LongitudinalPlanner.__new__(LongitudinalPlanner)
  planner.queue_hold_range = None
  lead = SimpleNamespace(dRel=3.5, vLead=0.0, vRel=0.0)
  assert not planner.queue_hold(False, lead, 0.0, False)
  assert planner.queue_hold(True, lead, 0.0, False)
  assert not planner.queue_hold(False, lead, 0.0, True)
  assert not planner.queue_hold(True, lead, 0.8, False)
  assert planner.queue_hold(True, lead, 0.8, True)
  assert not planner.queue_hold(True, lead, 1.1, True)


def test_queue_guard_preserves_a_quarter_metre_of_range_margin():
  lead = SimpleNamespace(dRel=3.25, vLead=1.0, aLeadK=0.0, vRel=0.0)
  assert queue_stop_guard(0.2, 1.0, lead, 0.5) == -1.0 / 1.5
