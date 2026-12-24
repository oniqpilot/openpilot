"""Watches every engagement with the camera's MAIN off (opendbc hyundai standstill_engage.py) and logs it. Recorded drives have such an
engagement once, at 4.1 km/h, so whether the car follows at other speeds is only seen while driving: when the ESC does not take the
request, the panda turns off by itself, or the camera shows a new fault, `lost` asks selfdrived to disengage with an alert instead of
staying on without effect.

One log event per step of an engagement ("oniq_main_off_engage"): start, followed, warning, lost, end. The camera turning its own MAIN off
without the driver's MAIN button is logged too ("oniq_camera_main_lost"); with MAIN on that disengages by itself (carState, panda)."""
from opendbc.car.hyundai.hyundaicanfd import CLUSTER_ALERTS_1, CLUSTER_ALERTS_2, CLUSTER_ALERTS_3, CLUSTER_ALERTS_4, CLUSTER_ALERTS_5
from openpilot.common.swaglog import cloudlog

NO_ANSWER_FRAMES = 100     # carState frames (100 Hz) of a request without the ESC's ACC_REQ; 31 recorded engagements: 0.042 s at most
MAIN_BUTTON_FRAMES = 100   # a MAIN press this recent turned the camera's MAIN off; in the recorded drives it came 0.02 s after the press
ALERTS = {"alerts_1": CLUSTER_ALERTS_1, "alerts_2": CLUSTER_ALERTS_2, "alerts_3": CLUSTER_ALERTS_3, "alerts_4": CLUSTER_ALERTS_4,
          "alerts_5": CLUSTER_ALERTS_5}  # CCNC_0x161
FAULTS = {name: (213 + 3 * i, 3) for i, name in enumerate(("fss", "fca", "lss", "sla", "daw", "hba", "scc", "lfa", "hda", "lca", "hdp",
                                                           "das", "ess"))}  # CCNC_0x162 FAULT_*


def shown(dat: bytes, fields: dict) -> set[tuple[str, int]]:
  """the fields that are not 0, with their values; none before the first frame"""
  bits = int.from_bytes(dat, "little")
  return {(name, value) for name, (start, length) in fields.items() if (value := bits >> start & (1 << length) - 1)}


class MainOffEngage:
  def __init__(self, car_state):
    self.car = car_state  # opendbc's hyundai CarState
    self.lost = False
    self.active = False
    self.frames = 0  # since the engagement began
    self.silent = 0  # requesting, without the ESC's answer
    self.requested = 0
    self.followed = False
    self.faults: set[tuple[str, int]] = set()
    self.warnings: set[tuple[str, int]] = set()
    self.camera_main = False
    self.main_button = MAIN_BUTTON_FRAMES

  def log(self, step: str, CS, **fields):
    cloudlog.event("oniq_main_off_engage", step=step, t=round(self.frames / 100, 2), v_kph=round(CS.vEgoRaw * 3.6, 1), **fields)

  def update(self, CS, enabled: bool) -> None:
    """Once per carState. enabled: openpilot's, from the carControl of a loop before."""
    self._camera_main(CS, enabled)
    engage = self.car.standstill_engage
    if engage.started:
      self._start(CS)
    if not self.active:
      return
    self.frames += 1
    if not engage.active:
      self.log("end", CS, followed=self.followed, lost=self.lost, camera_main=bool(self.car.camera_main))
      self.active = self.lost = False
      return

    # the controller requests nothing while the brake is held (at a stop openpilot waits for its release)
    if enabled and not CS.brakePressed:
      self.requested += 1
      self.silent = 0 if CS.cruiseState.enabled else self.silent + 1
      if CS.cruiseState.enabled and not self.followed:
        self.followed = True
        self.log("followed", CS, after=round(self.requested / 100, 2))
    else:
      self.silent = 0

    new = shown(self.car.cluster_dat, ALERTS) - self.warnings
    if new:
      self.warnings |= new
      self.log("warning", CS, alerts=dict(new))
    now = shown(self.car.cluster_cars_dat, FAULTS)
    faults, self.faults = now - self.faults, now  # one that went away and came back is new too
    if faults:
      self._lost(CS, "camera_fault", faults=dict(faults))
    if enabled and engage.panda_off:
      self._lost(CS, "panda_off")
    if self.silent >= NO_ANSWER_FRAMES:
      self._lost(CS, "no_answer")
    if CS.accFaulted:  # selfdrived disengages on this one by itself
      self._lost(CS, "esc_fault")

  def _start(self, CS):
    self.active, self.lost, self.followed = True, False, False
    self.frames = self.silent = self.requested = 0
    # what is up already is not of this engagement
    self.faults, self.warnings = shown(self.car.cluster_cars_dat, FAULTS), shown(self.car.cluster_dat, ALERTS)
    self.log("start", CS, brake=CS.brakePressed, gas=CS.gasPressed, faults=dict(self.faults), alerts=dict(self.warnings))

  def _lost(self, CS, why: str, **fields):
    if not self.lost:
      self.lost = True
      self.log("lost", CS, why=why, **fields)

  def _camera_main(self, CS, enabled: bool):
    self.main_button = 0 if any(self.car.main_buttons) else self.main_button + 1
    camera_main = bool(self.car.camera_main)
    if self.camera_main and not camera_main and self.main_button >= MAIN_BUTTON_FRAMES:
      cloudlog.event("oniq_camera_main_lost", v_kph=round(CS.vEgoRaw * 3.6, 1), enabled=enabled,
                     faults=dict(shown(self.car.cluster_cars_dat, FAULTS)))
    self.camera_main = camera_main
