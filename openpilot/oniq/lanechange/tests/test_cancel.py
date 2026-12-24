"""Ioniq 9 card -> modeld veto, before the next possible desire pulse."""
from openpilot.cereal import log, messaging
from openpilot.common.test import OpenpilotTestCase
from openpilot.oniq.blinker.tests.test_drive import lever_frame
from openpilot.oniq.lanechange.cancel import LeverVeto
from openpilot.oniq.lanechange.tests.test_lever import OFF, PRE, STARTING, Drive, cs

MS = 1_000_000


class TestVeto(OpenpilotTestCase):
  def setUp(self):
    super().setUp()
    self.veto = LeverVeto()
    self.d = Drive()
    self.d.warm()

  def sample(self, ms, **flags):
    assert self.veto.observe([(ms * MS, [(0x3C1, lever_frame(**flags), 0)])])

  def frame(self, ms, state):
    msg = messaging.new_message('oniqLever', valid=True)
    msg.oniqLever = self.veto.state
    lever = messaging.log_from_bytes(msg.to_bytes(), log.Event).oniqLever
    self.d.dh.before_inference(state, lever, ms * MS)
    if self.d.dh.lane_change_state == OFF:
      assert self.d.dh.desire == log.Desire.none
    return self.d.step(carstate=state, prob=0.9)

  def test_card_to_modeld_socket(self):
    pm = messaging.PubMaster(['oniqLever'])
    sm = messaging.SubMaster(['oniqLever'])
    self.sample(1000, right=True, tap_right=True)
    self.sample(1100)
    msg = messaging.new_message('oniqLever', valid=True)
    msg.oniqLever = self.veto.state
    pm.send('oniqLever', msg)
    sm.update(100)
    assert sm.updated['oniqLever']
    assert sm['oniqLever'].cancelLeftNs == 1000 * MS
    assert sm['oniqLever'].sampleNs == 1100 * MS

  def test_dec18_opposite_tap_no_right_lamp(self):
    self.sample(1000, left=True, tap_left=True)
    assert self.frame(1030, cs(left=True)) == PRE
    assert self.frame(1080, cs(left=True)) == STARTING
    for t in (1100, 1300, 1500, 1700, 1900, 2100):
      self.sample(t)
      assert self.frame(t, cs(left=True)) == STARTING
    self.sample(2260, right=True, tap_right=True)
    assert self.frame(2280, cs(left=True)) == OFF
    assert self.d.dh.desire == log.Desire.none
    self.sample(2370)
    assert self.frame(2400, cs(left=True)) == OFF
    assert self.frame(3000, cs(left=True)) == OFF

  def test_mask_then_delayed_opposite_lamp_and_fresh_edge(self):
    self.sample(1000, right=True, tap_right=True)
    assert self.d.step(2, carstate=cs(right=True)) == STARTING
    self.sample(1100)
    assert self.frame(1120, cs()) == STARTING
    self.sample(1200, tap_left=True)
    self.sample(1300)  # neutral conflated over the tap
    assert self.frame(1310, cs()) == OFF
    assert self.frame(1450, cs(left=True)) == OFF
    assert self.frame(2000, cs(left=True)) == OFF
    assert self.frame(2100, cs()) == OFF
    self.sample(2200, left=True, tap_left=True)
    assert self.frame(2210, cs(left=True)) == PRE
    assert self.frame(2260, cs(left=True)) == STARTING

  def test_release_of_held_lever_with_lamp_tail(self):
    for left in (True, False):
      lamp = cs(left=left, right=not left)
      self.d = Drive()
      self.d.warm()
      t = 1000 if left else 3000
      self.sample(t, left=left, right=not left)
      assert self.d.step(2, carstate=lamp) == STARTING
      assert self.frame(t + 50, lamp) == STARTING
      self.sample(t + 200)
      assert self.frame(t + 210, lamp) == OFF

  def test_veto_survives_a_skipped_inference_interval(self):
    self.sample(1000, left=True, tap_left=True)
    assert self.frame(1010, cs(left=True)) == PRE
    assert self.frame(1060, cs(left=True)) == STARTING
    self.sample(1300, tap_right=True)
    self.sample(1900)
    assert self.frame(1920, cs(left=True)) == OFF

  def test_stale_or_bad_input_cannot_start(self):
    self.sample(1000)
    bad = lever_frame()[:-1] + b'\xff'
    assert not self.veto.observe([(1500 * MS, [(0x3C1, bad, 0), (0x3C1, lever_frame(), 1), (0x413, lever_frame(), 0)])])
    assert self.frame(1500, cs(left=True)) == PRE
    assert self.frame(1550, cs(left=True)) == OFF

  def test_blindspot_and_opposite_lamp_before_first_pulse(self):
    for state in (cs(left=True, lbsd=True), cs(right=True), cs(left=True, right=True)):
      d = Drive()
      d.warm()
      assert d.step(2, carstate=cs(left=True)) == STARTING
      d.dh.before_inference(state, None, 1000 * MS)
      assert d.dh.desire == log.Desire.none
      assert d.step(carstate=state, prob=0.9) == OFF

  def test_blindspot_mid_change_with_mask(self):
    assert self.d.step(2, carstate=cs(right=True)) == STARTING
    assert self.d.step(20, carstate=cs(lbsd=True), prob=0.9) == STARTING
    assert self.d.step(carstate=cs(rbsd=True), prob=0.9) == OFF
    assert self.d.dh.desire == log.Desire.none
    assert self.d.step(carstate=cs(right=True), prob=0.9) == OFF

  def test_blue_paint_transport_and_expiry(self):
    raw = bytearray(32)
    raw[6] = 0x13
    for src, length in ((0, 32), (2, 32), (1, 31)):
      assert not self.veto.observe([(1000 * MS, [(0x362, bytes(raw[:length]), src)])])
    assert self.veto.observe([(1000 * MS, [(0x362, bytes(raw), 1)])])
    assert self.veto.state.leftPaintColor == 3
    assert self.veto.state.rightPaintColor == 1
    self.d.step(2, carstate=cs(left=True))
    assert self.d.dh.lane_change_state == STARTING
    self.frame(1500, cs(left=True))
    assert self.d.dh.desire == log.Desire.none
    self.frame(1501, cs())
    assert not self.d.dh._blue_left

  def test_type_nibble_never_promotes_color(self):
    raw = bytearray(32)
    raw[5], raw[6] = 0xFF, 0x12
    assert self.veto.observe([(1000 * MS, [(0x362, bytes(raw), 1)])])
    assert self.veto.state.leftPaintColor == 2
    assert self.veto.state.rightPaintColor == 1

  def test_dashed_needs_a_known_type_and_colour(self):
    ns = 1000 * MS
    for colour, kind, dashed in ((3, 0, True), (3, 5, True), (1, 0, True), (3, 1, False), (3, 4, False), (3, 2, False), (3, 15, False), (0, 0, False),
                                 (0, 5, False), (4, 5, False)):
      raw = bytearray(32)
      raw[5], raw[6] = 0x10 | kind, 0x10 | colour  # the right line is solid
      ns += MS
      assert self.veto.observe([(ns, [(0x362, bytes(raw), 1)])])
      assert self.veto.state.leftDashed == dashed, (colour, kind)
