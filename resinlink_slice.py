"""CTB v5 settings edits through the separately distributed UVtools engine.

Only a private working copy is given to the writer. Layer positions, image
payloads and all unselected layer fields are restored/verified byte for byte.
"""
import hashlib
import math
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

FIELDS = {
    'ExposureTime': ('Normal exposure (s)', .01, 300, False),
    'BottomExposureTime': ('Bottom exposure (s)', .01, 1000, False),
    'BottomLayerCount': ('Bottom layers', 1, 100, True),
    'TransitionLayerCount': ('Transition layers', 0, 100, True),
    'WaitTimeBeforeCure': ('Normal rest before exposure (s)', 0, 300, False),
    'BottomWaitTimeBeforeCure': ('Bottom rest before exposure (s)', 0, 300, False),
    'WaitTimeAfterCure': ('Normal rest after exposure (s)', 0, 300, False),
    'BottomWaitTimeAfterCure': ('Bottom rest after exposure (s)', 0, 300, False),
}
EXPOSURE_FIELDS = {'ExposureTime', 'BottomExposureTime', 'BottomLayerCount', 'TransitionLayerCount'}


def engine_path():
    if os.environ.get('RESINLINK_UVTOOLS'):
        path = Path(os.environ['RESINLINK_UVTOOLS'])
    else:
        base = Path(sys.executable).parent if getattr(sys, 'frozen', False) else Path(__file__).parent
        name = 'UVtoolsCmd.exe' if sys.platform == 'win32' else 'UVtoolsCmd'
        path = base / 'engines' / 'uvtools' / name
        if not path.is_file() and sys.platform != 'win32':
            installed = shutil.which(name)
            if installed:
                path = Path(installed)
    if not path.is_file():
        raise FileNotFoundError('UVtoolsCmd is missing. Install UVtools or set RESINLINK_UVTOOLS to its executable.')
    return path.resolve()


def run_engine(*args):
    result = subprocess.run([str(engine_path()), *map(str, args)], capture_output=True,
                            encoding='utf-8', errors='replace', timeout=120,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise RuntimeError('Slice engine failed: '+(result.stderr or result.stdout)[-1800:])
    return result.stdout


def parse_properties(text):
    values = {}
    for line in text.splitlines():
        name, sep, raw = line.partition(': ')
        if not sep or not name.replace('_', '').isalnum():
            continue
        try:
            value = raw == 'True' if raw in ('True', 'False') else float(raw)
        except ValueError:
            continue
        if isinstance(value, float) and not math.isfinite(value):
            continue
        if name in values and values[name] != value:
            raise ValueError('Conflicting settings readback: '+name)
        values[name] = value
    return values


def check_container(path):
    path = Path(path)
    with path.open('rb') as stream:
        header = stream.read(48)
    if (path.suffix.lower() != '.ctb' or len(header) != 48 or
            struct.unpack_from('<3I', header) != (0x12fd0107, 288, 48) or
            struct.unpack_from('<I', header, 16)[0] != 5):
        raise ValueError('This editor currently supports encrypted CTB version 5 only.')
    return header


def inspect_slice(path):
    path = Path(path).resolve()
    check_container(path)
    before = fingerprint(path)
    names = list(FIELDS)+['Version', 'LayerCount', 'LayerPointersOffset', 'LightOffDelay',
                         'BottomLightOffDelay']+['CanUse'+key for key in FIELDS]
    args = ['print-properties', path, '--partial-mode', '--all']
    for name in names:
        args += ['-n', name]
    values = parse_properties(run_engine(*args))
    if values.get('Version') != 5 or not 1 <= values.get('LayerCount', 0) <= 100000:
        raise ValueError('Unsupported or incomplete slice settings.')
    records = layer_records(path, values)
    groups = {'bottom': [], 'normal': []}
    bottom = int(values['BottomLayerCount'])
    normal_start = bottom+int(values['TransitionLayerCount'])
    for i, (_, record) in enumerate(records):
        if i < bottom:
            groups['bottom'].append(record)
        elif i >= normal_start:
            groups['normal'].append(record)
    layer_values = {}
    for key in FIELDS:
        if 'Count' in key:
            continue
        offset = 8 if 'ExposureTime' in key else 76 if 'BeforeCure' in key else 68
        group = groups['bottom' if key.startswith('Bottom') else 'normal']
        numbers = [struct.unpack_from('<f', record, offset)[0] for record in group]
        if any(not math.isfinite(number) or number < 0 for number in numbers):
            raise ValueError('Invalid per-layer settings.')
        if numbers:
            layer_values[key] = (min(numbers), max(numbers))
    if fingerprint(path) != before:
        raise RuntimeError('File changed while reading settings. Reopen the editor.')
    return {'path': str(path), 'values': values, 'layer_values': layer_values,
            'fingerprint': before}


def layer_records(path, values):
    size = Path(path).stat().st_size
    count = int(values['LayerCount']); table = int(values['LayerPointersOffset'])
    if table < 336 or table+count*16 > size:
        raise ValueError('Invalid layer pointer table.')
    result = []
    with Path(path).open('rb') as stream:
        stream.seek(table); pointers = stream.read(count*16)
        for i in range(count):
            offset, page, length, _ = struct.unpack_from('<4I', pointers, i*16)
            offset += page*(1 << 32)
            if length != 88 or offset < table+count*16 or offset+88 > size:
                raise ValueError('Unsupported layer metadata layout.')
            stream.seek(offset); record = stream.read(88)
            if struct.unpack_from('<I', record)[0] != 88:
                raise ValueError('Invalid layer record.')
            result.append((offset, record))
    spans = sorted((offset, offset+88) for offset, _ in result)
    if any(a[1] > b[0] for a, b in zip(spans, spans[1:])):
        raise ValueError('Overlapping layer records.')
    return result


def fingerprint(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def validate_changes(changes, info):
    if not changes:
        raise ValueError('Select at least one setting to change.')
    result = {}
    for key, value in changes.items():
        if key not in FIELDS or not info['values'].get('CanUse'+key):
            raise ValueError('Unsupported setting: '+str(key))
        _, low, high, integer = FIELDS[key]
        if (isinstance(value, bool) or not isinstance(value, (int, float)) or
                not math.isfinite(value) or not low <= value <= high or
                (integer and int(value) != value)):
            raise ValueError('Invalid value for '+key)
        result[key] = int(value) if integer else round(value, 2)
    bottom = result.get('BottomLayerCount', info['values']['BottomLayerCount'])
    transition = result.get('TransitionLayerCount', info['values']['TransitionLayerCount'])
    if bottom+transition >= info['values']['LayerCount']:
        raise ValueError('Keep at least one normal layer after bottom and transition layers.')
    return result


def save_modified_slice(info, changes, destination):
    source = Path(info['path']); destination = Path(destination).resolve()
    changes = validate_changes(changes, info)
    if destination.suffix.lower() != '.ctb' or destination.exists() or destination == source.resolve():
        raise FileExistsError('Choose a new .ctb filename. Existing files are never overwritten.')
    if fingerprint(source) != info['fingerprint']:
        raise RuntimeError('Source file changed. Reopen the editor.')
    # Temporary directory on destination volume allows publishing only a verified file.
    with tempfile.TemporaryDirectory(prefix='.resinlink-edit-', dir=destination.parent) as folder:
        candidate = Path(folder) / 'candidate.ctb'
        shutil.copyfile(source, candidate)
        args = ['set-properties', candidate]+[f'{key}={value}' for key, value in changes.items()]
        # Metadata-only edits need the partial writer. Independently verify its output.
        run_engine(*args, 'RequireFullEncode=False')
        original_records = layer_records(source, info['values'])
        if source.stat().st_size != candidate.stat().st_size:
            raise RuntimeError('Writer changed the slice layout; edited copy was not saved.')
        allowed = [(48, 336)]
        with candidate.open('r+b') as stream:
            for i, (offset, original) in enumerate(original_records):
                stream.seek(offset); generated = stream.read(88)
                record = bytearray(original)
                offsets = []
                if EXPOSURE_FIELDS.intersection(changes):
                    offsets.append(8)
                bottom = changes.get('BottomLayerCount', info['values']['BottomLayerCount'])
                prefix = 'Bottom' if i < bottom else ''
                for suffix, field_offset in (('WaitTimeBeforeCure', 76), ('WaitTimeAfterCure', 68)):
                    if prefix+suffix in changes:
                        # Explicit group value also handles files whose layer values differ
                        # from their global defaults, even when the default was unchanged.
                        struct.pack_into('<f', record, field_offset, changes[prefix+suffix])
                        offsets.append(field_offset)
                for field_offset in offsets:
                    if field_offset == 8:
                        record[8:12] = generated[8:12]
                    allowed.append((offset+field_offset, offset+field_offset+4))
                stream.seek(offset); stream.write(record)
        verify_unchanged(source, candidate, allowed)
        after = inspect_slice(candidate)
        if any(after['values'][key] != info['values'][key]
               for key in ('LayerCount', 'LayerPointersOffset', 'Version')):
            raise RuntimeError('Slice layout changed; copy was not saved.')
        for key, value in changes.items():
            observed = after['layer_values'].get(key) if 'WaitTime' in key else None
            verified = (all(math.isclose(number, value, abs_tol=.005) for number in observed)
                        if observed else math.isclose(after['values'].get(key, float('nan')), value, abs_tol=.005))
            if not verified:
                raise RuntimeError('Saved setting did not match: '+key)
        if EXPOSURE_FIELDS.intersection(changes):
            for key in ('ExposureTime', 'BottomExposureTime'):
                expected = after['values'][key]
                if any(not math.isclose(value, expected, abs_tol=.005)
                       for value in after['layer_values'].get(key, ())):
                    raise RuntimeError('Per-layer exposure verification failed; copy was not saved.')
        if fingerprint(source) != info['fingerprint']:
            raise RuntimeError('Source changed during editing. No output published.')
        # Exclusive creation protects files created after the dialog was opened.
        try:
            with destination.open('xb') as output, candidate.open('rb') as input_file:
                shutil.copyfileobj(input_file, output, 1024*1024)
        except FileExistsError:
            raise
        except Exception:
            destination.unlink(missing_ok=True)
            raise
    return {'path': str(destination), 'settings': changes,
            'status': 'Saved verified copy; all layer images and Z positions preserved.'}


def verify_unchanged(source, candidate, allowed):
    intervals = sorted(allowed)
    position = 0
    with Path(source).open('rb') as a, Path(candidate).open('rb') as b:
        for low, high in intervals+[(Path(source).stat().st_size, Path(source).stat().st_size)]:
            if low < position:
                raise ValueError('Overlapping editable metadata.')
            remaining = low-position
            while remaining:
                count = min(remaining, 1024*1024)
                if a.read(count) != b.read(count):
                    raise RuntimeError('Non-setting bytes changed; edited copy was not saved.')
                remaining -= count
            a.seek(high); b.seek(high); position = high
