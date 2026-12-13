"""Replay recorded Ioniq 9 stops through the camera-SCC SCC_CONTROL builder.

The fixture (data/recorded_stops_20261212.json.gz) holds the inputs the car
controller saw for every engaged openpilot stop of the 2026-12-12 drive (routes
0000000f--527919e23c and 00000010--74a18cd10f), one row per 50 Hz SCC_CONTROL
transmit, from t=-6 s to +3 s around the moment vEgo fell below 0.10 m/s:
carControl (enabled, stopping, accel), carState (speeds, aEgo, pedals, standstill),
ESP_STATUS AVH_Sta, IMU_01_10MS long accel (m/s^2), radarState leadOne and
longitudinalPlan.fcw, plus the recorded SCC_CONTROL jerk limits and output.

Only the minimum wheel speed was extracted, so all four wheels use it. This is an
open-loop replay: the recorded vehicle motion does not react to a changed command.
"""
import gzip
import json
import os
from types import SimpleNamespace

from opendbc.can import CANPacker
from opendbc.car import structs
from opendbc.car.hyundai.hyundaicanfd import create_acc_control_scc2
from opendbc.car.hyundai.stopping import CanfdStopping

VisualAlert = structs.CarControl.HUDControl.VisualAlert
DATA = os.path.join(os.path.dirname(__file__), "data", "recorded_stops_20261212.json.gz")


def load_stops():
  with gzip.open(DATA, "rt") as f:
    return json.load(f)


def frame_cs(stop, i):
  wheel = stop["wheel"][i]
  lead = SimpleNamespace(status=bool(stop["leadStatus"][i]), dRel=stop["dRel"][i], yRel=0.0,
                         vRel=stop["vRel"][i], vLead=stop["vLead"][i], radar=True, radarTrackId=1)
  none_lead = SimpleNamespace(status=False, dRel=0.0, yRel=0.0, vRel=0.0, vLead=0.0, radar=False, radarTrackId=-1)
  return SimpleNamespace(
    scc_control={"ACC_ObjRelSpd": 0.0, "InfoDisplay": 0, "ZEROS_7": 0, "AccelLimitBandLower": 0.0},
    canfdSccHoldActive=stop["avh"][i] == 1, softHoldActive=0, paddle_button_prev=0, paddle_hold_frames=0,
    imu_long_accel=stop["imuLong"][i],
    radarState=SimpleNamespace(leadOne=lead, leadTwo=none_lead), modelV2=None,
    out=SimpleNamespace(aEgo=stop["aEgo"][i], vEgo=stop["vEgo"][i], vEgoRaw=stop["vEgoRaw"][i],
                        wheelSpeeds=SimpleNamespace(fl=wheel, fr=wheel, rl=wheel, rr=wheel),
                        standstill=bool(stop["standstill"][i]),
                        canValid=True, gearShifter="drive", brakePressed=bool(stop["brake"][i]),
                        gasPressed=bool(stop["gas"][i]), brakeHoldActive=bool(stop["brakeHold"][i]),
                        parkingBrake=False, stockFcw=False, stockAeb=False,
                        cruiseState=SimpleNamespace(available=True, standstill=False)),
  )


def replay(stop, configure=None):
  """Return the packed SCC_CONTROL frames and decoded (StopReq, aReqValue, aReqRaw) per frame.

  configure(controller) may set options on the CanfdStopping instance before the replay.
  """
  packer = CANPacker("hyundai_canfd_generated")
  can = SimpleNamespace(ECAN=0)
  controller = CanfdStopping()
  if configure is not None:
    configure(controller)
  value_last = 0.0
  frames, outputs = [], []
  for i in range(len(stop["t"])):
    CS = frame_cs(stop, i)
    hud = SimpleNamespace(leadDistanceBars=2, leadVisible=bool(stop["leadStatus"][i]), signalStopObject=False,
                          visualAlert=VisualAlert.fcw if stop["fcw"][i] else VisualAlert.none)
    jerk = SimpleNamespace(carrot_cruise=0, jerk_u=stop["rec_jerk_u"][i], jerk_l=stop["rec_jerk_l"][i])
    msg, value_last = create_acc_control_scc2(packer, can, bool(stop["enabled"][i]), value_last, stop["accel"][i],
                                              bool(stop["stopping"][i]), bool(stop["gas"][i]), 30.0, hud, jerk, CS,
                                              controller)
    frames.append(bytes(msg[1]))
    packed = int.from_bytes(msg[1], "little")
    outputs.append((packed >> 184 & 3, value_last, controller.phase.value))
  return frames, outputs
