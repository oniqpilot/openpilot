# opendbc patches (slice 2: Ioniq 9 receive path)

`opendbc_repo` stays pinned to the v1.0 commit `66b40028` (`baseline/pins.tsv`). Until the PM decides how we carry
opendbc changes (our remote fork, patches, or vendoring: CONTRACTS.md "Where slices 2-3 cannot stay stock untouched"),
the port lives here as `git format-patch` output against that pin.

Apply in a checkout of this branch (the Ioniq 9 tests and `compat/ioniq9_replay.py` need it; check the submodule out
at `66b40028` again afterwards, so the outer worktree stays clean):

    git -C opendbc_repo am "$PWD"/openpilot/oniq/patches/opendbc/*.patch

The patches applied in order to `66b40028` give tree `36a14ecf743cd8cf4727c5e8a7d105ae82df8206`:

- `0001-hyundai-ioniq9-receive-only.patch`: the port.
- `0002-hyundai-ioniq9-raw-layout-tests.patch`: review r1, raw-frame tests that pin the bit layout of what 0001 added.
- `0003-hyundai-ioniq9-radar-raw-layout-test.patch`: review r2, the same for the front-radar tracks.

If the decision is a fork, push these commits there and move the pin in `pins.tsv` with the reason; then delete this
directory.

What it adds (receive only, no output; `openpilot/oniq/ioniq9/tests` checks card stays passive):

- `HYUNDAI_IONIQ_9`: CAN-FD EV, angle steering (`HyundaiFlags.ANGLE_CONTROL = 1 << 28`; the fork's `1 << 24` is
  `HAS_LDA_BUTTON` in stock, so never compare raw `CarParams.flags` across fork and stock logs). `dashcamOnly`, so
  card runs the noOutput safety mode and never sends.
- CarState from stock fields only: angle from `MDPS_EstStrAnglVal`, blinkers from the ALT lamps, BSM read on the
  camera bus, `parkingBrake` from `TCS.ESC_PrkBrkActvSta` (one signal added to the shared CAN-FD DBC; stock leaves
  `parkingBrake` unset on CAN-FD).
- Front radar tracks on A-CAN `0x3A5`-`0x3C4` (new DBC generator `hyundai_canfd_front_radar`).
- `ioniq9_body.Ioniq9BodyDecoder`: tires, doors, lock, tailgate, lamps, brake light as a dataclass
  outside CarState. Publishing it is slice 2b (a new struct in `custom.capnp`).

The guard does not look inside submodules; the fork-name check was run on the opendbc tree by hand (no hits).
