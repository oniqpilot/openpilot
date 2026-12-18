# navi: stock-navi receive (roadmap row 32, batch B-navi, risk L)

The Ioniq 9's own navigation puts ADASIS horizon data and limit frames on CAN. `navid` decodes them from raw `can`
and publishes `oniqNavi` (10 Hz, logged, qlog 1 Hz) for display. It is receive-only: it sends nothing on CAN and
nothing in control reads it. Off unless `Params OniqNavi` is set; then it starts at the next onroad transition as an
`OptionalProcess` (never required, restarted after a death).

| File | What |
|---|---|
| `navi_turn.py` | Carrot 34c677ef6 `NaviTurn`, byte-identical to the 12.16 release copy (blob `79a65d3b`). Name-guard exempt as hash-pinned fork code (CONTRACTS rule 2) |
| `oniq_navi.dbc` | the 12.16 `BO_` blocks for 0x1FA, 0x380, 0x4A3, 0x4B4, 0x4B9, 0x4BA, 0x4BE, 0x4BF, unchanged. Loaded by path into stock `CANParser`s (one per bus), so the car's own parsers and canValid are untouched |
| `decoders.py` | the 12.16 carstate decoders (segment, profile, camera/bump/school classification, curve, curvature), cited per function |
| `receiver.py` | the 12.16 navi update cut to the Ioniq 9's legacy-id frames, without the control policy |
| `messages.py`, `navid.py` | the message and the daemon |
| `replay.py` | `python -m openpilot.oniq.navi.replay ROUTE_PREFIX...`: the receiver over recorded drives, as navid runs it |

`oniqNavi` parts (each with its own `valid`): `hda` (0x4A3 limit, MapSource, link class), `guidance` (0x4B9 state),
`nextTurn` (left/right + m), `clusterSign` (0x1FA), `statusSign` (0x380 bus 1), `camera`, `bump`, `schoolZone`
(0x4BE), `curve` (0x4BA).

## Checked on recorded drives (2026-12-18)

- **Turn = the 12.16 car's own output.** Fork drives 12/13 route 13 and 12/12 route 0f were replayed from segment 0
  and compared per carState frame with what that build logged (`carState.vehicleNaviTurnInfo/Distance`):
  194,803 frames with a turn on both sides, same side every time, distance error max 0.02 m; 1 frame where only the
  car had one; 0 side mismatches. The episodes match the factory-navi report's table (route 13: L 22 m, phantom L
  137 m → −7 m, R 19 m, L from 526 m, L from 1,979 m, L 123 m). The oracle reads fork field names, so it lives outside
  this repo: `openpilot-lab/.work/artifacts/oniq-navi/oracle.py`.
- **Stock v1.0 drive 12/17 `00000003`** (no destination set): 0 turns; 0x1FA and 0x380 limits equal in 379/379 s;
  0x4A3 limit 250 s, always MapSource 2.
- **Live msgq**: navid as a subprocess fed 12/13 route 13 segment 42 in real time published the same turn cues.
- **Not verified against ground truth**: camera, bump, school zone and curve. They decode on the guided drives (e.g.
  50 km/h cameras with onPath, bumps, one school zone), but the 12.16 log gives no clean reference (its
  `speedBumpDistance` and `speedLimit` went through speed-camera policy) and nobody has compared them with the
  cluster. 0x4A3's MapSource 2 meaning and why limits are absent 60-70 % of the time are still open.

## What 12.16 did that this does not

Speed-camera policy, `VehicleNaviCanControl` route gating, section and school-zone latches, curve target speeds,
the 0x2A3 TBT decoder (never on this car's buses), and other cars' frame families (wrapped 0x09x, 0x4B5/0x4B8/0x4DE).
Differences on purpose: 0x4B9 all-FF padding is skipped and the route state lives 600 s (both from current Carrot);
every 0x4B9/0x4BA/0x4BE sample in a frame is used, not only the newest; school zones are kept as events.
