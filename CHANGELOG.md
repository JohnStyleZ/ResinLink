# Changelog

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
