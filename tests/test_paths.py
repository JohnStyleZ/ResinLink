import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from PySide6.QtWidgets import QApplication
import resinlink
import resinlink_paths


class RuntimePathTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_startup_does_not_write_beside_protected_executable(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            protected = root/'Program Files'/'ResinLink';protected.mkdir(parents=True)
            def location(kind):
                return str(root/('user-downloads' if kind == resinlink_paths.QStandardPaths.StandardLocation.DownloadLocation else 'user-data'))
            original = Path.mkdir
            def guarded(path, *args, **kwargs):
                if path == protected or protected in path.parents:
                    raise PermissionError('Simulated protected install directory')
                return original(path, *args, **kwargs)
            with patch.object(resinlink,'APP_DIR',protected),patch.object(resinlink_paths.QStandardPaths,'writableLocation',side_effect=location),patch.object(Path,'mkdir',guarded):
                window=resinlink.MainWindow(offline=True)
                try:
                    self.assertEqual(window.data_dir,root/'user-data/ResinLink/data')
                    self.assertEqual(window.local_folder,root/'user-downloads/ResinLink Downloads')
                finally:
                    window.transfers.shutdown();window.transfers.worker.join(timeout=2);window.close()
            self.assertTrue((root/'user-data/ResinLink/data/settings.json').is_file())
            self.assertEqual(list(protected.iterdir()),[])

    def test_explicit_data_dir_is_retained(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            with patch.object(resinlink_paths.QStandardPaths,'writableLocation',return_value=str(root/'downloads')):
                window=resinlink.MainWindow(root/'custom',offline=True)
                self.assertEqual(window.data_dir,root/'custom')
                window.transfers.shutdown();window.transfers.worker.join(timeout=2);window.close()

    def test_missing_user_location_reports_error(self):
        with patch.object(resinlink_paths.QStandardPaths,'writableLocation',return_value=''):
            with self.assertRaises(OSError):resinlink_paths.default_data_dir()
