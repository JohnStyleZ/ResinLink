import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QImage
import resinlink
import resinlink_core as core
import resinlink_jobs as jobs


class DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyleSheet(resinlink.STYLE)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        (self.folder / 'source.ctb').write_bytes(b'local')
        (self.folder / 'settings.json').write_text(json.dumps({'local_folder': str(self.folder)}))
        self.window = resinlink.MainWindow(self.folder, offline=True)
        self.a = core.Printer('10.0.0.1', 'a', 'brand', 'A', 'Saturn 4 Ultra 16K', storage=core.KNOWN_STORAGE)
        self.b = core.Printer('10.0.0.2', 'b', 'brand', 'B', 'Saturn 4 Ultra 16K', storage=core.KNOWN_STORAGE)
        self.window.printers = {'a': self.a, 'b': self.b}
        self.window.refresh_printer_list()
        self.window.device_list.setCurrentRow(0)
        self.window.files = [{'name': 'a.ctb', 'path': '/local/a.ctb', 'size': 100, 'downloadable': True},
                             {'name': 'b.ctb', 'path': '/local/b.ctb', 'size': 200, 'downloadable': True}]
        self.window.fill_remote()
        self.window.on_monitor('a', {'online': True, 'status': {'CurrentStatus': [0]}, 'attributes': {}})
        self.app.processEvents()

    def tearDown(self):
        self.window.transfers.shutdown()
        self.window.transfers.worker.join(timeout=2)
        self.window.close()
        self.app.processEvents()
        self.temp.cleanup()

    def test_pause_alerts_cover_unselected_printers_without_repeating(self):
        paused = {'online': True, 'status': {'CurrentStatus': [1],
                  'PrintInfo': {'Status': 6, 'TaskId': 'job', 'Filename': 'cover.ctb'}}}
        with patch.object(resinlink.QApplication, 'alert') as alert:
            self.window.on_monitor('b', paused)
            self.assertFalse(self.window.attention_banner.isHidden())
            self.assertIn('B: print paused', self.window.attention_banner.text())
            self.assertIn('cover.ctb', self.window.attention_banner.text())
            self.window.on_monitor('b', paused)
            self.window.on_monitor('b', {'online': False})
            self.window.on_monitor('b', paused)
            self.assertEqual(alert.call_count, 1)
            self.window.on_monitor('b', {'online': True, 'status': {'CurrentStatus': [1],
                                   'PrintInfo': {'Status': 3, 'TaskId': 'job'}}})
            self.assertTrue(self.window.attention_banner.isHidden())
            self.window.on_monitor('b', paused)
            self.assertEqual(alert.call_count, 2)

    def test_busy_state_disables_file_changes(self):
        self.window.local_table.selectRow(0)
        self.window.remote_table.selectRow(0)
        self.assertTrue(self.window.upload_button.isEnabled())
        self.assertTrue(self.window.delete_button.isEnabled())
        self.assertTrue(self.window.relay_button.isEnabled())
        self.window.on_monitor('a', {'online': True, 'status': {'CurrentStatus': [1],
            'PrintInfo': {'CurrentLayer': 25, 'TotalLayer': 100}}, 'attributes': {}})
        self.assertFalse(self.window.upload_button.isEnabled())
        self.assertFalse(self.window.delete_button.isEnabled())
        self.assertTrue(self.window.download_button.isEnabled())
        self.assertEqual(self.window.print_progress.value(), 25)

    def test_filtered_hidden_selection_is_not_transferred(self):
        self.window.remote_table.selectRow(0)
        self.assertEqual(len(self.window.selected_data(self.window.remote_table)), 1)
        self.window.remote_search.setText('no-match')
        self.assertEqual(self.window.selected_data(self.window.remote_table), [])
        self.assertFalse(self.window.download_button.isEnabled())

    def test_stale_camera_frame_ignored(self):
        self.window.camera_worker = SimpleNamespace(token='new-camera', stop=threading.Event())
        image = QImage(20, 20, QImage.Format.Format_RGB888)
        self.window.on_camera('old-camera', image)
        self.assertIsNone(self.window.camera_image)
        self.window.on_camera('new-camera', image)
        self.assertIsNotNone(self.window.camera_image)
        self.window.stop_camera()

    def test_usb_selector_and_inline_progress_without_tabs(self):
        from PySide6.QtWidgets import QTabWidget
        self.assertEqual(self.window.findChildren(QTabWidget),[])
        self.window.storage_selector.setCurrentIndex(1)
        self.assertEqual(self.window.current_volume(),'usb')
        self.assertFalse(self.window.upload_button.isEnabled())
        jobs=[{'id':'sample','kind':'Download','name':'file.ctb','source':'USB','target':'PC',
               'status':'Running','percent':42,'detail':'42 / 100 MiB'}]
        self.window.on_queue(jobs)
        self.assertEqual(self.window.transfer_progress.value(),42)
        self.assertIn('file.ctb',self.window.transfer_summary.text())

    def test_storage_context_menu_has_copy_and_move(self):
        from PySide6.QtWidgets import QMenu
        self.window.remote_table.selectRow(0)
        point=self.window.remote_table.visualItemRect(self.window.remote_table.item(0,0)).center()
        menu=self.window.build_remote_menu(point)
        collected=[action.text() for action in menu.actions()]
        self.assertIn('Copy to USB…',collected)
        self.assertIn('Move to USB…',collected)
        self.assertIn('Rename…',collected)

    def test_hover_preview_ignores_stale_result_and_shows_current(self):
        from PySide6.QtCore import QPoint
        self.window.hover_target={'key':('current',),'name':'current.ctb','position':QPoint(20,20)}
        data=(2,2,bytes([255,0,0])*4)
        self.window.preview_ready(('old',),data,'')
        self.assertFalse(self.window.preview_popup.isVisible())
        self.window.preview_ready(('current',),data,'')
        self.assertEqual(self.window.preview_name.text(),'current.ctb')
        self.assertFalse(self.window.preview_picture.pixmap().isNull())
        self.window.clear_hover()
        self.assertFalse(self.window.preview_popup.isVisible())

    def test_print_buttons_follow_job_state(self):
        self.window.remote_table.selectRow(0)
        self.window.local_table.selectRow(0)
        self.assertTrue(self.window.start_print_button.isEnabled())
        self.assertTrue(self.window.upload_print_button.isEnabled())
        self.assertFalse(self.window.pause_button.isEnabled())
        self.window.on_monitor('a',{'online':True,'status':{'CurrentStatus':[1],'PrintInfo':{'Status':3}},'attributes':{}})
        self.assertFalse(self.window.start_print_button.isEnabled())
        self.assertTrue(self.window.pause_button.isEnabled())
        self.assertFalse(self.window.resume_button.isEnabled())
        self.assertTrue(self.window.stop_button.isEnabled())
        self.window.on_monitor('a',{'online':True,'status':{'CurrentStatus':[1],'PrintInfo':{'Status':6}},'attributes':{}})
        self.assertFalse(self.window.pause_button.isEnabled())
        self.assertTrue(self.window.resume_button.isEnabled())


class QueueTests(unittest.TestCase):
    def test_persistence_and_recovery_do_not_auto_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder)
            job = {'id': 'old', 'status': 'Running', 'name': 'file.ctb', 'kind': 'Upload', 'payload': {}}
            (p / 'transfers.json').write_text(json.dumps([job]))
            queue = jobs.TransferQueue(p, lambda values: None)
            try:
                self.assertEqual(queue.snapshot()[0]['status'], 'Interrupted')
                self.assertIsNone(queue.active)
            finally:
                queue.shutdown()
                queue.worker.join(2)

    def test_worker_failure_surfaces_and_queue_continues(self):
        with tempfile.TemporaryDirectory() as folder:
            queue = jobs.TransferQueue(folder, lambda values: None)
            printer = core.Printer('10.0.0.1', 'a', 'brand', 'A', 'Saturn 4 Ultra 16K').serializable()
            try:
                with patch.object(jobs, 'download', side_effect=[IOError('disk full'), Path(folder) / 'done.ctb']):
                    queue.add('Download', 'a.ctb', 'A', 'PC', printer=printer, file={}, folder=folder)
                    queue.add('Download', 'b.ctb', 'A', 'PC', printer=printer, file={}, folder=folder)
                    deadline = time.monotonic() + 3
                    while time.monotonic() < deadline and any(j['status'] in {'Queued', 'Running'} for j in queue.snapshot()):
                        time.sleep(0.02)
                states = queue.snapshot()
                self.assertEqual([j['status'] for j in states], ['Failed', 'Completed'])
                self.assertEqual(states[0]['detail'], 'disk full')
                persisted = json.loads(queue.path.read_text())
                self.assertEqual(persisted[1]['status'], 'Completed')
            finally:
                queue.shutdown()
                queue.worker.join(2)


if __name__ == '__main__':
    unittest.main()
