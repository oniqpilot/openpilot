# RELEASE.json

Every commit pushed to the channel branch (`release-1.0` on origin, oniqpilot/openpilot; `policy.ONIQ_CHANNEL`) carries
`RELEASE.json`:

- `version`: `MAJOR.MINOR.PATCH` (`1.0.1`), see below. The home screen shows it as `Release 1.0.1`, the version details
  as is.
- `channel`: always `release`, the channel's name. Not the branch: the device does not use it, our release tool checks it.
- `base` (optional): what the build sits on, e.g. `openpilot v1.0`.
- `notes_ko` (required) and `notes_en` (optional): at most 10 notes of at most 200 characters; the whole file at most 8 KB.

Bump `version` and rewrite the notes in the same commit you push to the channel. The device reads the remote commit's file
(from Git objects, or raw.githubusercontent.com before the download) to show what 받기 would bring, and the staged tree's
file for what 재부팅해서 적용 installs.

A commit without this file, or whose `version` is not `MAJOR.MINOR.PATCH` (a calendar version of the 12.16 line), is
not an ONIQPILOT release: the device never offers, downloads, stages or installs it and shows 받을 업데이트 없음. The
same holds while the device cannot read the file (no network to raw.githubusercontent.com): it tries again on the next
check.

## The version number (user decision 2026-12-18)

`version` is `<stock MAJOR>.<stock MINOR>.<our PATCH>`:

- `MAJOR.MINOR` is the stock openpilot core this build is actually based on: `1.0` now (stock v1.0, `8773a6b3`).
- `PATCH` counts our releases on that core: the first is `1.0.1`, then `1.0.2`, `1.0.3`, ...
- Bump `MAJOR.MINOR` only in the release that rebases onto a newer stock core, and restart `PATCH` at 1 there
  (rebased onto stock 1.1: `1.1.1`). A stock release we have not rebased onto changes nothing: we stay on `1.0.x`.

The device compares versions as numbers (`versions.py`): `1.0.10` is newer than `1.0.9`. The 12.16 line's calendar
versions (`YEAR.MONTH.SEQ`, first field 2026 or more, e.g. `2026.12.4`) are still recognised and are older than every
`MAJOR.MINOR.PATCH` version, so a device on one of them sees `1.0.1` as newer. Any other text has no order.
What 받기 offers stays commit-based: any commit on the channel other than the running and the staged one.

The device draws only the characters its font atlas carries, and stock builds that atlas from the installed
`app_ko.po`. Write `notes_ko` with characters already in that catalog (`oniq/update/tests/test_ui_translations.py` checks
this file); a note with a syllable the catalog lacks draws a `?` on a device still running the older catalog.
