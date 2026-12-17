# Linux setup

ResinLink can run from source on a Linux desktop. The commands below use Python 3.12 and a virtual environment. Run them from the repository folder.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python tools/setup_agora_rtm.py
python tools/setup_agora_rtc.py
python -m playwright install chromium
python resinlink.py
```

Playwright may need system libraries. On supported distributions, `python -m playwright install-deps chromium` installs browser dependencies and may request administrator access. Qt also needs the desktop display libraries supplied by your distribution. On Debian and Ubuntu, install `libxcb-cursor0`, `libxkbcommon-x11-0` and `libatomic1` if missing.

Cloud control needs internet access and a bound ELEGOO account. For cloud video, Google Chrome can provide H.264 codecs that some Chromium builds lack. If Chrome is installed, ResinLink tries it first. Set `RESINLINK_BROWSER=chrome` to select it explicitly. Local camera access uses RTSP on the printer and needs LAN connectivity.

## Slice editing

Install the pinned Linux UVtools engine with the following command. It downloads and verifies the official archive and corresponding source.

```sh
python tools/setup_uvtools_linux.py
```

Alternatively, set `RESINLINK_UVTOOLS` to the absolute path of a compatible `UVtoolsCmd` executable. An installed `UVtoolsCmd` on `PATH` is also supported. The bundled setup supports x86_64 and aarch64.

## Portable build

Build on the Linux architecture you intend to run. Install the build requirements and both Agora SDKs as shown above. Include UVtools if slice editing should work from the portable folder.

```sh
python -m pip install -r requirements-build.txt
python tools/setup_uvtools_linux.py
python tools/setup_playwright_linux.py
python tools/build_linux.py --with-uvtools --with-browser
```

The result is in `dist/ResinLink-<version>-linux-<architecture>/`. Keep the entire folder together. Omit `--with-uvtools` to build without the optional engine. Omit `--with-browser` to use a browser installed on the host.
The bundled Playwright headless Chromium and FFmpeg are used automatically when a system Chrome is unavailable. The bundle includes browser license notices. Linux system libraries are still required. Run `python -m playwright install-deps chromium` on supported distributions to install build-host dependencies.

The browser is pinned to the Playwright version in `requirements.txt`. Update `tools/setup_playwright_linux.py` when upgrading Playwright, then rebuild and test cloud video. Chromium codec support can vary. Google Chrome remains a supported option for H.264 video.

For an offline startup check, run the executable with `--smoke --data-dir` followed by a writable temporary directory. Actual printer and cloud connectivity require separate hardware verification.
