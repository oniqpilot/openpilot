"""Recorded rests behind a lead (numbers only), played at 100 Hz through selfdrived's own alert and publish steps, whose
selfdriveState then goes to the real longitudinal planner. Used by test_lead_depart.py."""
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np

from opendbc.car.hyundai.values import CAR
from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.oniq.lead_depart import LeadDepartAlert
from openpilot.oniq.steer_alert import HOLD_LANE_ALERT, SteerAlert
from openpilot.selfdrive.controls.lib.longcontrol import LongCtrlState
from openpilot.selfdrive.selfdrived.alertmanager import AlertManager
from openpilot.selfdrive.selfdrived.events import Events
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
from openpilot.selfdrive.selfdrived.state import StateMachine

EventName = log.OnroadEvent.EventName
DATA = Path(__file__).parent / "data" / "lead_rests.bin"  # an npz; under that name the repository would put it in LFS
TICKS = 5  # selfdrived steps per model frame
LEAD = ("present", "dRel", "yRel", "vRel", "vLead", "vLeadK", "aLeadK", "aLeadTau", "modelProb", "radar", "radarTrackId")


class Sm(dict):
  def __init__(self):
    super().__init__(oniqSteering=NS(notSteering=False, cruiseLost=False), oniqLaneGate=NS(leftBlocked="", rightBlocked="", holdLane=False, blueLine=False,
                                                                                noLeftLane=False, noRightLane=False, waitSide=0, pushIgnored=False),
                     oniqStart=NS(holding=False, resTaken=False))
    self.frame = 0
    self.updated = {"radarState": False}
    self.alive = {"oniqSteering": True, "oniqLaneGate": True, "oniqStart": True}
    self.valid = dict.fromkeys(("carState", "modelV2", "radarState", "oniqLaneGate"), True)
    self.logMonoTime: dict[str, int] = {}

  def all_checks(self, *_):
    return True


def load(path=DATA) -> dict[str, dict[str, np.ndarray]]:
  rests: dict[str, dict[str, np.ndarray]] = {}
  with np.load(path) as f:
    for key in f.files:
      rest, name = key.split("/")
      rests.setdefault(rest, {})[name] = f[key]
  return rests


def fill(sm: Sm, r: dict[str, np.ndarray], i: int) -> None:
  """The recorded messages of model frame i, as they stood when its radarState came out."""
  v, a, gas, brake, still, v_cruise, steer = (float(x) for x in r["car"][i])
  sm["carState"] = NS(vEgo=v, vEgoRaw=v, vEgoCluster=v, aEgo=a, vCruise=v_cruise, standstill=still > 0, gasPressed=gas > 0, brakePressed=brake > 0,
                      cruiseState=NS(standstill=False), steeringAngleDeg=steer, leftBlinker=False, rightBlinker=False,
                      leftBlindspot=False, rightBlindspot=False)
  sm["carControl"] = NS(longActive=bool(r["long"][i]))
  sm["controlsState"] = NS(forceDecel=bool(r["force"][i]), longControlState=LongCtrlState.pid if r["long"][i] else LongCtrlState.off)
  sm["radarState"] = NS(**{name: NS(**{k: (bool(x) if k in ("present", "radar") else float(x)) for k, x in zip(LEAD, r[name][i], strict=True)})
                           for name in ("leadOne", "leadTwo")}, mdMonoTime=int(r["t"][i]))
  path, leads = r["path"][i], r["leads"][i]
  sm["modelV2"] = NS(frameId=int(r["frame"][i]), action=NS(desiredAcceleration=float(r["model"][i][0]), shouldStop=bool(r["model"][i][1])),
                     position=NS(x=path[0], t=path[3]), velocity=NS(x=path[1]), orientationRate=NS(z=path[2]),
                     leadsV3=[NS(prob=float(r["prob"][i][0]), x=leads[0], v=leads[1], a=leads[2], y=[r["prob"][i][2]], xStd=[r["prob"][i][3]],
                                 vStd=[r["prob"][i][4]]),
                              NS(prob=float(r["prob"][i][1]), a=leads[3])])
  sm["longitudinalPlan"] = NS(shouldStop=bool(r["plan"][i][0]), aTarget=float(r["plan"][i][1]), longitudinalPlanSource="recorded")
  sm["vehicleParameters"] = NS(roll=float(r["roll"][i]))
  sm.logMonoTime = {"carState": int(r["t"][i]), "modelV2": int(r["t"][i]), "radarState": int(r["radar_t"][i])}
  sm.valid["radarState"] = bool(r["radar_valid"][i])


class Selfdrive:
  """selfdrived without its sockets, engaged from the start."""

  def __init__(self, setting: bool):
    self.sm, self.sent = Sm(), {}
    self.d = NS(sm=self.sm, pm=NS(send=self.sent.__setitem__), state_machine=StateMachine(), AM=AlertManager(), steer_alert=SteerAlert(),
                hold_lane_alert=SteerAlert(HOLD_LANE_ALERT), lead_depart=LeadDepartAlert(), lead_depart_on=setting, events=Events(), events_prev=[],
                personality=log.LongitudinalPersonality.standard, CP=car.CarParams.new_message(), is_metric=True, enabled=False, active=False)

  def step(self, *events, radar=False):
    self.sm.frame += 1
    self.sm.updated["radarState"] = radar
    self.d.events.clear()
    for e in events:
      self.d.events.add(e)
    self.d.enabled, self.d.active = self.d.state_machine.update(self.d.events)
    SelfdriveD.update_alerts(self.d, self.sm["carState"])
    SelfdriveD.publish_selfdriveState(self.d, None)
    return self.sent["selfdriveState"].selfdriveState

  def engage(self, r):
    fill(self.sm, r, 0)
    self.step(EventName.buttonEnable)
    for _ in range(200):
      self.step()


def play(r: dict[str, np.ndarray], setting: bool, planner=None):
  """[(time, selfdriveState of every tick, planner output)] per model frame."""
  s = Selfdrive(setting)
  s.engage(r)
  out = []
  for i in range(len(r["t"])):
    fill(s.sm, r, i)
    override = [EventName.gasPressedOverride] if r["car"][i][2] > 0 else []
    ticks = [s.step(*override, radar=k == 0) for k in range(TICKS)]
    if planner is not None:
      s.sm["selfdriveState"] = ticks[-1]
      planner.update(s.sm)
    out.append((r["t"][i] * 1e-9, ticks, planner and (planner.output_a_target, planner.published_a_target, planner.output_should_stop,
                                                     planner.v_desired_trajectory.tobytes(), planner.a_desired_trajectory.tobytes())))
  return out


def new_planner(r):
  """With the stop features that are on by default. Call it inside an OpenpilotPrefix."""
  from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner
  CP = NS(openpilotLongitudinalControl=True, longitudinalActuatorDelay=.5, radarUnavailable=False, carFingerprint=CAR.HYUNDAI_IONIQ_9,
          stopAccel=-2., longitudinalTuning=NS(kiBP=[0.], kiV=[0.]))
  for key in ("CloserLeadStop", "EarlyLeadDecel"):
    Params().put_bool(key, True, block=True)
  return LongitudinalPlanner(CP, init_v=float(r["car"][0][0]))
