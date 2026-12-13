"""One-at-a-time persistent file transfer queue, independent of the desktop UI."""
import json
import threading
import time
import uuid
from pathlib import Path

from resinlink_core import Cancelled, Printer, delete_files, download, relay, upload
from resinlink_storage import copy_storage, rename_remote
from resinlink_print import prepare_and_print


class TransferQueue:
    def __init__(self, data_dir, callback, credentials=None):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / 'transfers.json'
        self.callback = callback
        self.credentials = credentials or (lambda board: None)
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.cancel = threading.Event()
        self.active = None
        self.jobs = []
        try:
            self.jobs = json.loads(self.path.read_text(encoding='utf-8'))
            for job in self.jobs:
                if job['status'] in {'Queued', 'Running'}:
                    job['status'] = 'Interrupted'
                    job['detail'] = 'App closed before completion. Retry to resume downloads.'
        except (OSError, ValueError, KeyError, TypeError):
            self.jobs = []
        self.worker = threading.Thread(target=self.loop, daemon=True, name='transfer-queue')
        self.worker.start()

    def snapshot(self):
        with self.lock:
            return json.loads(json.dumps(self.jobs))

    def save(self):
        with self.lock:
            temporary = self.path.with_suffix('.tmp')
            temporary.write_text(json.dumps(self.jobs, indent=2), encoding='utf-8')
            temporary.replace(self.path)

    def emit(self):
        self.callback(self.snapshot())

    def add(self, kind, name, source, target, **payload):
        job = {'id': uuid.uuid4().hex, 'kind': kind, 'name': name, 'source': source, 'target': target,
               'status': 'Queued', 'percent': 0, 'detail': '', 'created': int(time.time()), 'payload': payload}
        with self.lock:
            self.jobs.append(job)
            self.save()
        self.emit()
        self.wake.set()
        return job['id']

    def retry(self, ids):
        with self.lock:
            for job in self.jobs:
                if job['id'] in ids and job['status'] in {'Failed', 'Cancelled', 'Interrupted'}:
                    job.update(status='Queued', detail='', percent=0)
            self.save()
        self.emit()
        self.wake.set()

    def cancel_jobs(self, ids):
        with self.lock:
            for job in self.jobs:
                if job['id'] not in ids:
                    continue
                if job['status'] == 'Queued':
                    job.update(status='Cancelled', detail='Cancelled before starting')
                elif job['status'] == 'Running':
                    self.cancel.set()
            self.save()
        self.emit()

    def clear_finished(self):
        with self.lock:
            self.jobs = [j for j in self.jobs if j['status'] not in {'Completed', 'Cancelled'}]
            self.save()
        self.emit()

    def loop(self):
        while not self.stop.is_set():
            self.wake.wait(0.5)
            self.wake.clear()
            while not self.stop.is_set():
                with self.lock:
                    job = next((j for j in self.jobs if j['status'] == 'Queued'), None)
                    if not job:
                        break
                    self.active = job['id']
                    self.cancel.clear()
                    job.update(status='Running', detail='Connecting…')
                    self.save()
                self.emit()
                last_progress = 0
                def progress(done, total, name):
                    nonlocal last_progress
                    now = time.monotonic()
                    if now - last_progress >= 0.15 or done == total:
                        with self.lock:
                            job.update(percent=round(done / max(total, 1) * 100), detail=f'{done / 1048576:.1f} / {total / 1048576:.1f} MiB')
                        last_progress = now
                        self.emit()
                try:
                    args = job['payload']
                    kind = job['kind']
                    if kind == 'Download':
                        result = download(Printer(**args['printer']), args['file'], Path(args['folder']), progress, self.cancel)
                    elif kind == 'Upload':
                        result = upload(Printer(**args['printer']), Path(args['path']), progress=progress, cancel=self.cancel)
                    elif kind == 'Relay':
                        result = relay(Printer(**args['printer']), Printer(**args['destination']), args['file'], self.data_dir / 'Relay copies', progress, self.cancel)
                    elif kind == 'Delete':
                        result = delete_files(Printer(**args['printer']), args['files'])
                    elif kind in {'Copy storage', 'Move storage'}:
                        printer = Printer(**args['printer'])
                        credentials = self.credentials(printer.board)
                        if credentials is None and args['destination_volume'] == 'usb':
                            raise RuntimeError('Enter printer console credentials before retrying this operation.')
                        result = copy_storage(printer, args['file'], args['destination_volume'], credentials,
                                              kind == 'Move storage', progress, self.cancel, self.data_dir / 'Storage copies')
                    elif kind == 'Rename':
                        printer=Printer(**args['printer'])
                        result=rename_remote(printer,args['file'],args['new_name'],self.data_dir/'Rename backups',
                                             self.credentials(printer.board),progress,self.cancel)
                    elif kind in {'Print','Upload & print'}:
                        result=prepare_and_print(Printer(**args['printer']),entry=args.get('file'),source=args.get('path'),
                            staging=self.data_dir/'Job copies',confirmed=True,progress=progress,cancel=self.cancel)
                    else:
                        raise ValueError('Unknown queue operation')
                    with self.lock:
                        job.update(status='Completed', percent=100, detail='Done' if result is None else str(result))
                except Cancelled as exc:
                    with self.lock:
                        job.update(status='Cancelled', detail=str(exc))
                except Exception as exc:
                    with self.lock:
                        job.update(status='Failed', detail=str(exc))
                finally:
                    with self.lock:
                        self.active = None
                        self.save()
                    self.emit()

    def shutdown(self):
        self.stop.set()
        self.cancel.set()
        self.wake.set()
