import sys
from pathlib import Path
import unittest
from unittest.mock import patch, MagicMock
import tempfile
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import resinlink_print as printing
import resinlink_core as core

class ParameterTests(unittest.TestCase):
    def test_validation(self):
        for values in ({}, {'heater':30}, {'BottomLayer':1.5}, {'NormalExposureTime':float('nan')}, {'BottomLayer':True}):
            with self.assertRaises(ValueError):printing.validate_parameters(values)
        self.assertEqual(printing.validate_parameters({'BottomLayer':5.0}),{'BottomLayer':5})
    def test_no_normal_allowlist(self):
        self.assertNotIn(135,core.ALLOWED_COMMANDS)
    def test_ack_not_verified(self):
        printer=MagicMock(ip='192.168.50.10',firmware='test',resin=True)
        with tempfile.TemporaryDirectory() as folder, patch.object(core,'status_snapshot',return_value={'status':{'CurrentStatus':[1],'PrintInfo':{'Status':3,'TaskId':'job'}},'attributes':{}}),patch.object(core,'SDCP') as factory:
            client=factory.return_value.__enter__.return_value
            client.request.return_value={'Ack':0}
            result=printing.test_parameters(printer,{'BottomLayer':5},Path(folder)/'log',confirmed=True,expected_task='job')
            client.request.assert_called_once_with(135,{'BottomLayer':5},experimental_parameters=True)
            self.assertFalse(result['verified'])
            self.assertIn('Acknowledged',result['outcome'])
    def test_timeout_not_retried(self):
        printer=MagicMock(ip='192.168.50.10',firmware='test',resin=True)
        with tempfile.TemporaryDirectory() as folder, patch.object(core,'status_snapshot',return_value={'status':{'CurrentStatus':[1],'PrintInfo':{'Status':3,'TaskId':'job'}},'attributes':{}}),patch.object(core,'SDCP') as factory:
            client=factory.return_value.__enter__.return_value
            client.request.side_effect=TimeoutError('No response')
            result=printing.test_parameters(printer,{'BottomLayer':5},Path(folder)/'log',confirmed=True,expected_task='job')
            self.assertEqual(client.request.call_count,1)
            self.assertIn('Unconfirmed',result['outcome'])
    def test_reported_values_only(self):
        self.assertEqual(printing.reported_parameters({'status':{'PrintInfo':{'NormalExposureTime':2.5,'BottomLayer':float('nan')}}}),{'NormalExposureTime':2.5})
        self.assertEqual(printing.reported_parameters({'status':{}}),{})
    def test_idle_and_changed_job_do_not_send(self):
        printer=MagicMock(ip='192.168.50.10',firmware='test',resin=True)
        for status in ({'CurrentStatus':[0]}, {'CurrentStatus':[1],'PrintInfo':{'Status':3,'TaskId':'other'}}):
            with tempfile.TemporaryDirectory() as folder,patch.object(core,'status_snapshot',return_value={'status':status,'attributes':{}}),patch.object(core,'SDCP') as factory:
                result=printing.test_parameters(printer,{'BottomLayer':5},Path(folder)/'log',confirmed=True,expected_task='job')
                factory.assert_not_called()
                self.assertIn('Unconfirmed',result['outcome'])
