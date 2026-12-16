# Contracts with the stock core (option S)

Stock openpilot v1.0 is the core. Our layer plugs into it at named interfaces and never rewrites it in place.
This file lists, per slice (numbering from `.work/handoffs/oniqpilot-stock-first-report.md`), what the slice needs from
the core, what v1.0 actually offers, and the acceptance check. "test:" rows are executable in
`tests/test_contracts.py` (they pin today's stock interface, so an upstream bump that breaks one fails loudly);
"check:" rows are what the slice must add before it merges.

## Rules for every slice

1. **Stock ordinals are kept.** Every v1.0 ordinal keeps name and type (`schema/stock_v1_0.tsv`). Stock structs get
   no new fields. Our data goes in new structs in `custom.capnp` (rename a `CustomReservedN`, keep its id) and in the
   Event `customReserved0-19` / `customReservedRawData0-2` slots. Never at a fork ordinal. `guard.py ordinals`.
2. **No fork names in stock code.** A name only the fork schema had (`softHoldActive`, `liveTracks`, `carrotMan`, ...)
   may appear only in `openpilot/oniq/{schema,compat,guard}/`. `guard.py names` (`gaps` lists what it cannot search).
   Code brought over from the fork unchanged and pinned by hash (the bridge, slice 5) reads fork names by design: its
   path joins `NAME_EXEMPT` in `guard.py`, in the commit that brings it, and it reads stock logs only through
   `compat/view.py`. `git grep` does not enter submodules: a submodule pinned off its v1.0 commit (our fork, today
   opendbc) is scanned by `guard.py forks` against that v1.0 commit.
3. **Stock files are touched on purpose.** Any file that differs from v1.0 must be under a prefix in
   `guard/allowed_paths.txt`, added with its reason in the commit that first touches it. `guard.py paths`.
4. **Pins are decisions.** A submodule moving off `baseline/pins.tsv`, or a `.gitmodules` URL changing, is recorded
   there with the reason. `guard.py pins` (commit and URL). A forked submodule stays v1.0's commit plus ours: v1.0's
   commit is an ancestor of the pin (`guard.py forks`). Push the pinned commit to the fork before the gitlink moves.
5. **Old logs are read as old logs.** Fork logs decode only through `compat/` with the vendored fork schema; nothing
   reads fork bytes with the stock schema (slice 1).
6. **Absent is not zero.** A value stock does not produce is None / unavailable at our edge, never capnp's default.

## Ordinal collisions to avoid

`schema/clash_fork_vs_stock.tsv` (170 rows, generated, test-checked). Fork bytes read with the stock schema go wrong
silently in two ways (both shown in `compat/tests/test_compat.py`): where the type is the same (CarParams @22-24,
DriverMonitoringState @11/16, UIDebug, PandaState @33/40) stock reads the fork's value under its own name and unit;
where the type differs (CarState @58-61) the bits land elsewhere and the fork's values simply vanish. And an Event
member at a collided number is reported as the other service (@153 youtube index → chestnutGpuState). The rows that
matter, also the numbers never to reuse for a fork field:

| Where | @ | Fork (old logs) | Stock v1.0 |
|---|---|---|---|
| Event | 152, 153 | youtubeRoadEncodeData / Idx | chestnutState / chestnutGpuState (both ChestnutState) |
| Event | 107-109, 125, 126 | carrotMan, carrotNavi, carrotNaviMedia, navRouteNavd, navInstructionCarrot | customReserved0-2, customReservedRawData1-2 (free for us, but old logs carry carrot types there) |
| Event | 154 | customReservedRawData1 | (none: stock union ends at 153) |
| CarState | 58-61 | vCluRatio, logCarrot, softHoldActive, activateCruise | steeringDisengage, stockLkas, blockPcmEnable, carNotReady |
| CarState | 19 | brakeLights | deprecated.brakeLights (same bits; stock never sets it) |
| CarParams | 22-24 | rotationalInertia, tireStiffnessFront/Rear (absolute) | *PerMass (per kg): same Float32, different unit |
| CarControl | 18 | assistantLaneSignalId | driverMonitoringEscalation |
| DriverMonitoringState | 11, 15-17 | lockoutRecoveryPercent, cameraUnavailable, dm2Experimental, dm2StrictTimeRemaining | lockoutMinutesRemaining, lockoutCount, lockoutUntilRestart, sleepAlert1Count |
| OnroadEvent.EventName | 100-106 | trafficSign*, turning*, audio1-3 | bigModel*, carNotReady, userBookmarkNotPaired, startupCruiseCanceled, sleepWarning |
| RadarState.LeadData | 11 | status | present (same meaning, renamed) |
| SelfdriveState | 8, 13 | alertSound (HUD enum), distanceTraveled | deprecated.alertSound, alertSound (new enum) |
| PandaState / FaultType | 33, 40 / 9-17, 24 | fork firmware meanings | v1.0 firmware meanings |
| DeviceState.ThermalStatus | 0-3 | green, yellow, red, danger | ok, warmDEPRECATED, overheated, critical |

Renamed services (same ordinal, same meaning): liveTracks→radarTracks, liveCalibration→extrinsicsCalibration,
livePose→deviceMotion, liveParameters→vehicleParameters, liveTorqueParameters→lateralTorqueParameters,
liveDelay→lateralDelay, roadCameraState→narrowRoadCameraState, driverCameraState→cabinCameraState, and the encoder
streams. compat/ maps these by ordinal, not by name.

## Per slice

| Slice | Needs from the core | Stock v1.0 today | Acceptance |
|---|---|---|---|
| 1 Message boundary | Event custom slots; services.py entry per custom service; a way to tell fork logs from stock ones | 20 `customReserved` + 3 raw slots; services.py registers only `customReservedRawData0`; `initData.version` "1.0" vs fork "0.11.1" | test: `TestSlice1MessageBoundary`. check: compat/ tests (fork bytes never through stock names, dialect fails closed, golden frames incl. absent fields) |
| 2 Ioniq 9 receive | `CarInterfaceBase.get_params(candidate, fingerprint, car_fw, alpha_long, is_release, ...)`, `CarStateBase.update`, fingerprints / FW tables, HyundaiFlags | v1.0 has no Ioniq 9 platform: our opendbc fork adds `HYUNDAI_IONIQ_9` (`ANGLE_CONTROL = 1<<28`; slice 4: output only on the camera-SCC harness, receive-only via dashcamOnly elsewhere); `HyundaiFlags.CANFD == 1<<13`; no `extFlags` / RADAR_GROUP*; car structs from `opendbc.car.structs` (not `openpilot.cereal.car`) | test: `TestSlice2ReceivePath`, `ioniq9/tests/test_output_gate.py`. check: identity, units, validity and radar vs release-log CAN fixtures (`compat/ioniq9_replay.py`), output only with the panda angle mode |
| 3 Safety + controller | `opendbc/safety/modes/hyundai_canfd.h` + `hyundai_common.h`, panda board, pandad | safety lives in the opendbc submodule (our fork): CAN-FD angle mode under safety param 1024 (LFA_ALT 0xCB on the vehicle model); panda stays commaai. Controller (S4): opendbc `hyundai/carcontroller.py` angle path, closed-loop tests against libsafety in `hyundai/tests/test_hyundai_ioniq9_controller.py` | test: `TestSlice3Safety`, `ioniq9/tests/test_integration_contract.py` (param, vehicle model, angle limit and bit layout shared by host, controller and panda). check: opendbc safety tests incl. negative cases, repeated calls, disengage; review against stock double evaluation |
| 4 Long / SmoothStop | `LongitudinalPlanner`, `LongControl`, carcontroller stop path | no `xState` / `trafficState` / signal fields in LongitudinalPlan | test: `TestSlice4Longitudinal`. check: replay metrics with SmoothStop off == stock |
| 5 App messages | the services the bridge reads (field map in compat/) | `radarTracks`, `extrinsicsCalibration`; no `carrotNavi` / `carrotMan`; CarState lacks bodyState, tpms, lane-line codes, speedLimit, softHold | test: `TestSlice56Bridge.test_services_the_bridge_subscribes`. check: compat field map, absent fields hidden on the wire |
| 6 Bridge runtime | msgq subscription, manager process registration, Params | `sub_sock(endpoint, poller, conflate, timeout)`: no `addr`, loopback only; no `bridge` process; manager hooks `always_run` / `only_onroad` / `and_` / `or_`. Params is a fixed registry (`common/params_keys.h`): the fork's registry (`schema/fork/common/params_keys.h`) has 336 keys stock lacks, among them the 12 the hioniq code uses (`HioniqBridge*`, `HioniqFrameLog`, `Ionpilot*`) and `ExperimentalMode` | test: `TestSlice56Bridge`, `TestSlice69Params`. check: bridge runs on-device only via loopback; CPU guard; reconnect; each fork key kept is added to `params_keys.h` (an `allowed_paths.txt` line), the rest are dropped on purpose |
| 7 Guidance / ATC | a navigation source; desire input | stock `navd` / `mapsd` and `navInstruction` are back in v1.0 | test: `TestSlice7Guidance`. check: source priority and turn display only, before any speed cap |
| 8 Overtake | modelV2 meta, lane-change desire | `laneChangeState` yes, no overtake fields | test: `TestSlice8Overtake`. check: off-state equivalence with stock |
| 9 Release | updater, Params | stock `updated` (only_offroad); `UpdaterState` / `UpdaterTargetBranch` / `DoReboot` registered, our `Ionpilot*` update keys not | test: `TestSlice9Release`, `TestSlice69Params`. check: parked gating, manifest, rollback on a fixture |

## Where slices 2-3 cannot stay "stock untouched"

`car.capnp`, the Hyundai port and the safety code live in the **opendbc** and **panda** submodules. Decided
(2026-12-16): opendbc comes from our public fork `github.com/oniqpilot/opendbc` (absolute URL in `.gitmodules`), branch
`oniq/stock-v1.0` = v1.0's `66b40028` + slice 2 + slice 3; panda stays commaai until we change it. Our CarState extras
(bodyState, lane-line codes, side zones, softHold, tpms) still cannot go into stock CarState (rule 1): they need a new
message of ours (e.g. a renamed `CustomReserved` struct on a `customReserved` Event slot) published beside carState.

## What these checks cannot see

- **Process replay needs Linux.** `selfdrive/test/process_replay` dies on macOS (`getpgid` on a zombie raises ESRCH,
  see `baseline/known_fail_mac.tsv`). Every "replay metrics == stock" check above runs on a Linux box or in CI, not on
  the Mac this baseline was built on.
- **The fork schema is frozen at release b5f3039c.** `schema/fork/` is what old logs were written with. If another fork
  build ships before our stock-based one replaces it and its capnp differs, add a second snapshot directory next to
  this one (with its own SOURCE and table) and a version rule in `compat/logs.py`; never edit `schema/fork/`.
- **Enums map by type name.** `compat/view.py` maps an enum field when the type names match. The enumerant lists are
  checked separately (`fieldmap.enum_gaps`): of the enums the bridge and the lab read, only `OnroadEvent.EventName`
  differs (45 fork-only names such as `trafficSignGreen`, stock-only ones such as `bigModelLoading`).
