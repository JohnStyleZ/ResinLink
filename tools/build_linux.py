"""Build a portable Linux folder with PyInstaller on Linux."""
import argparse
import hashlib
import json
import platform
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--with-uvtools', action='store_true')
    parser.add_argument('--with-browser', action='store_true')
    args = parser.parse_args()
    if sys.platform != 'linux':
        raise SystemExit('Run this build on Linux.')
    from resinlink_core import VERSION
    from tools import setup_agora_rtm, setup_agora_rtc
    from tools.package_source import package_source

    for folder, name, expected in (
        ('agora-rtm', 'agora-rtm.js', setup_agora_rtm.ASSET['sdk_sha256']),
        ('agora-rtc', 'AgoraRTC_N-production.js', setup_agora_rtc.ASSET['sdk_sha256']),
    ):
        path = ROOT / 'engines' / folder / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise SystemExit('Install the pinned Agora SDKs with tools/setup_agora_rtm.py and tools/setup_agora_rtc.py first.')

    output = ROOT / 'dist' / f'ResinLink-{VERSION}-linux-{platform.machine()}'
    if output.exists():
        raise SystemExit(f'Output already exists: {output}')
    if args.with_uvtools:
        from tools.setup_uvtools_linux import VERSION as UV_VERSION
        from tools.setup_uvtools import digest
        manifest = json.loads((ROOT / 'tools/uvtools-assets.json').read_text(encoding='utf-8'))
        source = ROOT / 'vendor-source' / f'UVtools-v{UV_VERSION}-source.zip'
        if (manifest['version'] != UV_VERSION or not (ROOT / 'engines/uvtools/UVtoolsCmd').is_file()
                or not source.is_file() or digest(source) != manifest['source']['sha256']):
            raise SystemExit('Run tools/setup_uvtools_linux.py before building with UVtools.')
    browser_dirs = []
    if args.with_browser:
        from tools.setup_playwright_linux import BROWSER_ROOT, validate_bundle, smoke_browser
        browser_dirs = validate_bundle(BROWSER_ROOT)
        smoke_browser(BROWSER_ROOT)
    work = ROOT / 'work' / 'build-linux'
    work.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', '--onedir',
        '--name', 'ResinLink', '--distpath', str(work / 'dist'),
        '--workpath', str(work / 'pyinstaller'), '--specpath', str(work),
        '--paths', str(ROOT), '--hidden-import', 'resinlink_rtc', str(ROOT / 'resinlink.py'),
    ], cwd=ROOT, check=True)
    shutil.copytree(work / 'dist' / 'ResinLink', output)
    for name in ('README.md', 'LICENSE', 'NOTICE', 'THIRD-PARTY-NOTICES.txt', 'HISTORY.txt'):
        shutil.copy2(ROOT / name, output / name)
    for name in ('LICENSES', 'docs'):
        shutil.copytree(ROOT / name, output / name)
    for name in ('agora-rtm', 'agora-rtc'):
        shutil.copytree(ROOT / 'engines' / name, output / 'engines' / name)
    if args.with_uvtools:
        shutil.copytree(ROOT / 'engines/uvtools', output / 'engines/uvtools')
        shutil.copy2(source, output / 'engines' / source.name)
    if args.with_browser:
        destination = output / 'engines' / 'playwright'
        destination.mkdir(parents=True)
        for folder in browser_dirs:
            shutil.copytree(folder, destination / folder.name)
        shutil.copy2(BROWSER_ROOT / 'resinlink-browser.json', destination)
    package_source(output / 'SOURCE.zip')
    print(f'Linux build ready at {output}')


if __name__ == '__main__':
    main()
