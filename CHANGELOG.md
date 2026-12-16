# Changelog

## Unreleased — ELEGOO cloud control (local test build)

- Added **Cloud control (ELEGOO)…** (sidebar, or `--cloud`) for stock-firmware printers that only accept commands through ELEGOO's cloud: ELEGOO account sign-in, printer discovery from the account, live Z/light/print/exposure status, Z move up/down (≤200 mm, confirmation over 10 mm), home, emergency motor stop, light on/off, file list and info for Internal/USB, start/pause/resume/stop print, print history, printer rename, delete files with confirmation, and live exposure/bottom-layer changes (Cmd 135, seconds in the UI, milliseconds on the wire) with warnings.
- New modules: `resinlink_cloud.py` (Matrix login encryption, token cache, message builders, request/reply link), `resinlink_rtm.py` (Agora RTM web SDK in headless Edge/Chromium through Playwright for Python; no Node.js), `resinlink_cloud_ui.py` (window).
- Tokens are cached per user in app-data (`cloud-session.json`); passwords are never stored. State-changing commands are sent at most once.
- Commands the ELEGOO app sends but this firmware lacks (153-156, 162, 403) are rejected.
- Added `tools/setup_agora_rtm.py` (pinned, SHA-256-checked SDK download) and `tools/cloud_smoke.py` (read-only command-line check).
- Validation: 108 offline tests (36 new: crypto known-answer, RSA key wrapping, envelopes, limits, Matrix client and RTM link with fakes, window confirmations). Live read-only check on a Saturn 4 Ultra 16K (V1.5.9): sign-in, status (Z 178.85 mm), attributes, 101 Internal files, file info, 50 history records. Motion, light, print, delete, rename and exposure were not sent by automated tests.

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
