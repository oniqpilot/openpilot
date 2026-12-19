# Stock baseline (option S, slice 0)

Branch `feature/s-base` starts at upstream tag **v1.0 = `8773a6b3f7a92479638e2e97829a10d067f61e27`**
("update release", 2026-12-13; checked against `git ls-remote upstream refs/tags/v1.0`).
Everything outside `openpilot/oniq/` is byte-identical to that commit (`guard.py paths` enforces it).

## Pins

| Submodule | Commit | Note |
|---|---|---|
| msgq_repo | `42554d0a` | no `addr`/Context: loopback only, see CONTRACTS.md slice 6 |
| opendbc_repo | `863c5f69` | **our fork** (`oniqpilot/opendbc` `oniq/s-integrate-blinker-agree`): v1.0's `66b40028` + Ioniq 9 receive path + CAN-FD angle safety + S4 controller + real-car camera FW + fast gain drop on driver override + MDPS copy to the camera with its own Lv2 request (copy carries the real counter; panda safe un-block fallback) + review r1 · r2 · r3 · r4 · r5 · r6 · r7 + camera ADRV_0x160 (FCA) passed through in long + long needs the camera's MAIN (panda gate, car port) + no engaged ACCMode without controls + camera MAIN only from a valid, recent check, a receive gap exits whichever frame ends it + Ioniq 9 lateral down to 0.3 m/s with no floor (the 12 km/h gate of 12-18 removed 12-19; level 1 at once at standstill; rate 0.8 deg a frame at 0 to 1.1 at 15 km/h) + every Ioniq 9 start held until the request agrees with the wheel (15 deg for 0.2 s; held again if 30 deg off within 1 s; steers at 0.1 deg a frame from 3 s, never held after 3 s) + SPAS2 turn-lamp piggyback, off by default, + its review r1, merged, + a piggyback test with openpilot longitudinal + a tracking hold (the sent angle 30 deg from the wheel for 0.2 s while steering hands it back as a new start, compared as sent on CAN) + with openpilot longitudinal, a copy of the camera's cluster 0x161 with only openpilot's set speed, its color and the LFA icon (panda checks every other bit against the camera frame, OEM ALERTS_* kept) and a camera-copy 0x1E0 + the Ioniq 9 headlamp byte read bit by bit + while openpilot is engaged without its own DM alert, the camera's hands-off prompt (ALERTS_2 1/2, its double chime, 0x1E0 pop-up 5/6) hidden in the 0x161 copy, with openpilot longitudinal also its stalled-SCC prompt (ALERTS_5 5), and the LFA icon copy with stock longitudinal (oniq/hide-hands-on, user rule change 12-19), and smooth stop with openpilot longitudinal: StopReq held back to 0.05 m/s after a light glide, Param `SmoothStop` (feature/smooth-stop-v2, review r1) (69 commits). Holds `car.capnp` (unchanged), Hyundai port, safety (`opendbc/safety`) |
| panda | `27b35d27` | board firmware; **our fork** (`oniqpilot/panda` `oniq/panda-tx-starvation`, on top of `oniq/blinker-piggyback` `1ee05f00`): commaai `2ac5253d` + the SPAS2 held-frame send in `fdcan.h` (8 commits, parked-only until a bench panda) + host TX never starved by a stuck bus: per-bus host and forwarding lanes, SPI writes ACKed per bus, head-wait admission, late stateless frames of a stall's backlog dropped, 0xc7 TX stats 64 bytes (13 commits; health hash changes, ship with pandad) |
| rednose_repo | `b0113ffe` | |
| teleoprtc_repo | `f19ceb45` | |
| tinygrad_repo | `9ae5c0bd` | `.gitmodules` tracks `master`; the gitlink is what counts |

Full SHAs and URLs: `baseline/pins.tsv` (`guard.py pins` checks index, checkout and `.gitmodules`; `guard.py forks`
checks that a forked pin is built on v1.0's commit and scans it for fork names). The numbers below were measured with
opendbc at v1.0's `66b40028` (slice 0); the integration run with the fork is in the integration report.

LFS: 251 files are LFS-tracked (`.gitattributes`), `.lfsconfig` sets `fetchexclude = *`. 5 qrcode fixtures are
stored as real blobs. `baseline/lfs_materialize.py` fills the other 244 (about 105 MB) without touching the shared
`.git` and skips two: `big_driving_tinygrad.pkl` (765 MB prebuilt device model) and `common/hardware/comma/updater`
(41 MB device binary). Neither is needed to build or test on a Mac.

## Reproduce (macOS, Apple silicon)

The slice 0 numbers below were taken on `feature/s-base`, where every pin is v1.0's (upstream opendbc): there the
two opendbc lines marked "fork" are not needed. From `feature/s-integrate` on, `pins.tsv` pins opendbc to our fork and
they are.

```sh
git worktree add .worktrees/<name> <branch>           # feature/s-base for the slice 0 baseline, or a later branch
cd .worktrees/<name>
git -c submodule.opendbc.url="$(git config -f .gitmodules submodule.opendbc.url)" \
    submodule update --init --depth 1 --jobs 6        # fork: in a shared repo .git/config may still hold the commaai URL
git -C opendbc_repo fetch --deepen 50 origin            # fork: its commits on top of v1.0's 66b40028 (count in pins.tsv)
uv sync --frozen --all-extras                         # Python 3.12.13 (uv-managed), pycapnp 2.1.0
.venv/bin/python -m openpilot.oniq.baseline.lfs_materialize
source .venv/bin/activate && scons -j10               # 2026-12-16: exit 0, all targets incl. the two tinygrad models
python tools/test_runner.py -j8                       # see results below
python -m openpilot.oniq.guard.guard all              # stock untouched, no fork names, pins
python tools/test_runner.py openpilot/oniq            # our layer only
```

Do not run `./lfs.py pull` or `tools/op.sh setup` in a shared checkout: both call `lfs.py install`, which writes
`filter.lfs.*` into the common git config used by every worktree.

Without `lfs_materialize` the build fails only at the two model compiles (`driving_tinygrad.pkl`,
`dmonitoring_model_tinygrad.pkl`: "6 is not a valid WireType", the ONNX file is a pointer); `scons -k` builds all else.

## Stock tests on the Mac (2026-12-16)

`tools/test_runner.py -j8`: **1268 collected, 1173 passed, 51 skipped, 1 xfailed, 2 failed, 14 error** (102 s).
Rerunning the failing files with `-j1`: 262 passed, 4 failed, 21 error. The failing set moves between runs.
With slices 0-1 in the tree, `-j8`: 1321 collected, 1216 passed, 51 skipped, 1 xfailed, 5 failed, 21 error; the one
ID not seen before (`test_loggerd.test_record_front_0`, encoder timing) passes on rerun.
All 26 IDs seen failing are in `baseline/known_fail_mac.tsv` with a cause:

- spawn (2): macOS multiprocessing pickles the target; tests pass sockets / local functions.
- getpgid (14): `system/manager/process.py` calls `os.getpgid` on an exited child; macOS raises ESRCH for a zombie,
  Linux does not. Every process-replay based test (locationd scenarios, fuzzy replay, `test_leads`) dies in `stop()`.
- xattr (5): no `os.getxattr` on macOS.
- timing (5): not root-caused, intermittent (loggerd encoder, soundd, athena proxy). Linux unverified.

Upstream CI builds on macOS but runs tests only on Linux. What this Mac cannot show: process replay (`test_processes`,
`model_replay`), on-device tests (`system/hardware/tici`, camerad, sensord), the UI screenshot jobs, panda/opendbc
safety tests (they live in the submodules' own CI; not run here), and anything needing a car or a comma device.

A later slice compares its Mac run with `known_fail_mac.tsv`: a failure that is not listed is the slice's to explain.
