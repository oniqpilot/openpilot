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
  planner.queue_radar_time = 0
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


def confirm_frames(ranges, v_rel):
  planner = LongitudinalPlanner.__new__(LongitudinalPlanner)
  planner.queue_track, planner.queue_radar_time = -1, 0
  lead = SimpleNamespace(present=True, radar=True, radarTrackId=7, dRel=0.0, vLead=0.0, aLeadK=0.0, vRel=v_rel)

  class Snapshot(dict):
    valid = {'radarState': True}
    logMonoTime = {}

  sm = Snapshot(radarState=SimpleNamespace(leadOne=lead, mdMonoTime=0))
  out = []
  for i, d_rel in enumerate(ranges):
    lead.dRel = d_rel
    now = 1_000_000_000 + i * 50_000_000
    sm.logMonoTime = {'modelV2': now, 'radarState': now}
    out.append(planner.update_queue_lead(sm, True))
  return out


def test_queue_lead_range_must_move_as_its_speed_says():
  assert not any(confirm_frames([3.6] * 60, -1.5))  # stands still while it claims to close at 1.5 m/s
  assert confirm_frames([3.6 - 0.075 * i for i in range(12)], -1.5)[5:] == [True] * 7


def test_confirmed_queue_lead_survives_a_range_flip():
  ranges = [4.4 - 0.05 * i for i in range(10)] + [6.4 - 0.05 * i for i in range(10)]
  assert all(confirm_frames(ranges, -1.0)[5:])


def test_queue_lead_continuity_across_track_changes():
  planner = LongitudinalPlanner.__new__(LongitudinalPlanner)
  planner.queue_track = -1
  planner.queue_radar_time = 0
  planner.queue_hold_range = None

  class Snapshot(dict):
    valid = {'radarState': True}
    logMonoTime = {}

  lead = SimpleNamespace(present=True, radar=True, radarTrackId=7580, dRel=2.8, vLead=0.0, aLeadK=0.0, vRel=-0.1)
  sm = Snapshot(radarState=SimpleNamespace(leadOne=lead, mdMonoTime=0))

  def frame(ms):
    sm.logMonoTime.update(modelV2=ms * 1_000_000, radarState=ms * 1_000_000)
    return planner.update_queue_lead(sm, True)

  assert not frame(1000)
  assert not frame(1100)
  assert frame(1250)
  assert planner.queue_hold(True, lead, 0.1, True)
  lead.radarTrackId, lead.dRel, lead.vLead = 7949, 2.67, 0.27
  assert planner.queue_hold(frame(1300), lead, 0.1, True)
  lead.radarTrackId, lead.dRel, lead.vLead = 7580, 2.72, 0.0
  assert planner.queue_hold(frame(1350), lead, 0.1, True)

  lead.radarTrackId, lead.dRel = 45, 2.4
  assert not planner.queue_hold(frame(1400), lead, 0.1, True)
  lead.radarTrackId, lead.vLead = 46, 0.75
  assert not frame(1450)
  assert planner.queue_since == 1_450_000_000

  lead.present = False
  assert not frame(1500)
  assert planner.queue_track == -1


def test_published_acceleration_caps_without_changing_planner_feedback():
  planner = LongitudinalPlanner.__new__(LongitudinalPlanner)
  planner.output_a_target = -0.25
  planner.queue_brake = -0.5
  assert planner.published_a_target == -0.75
  assert planner.output_a_target == -0.25


def test_queue_hold_does_not_restart_on_speed_rebound_or_range_noise():
  planner = LongitudinalPlanner.__new__(LongitudinalPlanner)
  planner.queue_hold_range = None
  planner.queue_released_range = None
  lead = SimpleNamespace(dRel=4.15, vLead=0.06, vRel=-0.18)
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
  planner.queue_released_range = None
  lead = SimpleNamespace(dRel=3.5, vLead=0.0, vRel=0.0)
  assert not planner.queue_hold(True, lead, 0.0, False)
  assert not planner.queue_hold(True, lead, 0.0, True)
  assert not planner.queue_hold(True, lead, 0.8, True)
  lead.vRel = -0.8
  assert not planner.queue_hold(False, lead, 0.8, True)
  assert not planner.queue_hold(True, lead, 0.8, False)
  assert planner.queue_hold(True, lead, 0.8, True)
  assert not planner.queue_hold(False, lead, 0.8, True)
  assert planner.queue_hold(True, lead, 0.8, True)
  assert not planner.queue_hold(True, lead, 1.1, True)


def test_queue_hold_releases_slow_and_fast_departures_until_new_approach():
  for speed in (0.1, 1.0):
    planner = LongitudinalPlanner.__new__(LongitudinalPlanner)
    planner.queue_hold_range = None
    planner.queue_released_range = None
    lead = SimpleNamespace(dRel=3.0, vLead=0.0, vRel=-0.2)
    assert planner.queue_hold(True, lead, 0.2, True)

    lead.vLead = lead.vRel = speed
    lead.dRel = 3.25
    assert not planner.queue_hold(True, lead, 0.0, True)
    for frame in range(1, 11):
      lead.dRel = 3.25 + frame * speed * 0.05
      assert not planner.queue_hold(True, lead, 0.0, False)

    lead.vLead = 0.0
    lead.vRel = -0.05
    assert not planner.queue_hold(True, lead, 0.05, False)
    lead.dRel -= 0.20  # range jitter or a minor rebound
    assert not planner.queue_hold(True, lead, 0.05, False)
    lead.vRel = -0.25
    lead.dRel -= 0.06
    assert planner.queue_hold(True, lead, 0.25, True)


def test_queue_guard_preserves_a_quarter_metre_of_range_margin():
  lead = SimpleNamespace(dRel=3.25, vLead=1.0, aLeadK=0.0, vRel=0.0)
  assert queue_stop_guard(0.2, 1.0, lead, 0.5) == -1.0 / 1.5
