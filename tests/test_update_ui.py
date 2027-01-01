import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QTimer, QEventLoop
from PySide6.QtWidgets import QApplication, QMainWindow, QPushButton, QTextEdit
from resinlink_update import Asset, Release
from resinlink_update_ui import UpdateController


class UpdateUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_recurring_timer_and_preferences(self):
        window = QMainWindow()
        controller = UpdateController(window, '.', {}, Mock(), '0.7.2')
        self.addCleanup(controller.shutdown)
        controller.check = Mock()
        timer = controller.check_timer
        self.assertEqual(timer.interval(), 5000)
        for count in (1, 2):
            loop = QEventLoop()
            timer.timeout.connect(loop.quit)
            timer.start(1)
            QTimer.singleShot(1000, loop.quit)
            loop.exec()
            self.assertEqual(controller.check.call_count, count)
            self.assertTrue(timer.isActive())
            self.assertEqual(timer.interval(), 21600000)
        controller.settings['auto_check_updates'] = False
        controller.update_schedule()
        self.assertFalse(timer.isActive())
        controller.settings['auto_check_updates'] = True
        controller.update_schedule()
        self.assertTrue(timer.isActive())
        controller.shutdown()
        self.assertFalse(timer.isActive())

    def test_scheduled_prompts_and_manual_override(self):
        window = QMainWindow()
        controller = UpdateController(window, '.', {}, Mock(), '0.7.2')
        self.addCleanup(controller.shutdown)
        release = Release('v0.8.0', 'Changes', '', None, None)
        with patch('resinlink_update_ui.QDialog.exec', return_value=0) as prompt:
            controller.on_checked(release, None, False)
            controller.on_checked(release, None, False)
            self.assertEqual(prompt.call_count, 1)
            controller.on_checked(release, None, True)
            controller.on_checked(Release('v0.8.1', 'Changes', '', None, None), None, False)
            self.assertEqual(prompt.call_count, 3)
            controller.settings['auto_check_updates'] = False
            controller.on_checked(release, None, False)
            self.assertEqual(prompt.call_count, 3)

    def test_no_background_requests_when_offline_busy_or_staged(self):
        window = QMainWindow()
        controller = UpdateController(window, '.', {}, Mock(), '0.7.2', offline=True)
        self.assertFalse(controller.check_timer.isActive())
        with patch('resinlink_update_ui.threading.Thread') as worker:
            controller.check()
            controller.offline = False
            controller.downloading = True
            controller.check()
            controller.downloading = False
            controller.staged = ('pending',)
            controller.check()
            controller.staged = None
            worker.assert_not_called()
        controller.shutdown()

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
