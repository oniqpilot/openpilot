"""Ioniq 9 lever vetoes. Only negative evidence: these samples can never request a lane change. heldLamp only keeps a request
that is already waiting (lever.py)."""
from openpilot.cereal import custom
from openpilot.oniq.blinker.drive import LEVER_ADDR, parse_lever


DASHED = (0, 5)  # line type beside the colour in 0x362, as CarrotPilot reads it: 0 dashed, 1 solid, 4 double solid, 5 double dashed


class LeverVeto:
  def __init__(self):
    self.state = custom.OniqLever.new_message()
    self.held_left = self.held_right = False

  def observe(self, can_list) -> bool:
    updated = False
    for ns, frames in can_list:
      for addr, dat, src in frames:
        if addr == 0x362 and src == 1 and len(dat) == 32 and ns > self.state.paintSampleNs:
          left, right = dat[6] & 0xF, dat[6] >> 4
          self.state.leftPaintColor = left if left in (1, 2, 3) else 0
          self.state.rightPaintColor = right if right in (1, 2, 3) else 0
          self.state.leftDashed = left in (1, 2, 3) and (dat[5] & 0xF) in DASHED
          self.state.paintSampleNs = ns
          updated = True
        if addr != LEVER_ADDR or src != 0 or ns <= self.state.sampleNs:
          continue
        lever = parse_lever(dat)
        if lever is None:
          continue
        # A one-touch sets both position and tap for one sample. Only a position
        # seen without its tap bit establishes a held lever whose release cancels.
        if lever.right or lever.tap_right or (self.held_left and not lever.left):
          self.state.cancelLeftNs = ns
        if lever.left or lever.tap_left or (self.held_right and not lever.right):
          self.state.cancelRightNs = ns
        self.held_left = lever.left and not lever.tap_left
        self.held_right = lever.right and not lever.tap_right
        self.state.sampleNs = ns
        updated = True
    return updated

  def hold_lamp(self, side: int) -> bool:
    """The lamp card keeps lit for a lane change (BlinkerPiggyback.held); True when it changed."""
    changed = self.state.heldLamp != side
    self.state.heldLamp = side
    return changed
