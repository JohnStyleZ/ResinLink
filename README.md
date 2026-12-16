# ResinLink

A Windows desktop app for managing SDCP resin printers on your local network, with optional ELEGOO cloud control for stock-firmware printers.

<p>
  <a href="https://buymeacoffee.com/resinlink">
    <img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy Me a Coffee — support ResinLink" height="50">
  </a>
</p>

**Support ResinLink ☕**  
Help fund development, testing, and maintenance. **Donations are optional—ResinLink remains free and open source.** Contributions do not guarantee features or priority support.

---

**Community beta · unofficial project · tested primarily with the ELEGOO Saturn 4 Ultra 16K.** Model and firmware support varies. See [tested behavior](docs/testing.md) before using a feature on another printer.

![ResinLink desktop preview with demonstration data](docs/images/resinlink.png)

## Features

- Discover printers on the LAN or add an IP address.
- View printer status, progress, temperatures and an optional live camera feed. The camera panel is sized to the stream's aspect ratio (Saturn 4 Ultra 16K: 1280×720, 16:9; adapted to each frame), so there are no black bars. **⤢ Enlarge** or a double-click on the video opens a resizable camera window that shows the same frames (no second camera connection); F11 or its button toggles full screen, Esc leaves full screen or closes it.
- Browse Internal and USB storage; download files and upload slices to Internal storage.
- Transfer between compatible printers through the PC, with progress and cancellation.
- Search print history, preview recorded thumbnails, find stored files and review a reprint.
- Hover over PC and printer files to preview their thumbnails.
- Edit CTB v5 exposure, bottom/transition layer counts and rest times in a **new file copy**.
- Queue reviewed print jobs and use pause, resume, stop and timelapse controls.
- **ELEGOO cloud control (new, local beta):** sign in with your ELEGOO account to see live Z position, light and print status, move/home/stop the Z axis, switch the light, browse and delete printer files, start/pause/resume/stop prints, read history, rename the printer and adjust the running print's exposure.

Some storage operations require an authenticated printer console. USB writes and nested-folder renames are not claimed as hardware-verified. History reprints use the current stored file, which can differ from the historical job.

Live exposure adjustment over the LAN is **not working on tested firmware**. Its research controls are hidden by default. The supported alternative is editing a slice copy before starting a new job. Cloud control offers the firmware's own live-parameter command (Cmd 135); its effect is not yet hardware-verified.

**Cloud camera:** for a printer selected in the Cloud list, **Start camera** shows the printer camera over the ELEGOO cloud (Agora RTC, viewer only, slicer identity 2258; no printer command is sent). The stream is 1280×720 (16:9). The pop-out viewer works for LAN and cloud cameras. The RTC web SDK is installed with `python tools/setup_agora_rtc.py` (checksum-verified, into the ignored `engines/agora-rtc/`).

## Cloud control (stock firmware)

Stock ELEGOO firmware (tested: Saturn 4 Ultra 16K, V1.5.9) accepts Z motion, light, print and file commands **only through ELEGOO's cloud**, the route the ELEGOO app uses. There is no LAN path for them, so:

- both the printer and this PC need internet access;
- the printer must be bound to the ELEGOO account you sign in with (set up once in the ELEGOO app);
- commands travel ELEGOO's Matrix API and Agora real-time messaging, so they take about a second and depend on those services.

Everything stays on the one dashboard. Above the printer list, switch **Local | Cloud**: **Local** lists LAN printers as before; **Cloud** lists the printers bound to your ELEGOO account (start in Cloud with `resinlink.py --cloud`; the choice is remembered). Selecting a printer in either list drives the same dashboard: in Cloud the status, files, history and print buttons go through the cloud; in Local you keep the LAN features and, when the same printer (matched by mainboard ID / serial) is on your signed-in account, the compact **CLOUD** block at the top right of the CURRENT PRINT section, beside the status lines, adds Z up/down, Home, ■ STOP, light on/off, live exposure and rename, with a connection indicator. When you are signed out the CLOUD group is disabled and shows **Sign in to ELEGOO cloud to enable**. Clicking that, choosing Cloud, or the sidebar **Cloud control (ELEGOO)** button opens a sign-in popup with two methods: **Password**, or **Email code** (enter your e-mail, click **Send code**, type the code from ELEGOO's e-mail, click **Sign in**). After that you **stay signed in**: the session is restored silently at every start, the access token (about 7 days) is renewed in the background with the refresh token (about 30 days), and the printer's messaging token (about 24 h) is renewed automatically. The popup closes after sign-in; when signed in, the same button opens a small account popup (who is signed in, connection, Reconnect, Sign out). There is no Connect button: once signed in, ResinLink connects to the printer in the background (the only bound printer, or the last one you used), shows the state as a coloured indicator and reconnects by itself if the connection drops; **Reconnect** is only a manual fallback. The password is never saved; tokens go to `cloud-session.json` in your app-data folder (`%LOCALAPPDATA%\ResinLink\data`), never into the repository, and **Sign out** deletes them. `ELEGOO_EMAIL` and `ELEGOO_PASSWORD` environment variables prefill the popup.

ELEGOO keeps one active session per sign-in: signing in on another computer with ResinLink can end the session here (the CLOUD group asks you to sign in again). The printer connection uses the same messaging identity as ElegooSlicer, so running both at once makes them take the connection from each other; ResinLink then pauses (amber indicator) instead of fighting and continues when you click **Reconnect**.

Safety rules built in: Z moves are limited to 200 mm, moves over 10 mm and homing ask for confirmation, motion is blocked while a print is active, **STOP MOTION** is always available, deleting files and stopping or starting a print ask first, and exposure changes (0.001-99.999 s, sent as milliseconds) show warnings before sending. A state-changing command is sent at most once and never retried automatically. Commands the ELEGOO app has but this firmware lacks (fans, camera, timelapse toggle, heater, auto-feed) are not offered. See the [user guide](docs/user-guide.md#elegoo-cloud-control-stock-firmware).

Agora ships no Windows RTM SDK for Python, so ResinLink runs Agora's official RTM **web** SDK in a hidden Microsoft Edge page through Playwright for Python. **Node.js is not needed**, and Edge is already part of Windows. The SDK is downloaded once, checksum-verified, into the ignored `engines/agora-rtm/` folder.

## WINDOWS_SETUP

Exact steps on Windows 10/11 x64 in PowerShell (cloud control included):

```powershell
# 1. Python 3.12 x64 (skip if "py -3.12 --version" already works)
winget install -e --id Python.Python.3.12

# 2. In the extracted ResinLink folder
cd "$env:USERPROFILE\Downloads\ResinLink-cloud"
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 3. Agora RTM web SDK (pinned + SHA-256 checked; prints "already installed" if the zip included it)
.\.venv\Scripts\python.exe tools/setup_agora_rtm.py
.\.venv\Scripts\python.exe tools/setup_agora_rtc.py

# 4. Only if Microsoft Edge is missing or blocked by policy:
#    .\.venv\Scripts\python.exe -m playwright install chromium
#    $env:RESINLINK_BROWSER = "chromium"

# 5. Offline tests, then start the app with the Cloud printer list selected
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe resinlink.py --cloud
```

Optional read-only check from the command line (sends only status/file/history queries, never motion):

```powershell
$env:ELEGOO_EMAIL = "you@example.com"
$env:ELEGOO_PASSWORD = Read-Host "ELEGOO password"
.\.venv\Scripts\python.exe tools/cloud_smoke.py --files
Remove-Item Env:ELEGOO_PASSWORD
```

If Windows Firewall or a proxy blocks the hidden browser, allow outbound HTTPS (TCP 443) to `matrix.elegoo.com` and Agora (for example `*.agora.io`, `*.edge.agora.io`, `*.sd-rtn.com`); ResinLink uses Agora's cloud proxy over port 443.

## Run from source

Use **Python 3.12 on Windows x64**. Python 3.13 and later are not currently supported because the optional console adapter uses `telnetlib`.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe resinlink.py
```

Both the PC and printer must permit direct LAN communication. Discovery uses UDP port 3000; status and control use WebSocket port 3030. For a camera, the known model uses RTSP port 554. Keep the camera optional; some firmware leaks stream sessions when clients disconnect unexpectedly.

To use the file settings editor, install the pinned, separately licensed UVtools engine:

```powershell
.\.venv\Scripts\python.exe tools/setup_uvtools.py
```

This explicit setup command downloads the official UVtools v7.2.1 Windows archive and matching source, verifies their pinned SHA-256 hashes, and installs them into ignored folders. The app itself does not download dependencies. LAN features never contact a cloud service; only the optional cloud control talks to ELEGOO and Agora, and only after you sign in.

Application data is stored in the current user's application-data folder (`%LOCALAPPDATA%\ResinLink\data` on Windows). The default PC folder is `ResinLink Downloads` inside your user Downloads folder. Installation under Program Files does not require administrator access. Use `--data-dir PATH` for another writable data location, or `--offline` to inspect the interface without starting discovery. Existing portable `data` folders are retained; to reuse one, launch with `--data-dir` pointing to that folder. Settings, logs, job history and downloaded slices belong outside Git.

## Typical workflow

1. Select a printer and choose a PC slice folder.
2. Browse files or open **History…** to find a previous job. Hover to preview.
3. To change a file, select a local CTB and choose **Edit file settings…**. Change values and save under a new name.
4. Choose **Upload** or review **Upload & print…**. A modified file does not change a job already loaded on the printer.

See the [user guide](docs/user-guide.md) for storage, history and editing behavior.

## Test and build

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe resinlink.py --smoke --data-dir work/smoke-data
```

The unit suite uses mocks and temporary files; it does not contact printers. Hardware testing is a separate, manual process.

For a Windows build, install `requirements-build.txt` and follow [the build guide](docs/building.md). Builds start with empty application data and never copy developer settings. Generated binaries and third-party engines are excluded from this repository.

## Contribute

Bug reports with printer model, firmware, app version and reproducible steps are welcome. Please redact addresses and personal paths, and share only files you have permission to redistribute. See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

## License and acknowledgements

ResinLink source is licensed under **AGPL-3.0-only**. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Third-party components retain their own licenses; see [THIRD-PARTY-NOTICES.txt](THIRD-PARTY-NOTICES.txt).

The file settings editor calls the unmodified [UVtools](https://github.com/sn4k3/UVtools) command-line engine as a separate process. UVtools is AGPL-3.0 licensed. Full-engine builds include its notices and matching source archive. They also include ResinLink's source archive.

Protocol reference: [CBD-Tech SDCP V3](https://github.com/cbd-tech/SDCP-Smart-Device-Control-Protocol-V3.0.0). ELEGOO and other product names belong to their respective owners. This project is not affiliated with or endorsed by those vendors.
