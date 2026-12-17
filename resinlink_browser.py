"""Locate the optional Playwright browser shipped with the Linux portable build."""
import os
from pathlib import Path
import sys


def configure_bundled_browser():
    """Respect an explicit Playwright path and use the bundled cache when frozen."""
    if not sys.platform.startswith('linux') or not getattr(sys, 'frozen', False):
        return
    if 'PLAYWRIGHT_BROWSERS_PATH' in os.environ:
        return
    browser_dir = Path(sys.executable).resolve().parent / 'engines' / 'playwright'
    if browser_dir.is_dir():
        os.environ['PLAYWRIGHT_BROWSERS_PATH'] = str(browser_dir)
