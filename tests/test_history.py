import json
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import resinlink_core as core
import resinlink_history as history


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.printer=core.Printer('10.0.0.1','board','brand','Printer','Saturn 4 Ultra 16K',storage=core.KNOWN_STORAGE)

    def test_normalize_records(self):
        row=history.normalize({'TaskName':'/media/mmcblk0p3/part.ctb','TaskStatus':1,
            'BeginTime':float('nan'),'AlreadyPrintLayer':12,'SliceInformation':{'total_layer_numbers':12}},'job')
        self.assertEqual((row['name'],row['status'],row['started']),('part.ctb','Completed',0))
        self.assertEqual(row['total_layers'],12)

    def test_read_batches_sort_and_cache(self):
        ids=[str(i) for i in range(11)]+['0']
        def request(cmd,data):
            if cmd==320:return {'HistoryData':ids}
            self.assertEqual(cmd,321)
            return {'HistoryDetailList':[{'TaskId':i,'TaskName':'part.ctb','BeginTime':int(i)} for i in data['Id']]}
        with tempfile.TemporaryDirectory() as folder,patch.object(core,'SDCP') as factory:
            client=factory.return_value.__enter__.return_value;client.request.side_effect=request
            path=Path(folder)/'history.json'
            result=history.fetch_history(self.printer,path)
            self.assertEqual(len(result['rows']),11)
            self.assertEqual(result['rows'][0]['id'],'10')
            self.assertEqual(client.request.call_count,3)
            self.assertEqual(history.read_cache(path,'board'),result)
            self.assertEqual(history.read_cache(path,'different')['rows'],[])

    def test_bad_reply_does_not_replace_cache(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(core,'SDCP') as factory:
            path=Path(folder)/'history.json';path.write_text('original')
            factory.return_value.__enter__.return_value.request.return_value={'HistoryData':'bad'}
            with self.assertRaises(RuntimeError):history.fetch_history(self.printer,path)
            self.assertEqual(path.read_text(),'original')

    def test_internal_and_usb_lookup(self):
        entry={'name':'part.ctb','is_dir':False}
        for raw,volume,directory in [('/media/mmcblk0p3/part.ctb','internal',''),
                                    ('/media/sda1/models/part.ctb','usb','models/'),
                                    ('/usb/part.ctb','usb','')]:
            with patch.object(core,'list_files',return_value=([entry],'')) as listing:
                self.assertEqual(history.locate_history_file(self.printer,{'name':'part.ctb','original_path':raw}),entry)
                listing.assert_called_once_with(self.printer,volume,directory)

    def test_missing_file_and_unsafe_name(self):
        with patch.object(core,'list_files',return_value=([],'')) as listing:
            with self.assertRaises(FileNotFoundError):history.locate_history_file(self.printer,{'name':'part.ctb'})
            listing.reset_mock()
            with self.assertRaises(ValueError):history.locate_history_file(self.printer,{'name':'../part.ctb'})
            listing.assert_not_called()

    def test_unrequested_detail_not_substituted(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(core,'SDCP') as factory:
            factory.return_value.__enter__.return_value.request.side_effect=[
                {'HistoryData':['expected']},{'HistoryDetailList':[{'TaskId':'wrong','TaskName':'wrong.ctb'}]}]
            result=history.fetch_history(self.printer,Path(folder)/'cache')
            self.assertEqual(result['rows'][0]['name'],'expected')

    def test_corrupt_cache_empty(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'cache';path.write_text('bad json')
            self.assertEqual(history.read_cache(path,'board')['rows'],[])

    def test_thumbnail_is_retained(self):
        self.assertEqual(history.normalize({'Thumbnail':'/preview.bmp'},'job')['thumbnail'],'/preview.bmp')

    def test_preview_rejects_external_urls(self):
        for url in ('https://example.com/a.bmp','http://10.0.0.2:3030/a.bmp',
                    'http://user:pass@10.0.0.1:3030/a.bmp','http://10.0.0.1/a.bmp',''):
            with patch.object(core,'http_session') as session:
                with self.assertRaises(ValueError):history.history_preview(self.printer,{'thumbnail':url})
                session.assert_not_called()

    def test_preview_decodes_recorded_image(self):
        from PIL import Image
        buffer=io.BytesIO();Image.new('RGB',(2,3),(12,34,56)).save(buffer,format='BMP')
        with patch.object(core,'http_session') as factory:
            session=factory.return_value.__enter__.return_value
            response=session.get.return_value.__enter__.return_value
            response.status_code=200;response.iter_content.return_value=[buffer.getvalue()]
            result=history.history_preview(self.printer,{'thumbnail':'/record.bmp'})
            self.assertEqual(result,(2,3,bytes((12,34,56))*6))
            self.assertFalse(session.get.call_args.kwargs['allow_redirects'])

    def test_preview_rejects_large_payload(self):
        with patch.object(core,'http_session') as factory:
            response=factory.return_value.__enter__.return_value.get.return_value.__enter__.return_value
            response.status_code=200;response.iter_content.return_value=[b'x'*(2*1024*1024+1)]
            with self.assertRaises(ValueError):history.history_preview(self.printer,{'thumbnail':'/record.bmp'})
