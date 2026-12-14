# Changelog

## 0.7.2-beta.3 — protected installation folders

- Fixed startup Access Denied errors when extracted under Program Files or another protected directory.
- Store default application data per user and use the user's Downloads location for the default PC pane.
- Preserve the explicit `--data-dir` option and display a readable startup error if the chosen data folder cannot be written.
- Validation: 72 offline tests, including simulated protected-install startup and explicit data-folder coverage.

## 0.7.2-beta.2 — printer pause alerts

- Added a persistent warning for paused jobs on any monitored printer.
- Added Windows desktop notifications and taskbar attention, without repeating alerts on every status refresh.
- Retained warnings during connection loss and cleared them when a reported state resumes or ends the pause.
- Direct users to the touchscreen for the exact cause; resin/film prompts are not inferred from the pause state.
- Validation: 69 offline tests, compiled Windows startup check, and user-confirmed printer test.

## 0.7.2-beta.1 — prepared community source

- Added a clean source layout, documentation, licensing, contribution guidance and CI configuration.
- Replaced workspace-specific build paths with repository-local tools and clean application-data defaults.
- Added pinned/checksummed setup for the optional UVtools engine and source archive.
- Hid unsupported live-parameter research controls by default; retained an explicit research flag.
- Retained print history, recorded-thumbnail previews, CTB v5 file settings edits and single-line folder paths from 0.7.1.

Earlier development was tested against a limited set of Saturn 4 Ultra 16K firmware versions. See `docs/testing.md` for the scope of those checks.
