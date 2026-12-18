# RELEASE.json

Every commit pushed to the channel branch (`oniq-s-release`, `policy.ONIQ_CHANNEL`) carries `RELEASE.json`:

- `version`: `YEAR.MONTH.SEQ` (`2026.12.17`). The home screen shows it as `Release 2026.12.17`, the version details as is.
- `channel`: the branch name.
- `base` (optional): what the build sits on, e.g. `openpilot v1.0`.
- `notes_ko` (required) and `notes_en` (optional): at most 10 notes of at most 200 characters; the whole file at most 8 KB.

Bump `version` and rewrite the notes in the same commit you push to the channel. The device reads the remote commit's file
(from Git objects, or raw.githubusercontent.com before the download) to show what 받기 would bring, and the staged tree's
file for what 재부팅해서 적용 installs.

The line started at `2026.12.17`, after the 12.16 release line's last `2026.12.16`, so the number keeps going up across the
switch to the stock v1.0 lineage.

The device draws only the characters its font atlas carries, and stock builds that atlas from the installed
`app_ko.po`. Write `notes_ko` with characters already in that catalog (`oniq/update/tests/test_ui_translations.py` checks
this file); a note with a syllable the catalog lacks draws a `?` on a device still running the older catalog.
