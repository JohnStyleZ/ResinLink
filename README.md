# ResinLink

A desktop manager for SDCP resin printers, with local LAN tools and optional ELEGOO cloud control. Built for Windows and Linux.

<p>
  <a href="https://buymeacoffee.com/resinlink">
    <img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy Me a Coffee" height="50">
  </a>
</p>

ResinLink is free and open source. Optional donations support development and testing.

**Community beta · Unofficial project.** Testing has focused on the ELEGOO Saturn 4 Ultra 16K. Compatibility varies by model and firmware. See [tested behavior and limits](docs/testing.md).

![ResinLink desktop preview with demonstration data](docs/images/resinlink.png)

## Features

### Local printer management

- Discover printers on the LAN or add a private IP address manually.
- View print progress, temperatures and printer status.
- Browse Internal and USB storage, download files and upload slices to Internal storage.
- Transfer files between compatible printers through the PC. Track progress and cancel transfers.
- Search print history, find the current stored file and review a reprint. Hover over files or history entries for available thumbnails.
- Rename files from the context menu. Some USB and nested-folder operations require an authenticated console connection.
- View the local camera feed, pop it out, resize it or enter full screen. If RTSP transport fails, ResinLink can try TCP after UDP.
- Edit supported CTB v5 exposure, layer counts and rest times in a new file copy using UVtools. Review the saved slice before printing.

### ELEGOO cloud

- Sign in with a password or email code and list printers bound to your account.
- View cloud status, files and history, and watch the cloud camera in the dashboard or a separate window.
- See elapsed and estimated remaining time during a print. If cloud temperatures are missing, ResinLink uses readings less than 15 seconds old from the same printer’s existing local connection. Readings marked **LAN** may be unavailable away from home.
- Use cloud controls for Z movement, homing, motor stop, light, printer rename and print actions where supported.
- Review live exposure and bottom-layer changes during a print. Hardware verification of these controls is limited.
- Pair a printer using the PIN displayed on its touchscreen. Pairing and force-binding require user confirmation.
- Restore sessions and reconnect automatically when possible.

Cloud features require internet access on the PC and printer, plus an ELEGOO account with the printer bound to it. The cloud file view supports listing, file information, printing and deletion. Local file uploads and downloads use the LAN workflow. See the [user guide](docs/user-guide.md) for details.

## Download and run

Visit [GitHub Releases](https://github.com/JohnStyleZ/ResinLink/releases) for published builds.

**Windows x64**

1. Extract the complete portable archive.
2. Open **ResinLink.exe** from the extracted folder. Keep the adjacent support files together.

ResinLink tries installed Microsoft Edge or Chrome for cloud features.

**Linux x86-64**

1. Extract the Linux archive and enter the extracted folder.
2. Run:

~~~sh
./ResinLink
~~~

The Linux build with browser includes Playwright headless Chromium and FFmpeg. Desktop system libraries are still required. The build was tested on Ubuntu 24.04 x86-64. See [Linux setup](docs/linux.md) for dependencies and troubleshooting. A system Chrome can also be used.

### Updating ResinLink

ResinLink checks GitHub for updates at startup and every six hours while running. Choose **Later** to dismiss a release until you restart ResinLink or check manually. A newer release can still trigger a prompt. Choose **Download and install** to download and verify the package, then confirm the restart. Open **Updates…** to check manually or change the automatic-check and prerelease preferences. Prereleases are included by default when running a prerelease.

Automatic installation requires a complete portable build in a writable ResinLink folder. Keep the extracted folder together. The previous folder is retained as a backup beside the installation. After the updated app starts successfully, ResinLink removes older backups it created, keeping the newest one. If the folder is protected, the verified archive is saved in the user data folder for manual installation. Source checkouts and releases without a matching package and checksum open the release page instead. Installation errors are logged under the user data folder in `updates/download-*/install.log`.

Updates apply to ResinLink only. They do not update printer firmware.

## Getting started

1. Choose **Local** and discover a printer, or select **Add printer by IP**.
2. Select a printer and choose a local slice folder.
3. Browse Internal or USB files, or open **History…** to find a previous job.
4. For cloud features, choose **Cloud** or **Cloud control (ELEGOO)** and sign in with the account bound to the printer.
5. Select the printer and use **Start camera** to view its feed. Use **Enlarge** or double-click the video for the pop-out. Toggle **Status overlay** to show or hide print progress, layers, timing and available temperatures over the video. Press **F11** for full screen.

Local discovery uses UDP 3000. Local status and control use WebSocket port 3030, and the known model's RTSP camera uses port 554. If discovery fails, try adding the printer's IP and check LAN connectivity. Virtual machines with NAT may need manual IP entry.

## Safety and compatibility

- Review the printer and selected file before starting a job. Reprints use the file currently stored at the recorded location.
- Z moves are limited to 200 mm. Larger moves and homing ask for confirmation, and movement is blocked during an active print.
- Starting or stopping prints, deleting files and changing live exposure ask for confirmation. A state-changing cloud command is sent once and is never automatically retried.
- LAN live exposure adjustment did not work on the tested firmware. Edit a supported slice copy before starting a new job. Editing a file does not change an already loaded or paused job.
- USB writes, nested-folder renames and several cloud controls still need broader hardware verification. Some operations require an authenticated printer console.
- Close competing camera viewers if the LAN stream fails. If the printer has exhausted camera sessions, power-cycle it only when idle.
- Passwords are not saved. Cloud session tokens are stored in the user's application-data folder. Signing in elsewhere or running ElegooSlicer can interrupt the cloud session.

See [tested behavior](docs/testing.md) for evidence and model-specific limits. ResinLink is not affiliated with or endorsed by ELEGOO.

## Run from source

Use Python 3.12. Install the pinned dependencies and Agora SDKs before starting the app.

**Windows PowerShell**

~~~powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe tools/setup_agora_rtm.py
.\.venv\Scripts\python.exe tools/setup_agora_rtc.py
.\.venv\Scripts\python.exe resinlink.py
~~~

**Linux**

~~~sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python tools/setup_agora_rtm.py
python tools/setup_agora_rtc.py
python -m playwright install --only-shell chromium
python resinlink.py
~~~

Cloud mode needs a supported browser. On Linux, Playwright may also need system libraries. See [Linux setup](docs/linux.md).

For slice editing from source, install the pinned UVtools engine with the matching setup script.

**Windows**

~~~powershell
.\.venv\Scripts\python.exe tools/setup_uvtools.py
~~~

**Linux**, with the virtual environment activated

~~~sh
python tools/setup_uvtools_linux.py
~~~

Use **--cloud** to start with the cloud list selected, **--offline** to open without discovery, or **--data-dir PATH** to choose a writable data folder. Settings and history are stored in the user's application-data directory.

## Tests and builds

~~~sh
python -m unittest discover -s tests
python resinlink.py --smoke --data-dir work/smoke-data
~~~

The unit tests use mocks and temporary files. Hardware testing is a separate manual process.

- [Windows portable build guide](docs/building.md)
- [Linux setup and portable builds](docs/linux.md)
- [Publishing guide](docs/publishing.md)

Full portable builds include source archives and third-party notices. Keep the entire extracted folder together. Build artifacts and downloaded dependencies are excluded from Git.

## Contributing

Bug reports with the printer model, firmware, ResinLink version and reproduction steps are welcome. Redact addresses, account details and personal paths. See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

## License and acknowledgements

ResinLink is licensed under **AGPL-3.0-only**. See [LICENSE](LICENSE), [NOTICE](NOTICE) and [third-party notices](THIRD-PARTY-NOTICES.txt).

The slice editor uses the separately licensed [UVtools](https://github.com/sn4k3/UVtools) command-line engine. The cloud integration uses Agora web SDKs through Playwright. Product names belong to their respective owners.

Protocol reference: [CBD-Tech SDCP V3](https://github.com/cbd-tech/SDCP-Smart-Device-Control-Protocol-V3.0.0).
