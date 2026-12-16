# LFA (0x12A) camera-SCC forwarding queue: the standing-backlog trim in safety_hyundai_canfd.h.
# Each stock LFA frame from the camera carries the oldest queued host command. A host that runs
# slightly faster than the camera can leave the queue near capacity indefinitely.
import pytest

from opendbc.safety.tests.test_hyundai_canfd_cluster import Hooks, native as native_fixture

native = native_fixture  # reuse the session fixture that compiles the production hooks

LFA = 0x12A
PARAM = 29  # camera SCC + HDA2, as test_hyundai_canfd_fwd_timer
ANGLE = 1024  # HyundaiSafetyFlags.CANFD_ANGLE_STEERING
T = 10000   # stock LFA period, us


def lfa(marker, torque=0, req=True):
  d = bytearray(16)
  raw = (torque + 1024) & 0x7FF
  d[5] = (raw & 0x7F) << 1
  d[6] = ((raw >> 7) & 0xF) | (0x10 if req else 0)
  d[10:14] = marker.to_bytes(4, "little")
  return bytes(d)


def marker(out):
  return int.from_bytes(out[1][10:14], "little")


def torque(out):
  return (((out[1][6] & 0xF) << 7) | (out[1][5] >> 1)) - 1024


def req(out):
  return bool(out[1][6] & 0x10)


class Stream:
  def __init__(self, native):
    self.h = Hooks(native, PARAM)
    self.now = 1000
    self.n = 0

  def push(self, tq=0, rq=True):
    self.n += 1
    assert self.h.tx(LFA, lfa(self.n, tq, rq), self.now, bus=0) == 3
    self.now += 50
    return self.n

  def stock(self):
    self.now += T
    return self.h.rx(LFA, bytes(16), self.now, bus=2)


def backlog(s, pops, depth=3, tq=0):
  # keep `depth` commands queued before every stock frame
  for _ in range(depth):
    s.push(tq)
  out = []
  for _ in range(pops):
    out.append(s.stock())
    s.push(tq)
  return out


def test_standing_backlog_is_trimmed_to_target(native):
  s = Stream(native)
  out = backlog(s, 400, depth=5)
  # 5 queued -> trimmed one at a time down to 2 before a pop: newest output lags the newest push by 1
  assert s.n - marker(out[-1]) == 2
  assert all(marker(b) - marker(a) in (1, 2) for a, b in zip(out[:-1], out[1:], strict=True))


def test_target_depth_is_left_alone(native):
  s = Stream(native)
  out = backlog(s, 400, depth=2)
  assert all(marker(b) - marker(a) == 1 for a, b in zip(out[:-1], out[1:], strict=True))


@pytest.mark.parametrize("n", [3, 4, 5])
def test_burst_is_sent_in_order(native, n):
  s = Stream(native)
  s.push()
  s.push()
  first = [marker(s.stock()), marker(s.stock())]
  burst = [s.push() for _ in range(n)]
  seen = [marker(s.stock()) for _ in range(n)]
  assert first == [1, 2] and seen == burst


def _arm_with(s, tail):
  # Keep 3 commands queued before each stock frame. Commands c1..c3 are queued first; stock frame
  # i sends c_i and is followed by c_(i+3). Frames 1..99 are deep pops, so frame 100 is the first
  # that may trim, and it sees c100, c101, c102 queued with c99 as the last output.
  # `tail` = (torque, request) for c100, c101, c102; everything before is (0, request on).
  plan = [(0, True)] * 99 + list(tail)
  for k in range(3):
    s.push(*plan[k])
  outs = []
  for i in range(1, 100):
    outs.append(s.stock())
    s.push(*plan[i + 2])
  assert marker(outs[-1]) == 99 and s.n == 102
  return outs


def test_trim_happens_when_safe(native):
  s = Stream(native)
  _arm_with(s, [(0, True)] * 3)
  assert marker(s.stock()) == 101  # c100 trimmed


def test_large_torque_step_is_refused_before_the_queue(native):
  # The torque limits (rate up 2 per frame) now reject the step at TX, before it can reach the queue.
  # Skipping a queued command still needs a step no larger than the ordinary next one, see below.
  s = Stream(native)
  _arm_with(s, [(0, True)] * 3)
  assert s.h.tx(LFA, lfa(999, 20), s.now, bus=0) == 0
  assert marker(s.stock()) == 101


@pytest.mark.parametrize("pattern", [(False, False, True), (False, True, True), (True, False, True)])
def test_request_off_frames_are_never_trimmed(native, pattern):
  s = Stream(native)
  _arm_with(s, [(0, rq) for rq in pattern])
  sent = [marker(s.stock()) for _ in range(3)]
  assert sent == [100, 101, 102]


def test_overflow_restarts_the_trim_count(native):
  s = Stream(native)
  _arm_with(s, [(0, True)] * 3)
  for _ in range(4):  # c103..c106: the 6-entry queue drops c100
    s.push()
  assert marker(s.stock()) == 101  # no extra trim on top of the overflow


# steps within the torque rate limit (up 2 per frame): skipping c100 would double the step
@pytest.mark.parametrize("first,second", [(2, 4), (-2, -4), (0, 2)])
def test_trim_does_not_amplify_the_host_torque_step(native, first, second):
  s = Stream(native)
  _arm_with(s, [(first, True), (second, True), (second, True)])
  out = s.stock()
  assert marker(out) == 100 and torque(out) == first


def test_trim_preserves_the_valid_request_run_between_fault_avoidance_cuts(native):
  s = Stream(native)
  def push():
    s.push(0, s.n % 91 < 89)  # valid host sequence: 89 ON, 2 OFF
  for _ in range(3):
    push()
  runs, active = [], 0
  for _ in range(600):
    if req(s.stock()):
      active += 1
    elif active:
      runs.append(active)
      active = 0
    push()
  assert len(runs) >= 6 and min(runs) >= 89


@pytest.mark.parametrize("fault", ["length", "relay"])
def test_rejected_host_frame_cannot_enter_the_control_queue(native, fault):
  h = Hooks(native, PARAM)
  bad = lfa(1)[:12] if fault == "length" else lfa(1)
  assert h.tx(LFA, bad, 1000, bus=0, relay=fault == "relay") == 0
  assert h.tx(LFA, lfa(2), 2000, bus=0) == 3
  # Just one accepted packet: prefill is not met, so the stock frame survives.
  stock = lfa(999)
  assert h.rx(LFA, stock, 3000, bus=2) == (0, stock)


@pytest.mark.parametrize("address,bus,length", [(0x1A0, 0, 32), (0x0CB, 0, 24), (0x0EA, 2, 24),
                                              (0x1AA, 2, 16), (0x175, 2, 24)])
def test_other_control_fifos_keep_every_command(native, address, bus, length):
  # LFA_ALT is admitted only for angle cars, and only as a valid command: here inactive at 0 deg, gain 0
  h = Hooks(native, PARAM | (ANGLE if address == 0x0CB else 0))
  def push(n):
    data = bytearray(length)
    # SCC raw/val acceleration = 0; request ON in byte 6 must not enable LFA trimming on another ID.
    if address == 0x1A0:
      data[16:19] = bytes((255, 0xF3, 63))
    if address != 0x0CB:
      data[6] = 0x10
    data[10:14] = n.to_bytes(4, 'little')
    assert h.tx(address, bytes(data), n * T, bus=bus) == 3
  for n in (1, 2, 3):
    push(n)
  for n in range(1, 401):
    out = h.rx(address, bytes(length), (n + 3) * T, bus=2 - bus)
    assert marker(out) == n
    push(n + 3)


def test_angle_mode_request_off_keeps_every_lfa_command(native):
  s = Stream(native)
  for _ in range(5):
    s.push(rq=False)
  for n in range(1, 401):
    assert marker(s.stock()) == n
    s.push(rq=False)


def test_low_depth_and_mode_reset_restart_deep_confirmation(native):
  s = Stream(native)
  _arm_with(s, [(0, True)] * 3)
  # Disabling the safety mode resets the FIFO and its pending trim confirmation.
  s.h.lib.alt2_test_init(PARAM)
  s.n = 0
  out = backlog(s, 99, depth=3)
  assert marker(out[-1]) == 99
  assert marker(s.stock()) == 101
  # A shallow pop resets confirmation, even after previously reaching the threshold.
  assert marker(s.stock()) == 102
  s.push()
  s.push()
  s.push()
  assert marker(s.stock()) == 103


@pytest.mark.parametrize("fault", ["length", "relay"])
def test_rejected_host_frame_cannot_overflow_or_reset_a_pending_trim(native, fault):
  s = Stream(native)
  _arm_with(s, [(0, True)] * 3)
  for n in range(4):
    bad = lfa(900 + n)[:12] if fault == "length" else lfa(900 + n)
    assert s.h.tx(LFA, bad, s.now, bus=0, relay=fault == "relay") == 0
  assert marker(s.stock()) == 101


def lfa_alt(marker, gain=100, angle=0):
  d = bytearray(24)
  d[3] = 0x20  # LKAS_ANGLE_ACTIVE 2
  d[4] = angle & 0xFF  # LKAS_ANGLE_CMD, 14-bit, 0.1 deg
  d[5] = (angle >> 8) & 0x3F
  d[6] = gain
  d[10:14] = marker.to_bytes(4, "little")
  return bytes(d)


def lfa_alt_angle(data):
  raw = data[4] | ((data[5] & 0x3F) << 8)
  return raw - (1 << 14) if raw >= (1 << 13) else raw


def test_rejected_angle_command_hands_back_to_stock_within_the_reuse_bound(native):
  # A refused LFA_ALT never enters the queue: the camera's own frames come back after the queued
  # commands and at most CANFD_BFWD_REUSE_MAX (2) repeats of the last one.
  h = Hooks(native, PARAM | ANGLE)
  h.lib.cluster_test_set_steering_ready(True)
  assert h.tx(0x0CB, lfa_alt(1), 1000, bus=0) == 3
  assert h.tx(0x0CB, lfa_alt(2), 2000, bus=0) == 3
  assert h.tx(0x0CB, lfa_alt(3, gain=251), 3000, bus=0) == 0
  stock = bytearray(24)
  stock[10:14] = (777).to_bytes(4, "little")
  sent = [marker(h.rx(0x0CB, bytes(stock), 10000 * (i + 1), bus=2)) for i in range(6)]
  assert sent == [1, 2, 2, 2, 777, 777]


def test_camera_rx_gap_refuses_angle_commands_instead_of_skipping_queued_ones(native):
  # A full LFA_ALT queue must not drop its oldest entry: the forwarded angles would jump several checked steps.
  h = Hooks(native, PARAM | ANGLE)
  h.lib.cluster_test_set_steering_ready(True)
  stock = bytearray(24)
  stock[10:14] = (777).to_bytes(4, "little")
  now = 1000
  # establish an active output: angle steps of 0.1 deg
  for n in (1, 2):
    assert h.tx(0x0CB, lfa_alt(n, angle=n), now, bus=0) == 3
    now += 1000
  sent = []
  for _ in range(2):
    now += 10000
    sent.append(lfa_alt_angle(h.rx(0x0CB, bytes(stock), now, bus=2)[1]))
  # the camera's frames stop; the host keeps queueing one step at a time
  results = []
  for n in range(3, 11):
    now += 10000
    results.append(h.tx(0x0CB, lfa_alt(n, angle=n), now, bus=0))
  assert results == [3] * 6 + [0, 0]
  for _ in range(6):
    now += 10000
    sent.append(lfa_alt_angle(h.rx(0x0CB, bytes(stock), now, bus=2)[1]))
  assert sent == [1, 2, 3, 4, 5, 6, 7, 8]


def lfa_alt_inactive(marker):
  d = bytearray(lfa_alt(marker, gain=0, angle=0))
  d[3] = 0x10  # LKAS_ANGLE_ACTIVE 1, at the measured angle (0 here)
  return bytes(d)


def lfa_alt_active(data):
  return (data[3] >> 4) == 2


def test_handback_replaces_old_steering_queued_during_a_camera_gap(native):
  # r2: the camera's LFA_ALT pauses while speed, MDPS and host TX continue, and the host hands back meanwhile.
  # The inactive command must not wait behind the six active ones queued before it.
  h = Hooks(native, PARAM | ANGLE)
  h.lib.cluster_test_set_steering_ready(True)
  stock = bytearray(24)
  stock[10:14] = (777).to_bytes(4, "little")
  now = 1000
  for n in (1, 2):
    assert h.tx(0x0CB, lfa_alt(n, angle=n), now, bus=0) == 3
    now += 1000
  for _ in range(2):
    now += 10000
    h.rx(0x0CB, bytes(stock), now, bus=2)
  results = []
  for n in range(3, 9):
    now += 10000
    results.append(h.tx(0x0CB, lfa_alt(n, angle=n), now, bus=0))
  assert results == [3] * 6
  # the host goes inactive while the queue is full: accepted, and it replaces the queued steering
  for n in (100, 101):
    now += 10000
    assert h.tx(0x0CB, lfa_alt_inactive(n), now, bus=0) == 3
  out = []
  for _ in range(3):
    now += 10000
    out.append(h.rx(0x0CB, bytes(stock), now, bus=2)[1])
  assert [marker((0, o)) for o in out] == [100, 101, 101]
  assert not any(lfa_alt_active(o) for o in out)
  # a full queue still refuses a new active command
  for n in range(9, 15):
    now += 10000
    h.tx(0x0CB, lfa_alt(n, angle=0), now, bus=0)
  now += 10000
  assert h.tx(0x0CB, lfa_alt(15, angle=0), now, bus=0) == 0


def test_refused_command_that_resets_the_baseline_drops_queued_active_steering(native):
  # r3: during a camera gap six active angles 0.4 .. 2.4 deg are queued (baseline 2.4). An inactive 1.0 deg command
  # is refused (not at the measured 0 deg) and moves the baseline to the measured angle. A later active 0.1 deg
  # command is checked against 0 deg, so it must not follow the queued 2.4 deg: the reset drops the queued active
  # commands.
  h = Hooks(native, PARAM | ANGLE)
  h.lib.cluster_test_set_steering_ready(True)
  stock = bytearray(24)
  stock[10:14] = (777).to_bytes(4, "little")
  now = 1000
  for n in (1, 2):
    assert h.tx(0x0CB, lfa_alt(n, angle=0), now, bus=0) == 3
    now += 1000
  for _ in range(2):
    now += 10000
    h.rx(0x0CB, bytes(stock), now, bus=2)
  for i in range(6):
    now += 10000
    assert h.tx(0x0CB, lfa_alt(10 + i, angle=4 * (i + 1)), now, bus=0) == 3
  now += 10000
  inactive = bytearray(lfa_alt_inactive(50))
  inactive[4] = 10  # 1.0 deg
  assert h.tx(0x0CB, bytes(inactive), now, bus=0) == 0
  now += 10000
  out = [h.rx(0x0CB, bytes(stock), now, bus=2)[1]]
  now += 1000
  assert h.tx(0x0CB, lfa_alt(60, angle=1), now, bus=0) == 3
  for _ in range(4):
    now += 10000
    out.append(h.rx(0x0CB, bytes(stock), now, bus=2)[1])
  markers = [marker((0, o)) for o in out]
  assert not set(markers) & set(range(10, 16)), markers
  assert 60 in markers


def test_refused_command_that_resets_the_baseline_keeps_a_queued_handback(native):
  # r4: the last forwarded command is active 0.4 deg. Between camera frames the host queues an inactive 0 deg handback
  # and an active 0.1 deg command, then an inactive 1.0 deg command is refused (baseline reset). The queued active
  # command goes, the handback stays and is the next frame sent (no reuse of the old active one).
  h = Hooks(native, PARAM | ANGLE)
  h.lib.cluster_test_set_steering_ready(True)
  stock = bytearray(24)
  stock[10:14] = (777).to_bytes(4, "little")
  now = 1000
  for n in (1, 2):
    assert h.tx(0x0CB, lfa_alt(n, angle=4), now, bus=0) == 3
    now += 1000
  for _ in range(2):
    now += 10000
    last = h.rx(0x0CB, bytes(stock), now, bus=2)[1]
  assert marker((0, last)) == 2 and lfa_alt_active(last) and lfa_alt_angle(last) == 4
  now += 1000
  assert h.tx(0x0CB, lfa_alt_inactive(50), now, bus=0) == 3
  now += 1000
  assert h.tx(0x0CB, lfa_alt(51, angle=1), now, bus=0) == 3
  now += 1000
  refused = bytearray(lfa_alt_inactive(52))
  refused[4] = 10  # 1.0 deg
  assert h.tx(0x0CB, bytes(refused), now, bus=0) == 0
  out = []
  for _ in range(4):
    now += 10000
    out.append(h.rx(0x0CB, bytes(stock), now, bus=2)[1])
  assert marker((0, out[0])) == 50 and not lfa_alt_active(out[0])
  assert not any(lfa_alt_active(o) for o in out), [marker((0, o)) for o in out]


def test_refused_command_that_keeps_the_baseline_keeps_the_queue(native):
  # a refusal that does not move the baseline (reserved gain) leaves the queued, checked steering in place
  h = Hooks(native, PARAM | ANGLE)
  h.lib.cluster_test_set_steering_ready(True)
  stock = bytes(24)
  now = 1000
  for n in (1, 2, 3):
    assert h.tx(0x0CB, lfa_alt(n, angle=n), now, bus=0) == 3
    now += 1000
  assert h.tx(0x0CB, lfa_alt(4, angle=4, gain=251), now, bus=0) == 0
  sent = []
  for _ in range(3):
    now += 10000
    sent.append(marker(h.rx(0x0CB, stock, now, bus=2)))
  assert sent == [1, 2, 3]


@pytest.mark.parametrize("fault", ["length", "relay"])
def test_unlisted_angle_command_changes_no_queue_or_baseline(native, fault):
  # the tx hook returns before any check for a frame the outer hook rejects (unlisted length, relay fault): a
  # violating 20-byte or relay-fault LFA_ALT must not reset the baseline or drop the queued steering
  h = Hooks(native, PARAM | ANGLE)
  h.lib.cluster_test_set_steering_ready(True)
  stock = bytes(24)
  now = 1000
  for n in (1, 2, 3):
    assert h.tx(0x0CB, lfa_alt(n, angle=n), now, bus=0) == 3
    now += 1000
  bad = bytearray(lfa_alt_inactive(9))
  bad[4] = 50  # 5.0 deg while not steering, measured 0: a violation if checked
  if fault == "length":
    bad = bad[:20]
  assert h.tx(0x0CB, bytes(bad), now, bus=0, relay=fault == "relay") == 0
  now += 1000
  assert h.tx(0x0CB, lfa_alt(4, angle=4), now, bus=0) == 3
  sent = []
  for _ in range(4):
    now += 10000
    sent.append(marker(h.rx(0x0CB, stock, now, bus=2)))
  assert sent == [1, 2, 3, 4]


def test_handback_is_sent_before_queued_steering(native):
  # not full: the inactive command also replaces queued active ones (disengage does not wait ~60 ms)
  h = Hooks(native, PARAM | ANGLE)
  h.lib.cluster_test_set_steering_ready(True)
  stock = bytes(24)
  now = 1000
  for n in (1, 2, 3):
    assert h.tx(0x0CB, lfa_alt(n, angle=n), now, bus=0) == 3
    now += 1000
  assert h.tx(0x0CB, lfa_alt_inactive(50), now, bus=0) == 3
  now += 10000
  first = h.rx(0x0CB, stock, now, bus=2)[1]
  assert marker((0, first)) == 50 and not lfa_alt_active(first)
  # inactive frames that follow inactive ones queue normally
  for n in (51, 52):
    now += 1000
    assert h.tx(0x0CB, lfa_alt_inactive(n), now, bus=0) == 3
  sent = []
  for _ in range(2):
    now += 10000
    sent.append(marker(h.rx(0x0CB, stock, now, bus=2)))
  assert sent == [51, 52]


def test_active_angle_message_rate_ceiling(native):
  # upstream rt_angle_rate_limit_check: 100 Hz * 250 ms * 1.2 + 1 = 31 messages counted per 250 ms interval.
  # Each command is followed by a camera frame, so the queue never fills and only the count limits.
  h = Hooks(native, PARAM | ANGLE)
  h.lib.cluster_test_set_steering_ready(True)
  stock = bytes(24)
  now, accepted = 1000, 0
  while accepted < 100:
    now += 1000  # 1 ms apart
    if h.tx(0x0CB, lfa_alt(accepted, angle=1), now, bus=0) != 3:
      break
    h.rx(0x0CB, stock, now + 1, bus=2)
    accepted += 1
  assert accepted == 32
  # as upstream, the first frame after the interval is still checked against the old count and closes it
  now += 250_000
  assert h.tx(0x0CB, lfa_alt(500, angle=1), now, bus=0) == 0
  h.rx(0x0CB, stock, now + 1, bus=2)
  assert h.tx(0x0CB, lfa_alt(501, angle=1), now + 1000, bus=0) == 3
