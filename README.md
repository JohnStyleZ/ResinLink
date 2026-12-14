# ResinLink

A Windows desktop app for managing SDCP resin printers on your local network.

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
- View printer status, progress, temperatures and an optional live camera feed.
- Browse Internal and USB storage; download files and upload slices to Internal storage.
- Transfer between compatible printers through the PC, with progress and cancellation.
- Search print history, preview recorded thumbnails, find stored files and review a reprint.
- Hover over PC and printer files to preview their thumbnails.
- Edit CTB v5 exposure, bottom/transition layer counts and rest times in a **new file copy**.
- Queue reviewed print jobs and use pause, resume, stop and timelapse controls.

Some storage operations require an authenticated printer console. USB writes and nested-folder renames are not claimed as hardware-verified. History reprints use the current stored file, which can differ from the historical job.

Live exposure adjustment is **not working on tested firmware**. Its research controls are hidden by default. The supported alternative is editing a slice copy before starting a new job.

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

This explicit setup command downloads the official UVtools v7.2.1 Windows archive and matching source, verifies their pinned SHA-256 hashes, and installs them into ignored folders. The app itself does not download dependencies or upload files to a cloud service.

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
