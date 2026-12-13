import threading
import unittest
from pathlib import Path
from unittest.mock import patch
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import resinlink_core as core
import resinlink_print as printing


class FakeSDCP:
    commands=[]
    def __init__(self,*args,**kwargs):pass
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def request(self,command,data):
        self.commands.append((command,data));return {'Ack':0}


class PrintTests(unittest.TestCase):
    def setUp(self):
        self.p=core.Printer('10.0.0.1','a','brand','A','Saturn 4 Ultra 16K',storage=core.KNOWN_STORAGE)
        self.entry={'name':'sample.ctb','path':'/local/sample.ctb','volume':'internal','directory':'',
                    'size':100,'modified':123,'downloadable':True}
        self.idle={'status':{'CurrentStatus':[0]},'attributes':{'Capabilities':['PRINT_CONTROL'],'CameraStatus':1}}
        FakeSDCP.commands=[]
        self.patches=[patch.object(core,'SDCP',FakeSDCP),patch.object(core,'ensure_idle',return_value=self.idle),
            patch.object(core,'status_snapshot',return_value=self.idle),patch.object(core,'list_files',return_value=([self.entry],''))]
        for p in self.patches:p.start()
    def tearDown(self):
        for p in reversed(self.patches):p.stop()
    def active(self,stage=3,task='job'):
        return {'status':{'CurrentStatus':[1],'PrintInfo':{'Status':stage,'TaskId':task}},'attributes':{'Capabilities':['PRINT_CONTROL']}}

    def test_start_requires_confirmation_and_sends_exact_filename(self):
        with self.assertRaises(ValueError):printing.start_print(self.p,self.entry)
        self.assertEqual(FakeSDCP.commands,[])
        printing.start_print(self.p,self.entry,confirmed=True)
        self.assertEqual(FakeSDCP.commands,[(128,{'Filename':'/local/sample.ctb','StartLayer':0})])

    def test_changed_or_cancelled_job_never_starts(self):
        changed={**self.entry,'modified':100}
        with self.assertRaisesRegex(RuntimeError,'changed'):
            printing.start_print(self.p,changed,confirmed=True)
        cancel=threading.Event();cancel.set()
        with self.assertRaises(core.Cancelled):printing.start_print(self.p,self.entry,confirmed=True,cancel=cancel)
        self.assertEqual(FakeSDCP.commands,[])

    def test_pause_resume_stop_validate_actual_state(self):
        with patch.object(core,'status_snapshot',return_value=self.active()):
            printing.control_print(self.p,'pause',expected_task='job')
            with self.assertRaises(RuntimeError):printing.control_print(self.p,'resume')
            with self.assertRaises(ValueError):printing.control_print(self.p,'stop')
            printing.control_print(self.p,'stop',confirmed=True,expected_task='job')
        with patch.object(core,'status_snapshot',return_value=self.active(6)):
            printing.control_print(self.p,'resume',expected_task='job')
            with self.assertRaises(RuntimeError):printing.control_print(self.p,'pause')
        self.assertEqual([c[0] for c in FakeSDCP.commands],[129,130,131])

    def test_idle_or_changed_active_job_rejects_controls(self):
        with self.assertRaises(RuntimeError):printing.control_print(self.p,'stop',confirmed=True)
        with patch.object(core,'status_snapshot',return_value=self.active(task='new-job')):
            with self.assertRaisesRegex(RuntimeError,'changed'):
                printing.control_print(self.p,'stop',confirmed=True,expected_task='old-job')
        self.assertEqual(FakeSDCP.commands,[])

    def test_timelapse_is_the_only_settings_command(self):
        printing.set_timelapse(self.p,True)
        self.assertEqual(FakeSDCP.commands,[(387,{'Enable':1})])
        with self.assertRaises(ValueError):printing.set_timelapse(self.p,1)
        self.assertNotIn(135,core.ALLOWED_COMMANDS)

    def test_upload_must_complete_before_start(self):
        order=[]
        with patch.object(core,'upload',side_effect=lambda *a,**k:order.append('upload')),\
             patch.object(printing,'start_print',side_effect=lambda *a,**k:order.append('start')):
            printing.prepare_and_print(self.p,source='sample.ctb',confirmed=True)
        self.assertEqual(order,['upload','start'])

    def test_failed_upload_or_unconfirmed_job_never_starts(self):
        with patch.object(core,'upload',side_effect=IOError('upload failed')),patch.object(printing,'start_print') as start:
            with self.assertRaises(IOError):printing.prepare_and_print(self.p,source='sample.ctb',confirmed=True)
            with self.assertRaises(ValueError):printing.prepare_and_print(self.p,source='sample.ctb')
            start.assert_not_called()

    def test_usb_name_conflict_requires_matching_contents(self):
        usb={**self.entry,'volume':'usb','path':'/usb/sample.ctb'}
        with patch.object(printing,'remote_hash',side_effect=['internal','different']):
            with self.assertRaises(FileExistsError):printing.prepare_and_print(self.p,entry=usb,confirmed=True)
        self.assertEqual(FakeSDCP.commands,[])

    def test_printer_without_control_capability_rejected(self):
        with patch.object(core,'ensure_idle',return_value={'status':{'CurrentStatus':[0]},'attributes':{'Capabilities':[]}}):
            with self.assertRaisesRegex(RuntimeError,'support'):printing.start_print(self.p,self.entry,confirmed=True)
        self.assertEqual(FakeSDCP.commands,[])


if __name__=='__main__':unittest.main()
