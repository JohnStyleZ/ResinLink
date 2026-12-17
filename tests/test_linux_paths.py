import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import resinlink_rtm as rtm
import resinlink_slice as slices


class LinuxPathTests(unittest.TestCase):
    def test_linux_slice_engine_on_path(self):
        with tempfile.TemporaryDirectory() as folder:
            command = Path(folder) / 'UVtoolsCmd'
            command.touch()
            with patch.dict(os.environ, {}, clear=True), patch.object(slices.sys, 'platform', 'linux'), \
                    patch.object(slices.shutil, 'which', return_value=str(command)):
                self.assertEqual(slices.engine_path(), command.resolve())

    def test_linux_browser_preference(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(rtm.sys, 'platform', 'linux'):
            self.assertEqual(rtm.browser_channels()[0], 'chrome')
        with patch.dict(os.environ, {'RESINLINK_BROWSER': 'chromium'}):
            self.assertEqual(rtm.browser_channels(), [None])
