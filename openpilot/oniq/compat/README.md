# compat: the message boundary (slice 1)

Old logs and our app-side code (hioniq bridge, lab `tools/eval` and `tools/scarab_compare`) speak the fork's message
names and ordinals. The core now speaks stock v1.0. Stock cereal stays untouched; the translation happens here, at the
reader / app edge, and only here.

| Module | Use |
|---|---|
| `logs.read_log(path_or_bytes, dialect="auto")` | decode one rlog / qlog (raw, .bz2, .zst) with the schema that wrote it. Fork logs use the vendored fork schema (`schema/fork/`). Dialect from `initData.version` (0.x fork, 1.x+ stock); no initData → `UnknownDialect`, a contradiction → `DialectMismatch`. |
| `view.fork_view(stock_event)` | one stock event read by fork names: `which()` gives `liveTracks` for `radarTracks`, `lead.status` reads `present`. A field stock does not produce raises `AbsentField` (an `AttributeError`), never capnp's 0. |
| `view.fork_named(path)` | both in one: `(dialect, events)` readable by fork names, whatever wrote the file. |
| `fieldmap.BRIDGE` / `EVAL` | every field the bridge and tools/eval read, and what it is on stock (mapped / absent, and for absent bridge reads: hidden, crash or default). `fieldmap.to_fix()` is slice 5's list. |
| `fixtures.py` | the synthetic golden logs and snapshots in `tests/data/` (`.events`: concatenated capnp Events, an uncompressed rlog; `*.rlog` is gitignored) (made-up values only). `python -m openpilot.oniq.compat.fixtures` rewrites them. |

How a field is decided (`view.resolve`): same name (or a listed rename) **and** same type in the two frozen ordinal
tables → mapped; otherwise absent. Fields stock keeps only under `deprecated` are absent (stock never writes them,
e.g. `CarState.brakeLights`). What the tables cannot show is a field with the same name and type whose meaning changed;
the bridge's reads were reviewed by hand in `fieldmap.py`.

Plugging the bridge in (slice 5, without editing the hash-pinned bridge files): `sources.sample_frames(events)` takes
any events, so replay is `sample_frames(view.fork_named(route)[1])`; live is a `Bus` whose `receive()` returns
`[fork_view(e) for e in ...]` over stock service names (`radarTracks`, not `liveTracks`), on loopback msgq (stock
`sub_sock` has no `addr`). The rows in `fieldmap.to_fix()` must be dealt with first: on stock they raise
(`carState.speedLimit`, `radarSource`, ...) or lie (`carParams.extFlags` = 0 reads as radar group 2).
Also outside the field map: the bridge's `live._cereal()` imports `car` from `openpilot.cereal`, which stock no longer
exports (`opendbc.car.structs.car`), so `read_car_params` fails on stock as is.
