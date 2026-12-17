import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import resinlink_browser
from tools import setup_playwright_linux as setup


class BundledBrowserTests(unittest.TestCase):
    def test_frozen_linux_uses_bundled_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'engines' / 'playwright').mkdir(parents=True)
            with patch.dict(os.environ, {}, clear=True), \
                    patch.object(resinlink_browser.sys, 'platform', 'linux'), \
                    patch.object(resinlink_browser.sys, 'frozen', True, create=True), \
                    patch.object(resinlink_browser.sys, 'executable', str(root / 'ResinLink')):
                resinlink_browser.configure_bundled_browser()
                self.assertEqual(os.environ['PLAYWRIGHT_BROWSERS_PATH'], str((root / 'engines' / 'playwright').resolve()))

    def test_explicit_path_is_preserved(self):
        with patch.dict(os.environ, {'PLAYWRIGHT_BROWSERS_PATH': '/custom/browser'}, clear=True):
            resinlink_browser.configure_bundled_browser()
            self.assertEqual(os.environ['PLAYWRIGHT_BROWSERS_PATH'], '/custom/browser')

    def test_bundle_requires_complete_shell_and_ffmpeg(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shell = root / 'chromium_headless_shell-1208'
            ffmpeg = root / 'ffmpeg-1011'
            shell.mkdir()
            ffmpeg.mkdir()
            with self.assertRaises(RuntimeError):
                setup.browser_directories(root)
            for path in (shell, ffmpeg):
                (path / 'INSTALLATION_COMPLETE').touch()
            self.assertEqual(setup.browser_directories(root), [shell, ffmpeg])


if __name__ == '__main__':
    unittest.main()
