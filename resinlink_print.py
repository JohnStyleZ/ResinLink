"""Validated print controls for the firmware's registered SDCP LAN commands."""
from pathlib import Path
import math
import json
from datetime import datetime, timezone

import resinlink_core as core
from resinlink_storage import copy_storage, remote_hash

# Names recovered from the firmware's legacy Cmd 135 parser. Its LAN routing
# is unverified; these are deliberately excluded from the normal command list.
PARAMETERS = {
    'BottomExposureTime': ('Bottom exposure (seconds)', 0.001, 1000, False),
    'BottomLayer': ('Bottom layers', 1, 100, True),
    'BottomRestTimeAfterDrop': ('Bottom rest after drop (seconds)', 0, 300, False),
    'BottomResetTimeBeforeLift': ('Bottom rest before lift (seconds)', 0, 300, False),
    'NormalExposureTime': ('Normal exposure (seconds)', 0.001, 300, False),
    'NormalRestTimeAfterDrop': ('Normal rest after drop (seconds)', 0, 300, False),
    'NormalResetTimeBeforeLift': ('Normal rest before lift (seconds)', 0, 300, False),
    'TransitionLayer': ('Transition layers', 0, 100, True),
    'LightOffTime': ('Light off time (seconds)', 0, 300, False),
}


def reported_parameters(snapshot):
    """Only report explicit live fields; never substitute slice defaults."""
    status = snapshot.get('status', {})
    scopes = [status]
    for name in ('PrintInfo', 'PrintParams', 'PrintParameters'):
        scope = status.get(name)
        if isinstance(scope, dict):
            scopes.append(scope)
    result = {}
    for scope in scopes:
        for key in PARAMETERS:
            if key in scope:
                try:
                    result.update(validate_parameters({key: scope[key]}))
                except ValueError:
                    pass
    return result


def validate_parameters(values):
    if not isinstance(values, dict) or not values:
        raise ValueError('Select at least one parameter.')
    result = {}
    for key, value in values.items():
        if key not in PARAMETERS:
            raise ValueError('Unmapped parameter: '+str(key))
        _, low, high, integer = PARAMETERS[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError('Invalid value for '+key)
        if not low <= value <= high or (integer and int(value) != value):
            raise ValueError('Value outside allowed range for '+key)
        result[key] = int(value) if integer else float(value)
    return result


def test_parameters(printer, values, log_path, *, confirmed=False, expected_task=None):
    if not confirmed:
        raise ValueError('Review the experimental parameter payload first.')
    payload = validate_parameters(values)
    record = {'time': datetime.now(timezone.utc).isoformat(), 'ip': printer.ip,
              'firmware': printer.firmware, 'command': 135, 'payload': payload,
              'verified': False, 'outcome': 'not sent'}
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Confirm a writable diagnostic destination before touching the printer.
    with path.open('a', encoding='utf-8') as log:
        log.write(json.dumps(dict(record, outcome='requested'))+'\n')
        log.flush()
        try:
            snapshot = core.status_snapshot(printer)
            require_print_control(printer, snapshot)
            active, phase = print_state(snapshot)
            info = snapshot.get('status', {}).get('PrintInfo', {})
            if not active or phase is None or phase in (7, 8, 9):
                raise RuntimeError('Wait until the printer loads an active print job.')
            if not expected_task or info.get('TaskId') != expected_task:
                raise RuntimeError('The active job changed or cannot be identified. Reopen print settings.')
            with core.SDCP(printer, timeout=5) as client:
                response = client.request(135, payload, experimental_parameters=True)
            record.update(outcome='Acknowledged; verify every selected value on the touchscreen.', response=response)
        except Exception as exc:
            record.update(outcome='Unconfirmed: '+str(exc)+ ' Check touchscreen before retrying.')
        log.write(json.dumps(record)+'\n')
    return record


def print_state(snapshot):
    status=snapshot.get('status',{})
    current=status.get('CurrentStatus')
    codes=current if isinstance(current,list) else [current]
    return 1 in codes,status.get('PrintInfo',{}).get('Status')


def require_print_control(printer,snapshot):
    if not printer.resin:
        raise ValueError('Print control currently supports SDCP resin printers only.')
    capabilities=snapshot.get('attributes',{}).get('Capabilities')
    if capabilities is not None and 'PRINT_CONTROL' not in capabilities:
        raise RuntimeError('Printer does not report print-control support.')


def start_print(printer,entry,confirmed=False,cancel=None):
    if not confirmed:
        raise ValueError('Review and confirm the print job before starting it.')
    snapshot=core.ensure_idle(printer)
    require_print_control(printer,snapshot)
    name=core.slice_name(entry['name'])
    if entry.get('volume','internal')!='internal' or entry.get('directory',''):
        raise ValueError('Prepare this job in Internal storage before starting it.')
    if entry.get('path')!='/local/'+name:
        raise ValueError('Invalid printer job path.')
    files,error=core.list_files(printer)
    current=next((f for f in files if f['name']==name and not f.get('is_dir')),None)
    if current is None:
        raise FileNotFoundError('This job no longer appears on the printer.')
    for key in ('size','modified'):
        if entry.get(key) is not None and current.get(key)!=entry[key]:
            raise RuntimeError('The selected job changed. Refresh and review it again.')
    with core.SDCP(printer) as client:
        core.check_cancel(cancel)
        client.request(128,{'Filename':'/local/'+name,'StartLayer':0})
    return {'name':name,'printer':printer.ip,'status':'Start accepted; watch live status'}


def control_print(printer,action,confirmed=False,expected_task=None):
    snapshot=core.status_snapshot(printer)
    require_print_control(printer,snapshot)
    printing,substatus=print_state(snapshot)
    if not printing:
        raise RuntimeError('Printer is not reporting an active print.')
    info=snapshot['status'].get('PrintInfo',{})
    if expected_task and info.get('TaskId')!=expected_task:
        raise RuntimeError('The active job changed. Review the current job before controlling it.')
    if action=='pause':
        if substatus in {5,6,7,8,9}:
            raise RuntimeError('This print is already paused, pausing, stopping or finished.')
        command=129
    elif action=='resume':
        if substatus!=6:
            raise RuntimeError('Printer is not paused yet.')
        command=131
    elif action=='stop':
        if not confirmed:
            raise ValueError('Confirm stopping the current print first.')
        if substatus in {7,8,9}:
            raise RuntimeError('This print is already stopping or finished.')
        command=130
    else:
        raise ValueError('Unknown print action.')
    with core.SDCP(printer) as client:
        client.request(command,{})
    return {'action':action,'status':'Command accepted; watch live status'}


def set_timelapse(printer,enabled):
    if not isinstance(enabled,bool):
        raise ValueError('Timelapse must be enabled or disabled.')
    snapshot=core.ensure_idle(printer)
    if snapshot['attributes'].get('CameraStatus')==0:
        raise RuntimeError('Printer reports no connected camera.')
    with core.SDCP(printer) as client:
        client.request(387,{'Enable':1 if enabled else 0})
    return {'timelapse':enabled,'status':'Setting accepted'}


def prepare_and_print(printer,entry=None,source=None,staging=None,confirmed=False,
                      progress=lambda *args:None,cancel=None):
    if not confirmed:
        raise ValueError('Review and confirm this job before preparing it.')
    core.ensure_idle(printer)
    core.check_cancel(cancel)
    if source is not None:
        path=Path(source)
        core.upload(printer,path,progress=progress,cancel=cancel)
        files,_=core.list_files(printer)
        entry=next((f for f in files if f['name']==path.name),None)
        if not entry:
            raise RuntimeError('Uploaded job could not be found. Print was not started.')
    elif entry is not None and entry.get('volume','internal')=='usb':
        internal,_=core.list_files(printer)
        existing=next((f for f in internal if f['name'].casefold()==entry['name'].casefold()),None)
        if existing:
            if not existing.get('downloadable') or not entry.get('downloadable') or remote_hash(printer,existing,cancel)!=remote_hash(printer,entry,cancel):
                raise FileExistsError('Internal contains a different file with this name. Print was not started.')
        else:
            copy_storage(printer,entry,'internal',staging=staging,progress=progress,cancel=cancel)
        internal,_=core.list_files(printer)
        entry=next(f for f in internal if f['name'].casefold()==entry['name'].casefold())
    if entry is None:
        raise ValueError('Choose a PC or printer slice first.')
    core.check_cancel(cancel)
    progress(1,1,'Starting '+entry['name'])
    return start_print(printer,entry,confirmed=True,cancel=cancel)
