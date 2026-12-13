import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
import zipfile

from tools.package_source import package_source
from tools.setup_uvtools import extract_checked, obtain


class PublicPackagingTests(unittest.TestCase):
    def test_live_research_controls_hidden_by_default(self):
        os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
        from PySide6.QtWidgets import QApplication
        import resinlink
        app=QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            window=resinlink.MainWindow(folder,offline=True)
            self.assertFalse(window.experimental_parameters)
            self.assertTrue(window.print_settings_button.isHidden())
            window.transfers.shutdown();window.transfers.worker.join(timeout=2)
            window.close();app.processEvents()

    def test_export_excludes_local_and_printer_data(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            for name in ('resinlink.py','README.md','data/settings.json','work/debug.txt',
                         'engines/private.txt','vendor-source/source.txt','settings.json',
                         'model.ctb','.env','docs/example.md'):
                path=root/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text('test')
            archive=root/'export.zip';package_source(archive,root)
            with zipfile.ZipFile(archive) as z:
                self.assertEqual(set(z.namelist()),{'ResinLink/resinlink.py','ResinLink/README.md','ResinLink/docs/example.md'})

    def test_source_export_does_not_overwrite(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'export.zip';path.write_bytes(b'keep')
            with self.assertRaises(FileExistsError):package_source(path,folder)
            self.assertEqual(path.read_bytes(),b'keep')

    def test_archive_traversal_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);archive=root/'bad.zip'
            with zipfile.ZipFile(archive,'w') as z:z.writestr('../outside.txt','bad')
            stage=root/'stage';stage.mkdir()
            with self.assertRaises(ValueError):extract_checked(archive,stage)
            self.assertFalse((root/'outside.txt').exists())

    def test_checked_archive_extracts(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);archive=root/'ok.zip'
            with zipfile.ZipFile(archive,'w') as z:z.writestr('folder/file.txt','ok')
            stage=root/'stage';stage.mkdir();extract_checked(archive,stage)
            self.assertEqual((stage/'folder/file.txt').read_text(),'ok')

    def test_valid_cached_asset_used_without_network(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);payload=b'known';digest=hashlib.sha256(payload).hexdigest()
            path=root/(digest+'.zip');path.write_bytes(payload)
            self.assertEqual(obtain({'url':'unused','size':5,'sha256':digest},root),path)
            path.write_bytes(b'wrong')
            with self.assertRaises(ValueError):obtain({'url':'unused','size':5,'sha256':digest},root)
