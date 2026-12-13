import io
import json
import struct
import tempfile
import threading
import unittest
import sys
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import resinlink_core as core
import resinlink_storage as storage


class FakePrinterHTTP(BaseHTTPRequestHandler):
    store = {'a': {}, 'b': {}}
    uploads = {}
    ignore_range = False
    requests_seen = []

    def log_message(self, *args):
        pass

    def reply(self, code, data, **headers):
        self.send_response(code)
        self.send_header('Content-Length', str(len(data)))
        for key, value in headers.items():
            self.send_header(key.replace('_', '-'), value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        from urllib.parse import unquote
        self.requests_seen.append(('GET', self.path))
        board = self.path.split('/')[1]
        prefix = '/' + board + core.KNOWN_STORAGE
        if self.path == prefix:
            rows = ''.join(f'<tr><td><a href="{core.quote(name)}">{name}</a></td><td name=123>time</td><td name={len(data)}>{len(data)}</td></tr>' for name, data in self.store[board].items())
            self.reply(200, ('<table>' + rows + '</table>').encode())
            return
        name = unquote(self.path.removeprefix(prefix))
        if name not in self.store[board]:
            self.reply(404, b'Not found')
            return
        data = self.store[board][name]
        if self.ignore_range:
            self.reply(200, data)
            return
        start = int(self.headers['Range'].split('=')[1].split('-')[0])
        self.reply(206, data[start:], Content_Range=f'bytes {start}-{len(data)-1}/{len(data)}', Etag=f'"123.{len(data)}"')

    def do_POST(self):
        self.requests_seen.append(('POST', self.path))
        board = self.path.split('/')[1]
        assert self.path == '/' + board + '/uploadFile/upload'
        raw = self.rfile.read(int(self.headers['Content-Length']))
        message = BytesParser(policy=default).parsebytes(('Content-Type: ' + self.headers['Content-Type'] + '\r\n\r\n').encode() + raw)
        fields, payload, name = {}, None, None
        for part in message.iter_parts():
            key = part.get_param('name', header='content-disposition')
            if key == 'File':
                payload, name = part.get_payload(decode=True), part.get_filename()
            else:
                fields[key] = part.get_content().strip()
        transfer = self.uploads.setdefault((board, fields['Uuid']), bytearray())
        if len(transfer) != int(fields['Offset']):
            self.reply(400, b'Bad offset')
            return
        transfer.extend(payload)
        if len(transfer) == int(fields['TotalSize']):
            import hashlib
            if hashlib.md5(transfer).hexdigest() != fields['S-File-MD5']:
                self.reply(400, b'MD5 mismatch')
                return
            self.store[board][name] = bytes(transfer)
        self.reply(200, b'{"code":"000000","success":true}')


class FakeSDCP:
    seen = []
    def __init__(self, printer, **kwargs):
        self.p = printer
    def __enter__(self):
        return self
    def __exit__(self, *args):
        pass
    def request(self, cmd, data=None):
        self.seen.append((cmd, data))
        if cmd == 258:
            return {'Ack': 0, 'FileList': [{'name': '/local//' + name, 'type': 1} for name in FakePrinterHTTP.store[self.p.board]]}
        if cmd == 259:
            for path in data['FileList']:
                del FakePrinterHTTP.store[self.p.board][path.removeprefix('/local/')]
        return {'Ack': 0}


class CoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), FakePrinterHTTP)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.data = struct.pack('<I', 0x12FD0107) + b'slice-data' * 230000
        FakePrinterHTTP.store = {'a': {'test #1.ctb': self.data}, 'b': {}}
        FakePrinterHTTP.uploads = {}
        FakePrinterHTTP.requests_seen = []
        FakePrinterHTTP.ignore_range = False
        FakeSDCP.seen = []
        self.a = core.Printer('10.0.0.1', 'a', 'brand', 'A', 'Saturn 4 Ultra 16K', storage=core.KNOWN_STORAGE)
        self.b = core.Printer('10.0.0.2', 'b', 'brand', 'B', 'Saturn 4 Ultra 16K', storage=core.KNOWN_STORAGE)
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        self.patches = [patch.object(core.Printer, 'base', property(lambda p: f'http://127.0.0.1:{self.server.server_port}/{p.board}')),
                        patch.object(core, 'SDCP', FakeSDCP),
                        patch.object(core, 'status_snapshot', return_value={'status': {'CurrentStatus': [0]}, 'attributes': {'SupportFileType': ['CTB']}})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.temp.cleanup()

    def test_inventory_and_download_hash(self):
        files, error = core.list_files(self.a)
        self.assertFalse(error)
        self.assertEqual(files[0]['path'], '/local/test #1.ctb')
        saved = core.download(self.a, files[0], self.folder)
        self.assertEqual(saved.read_bytes(), self.data)
        with self.assertRaises(FileExistsError):
            core.download(self.a, files[0], self.folder)

    def test_cancel_and_resume(self):
        entry = core.list_files(self.a)[0][0]
        cancel = threading.Event()
        def progress(*args):
            cancel.set()
        with self.assertRaises(core.Cancelled):
            core.download(self.a, entry, self.folder, progress, cancel)
        self.assertFalse((self.folder / entry['name']).exists())
        part = self.folder / (entry['name'] + '.resinlink-part')
        self.assertTrue(0 < part.stat().st_size < len(self.data))
        saved = core.download(self.a, entry, self.folder)
        self.assertEqual(saved.read_bytes(), self.data)

    def test_ignore_range_never_appends(self):
        entry = core.list_files(self.a)[0][0]
        FakePrinterHTTP.ignore_range = True
        with self.assertRaisesRegex(IOError, 'requested file range'):
            core.download(self.a, entry, self.folder)
        self.assertEqual((self.folder / (entry['name'] + '.resinlink-part')).stat().st_size, 0)

    def test_upload_chunks_and_conflict(self):
        source = self.folder / 'new.ctb'
        source.write_bytes(self.data)
        result = core.upload(self.b, source)
        self.assertEqual(result['size'], len(self.data))
        self.assertEqual(FakePrinterHTTP.store['b']['new.ctb'], self.data)
        self.assertEqual(sum(method == 'POST' for method, path in FakePrinterHTTP.requests_seen), 3)
        with self.assertRaises(FileExistsError):
            core.upload(self.b, source)

    def test_relay_round_trip(self):
        entry = core.list_files(self.a)[0][0]
        result = core.relay(self.a, self.b, entry, self.folder)
        self.assertEqual(FakePrinterHTTP.store['a']['test #1.ctb'], FakePrinterHTTP.store['b']['test #1.ctb'])
        self.assertEqual(Path(result['pc_copy']).read_bytes(), self.data)
        with self.assertRaises(FileExistsError):
            core.relay(self.a, self.b, entry, self.folder)
        self.b.model = 'Mars 5 Ultra'
        with self.assertRaisesRegex(ValueError, 'same model'):
            core.relay(self.a, self.b, entry, self.folder)

    def test_delete_scoped_to_selected_slice(self):
        files, _ = core.list_files(self.a)
        core.delete_files(self.a, files)
        self.assertEqual(FakePrinterHTTP.store['a'], {})
        with self.assertRaises(ValueError):
            core.delete_files(self.a, [{'name': 'test.ctb', 'path': '/etc/test.ctb'}])

    def test_busy_printer_rejects_changes(self):
        source = self.folder / 'new.ctb'
        source.write_bytes(self.data)
        with patch.object(core, 'status_snapshot', return_value={'status': {'CurrentStatus': [1]}, 'attributes': {}}):
            with self.assertRaisesRegex(RuntimeError, 'busy'):
                core.upload(self.b, source)
            with self.assertRaisesRegex(RuntimeError, 'busy'):
                core.delete_files(self.a, [])
        self.assertFalse(any(method == 'POST' for method, path in FakePrinterHTTP.requests_seen))

    def test_reject_unsafe_names_and_paths(self):
        for name in ['../x.ctb', 'x/y.ctb', 'x:stream.ctb', 'CON.ctb', 'x.ctb\n', 'x.ctb.']:
            with self.assertRaises(ValueError):
                core.slice_name(name)
        for path in ['/etc/', '/media/../etc/', '/media/x?y', '/media/%2e%2e/']:
            with self.assertRaises(ValueError):
                core.storage_path(path)
        with self.assertRaises(ValueError):
            core.private_ip('8.8.8.8')

    def test_internal_rename_verified_before_old_name_deleted(self):
        entry=core.list_files(self.a)[0][0]
        result=storage.rename_remote(self.a,entry,'renamed.ctb',self.folder)
        self.assertNotIn('test #1.ctb',FakePrinterHTTP.store['a'])
        self.assertEqual(FakePrinterHTTP.store['a']['renamed.ctb'],self.data)
        self.assertEqual(Path(result['pc_backup']).read_bytes(),self.data)

    def test_internal_rename_verification_failure_preserves_source(self):
        entry=core.list_files(self.a)[0][0]
        with patch.object(storage,'remote_hash',return_value='wrong-checksum'):
            with self.assertRaisesRegex(IOError,'differs'):
                storage.rename_remote(self.a,entry,'renamed.ctb',self.folder)
        self.assertEqual(FakePrinterHTTP.store['a']['test #1.ctb'],self.data)

    def test_internal_rename_conflict_preserves_both_files(self):
        entry=core.list_files(self.a)[0][0]
        FakePrinterHTTP.store['a']['existing.ctb']=b'existing'
        with self.assertRaises(FileExistsError):
            storage.rename_remote(self.a,entry,'existing.ctb',self.folder)
        self.assertEqual(FakePrinterHTTP.store['a']['existing.ctb'],b'existing')
        self.assertIn('test #1.ctb',FakePrinterHTTP.store['a'])


if __name__ == '__main__':
    unittest.main()
