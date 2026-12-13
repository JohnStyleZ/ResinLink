# Windows builds

Use a clean checkout and Python 3.12 on Windows x64:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe tools/setup_uvtools.py
.\.venv\Scripts\python.exe tools/build_windows.py --with-uvtools
```

The output is `dist/ResinLink-<version>/`. Keep `_internal/` beside the executable. The full build includes `engines/uvtools/`, UVtools' corresponding source archive, third-party notices and a `SOURCE.zip` containing ResinLink's source. The build never copies local `data/` or saved printer settings.

To build without the optional engine, omit `--with-uvtools`; file settings editing will require a separate engine installation. For development, `RESINLINK_UVTOOLS` may point to a compatible `UVtoolsCmd.exe`. No engine code is downloaded at application startup.

Run an offline startup check against a separate data directory:

```powershell
.\dist\ResinLink-<version>\ResinLink.exe --smoke --data-dir work/packaged-smoke
```

Zip the complete release folder without adding application data. Test extraction into a fresh folder. The current build is unsigned; code signing and automatic updates are not configured.

Do not commit downloaded engines, vendor-source archives or packaged releases to Git. Upload reviewed portable archives as GitHub Release assets when publishing is explicitly intended. Keep the license, corresponding sources and notices with distributions.

To export just repository source:

```powershell
python tools/package_source.py work/ResinLink-source.zip
```

The source exporter excludes application data, dependency folders, compiled binaries, printer slices and environment files. The unit tests exercise these exclusions. Still review the file list and diffs before publishing any changes.
