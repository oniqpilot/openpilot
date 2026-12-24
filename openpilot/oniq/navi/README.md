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
| `turn_preview.py` | the next turn for the driving screen and the Hioniq app (`turnPreview`, shown by `turn_display.py`), from 30 degrees up and with a corrected distance. Display and log only; `nextTurn` keeps Carrot's rules because the lever, the lamp and the blinker yield act on it |
| `messages.py`, `navid.py` | the message and the daemon |
| `replay.py` | `python -m openpilot.oniq.navi.replay ROUTE_PREFIX...`: the receiver over recorded drives, as navid runs it |

`oniqNavi` parts (each with its own `valid`): `hda` (0x4A3 limit, MapSource, link class), `guidance` (0x4B9 state),
`nextTurn` (left/right + m), `turnPreview` (the same for the screen), `clusterSign` (0x1FA), `statusSign` (0x380 bus 1), `camera`, `bump`, `schoolZone`
(0x4BE), `curve` (0x4BA).

## Checked on recorded drives (2026-12-18)

Scripts outside this repo (they read fork field names, which the name guard forbids here):
`openpilot-lab/.work/artifacts/oniq-navi/oracle.py` (per-frame comparison with what the fork build logged) and
`live_msgq.py` (navid on real msgq). Results in the same folder (`oracle-r3-*.json`).

- **Turn = the fork car's own output.** Fork drives 12/13 route 13 and 12/12 route 0f (builds with the 12-12 port
  `e98216c3f`, the same navi_turn.py as 12.16), replayed from segment 0:
  - odometer stepped 10 ms per carState frame, as card did: 194,803 frames with a turn on both sides, same side every
    time, distance error max 0.02 m, 1 frame where only the car had one;
  - odometer on carState time, as navid runs live: p50 0.39 / 0.20 m, p99.9 1.2 / 0.6 m; 28 frames over 5 m, 14
    frames with the other side and 18 with only one side having a turn, all at episode edges (about 0.3 s in total).
  The episodes match the factory-navi report's table (route 13: L 22 m, phantom L 137 m -> -7 m, R 19 m, L from 526 m,
  L from 1,979 m, L 123 m).
- **Stock v1.0 drive 12/17 `00000003`** (no destination set): 0 turns; 0x1FA and 0x380 limits equal in 379/379 s;
  0x4A3 limit 250 s, always MapSource 2.
- **Live msgq**: navid fed 50 s of route 13 segment 42 in real time published at 9.9 Hz; its odometer was within 0.15 %
  of the offline replay and all 343 turn messages within 2 m of it (median 0.04 m).
- **Camera** against the fork's `speedLimitDistance` (when > 1 m): within 2 m in 52,485 / 77,927 frames (route 13) and
  184,123 / 213,820 (0f), median 0.6 / 0.3 m. The rest is 12.16's camera choice (the camera matching the 0x4A3 warning
  speed, or a virtual distance, `carstate.py:2420-2464`); this publishes the nearest camera ahead of any speed.
- **Bump** against `speedBumpDistance`: 38 / 38 frames within 2 m on route 13, 68 / 187 on 0f. The 0f misses are two
  episodes where this shows a nearer bump (17 m, 982 m) that the fork log did not; not caused by reading every sample
  (newest-only gives the same 68). Cause unconfirmed.
- **Not checked at all**: school zone and curve (no fork reference; 12.16's curve state expired 2 s after each 0x4B9),
  and any of it against what the cluster showed. 0x4A3's MapSource 2 meaning and why limits are absent 60-70 % of the
  time are still open (factory-navi report section 4 has the guided-drive plan).
- The fork's `carState.speedLimit` is not comparable: 12.16 overwrote it with the camera speed ahead.

## Turn preview (2026-12-25)

`turnPreview` differs from `nextTurn` in its limit (30 degrees, not 45) and in its corrected distance. Rules were fixed
before scoring; the limit and the merging of points come from one drive with two videos of the car's screen, which is
left out of the first table. The 16 other guided drives since 12-06, 104 km guided (every third minute of all drives was
searched for guidance, so a very short one may be missing):

| Limit | Points reached | Car turned that way | Driver left the route | Drove straight on, still guided | Missed, of 45 real turns |
|---|---|---|---|---|---|
| 45 | 63 | 53 | 9 | 1 | 12 |
| 30 | 73 | 59 | 12 | 2 | 11 |
| 20 | 89 | 72 | 13 | 4 | 7 |

- **The 30 degree limit is not proven.** Between 30 and 45 degrees only 7 points count (6 followed, 1 not); the rule
  asked for 10. The one that was not is 26 m from a 53 degree point that was not followed either.
- **Missed turns**: 7 of the 11 were followed by a route reset within 9 s. The other 4 are 73 to 85 degree turns, sent as points of
  22 to 32 degrees.
- **Hidden on purpose**: points to both sides at one place, and two sharp points to one side within 60 m (a U-turn).
- **Distance**: a point's place is fixed when it is announced. Against the middle of the real turn it lies 8 m + 4 m per
  km of announcement too far (43 turns; 90 % of resamples: 6 to 10 m and 2 to 7 m per km). The middle of the turn is
  about 12 m past the screen's zero (videos). Together 20 m + 4 per km; `ZERO_M` 20 and `PER_M` 0.005 were set from
  the videos before that and stay.
- **What is left**: printed against the car's screen in the videos, below 300 m, 72 % within 10 m (22 % without the
  correction), 90 % between -20 and +30 m; from 300 m up, 89 % the same number. A few points lie 50 to 65 m too far and nothing in
  the frames tells them apart.
- The screen itself was seen only in the two videos. In the other drives only the car's own path is the witness.

## What 12.16 did that this does not

Speed-camera policy, `VehicleNaviCanControl` route gating, section and school-zone latches, curve target speeds,
the 0x2A3 TBT decoder (never on this car's buses), and other cars' frame families (wrapped 0x09x, 0x4B5/0x4B8/0x4DE).
Differences on purpose: 0x4B9 all-FF padding is skipped and the route state lives 600 s (both from current Carrot);
every 0x4B9/0x4BA/0x4BE sample in a frame is used, not only the newest (several in one CAN event included);
the event list is re-sorted when an announcement moves an event, not only on insert; school zones are kept as events;
the odometer integrates vEgo over carState time (SubMaster conflates, so navid can skip frames), not 10 ms per frame;
spots are the nearest still ahead (12.16 `upcoming`).
