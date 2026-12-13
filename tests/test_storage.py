import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import resinlink_core as core
import resinlink_storage as storage


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.printer=core.Printer('10.0.0.1','a','brand','A','Saturn 4 Ultra 16K',storage=core.KNOWN_STORAGE)
        self.source={'name':'file #1.ctb','path':'/local/file #1.ctb','volume':'internal','directory':'',
                     'is_dir':False,'size':100,'modified':123,'downloadable':True}
        self.copied={**self.source,'path':'/usb/file #1.ctb','volume':'usb','modified':124}
        self.created=False
        self.calls=[]
        outer=self
        class Console:
            def __init__(self,*args):pass
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def run(self,command,**kwargs):
                outer.calls.append(command)
                outer.created=True
        self.patches=[patch.object(core,'ensure_idle'),patch.object(core,'list_files',side_effect=self.listing),
            patch.object(storage,'PrinterConsole',Console),patch.object(storage,'remote_hash',return_value='same-checksum'),
            patch.object(core,'delete_files')]
        self.mocks=[p.start() for p in self.patches]

    def tearDown(self):
        for p in reversed(self.patches):p.stop()

    def listing(self,printer,volume='internal',directory=''):
        return ([self.source] if volume=='internal' else ([self.copied] if self.created else [])),''

    def test_copy_to_usb_preserves_source_and_quotes_filename(self):
        result=storage.copy_storage(self.printer,self.source,'usb',('root','test-secret'))
        self.assertFalse(result['source_deleted'])
        self.mocks[-1].assert_not_called()
        self.assertIn('set -C',self.calls[0])
        self.assertIn("'/media/sda1/file #1.ctb'",self.calls[0])
        self.assertNotIn('rm ',self.calls[0])

    def test_move_deletes_only_after_both_contents_verified(self):
        events=[]
        with patch.object(storage,'remote_hash',side_effect=lambda *a,**k: events.append('hash') or 'same'),\
             patch.object(core,'delete_files',side_effect=lambda *a:events.append('delete')):
            result=storage.copy_storage(self.printer,self.source,'usb',('root','secret'),move=True)
        self.assertEqual(events,['hash','hash','delete'])
        self.assertTrue(result['source_deleted'])

    def test_verification_failure_preserves_original(self):
        with patch.object(storage,'remote_hash',side_effect=['source','different']):
            with self.assertRaisesRegex(IOError,'differ'):
                storage.copy_storage(self.printer,self.source,'usb',('root','secret'),move=True)
        self.mocks[-1].assert_not_called()

    def test_destination_conflict_does_not_copy_or_delete(self):
        self.created=True
        with self.assertRaises(FileExistsError):
            storage.copy_storage(self.printer,self.source,'usb',('root','secret'),move=True)
        self.assertEqual(self.calls,[])
        self.mocks[-1].assert_not_called()

    def test_usb_to_internal_uses_pc_relay_without_console_login(self):
        usb={**self.source,'volume':'usb','path':'/usb/file #1.ctb'}
        internal={**self.source,'modified':125}
        state={'uploaded':False}
        def listing(printer,volume='internal',directory=''):
            return ([usb] if volume=='usb' else ([internal] if state['uploaded'] else [])),''
        with tempfile.TemporaryDirectory() as folder:
            def download(printer,entry,dest,*args):
                path=Path(dest)/entry['name'];path.write_bytes(b'copied');return path
            def upload(*args,**kwargs):state['uploaded']=True
            digest=hashlib.sha256(b'copied').hexdigest()
            with patch.object(core,'list_files',side_effect=listing),patch.object(core,'download',side_effect=download),\
                 patch.object(core,'upload',side_effect=upload),patch.object(storage,'remote_hash',return_value=digest):
                result=storage.copy_storage(self.printer,usb,'internal',move=True,staging=folder)
        self.assertTrue(result['source_deleted'])
        self.mocks[-1].assert_called_once_with(self.printer,[usb])
        self.assertEqual(self.calls,[])

    def test_invalid_volume_and_escape_rejected(self):
        with self.assertRaises(ValueError):core.volume_root(self.printer,'system')
        for path in ['../','folder/../','/absolute/']:
            with self.assertRaises(ValueError):core.relative_dir(path)


if __name__=='__main__':unittest.main()
