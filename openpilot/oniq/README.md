# oniq: our layer on stock openpilot v1.0 (option S)

Stock v1.0 (`8773a6b3`) is the core; everything we add lives here or in a stock file listed in
`guard/allowed_paths.txt`.

| Path | What |
|---|---|
| `BASELINE.md` | pinned baseline, build and test commands, Mac results (slice 0) |
| `CONTRACTS.md` | what each slice needs from the core, ordinal collisions, acceptance checks (slice 0) |
| `baseline/` | `pins.tsv`, `known_fail_mac.tsv`, `lfs_materialize.py` |
| `schema/` | frozen ordinal tables (stock v1.0, fork b5f3039c), the vendored fork schema, `clash_fork_vs_stock.tsv` |
| `guard/` | `python -m openpilot.oniq.guard.guard all`: stock ordinals kept, no fork names, stock files untouched, pins and URLs, forked submodules |
| `compat/` | slice 1: reading old fork logs and the stock-to-app message view for the hioniq bridge; slice 2's Ioniq 9 replay comparator |
| `ioniq9/` | slice 2-4 tests: output gate (camera-SCC harness only), host/panda integration contract (the port and its controller are in the opendbc fork) |
| `lanechange/` | lever-only lane change (12.16 `LaneChangeNeedTorque = 0`), only on the Ioniq 9 and only when switched on (`OniqLeverLaneChange`): `LeverDesireHelper` used by modeld, `replay.py` to list a route's lane-change starts |
| `lanecenter/` | lane-centre shadow estimator: `lanecenterd` (opt-in, Params `LaneCenterShadow`) learns the persistent lane offset from the model lines, checked against the front camera's CAN 0x1B5 lines, and logs `laneCenterShadow`; nothing steers from it. `replay.py` runs it over logged drives |
| `tests/` | contract tests: the stock interfaces each slice relies on |

Tests: `python tools/test_runner.py openpilot/oniq`.
