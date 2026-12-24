"""「앞차 출발」: tells the driver that the car ahead has left while ours still stands, and logs every such moment (param OniqLeadDepartAlert).

It only informs. The alert is no event, so openpilot's state machine never sees it, and nothing here reaches the planner: the car
does not start by itself. It knows nothing about traffic lights, so it also speaks up when only the lead leaves on a red light.

A departure needs three things: the lead stood in front of us while we stood, radar shows it leaving (speed and opened range),
and the camera shows the same car leaving. It is logged once, WAIT_S later, and only while the plan still holds us. The driver
hears of it LATER_S after that, if we still stand and the lead has not stopped again: most often our car has set off by itself by then.
"""
import math
from dataclasses import dataclass

from openpilot.common.realtime import DT_CTRL, DT_MDL
from openpilot.common.swaglog import cloudlog
from openpilot.oniq.go_count import Seen, light_fields, missing
from openpilot.oniq.signal6 import green
from openpilot.oniq.signal6.status import visible_red
from openpilot.selfdrive.selfdrived.events import Alert, AlertSize, AlertStatus, AudibleAlert, EmptyAlert, Priority, VisualAlert

PARAM = "OniqLeadDepartAlert"
LOG_EVENT = "oniq_lead_depart"

REST_V = 0.1  # m/s, ours
STAND_S = 1.5  # both at rest
STILL_V = 0.3  # m/s, the lead's radar speed at rest
STILL_RANGE = 0.3  # m; a range that keeps moving is not a standing lead
GAP_MIN, GAP_MAX = 2.0, 15.0  # m at rest, for the alert and the log
OPEN = 0.5  # m, by radar and by camera (wander at rest, p95: 0.23 radar, 0.73 camera, so speed is needed as well)
RADAR_V, CAMERA_V = 0.3, 0.25  # m/s
CAMERA_PROB = 0.9
CAMERA_RADAR = 2.0  # m; further apart at rest they do not see the same car
# Radar and camera still follow one car while it leaves. In 66 recorded departures the opened distances differ by up to 0.9 m
# (p95); the camera's speed lags a car pulling away, by up to 1.4 m/s, and hardly ever leads the radar's.
OPENED_APART = 1.0  # m
CAMERA_SLOWER, CAMERA_FASTER = 1.5, 0.5  # m/s
RADAR_TO_CAMERA = 1.52  # m
JUMP = 1.0  # m from the predicted range: another object
LOST_S = 0.15  # without a usable lead, or without one of the signs
GAP_S = 0.5  # between radar messages: start over
SMOOTH_S = 1.0  # of the range at rest
WAIT_S = 0.5  # the signs hold this long before it is told
WATCH_S = 20.0  # a told departure is followed this long for the log
STOPPED_S = 0.5  # the lead stands again

LATER_S = 1.5  # from the departure to the notice: in 5 of 18 recorded ones our car set off by itself within 2.5 s, none of them is told now
SHOW_S = 3.0
QUIET_S = 1.1  # after any other sound: soundd would cut off a chime (1.01 s) that is still playing

LEAD_DEPART_ALERT = Alert("Lead Car Departed", "", AlertStatus.normal, AlertSize.small, Priority.LOWEST, VisualAlert.none,
                          AudibleAlert.complete, SHOW_S)
LEAD_DEPART_ALERT.alert_type = "oniqLeadDepart/permanent"


@dataclass(frozen=True)
class Sample:
  """What was known when a radarState arrived."""
  t: float
  v_ego: float
  gas: bool
  engaged: bool  # openpilot controls the speed
  held: bool  # the plan still asks for a stop
  radar: tuple[float, float, float] | None  # range, speed, relative speed
  camera: tuple[float, float] | None  # range from the radar's position, speed

  @classmethod
  def read(cls, sm, CS) -> 'Sample':
    lead, seen = sm['radarState'].leadOne, sm['modelV2'].leadsV3
    radar = (lead.dRel, lead.vLead, lead.vRel) if sm.valid['radarState'] and lead.present and lead.radar else None
    camera = (seen[0].x[0] - RADAR_TO_CAMERA, seen[0].v[0]) if len(seen) and seen[0].prob >= CAMERA_PROB else None
    return cls(sm.logMonoTime['radarState'] * 1e-9, CS.vEgo, CS.gasPressed, sm['carControl'].longActive, sm['longitudinalPlan'].shouldStop,
               radar if radar and all(map(math.isfinite, radar)) else None, camera if camera and all(map(math.isfinite, camera)) else None)


@dataclass
class Rest:
  """The lead as it stood."""
  since: float
  gap: float
  camera_gap: float
  signs_since: float | None = None
  signs_last: float = 0.0


@dataclass
class Departure:
  """A told departure, until it is known how it ended."""
  t: float
  gap: float
  opened: float
  still_since: float | None = None


class LeadDepart:
  """The rule. update() returns the log fields of a departure just told ("depart") or of how the last one ended ("end")."""

  def __init__(self, wait: float = WAIT_S, gap_max: float = GAP_MAX):
    self.wait, self.gap_max = wait, gap_max
    self.rest: Rest | None = None
    self.departure: Departure | None = None
    self.last: tuple[float, float] | None = None  # time and range of the last usable lead
    self.lead: tuple[float, float, float, float] | None = None  # the followed car in this sample (_continuous); None: lost, or another object
    self.t: float | None = None

  def update(self, s: Sample) -> dict | None:
    if self.t is not None and not 0 <= s.t - self.t < GAP_S:
      self.rest = self.last = None
    self.t = s.t
    if self.rest is not None and self.last is not None and s.t - self.last[0] > LOST_S:
      self.rest.signs_since = None  # the wait counts only time with a usable lead
    lead = self.lead = self._continuous(s)
    if self.departure is not None:
      return self._watch(self.departure, s, lead)
    if s.gas or not s.engaged or s.v_ego > REST_V or (self.last is not None and s.t - self.last[0] > LOST_S):
      self.rest = self.last = None
      return None
    return None if lead is None else self._stand(s, *lead)

  def _continuous(self, s: Sample) -> tuple[float, float, float, float] | None:
    """Range and speed by radar and by camera, while both see one lead without a jump."""
    if s.radar is None or s.camera is None:
      return None
    d, v, v_rel = s.radar
    if self.last is not None and abs(d - self.last[1] - v_rel * (s.t - self.last[0])) > JUMP:
      return None
    self.last = s.t, d
    return d, v, *s.camera

  def _stand(self, s: Sample, d: float, v: float, camera_d: float, camera_v: float) -> dict | None:
    r, t = self.rest, s.t
    still = abs(v) < STILL_V
    if r is None or (still and abs(d - r.gap) >= STILL_RANGE) or (not still and t - r.since < STAND_S):
      self.rest = Rest(t, d, camera_d) if still else None
      return None
    if still:
      k = DT_MDL / SMOOTH_S
      r.gap, r.camera_gap = r.gap + k * (d - r.gap), r.camera_gap + k * (camera_d - r.camera_gap)
      r.signs_since = None
      return None
    opened, camera_opened = d - r.gap, camera_d - r.camera_gap
    one_car = (abs(r.camera_gap - r.gap) < CAMERA_RADAR and abs(camera_opened - opened) < OPENED_APART and
               -CAMERA_SLOWER < camera_v - v < CAMERA_FASTER)
    if one_car and GAP_MIN <= r.gap <= self.gap_max and v > RADAR_V and camera_v > CAMERA_V and opened > OPEN and camera_opened > OPEN:
      r.signs_since, r.signs_last = r.signs_since or t, t
    elif t - r.signs_last > LOST_S:
      r.signs_since = None
    if r.signs_since is None or r.signs_last != t or t - r.signs_since < self.wait - 1e-3 or not s.held:
      return None
    self.rest, self.departure = None, Departure(t, r.gap, opened)
    return {"phase": "depart", "gap": r.gap, "camera_gap": r.camera_gap, "stood": t - r.since, "opened": opened, "camera_opened": camera_opened,
            "lead_v": v, "camera_v": camera_v}

  def _watch(self, dep: Departure, s: Sample, lead) -> dict | None:
    if lead is None:
      dep.still_since = None
    else:
      dep.opened = max(dep.opened, lead[0] - dep.gap)
      dep.still_since = (dep.still_since or s.t) if abs(lead[1]) < STILL_V else None
    why = ("driver_gas" if s.gas else "disengaged" if not s.engaged else "own_start" if s.v_ego > REST_V else
           "lead_stopped" if dep.still_since is not None and s.t - dep.still_since >= STOPPED_S else
           "timeout" if s.t - dep.t >= WATCH_S else None)
    if why is None:
      return None
    self.departure = self.rest = self.last = None
    return {"phase": "end", "why": why, "after": s.t - dep.t, "opened": dep.opened}


class LeadDepartAlert:
  """Runs the rule in selfdrived, logs it with the setting on or off, and shows the alert when nothing else is shown."""

  def __init__(self):
    self.rule = LeadDepart()
    self.frames_left = 0
    self.quiet_frames = 0  # since the last other sound
    self.shown = False
    self.could_go: float | None = None  # after this many seconds of the open departure, for the log
    self.why_not = ""  # what was missing at the last look

  def update(self, sm, CS, on: bool, current: Alert) -> Alert:
    """The alert to show: the current one, or ours in place of none."""
    if sm.updated['radarState']:
      sample = Sample.read(sm, CS)
      if (told := self.rule.update(sample)) is not None:
        model, plan = sm['modelV2'], sm['longitudinalPlan']
        if told["phase"] == "depart":
          self.frames_left, self.shown = round((LATER_S + SHOW_S) / DT_CTRL), False
          self.could_go, self.why_not = None, ""
          told |= {"setting": on, "plan_stop": plan.shouldStop, "plan_source": str(plan.longitudinalPlanSource), "a_target": plan.aTarget,
                   "model_stop": model.action.shouldStop, "force_decel": sm['controlsState'].forceDecel, "red_seen": visible_red(),
                   "frame_id": model.frameId, "other_alert": current.alert_type}
        else:
          told |= {"shown": self.shown, "could_go": -1.0 if self.could_go is None else self.could_go, "why_not": self.why_not}
        self._log(told | light_fields(green.latest()))
      if self.rule.departure is not None and self.could_go is None:
        self._count(sm, CS, sample, self.rule.departure)

    self.quiet_frames = self.quiet_frames + 1 if current.audible_alert == AudibleAlert.none else 0
    if self.frames_left == 0:
      return current
    self.frames_left -= 1
    if not on or CS.gasPressed or CS.vEgo > REST_V or not sm['carControl'].longActive:
      self.frames_left = 0
    elif not self.shown and self.rule.departure is None:
      self.frames_left = 0  # the lead stopped again
    elif self.frames_left >= round(SHOW_S / DT_CTRL):
      pass  # not yet
    elif not self.shown and not sm['longitudinalPlan'].shouldStop:
      self.frames_left = 0  # we are about to set off
    elif not self.shown and self.rule.departure.still_since is not None:
      pass  # one slow radar frame, or the lead stands again: the rule knows after STOPPED_S
    elif current is EmptyAlert and self.quiet_frames > QUIET_S / DT_CTRL:
      self.shown = True
      return LEAD_DEPART_ALERT
    elif self.shown:
      self.frames_left = 0  # something else took its place: told once is enough
    return current

  def _count(self, sm, CS, s: Sample, departure: Departure) -> None:
    """Logs once per departure that the driving model holds us although we could probably go. Changes nothing (see go_count.py)."""
    lead, second = self.rule.lead, sm['radarState'].leadTwo
    light = green.latest()
    seen = Seen(lead_gap=lead[0] if lead else None, lead_still=departure.still_since is not None,
                second_gap=second.dRel if second.present else None, model_stop=sm['modelV2'].action.shouldStop, plan_stop=s.held,
                force_decel=sm['controlsState'].forceDecel, blinker=CS.leftBlinker or CS.rightBlinker, light=light)
    self.why_not = ",".join(missing(seen))
    if self.why_not or lead is None:
      return
    self.could_go, plan = s.t - departure.t, sm['longitudinalPlan']
    self._log({"phase": "could_go", "after": self.could_go, "gap": departure.gap, "lead_gap": lead[0], "lead_v": lead[1],
               "a_target": plan.aTarget, "plan_source": str(plan.longitudinalPlanSource), "frame_id": sm['modelV2'].frameId} | light_fields(light))

  @staticmethod
  def _log(fields: dict) -> None:
    cloudlog.event(LOG_EVENT, **{k: round(v, 2) if isinstance(v, float) else v for k, v in fields.items()})
