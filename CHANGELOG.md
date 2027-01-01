# Changelog

## 0.7.2-beta.7

- Refresh the beta.7 packages to check for updates at startup and every six hours. Choosing Later silences that release for the session. Manual checks remain available.

- Show printer and job status, progress, layers, timing and available temperatures over the enlarged camera feed in Local and Cloud modes. Toggle the overlay in windowed or full-screen view.

## 0.7.2-beta.6

- Show elapsed and estimated remaining print time in Cloud mode. Keep Z position and light state in the cloud controls.
- Show tank and UV LED temperatures when available. Missing cloud readings can come from the same printer's LAN monitor. Each local reading is labeled LAN and expires after 15 seconds.
- Show partial readings independently and leave unknown time estimates blank.

## 0.7.2-beta.5

- Check GitHub releases at startup and show release notes before offering an update.
- Download and verify portable packages with SHA-256, then restart with confirmation. Keep the newest updater-created backup after successful startup.
- Add manual update checks and preferences for automatic checks and prereleases.
- Use the account client ID for ELEGOO cloud login and refresh to allow Matrix and ResinLink sessions to coexist.

## 0.7.2-beta.4

- Add Linux portable builds with bundled headless Chromium, FFmpeg and UVtools.
- Add bounded UDP-to-TCP fallback for local camera streams.
- Refresh the README and dashboard preview for the cloud controls and both platforms.
- Include ELEGOO cloud control, camera and pairing from the cloud-control work.

## Unreleased — ELEGOO cloud control (local test build)

- The CLOUD controls moved from the rows under Pause / Resume / Stop / Timelapse into the empty right-hand side of CURRENT PRINT, as a compact vertical block aligned to the top right: CLOUD ● status with Reconnect (or the sign-in link when signed out), Z readout, then distance / ▲ Up, ▼ Down / Home Z…, ■ STOP / Light on, Light off / Exposure… / Rename…. The rows under the print buttons are gone, so the file panes get that height. Behaviour and confirmations are unchanged.

- The separate ELEGOO CLOUD strip between the camera row and the file panes is gone, so the file panes get that height back. Its controls moved into the CURRENT PRINT section as a compact CLOUD group: status dot, Z readout, sign-in link or Reconnect; distance, ▲ Up, ▼ Down, Home Z…, ■ STOP; Light on/off, Exposure…, Rename…. Small buttons like the Pause / Resume / Stop row.
- Camera panel sized to the video's aspect ratio (16:9 by default for the 1280×720 Saturn 4 Ultra 16K stream, updated from each frame), removing the black bars; the freed width goes to CURRENT PRINT.
- New pop-out camera viewer: **⤢ Enlarge** or double-click the video opens a resizable window with the same frames (no second camera connection). F11 or **Full screen** toggles full screen; Esc leaves full screen or closes the window.
- Validation (layout): 144 offline tests on Linux.
- Cloud camera: **Start camera** works for printers selected in the Cloud list. New `resinlink_rtc.py` joins the printer's Agora RTC channel (serial) as audience with the slicer RTC identity (uid 2258), direct first and Agora cloud proxy (5) as fallback, in a hidden browser page like RTM. Frames are pulled as JPEG about 12 fps into the existing camera view and pop-out. No RTM command and no Cmd 162 are sent; uid 2257 is refused. Tokens are renewed when Agora warns they expire. New `tools/setup_agora_rtc.py` (pinned agora-rtc-sdk-ng 4.23.0, SHA-256 checked); the build bundles `engines/agora-rtc/` and `--cloud-selftest` also loads the RTC SDK. Added to THIRD-PARTY-NOTICES.
- Fixed a crash-to-dialog case where a late discovery result saved settings after the data folder was removed.

- Cloud control now lives on the original dashboard; the separate cloud page is gone. A **Local | Cloud** switch above the printer list picks LAN printers or the account's printers (remembered; `--cloud` starts in Cloud). A cloud printer drives the same status cards, file list (Cmd 144), Print, Delete, History and Pause/Resume/Stop; a LAN printer that matches an account printer by mainboard ID gets the **ELEGOO CLOUD** strip (indicator, Z up/down, Home, STOP, light, live exposure, rename). Signed out, the strip is disabled with **Sign in to ELEGOO cloud to enable**.
- Sign-in is a popup (Password / Email code) that closes on success; when signed in, the sidebar button opens an account popup with Sign out.
- Added **Email code** sign-in next to Password: `POST /api/v1/account-center-server/verify-code/email` `{"email", "useType": 2}`, then `POST .../account-auth/login_with_check/email/code` `{"clientId": "Graft", "email", "code"}` (from the ELEGOO Matrix app). Server messages are shown inline; Send code has a 60 s cooldown.
- Stay signed in: the cached session is restored silently at start (no password), validated, refreshed with the refresh token when needed and proactively a day before expiry. Network errors never sign you out; only a rejected session or **Sign out** shows the form again.
- No Connect button: after sign-in the printer connection opens in the background (only printer or last used, remembered in settings), the RTM token is renewed before expiry, and dropped connections reconnect with backoff. The state is a coloured indicator; **Reconnect** is a small fallback. If ElegooSlicer or another ResinLink takes over the same messaging identity, ResinLink pauses instead of reconnecting back and forth.
- Validation (dashboard integration): 140 offline tests on Linux, including the Local/Cloud switch, cloud-only selection, sign-in/account popups and the strip's safety rules.
- Validation (previous build): 133 offline tests on Linux and on the Windows build PC; Windows exe --smoke and --cloud-selftest pass (Edge 159); read-only cloud check on the PC restored the saved session without a password (Cmd 0/1/2/136/144). E-mail code sign-in has not yet been tried against the live service.
- Added **Cloud control (ELEGOO)…** (sidebar, or `--cloud`) for stock-firmware printers that only accept commands through ELEGOO's cloud: ELEGOO account sign-in, printer discovery from the account, live Z/light/print/exposure status, Z move up/down (≤200 mm, confirmation over 10 mm), home, emergency motor stop, light on/off, file list and info for Internal/USB, start/pause/resume/stop print, print history, printer rename, delete files with confirmation, and live exposure/bottom-layer changes (Cmd 135, seconds in the UI, milliseconds on the wire) with warnings.
- New modules: `resinlink_cloud.py` (Matrix login encryption, token cache, message builders, request/reply link), `resinlink_rtm.py` (Agora RTM web SDK in headless Edge/Chromium through Playwright for Python; no Node.js), `resinlink_cloud_ui.py` (controller, sign-in/account popups, dashboard cloud strip).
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
