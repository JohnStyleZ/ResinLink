import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import resinlink_preview as preview
import resinlink_core as core
from resinlink_storage import rename_local


def sample():
    data=bytearray(132)
    struct.pack_into('<III',data,0,0x12FD0107,64,48)
    struct.pack_into('<4I',data,112,2,2,128,4)
    struct.pack_into('<HH',data,128,0xf820,3)
    return bytes(data)


class PreviewTests(unittest.TestCase):
    def test_embedded_rgb15_thumbnail_uses_small_reads(self):
        data=sample();reads=[]
        def read(off,count):reads.append((off,count));return data[off:off+count]
        width,height,rgb=preview.read_preview(read,len(data),'.ctb')
        self.assertEqual((width,height),(2,2))
        self.assertEqual(rgb,bytes([255,0,0])*4)
        self.assertLess(sum(count for off,count in reads),len(data))

    def test_bad_rle_does_not_allocate_beyond_dimensions(self):
        with self.assertRaisesRegex(ValueError,'exceeds'):
            preview.decode_rgb15_rle(struct.pack('<HH',0xf820,4095),2,2)
        with self.assertRaisesRegex(ValueError,'Truncated'):
            preview.decode_rgb15_rle(b'\x20',2,2)

    def test_invalid_dimensions_and_offset_rejected(self):
        data=bytearray(sample());struct.pack_into('<I',data,112,9999999)
        with self.assertRaisesRegex(ValueError,'dimensions'):
            preview.read_preview(lambda o,n:bytes(data[o:o+n]),len(data),'.ctb')
        data=bytearray(sample());struct.pack_into('<I',data,120,9000)
        with self.assertRaisesRegex(ValueError,'bounds'):
            preview.read_preview(lambda o,n:bytes(data[o:o+n]),len(data),'.ctb')

    def test_local_preview_and_rename_preserve_file_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'old.ctb';p.write_bytes(sample())
            self.assertEqual(preview.local_preview(p)[:2],(2,2))
            target=rename_local(p,'new.ctb')
            self.assertFalse(p.exists())
            self.assertEqual(target.read_bytes(),sample())
            (Path(folder)/'existing.ctb').write_bytes(b'keep')
            with self.assertRaises(FileExistsError):rename_local(target,'existing.ctb')
            with self.assertRaises(ValueError):rename_local(target,'new.goo')


if __name__=='__main__':unittest.main()
