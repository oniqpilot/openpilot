"""Bench replay of the SPAS2 blinker piggyback on recorded Ioniq 9 logs (E0, 2026-12-17), through the panda safety library.

The panda's FDCAN RX interrupt calls, per received frame: safety_fwd_hook, safety_rx_hook, then (piggyback firmware only)
safety_rx_tx_hook; host frames go through safety_tx_hook (and safety_tx_held). This replays each logged native frame
(src 0-2) and each logged sendcan frame through libsafety in log order, switching the safety mode as pandaStates did,
with the panda timer at logMonoTime. It cannot show IRQ timing, the FDCAN TX queue or the bus: see the report.

Runs:
  base       opendbc before the piggyback (--base-opendbc), logged safety param
  off        this opendbc, logged safety param (flag off)
  on_idle    this opendbc, logged param + CANFD_SPAS_PIGGYBACK, no request
  on_request this opendbc, flag on, a host request before every can event (100 Hz): left 4 s, none 1 s, right 4 s, none 1 s
A/B: base, off and on_idle must agree on every forwarding, rx and tx decision and on the controls / relay state;
off and on_idle send nothing behind any frame. on_request: every frame sent is the stock SPAS2 it follows with only
BLINKER_CONTROL set, the counter + 1 and a valid checksum, and none follows a stock frame that fails a gate. A segment
where requests met eligible stock frames (canfd mode, idle, requested) but none was followed fails, and so does a run
with no eligible stock frame at all (it showed nothing, review r1). A stock 0x16A that is not 32 bytes is counted, never
indexed (review r1), and fails the segment if a frame was sent behind it.

  python -m openpilot.oniq.blinker.bench_replay --base-opendbc <checkout of 54f5dd3> <segment dir> ... [--json out.json]
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from cffi import FFI

SPAS2 = 0x16A
SPAS2_LEN = 32
SPAS_PIGGYBACK = 8192  # HyundaiSafetyFlags.CANFD_SPAS_PIGGYBACK
LEFT, RIGHT = 3, 4
REQUEST_CYCLE = ((4.0, LEFT), (1.0, 0), (4.0, RIGHT), (1.0, 0))  # seconds, blink
TICK_NS = 1_000_000_000

CDEF = """
typedef struct {
  unsigned char fd : 1;
  unsigned char bus : 3;
  unsigned char data_len_code : 4;
  unsigned char rejected : 1;
  unsigned char returned : 1;
  unsigned char extended : 1;
  unsigned int addr : 29;
  unsigned char checksum;
  unsigned char data[64];
} CANPacket_t;
int set_safety_hooks(uint16_t mode, uint16_t param);
bool safety_rx_hook(const CANPacket_t *msg);
bool safety_tx_hook(CANPacket_t *msg);
int safety_fwd_hook(int bus_num, int addr);
void safety_tick(void);
void set_timer(uint32_t t);
bool get_controls_allowed(void);
bool get_relay_malfunction(void);
"""
CDEF_PIGGYBACK = """
bool safety_tx_held(const CANPacket_t *msg);
bool safety_rx_tx_hook(const CANPacket_t *msg, CANPacket_t *to_send);
"""
LEN_TO_DLC = {0: 0, 1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6, 7: 7, 8: 8, 12: 9, 16: 10, 20: 11, 24: 12, 32: 13, 48: 14, 64: 15}


def build_lib(opendbc_root: Path) -> str:
  """libsafety.so from an opendbc checkout, built as its tests build it (no sanitizer, no coverage)"""
  src = opendbc_root / "opendbc/safety/tests/libsafety/safety.c"
  out = tempfile.mkdtemp(prefix="libsafety-")
  obj, so = os.path.join(out, "safety.o"), os.path.join(out, "libsafety.so")
  flags = ["-Wall", "-Werror", "-nostdlib", "-fno-builtin", "-std=gnu11", "-Wno-pointer-to-int-cast", "-O0", "-fPIC", "-DALLOW_DEBUG"]
  subprocess.check_call(["cc", *flags, "-I", str(opendbc_root), "-c", str(src), "-o", obj])
  subprocess.check_call(["cc", "-shared", obj, "-o", so])
  return so


def spas2_checksum(dat: bytes) -> int:
  from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum
  return hkg_can_fd_checksum(SPAS2, None, bytearray(dat))


def request_frame(blink: int) -> bytes:
  dat = bytearray(32)
  dat[16] = blink << 5
  dat[0:2] = spas2_checksum(bytes(dat)).to_bytes(2, "little")
  return bytes(dat)


def request_at(t_ns: int, t0_ns: int) -> int:
  cycle = sum(d for d, _ in REQUEST_CYCLE)
  t = ((t_ns - t0_ns) / 1e9) % cycle
  for d, blink in REQUEST_CYCLE:
    if t < d:
      return blink
    t -= d
  return 0


@dataclass
class Event:
  t: int                                    # logMonoTime, ns
  kind: str                                 # can, sendcan, mode
  frames: list = field(default_factory=list)  # (addr, bus, dat)
  mode: tuple = ()                          # (safety model int, param)


def extract(segment: Path) -> list[Event]:
  from openpilot.tools.lib.logreader import LogReader
  from opendbc.car.structs import CarParams
  enum = CarParams.SafetyModel.schema.enumerants
  events, mode = [], None
  for m in LogReader(str(segment / "rlog.zst")):
    w = m.which()
    if w == "pandaStates" and len(m.pandaStates):
      ps = m.pandaStates[0]
      k = (enum[str(ps.safetyModel)], ps.safetyParam)
      if k != mode:
        mode = k
        events.append(Event(m.logMonoTime, "mode", mode=k))
    elif w == "can":
      frames = [(f.address, f.src, bytes(f.dat)) for f in m.can if f.src < 3]
      if frames:
        events.append(Event(m.logMonoTime, "can", frames))
    elif w == "sendcan":
      frames = [(f.address, f.src, bytes(f.dat)) for f in m.sendcan]
      if frames:
        events.append(Event(m.logMonoTime, "sendcan", frames))
  return events


class Lib:
  def __init__(self, path: str, piggyback: bool):
    self.ffi = FFI()
    self.ffi.cdef(CDEF + (CDEF_PIGGYBACK if piggyback else ""), packed=True)
    self.lib = self.ffi.dlopen(path)
    self.piggyback = piggyback

  def packet(self, addr: int, bus: int, dat: bytes):
    p = self.ffi.new("CANPacket_t *")
    p[0].extended = 1 if addr >= 0x800 else 0
    p[0].addr = addr
    p[0].bus = bus
    p[0].fd = 1 if len(dat) > 8 else 0
    p[0].data_len_code = LEN_TO_DLC[len(dat)]
    p[0].data = dat + bytes(64 - len(dat))
    return p


def replay(lib: Lib, events: list[Event], flag: bool, requests: bool) -> dict:
  """per-frame decisions (A/B) and every frame sent behind a stock one"""
  decisions, sent, held, refused = [], [], Counter(), Counter()
  mode, t0, last_tick, last_blink = None, None, None, 0
  # a fresh panda: no state from an earlier run. A segment that starts mid-route is in noOutput until its first pandaStates
  from opendbc.car.structs import CarParams
  lib.lib.set_safety_hooks(CarParams.SafetyModel.schema.enumerants["noOutput"], 0)
  now = 0
  for ev in events:
    # the panda's timer never steps back, but log order does: a sendcan event is logged after a CAN batch it predates
    # (by up to ~17 ms in E0), and the safety expires its windows on a backward step (fail closed)
    now = max(now, ev.t)
    lib.lib.set_timer((now // 1000) & 0xFFFFFFFF)
    if last_tick is None or now - last_tick >= TICK_NS:
      if last_tick is not None:
        lib.lib.safety_tick()
      last_tick = now
    if ev.kind == "mode":
      model, param = ev.mode
      mode = (model, param | (SPAS_PIGGYBACK if flag else 0))
      lib.lib.set_safety_hooks(*mode)
      decisions.append(("mode", ev.t, mode))
      continue
    if ev.kind == "sendcan":
      for addr, bus, dat in ev.frames:
        p = lib.packet(addr, bus, dat)
        decisions.append(("tx", ev.t, addr, bus, bool(lib.lib.safety_tx_hook(p))))
        if lib.piggyback and lib.lib.safety_tx_held(p):
          held["logged"] += 1
      continue

    if requests:
      t0 = ev.t if t0 is None else t0
      blink = request_at(ev.t, t0)
      if blink or last_blink:  # as the controller: every frame while requested, then one cancel
        p = lib.packet(SPAS2, 0, request_frame(blink))
        ok = bool(lib.lib.safety_tx_hook(p))
        if ok and lib.lib.safety_tx_held(p):
          held[blink] += 1
        elif not ok:
          refused[blink] += 1
      last_blink = blink
    for addr, bus, dat in ev.frames:
      p = lib.packet(addr, bus, dat)
      fwd = lib.lib.safety_fwd_hook(bus, addr)
      valid = bool(lib.lib.safety_rx_hook(p))
      decisions.append(("rx", ev.t, addr, bus, fwd, valid))
      if lib.piggyback:
        out = lib.ffi.new("CANPacket_t *")
        if lib.lib.safety_rx_tx_hook(p, out):
          n = [0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 20, 24, 32, 48, 64][out[0].data_len_code]
          sent.append({"t": ev.t, "stock": dat.hex(), "out": bytes(out[0].data)[:n].hex(), "addr": out[0].addr,
                       "bus": out[0].bus, "mode": mode, "request": blink if requests else 0})
    decisions.append(("state", ev.t, bool(lib.lib.get_controls_allowed()), bool(lib.lib.get_relay_malfunction())))
  return {"decisions": decisions, "sent": sent, "held": dict(held), "refused": dict(refused)}


def check_sent(events: list[Event], sent: list[dict]) -> dict:
  """every frame sent: the stock SPAS2 it follows with only BLINKER_CONTROL, counter + 1 and checksum changed; plus the
  stock frames a request could have followed and the gates that stopped it"""
  problems = []
  for s in sent:
    stock, out = bytes.fromhex(s["stock"]), bytes.fromhex(s["out"])
    if len(stock) != SPAS2_LEN or len(out) != SPAS2_LEN:
      problems.append(("length", s))
      continue
    exp = bytearray(stock)
    exp[2] = (stock[2] + 1) % 256
    exp[16] = (stock[16] & 0x1F) | (s["request"] << 5)
    exp[0:2] = spas2_checksum(bytes(exp)).to_bytes(2, "little")
    if out != bytes(exp) or (s["addr"], s["bus"]) != (SPAS2, 0) or s["request"] not in (LEFT, RIGHT):
      problems.append(("payload", s))
    if stock[3] != 0x01 or stock[7] != 0 or (stock[16] >> 5) != 0 or s["mode"][1] & SPAS_PIGGYBACK == 0:
      problems.append(("gate", s))
    if int.from_bytes(out[:2], "little") != spas2_checksum(out):
      problems.append(("checksum", s))
    if int.from_bytes(stock[:2], "little") != spas2_checksum(stock):  # the panda follows only a valid stock frame (merge r1)
      problems.append(("stock_checksum", s))

  # stock SPAS2 on bus 0 while the piggyback mode was on and a request was due: followed, or which gate stopped it
  from opendbc.car.structs import CarParams
  canfd = CarParams.SafetyModel.schema.enumerants["hyundaiCanfd"]
  sent_by_t = Counter(s["t"] for s in sent)
  stats, mode, t0, gaps = Counter(), None, None, []
  last_counter, last_out_counter = None, None
  sent_iter = iter(sent)
  nxt = next(sent_iter, None)
  for ev in events:
    if ev.kind == "mode":
      mode = ev.mode
      continue
    if ev.kind != "can":
      continue
    t0 = ev.t if t0 is None else t0
    blink = request_at(ev.t, t0)
    for addr, bus, dat in ev.frames:
      if (addr, bus) != (SPAS2, 0):
        continue
      followed = nxt is not None and nxt["stock"] == dat.hex() and nxt["t"] == ev.t
      if len(dat) != SPAS2_LEN:  # no counter or gate bytes to read: count it, and the stream restarts
        stats["stock_bad_length"] += 1
        stats["followed_bad_length"] += followed
        nxt = next(sent_iter, None) if followed else nxt
        last_counter, last_out_counter = None, None
        continue
      if int.from_bytes(dat[:2], "little") != spas2_checksum(dat):  # corrupt: not eligible, its counter not trusted (merge r1)
        stats["stock_bad_checksum"] += 1
        stats["followed_bad_checksum"] += followed
        nxt = next(sent_iter, None) if followed else nxt
        last_counter, last_out_counter = None, None
        continue
      if last_counter is not None and dat[2] != (last_counter + 1) % 256:
        stats["stock_counter_jumps"] += 1
      last_counter = dat[2]
      if followed:
        out = bytes.fromhex(nxt["out"])
        if len(out) != SPAS2_LEN:  # already a length problem (first pass): no counter to read, the output stream restarts
          last_out_counter = None
        else:
          if last_out_counter is not None and out[2] != (last_out_counter + 1) % 256:
            gaps.append(ev.t)
          last_out_counter = out[2]
        nxt = next(sent_iter, None)
      else:
        last_out_counter = None
      if mode is None or mode[0] != canfd:
        stats["stock_before_canfd_mode"] += 1
        stats["followed_before_canfd_mode"] += followed
        continue
      if not blink:
        stats["stock_no_request"] += 1
        stats["followed_no_request"] += followed
        continue
      if dat[3] != 0x01 or dat[7] != 0:
        stats["stock_parking_active"] += 1
        stats["followed_parking_active"] += followed
        continue
      if dat[16] >> 5:  # the parking ECU asks for a lamp itself: the panda never follows it, so it is not eligible (review r2)
        stats["stock_lamp_request"] += 1
        stats["followed_stock_lamp_request"] += followed
        continue
      stats["stock_requested_idle"] += 1
      stats["followed_requested_idle"] += followed
  stats["sent"] = len(sent)
  stats["sent_events_with_two_frames"] = sum(1 for v in sent_by_t.values() if v > 1)
  stats["output_counter_gaps"] = len(gaps)
  return {"problems": problems, "stats": dict(stats)}


def segment_ok(seg_report: dict) -> bool:
  """A/B identical, nothing sent or held without a request, no problem in what was sent, nothing followed where a gate
  should stop it, and requests that met eligible stock frames produced output"""
  checks = seg_report["on_request"]
  st = checks["stats"]
  return (seg_report["ab_base_vs_off"]["identical"] and seg_report["ab_base_vs_on_idle"]["identical"] and
          seg_report["ab_base_vs_on_request"]["identical"] and not seg_report["sent_off"] and
          not seg_report["sent_on_idle"] and not seg_report["held_logged"] and not checks["problems"] and
          not st.get("followed_before_canfd_mode") and not st.get("followed_no_request") and
          not st.get("followed_parking_active") and not st.get("followed_bad_length") and not st.get("followed_bad_checksum") and
          not st.get("followed_stock_lamp_request") and
          (st.get("followed_requested_idle", 0) > 0 or not st.get("stock_requested_idle")))


def verdict(report: dict) -> bool:
  """every segment ok, and at least one eligible stock frame in the run"""
  eligible = sum(r["on_request"]["stats"].get("stock_requested_idle", 0) for r in report.values())
  return bool(report) and all(r["ok"] for r in report.values()) and eligible > 0


def report_key(report: dict, seg: Path) -> str:
  """the full path given, so two segments with the same directory name (routeA/0, routeB/0) never share an entry
  (review r2); the same path given twice gets #2, #3"""
  key, n = str(seg), 1
  while key in report:
    n += 1
    key = f"{seg}#{n}"
  return key


def compare(a: list, b: list) -> dict:
  n = min(len(a), len(b))
  first = next((i for i in range(n) if a[i] != b[i]), None)
  return {"len": (len(a), len(b)), "identical": len(a) == len(b) and first is None,
          "first_diff": None if first is None else (a[first], b[first])}


def main(argv=None):
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  ap.add_argument("--base-opendbc", type=Path, required=True)
  ap.add_argument("--opendbc", type=Path, default=Path(__file__).resolve().parents[3] / "opendbc_repo")
  ap.add_argument("--json", type=Path)
  ap.add_argument("segments", nargs="+", type=Path)
  args = ap.parse_args(argv)

  base = Lib(build_lib(args.base_opendbc), piggyback=False)
  new = Lib(build_lib(args.opendbc), piggyback=True)
  report = {}
  for seg in args.segments:
    events = extract(seg)
    r_base = replay(base, events, flag=False, requests=False)
    r_off = replay(new, events, flag=False, requests=False)
    r_idle = replay(new, events, flag=True, requests=False)
    r_req = replay(new, events, flag=True, requests=True)
    mode_free = lambda d: [x for x in d if x[0] != "mode"]  # noqa: E731 (on_idle's param carries the flag)
    checks = check_sent(events, r_req["sent"])
    seg_report = {
      "frames_rx": sum(len(e.frames) for e in events if e.kind == "can"),
      "frames_sendcan": sum(len(e.frames) for e in events if e.kind == "sendcan"),
      "modes": [e.mode for e in events if e.kind == "mode"],
      "ab_base_vs_off": compare(r_base["decisions"], r_off["decisions"]),
      "ab_base_vs_on_idle": compare(mode_free(r_base["decisions"]), mode_free(r_idle["decisions"])),
      "ab_base_vs_on_request": compare(mode_free(r_base["decisions"]), mode_free(r_req["decisions"])),
      "sent_off": len(r_off["sent"]), "sent_on_idle": len(r_idle["sent"]),
      "held_logged": r_off["held"].get("logged", 0) + r_idle["held"].get("logged", 0),
      "requests_held": r_req["held"], "requests_refused": r_req["refused"],
      "on_request": checks,
      "examples": r_req["sent"][:2] + [s for s in r_req["sent"] if bytes.fromhex(s["stock"])[15:16] != b"\x03"][:1],
    }
    seg_ok = segment_ok(seg_report)
    seg_report["ok"] = seg_ok
    key = report_key(report, seg)
    report[key] = seg_report
    s = checks["stats"]
    print(" ".join([
      f"{key}: ok={seg_ok} rx={seg_report['frames_rx']} sendcan={seg_report['frames_sendcan']}",
      f"A/B off={seg_report['ab_base_vs_off']['identical']} idle={seg_report['ab_base_vs_on_idle']['identical']}",
      f"request={seg_report['ab_base_vs_on_request']['identical']} sent off/idle={seg_report['sent_off']}/{seg_report['sent_on_idle']}",
      f"sent={s.get('sent', 0)} followed {s.get('followed_requested_idle', 0)}/{s.get('stock_requested_idle', 0)}",
      f"parking {s.get('followed_parking_active', 0)}/{s.get('stock_parking_active', 0)}",
      f"no-request {s.get('followed_no_request', 0)}/{s.get('stock_no_request', 0)}",
      f"pre-mode {s.get('followed_before_canfd_mode', 0)}/{s.get('stock_before_canfd_mode', 0)}",
      f"stock lamp {s.get('followed_stock_lamp_request', 0)}/{s.get('stock_lamp_request', 0)}",
      f"counter gaps={s.get('output_counter_gaps', 0)} problems={len(checks['problems'])}",
      f"bad length {s.get('followed_bad_length', 0)}/{s.get('stock_bad_length', 0)}",
    ]))
  ok = verdict(report)
  if not any(r["on_request"]["stats"].get("stock_requested_idle") for r in report.values()):
    print("FAIL: no eligible stock SPAS2 in any segment (canfd mode, idle, request due): the run showed nothing")
  if args.json:
    args.json.write_text(json.dumps(report, indent=1, default=str))
  return 0 if ok else 1


if __name__ == "__main__":
  sys.exit(main())
