import math
from pathlib import Path
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import resinlink_slice as slices


class SliceTests(unittest.TestCase):
    def info(self):
        return {'values': {'LayerCount': 100, 'BottomLayerCount': 5,
                           'TransitionLayerCount': 10, **{'CanUse'+k: True for k in slices.FIELDS}}}

    def test_reject_invalid_changes(self):
        for change in ({}, {'ExposureTime': math.nan}, {'ExposureTime': True},
                       {'BottomLayerCount': 2.5}, {'Heater': 30},
                       {'BottomLayerCount': 95}, {'ExposureTime': 0}):
            with self.assertRaises(ValueError):
                slices.validate_changes(change, self.info())

    def test_rounding_and_counts(self):
        self.assertEqual(slices.validate_changes({'ExposureTime': 2.345, 'BottomLayerCount': 6}, self.info()),
                         {'ExposureTime': 2.35, 'BottomLayerCount': 6})

    def test_property_parser(self):
        values = slices.parse_properties('ExposureTime: 2.3\nCanUseExposureTime: True\nnoise: nope\n')
        self.assertEqual(values, {'ExposureTime': 2.3, 'CanUseExposureTime': True})
        with self.assertRaises(ValueError):
            slices.parse_properties('ExposureTime: 2.3\nExposureTime: 3\n')

    def test_preservation_checker_rejects_payload_change(self):
        with tempfile.TemporaryDirectory() as folder:
            a = Path(folder)/'a'; b = Path(folder)/'b'
            a.write_bytes(b'abcdefghijkl'); b.write_bytes(b'abXXefghijkl')
            slices.verify_unchanged(a, b, [(2, 4)])
            b.write_bytes(b'abXXefghiXkl')
            with self.assertRaises(RuntimeError):slices.verify_unchanged(a, b, [(2, 4)])

    def test_unsupported_container_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder)/'wrong.ctb';p.write_bytes(bytes(100))
            with self.assertRaises(ValueError):slices.check_container(p)

    def test_existing_output_never_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'existing.ctb';p.write_bytes(b'keep')
            info=self.info();info['path']=str(Path(folder)/'input.ctb')
            with self.assertRaises(FileExistsError):
                slices.save_modified_slice(info, {'ExposureTime': 2.5}, p)
            self.assertEqual(p.read_bytes(), b'keep')
