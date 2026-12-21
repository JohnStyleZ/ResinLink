import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMainWindow, QPushButton, QTextEdit
from resinlink_update import Asset, Release
from resinlink_update_ui import UpdateController


class UpdateUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_release_notes_and_consent(self):
        with tempfile.TemporaryDirectory() as tmp:
            window = QMainWindow()
            controller = UpdateController(window, tmp, {}, Mock(), '0.7.2', offline=True)
            controller.download = Mock()
            asset = Asset('test', 'https://example.invalid', 10)
            release = Release('v0.8.0', 'New features', 'https://example.invalid', asset, asset)
            observed = []

            def choose(button):
                dialog = QApplication.activeModalWidget()
                observed.append(dialog.findChild(QTextEdit).toPlainText())
                next(b for b in dialog.findChildren(QPushButton) if b.text() == button).click()

            with patch('resinlink_update_ui.updates.install_location', return_value=Path(tmp)):
                QTimer.singleShot(0, lambda: choose('Later'))
                controller.on_checked(release, None, True)
                controller.download.assert_not_called()
                QTimer.singleShot(0, lambda: choose('Download and install'))
                controller.on_checked(release, None, True)
                controller.download.assert_called_once_with(release)
            self.assertEqual(observed, ['New features', 'New features'])
            controller.shutdown()
            window.close()


if __name__ == '__main__':
    unittest.main()
