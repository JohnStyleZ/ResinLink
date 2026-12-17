"""Install and validate the pinned Playwright headless browser for Linux builds."""
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
BROWSER_ROOT = ROOT / 'work' / 'playwright-browsers'
PLAYWRIGHT_VERSION = '1.58.0'
MANIFEST = 'resinlink-browser.json'


def check_version():
    version = importlib.metadata.version('playwright')
    if version != PLAYWRIGHT_VERSION:
        raise RuntimeError(f'Playwright {PLAYWRIGHT_VERSION} is required, found {version}.')


def browser_directories(root):
    root = Path(root)
    shells = sorted(p for p in root.glob('chromium_headless_shell-*') if p.is_dir())
    ffmpeg = sorted(p for p in root.glob('ffmpeg-*') if p.is_dir())
    if len(shells) != 1 or len(ffmpeg) != 1:
        raise RuntimeError('Expected one headless Chromium and one FFmpeg directory. Use a fresh browser cache.')
    if not (shells[0] / 'INSTALLATION_COMPLETE').is_file():
        raise RuntimeError('The headless Chromium installation is incomplete.')
    if not (ffmpeg[0] / 'INSTALLATION_COMPLETE').is_file():
        raise RuntimeError('The FFmpeg installation is incomplete.')
    return shells + ffmpeg


def smoke_browser(root):
    env = os.environ.copy()
    env['PLAYWRIGHT_BROWSERS_PATH'] = str(Path(root).resolve())
    code = ("from playwright.sync_api import sync_playwright; "
            "p=sync_playwright().start(); b=p.chromium.launch(headless=True); "
            "page=b.new_page(); page.goto('data:text/html,ResinLink'); "
            "assert page.text_content('body')=='ResinLink'; b.close(); p.stop()")
    subprocess.run([sys.executable, '-c', code], env=env, check=True)


def validate_bundle(root):
    check_version()
    root = Path(root)
    manifest = json.loads((root / MANIFEST).read_text(encoding='utf-8'))
    if manifest['playwright'] != PLAYWRIGHT_VERSION or manifest['architecture'] != platform.machine():
        raise RuntimeError('Browser bundle version or architecture does not match this build.')
    dirs = browser_directories(root)
    if [p.name for p in dirs] != manifest['directories']:
        raise RuntimeError('Browser bundle does not match its manifest.')
    return dirs


def main():
    if not sys.platform.startswith('linux'):
        raise SystemExit('Run this setup on Linux.')
    check_version()
    if BROWSER_ROOT.exists() and any(BROWSER_ROOT.iterdir()):
        raise SystemExit(f'Browser cache already exists at {BROWSER_ROOT}. Move it aside before reinstalling.')
    BROWSER_ROOT.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env['PLAYWRIGHT_BROWSERS_PATH'] = str(BROWSER_ROOT)
    subprocess.run([sys.executable, '-m', 'playwright', 'install', '--only-shell', 'chromium'], env=env, check=True)
    dirs = browser_directories(BROWSER_ROOT)
    smoke_browser(BROWSER_ROOT)
    manifest = {'playwright': PLAYWRIGHT_VERSION, 'architecture': platform.machine(),
                'directories': [p.name for p in dirs]}
    (BROWSER_ROOT / MANIFEST).write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    print(f'Headless browser ready at {BROWSER_ROOT}')


if __name__ == '__main__':
    main()
