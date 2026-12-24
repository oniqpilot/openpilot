"""RES with no set speed starts one as SET does, instead of being refused as a resume with nothing to resume (card.py, where a press
engages with the camera's MAIN off). A press openpilot did not engage on leaves no set speed behind: a later RES would go back to it."""
from opendbc.car.structs import car
from openpilot.selfdrive.car.cruise import V_CRUISE_UNSET, VCruiseHelper

ButtonType = car.CarState.ButtonEvent.Type
ENGAGE_FRAMES = 50  # openpilot has this long to engage on the press, as opendbc's StandstillEngage gives it


class ResumeStart:
  def __init__(self):
    self.waiting = 0  # carState frames left for openpilot to engage on the set speed started here

  def update(self, helper: VCruiseHelper, CS, enabled: bool, initial_speed: int) -> None:
    """Once per carState, after the helper's own update."""
    if enabled or not CS.cruiseState.available:
      self.waiting = 0  # the helper clears the set speed itself without cruise
      return
    if self.waiting:
      self.waiting -= 1
      if not self.waiting:
        helper.v_cruise_kph = helper.v_cruise_cluster_kph = V_CRUISE_UNSET
    released = any(b.type in (ButtonType.accelCruise, ButtonType.resumeCruise) and not b.pressed for b in CS.buttonEvents)
    if released and not helper.v_cruise_initialized:
      helper.initialize_v_cruise(CS, initial_speed)
      self.waiting = ENGAGE_FRAMES
