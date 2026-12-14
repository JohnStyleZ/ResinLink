"""SDCP resin-printer networking and verified HTTP transfers for ResinLink."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
import struct
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote, urlsplit

import requests
import websocket

VERSION = '0.7.2-beta.3'
EXTENSIONS = {'.ctb', '.goo'}
KNOWN_STORAGE = '/media/mmcblk0p3/'
KNOWN_USB = '/media/sda1/'
ALLOWED_COMMANDS = {0, 1, 128, 129, 130, 131, 255, 258, 259, 320, 321, 386, 387}
PRIVATE_NETWORKS = [ipaddress.ip_network(n) for n in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')]


class Cancelled(Exception):
    pass


def private_ip(value):
    addr = ipaddress.IPv4Address(value)
    if not any(addr in network for network in PRIVATE_NETWORKS):
        raise ValueError('Enter a private IPv4 address on your LAN.')
    return str(addr)


def safe_name(name):
    if (not isinstance(name, str) or not name or len(name) > 220
            or name != PurePosixPath(name).name or name in {'.', '..'}
            or any(c in name for c in '\\/:<>|?*"')
            or any(ord(c) < 32 for c in name) or name.endswith((' ', '.'))
            or name.split('.')[0].upper() in {'CON', 'PRN', 'AUX', 'NUL', *[f'COM{i}' for i in range(1, 10)], *[f'LPT{i}' for i in range(1, 10)]}):
        raise ValueError(f'Unsupported filename: {name!r}')
    return name


def slice_name(name):
    safe_name(name)
    if Path(name).suffix.lower() not in EXTENSIONS:
        raise ValueError('Choose a sliced .ctb or .goo file.')
    return name


def storage_path(value):
    if not value:
        return ''
    path = PurePosixPath(value)
    if (not value.startswith('/media/') or '..' in path.parts or '?' in value or '#' in value
            or '\\' in value or '%' in value or any(ord(c) < 32 for c in value)):
        raise ValueError('Storage path must be an absolute folder beneath /media/.')
    return str(path).rstrip('/') + '/'


def check_cancel(cancel):
    if cancel and cancel.is_set():
        raise Cancelled('Cancelled. Any partial download can be resumed by retrying.')


def hash_file(path, algorithm='sha256', cancel=None):
    digest = hashlib.new(algorithm)
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            check_cancel(cancel)
            digest.update(block)
    return digest.hexdigest()


def http_session():
    session = requests.Session()
    session.trust_env = False
    return session


@dataclass
class Printer:
    ip: str
    board: str
    brand_id: str
    name: str
    model: str
    firmware: str = ''
    brand: str = 'ELEGOO'
    storage: str = ''
    attributes: dict = field(default_factory=dict)
    usb_storage: str = ''

    @property
    def resin(self):
        return any(token in self.model.casefold() for token in ('saturn', 'mars', 'jupiter'))

    @property
    def base(self):
        return f'http://{private_ip(self.ip)}:3030'

    def serializable(self):
        return asdict(self)

    @classmethod
    def from_reply(cls, reply, ip):
        info = reply.get('Data', {})
        if not isinstance(info, dict) or not info.get('MainboardID') or not info.get('MachineName'):
            raise ValueError('Not an SDCP printer discovery response.')
        model = str(info['MachineName'])
        return cls(private_ip(ip), str(info['MainboardID']), str(reply.get('Id', '')),
                   str(info.get('Name') or model), model, str(info.get('FirmwareVersion', '')),
                   str(info.get('BrandName', '')), KNOWN_STORAGE if 'saturn 4 ultra 16k' in model.casefold() else '')


def broadcast_addresses():
    targets = {'255.255.255.255'}
    try:
        import psutil
        for addresses in psutil.net_if_addrs().values():
            for address in addresses:
                if address.family == socket.AF_INET and address.netmask:
                    try:
                        private_ip(address.address)
                        network = ipaddress.ip_network(f'{address.address}/{address.netmask}', strict=False)
                        targets.add(str(network.broadcast_address))
                    except ValueError:
                        pass
    except ImportError:
        pass
    return targets


def discover(known=(), seconds=3.0):
    """Broadcast SDCP discovery on local interfaces; known IPs also receive a unicast."""
    found = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(0.2)
        sock.bind(('', 0))
        targets = broadcast_addresses() | {private_ip(ip) for ip in known}
        for target in targets:
            try:
                sock.sendto(b'M99999', (target, 3000))
            except OSError:
                continue
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                data, source = sock.recvfrom(65535)
                printer = Printer.from_reply(json.loads(data), source[0])
                found[printer.board] = printer
            except (socket.timeout, ValueError, KeyError, TypeError):
                continue
    return list(found.values())


class SDCP:
    def __init__(self, printer, timeout=8):
        self.printer = printer
        self.timeout = timeout
        self.ws = None
        self.latest_status = {}
        self.latest_attributes = {}

    def __enter__(self):
        self.ws = websocket.create_connection(f'ws://{private_ip(self.printer.ip)}:3030/websocket', timeout=self.timeout,
                                               http_no_proxy=[self.printer.ip], enable_multithread=True)
        return self

    def __exit__(self, *args):
        if self.ws:
            self.ws.close(timeout=1)

    def send(self, cmd, data=None, *, experimental_parameters=False):
        if cmd not in ALLOWED_COMMANDS and not (cmd == 135 and experimental_parameters):
            raise ValueError('Command is outside this application’s supported printer controls.')
        rid = uuid.uuid4().hex
        self.ws.send(json.dumps({'Id': self.printer.brand_id, 'Topic': f'sdcp/request/{self.printer.board}',
                                'Data': {'Cmd': cmd, 'Data': data or {}, 'RequestID': rid,
                                         'MainboardID': self.printer.board, 'TimeStamp': int(time.time()), 'From': 0}}))
        return rid

    def receive(self):
        raw = self.ws.recv()
        if raw == 'ping':
            self.ws.send('pong')
            return {}
        if not raw or raw == 'pong':
            return {}
        try:
            result = json.loads(raw)
        except (ValueError, TypeError):
            return {}
        if not isinstance(result, dict):
            return {}
        if isinstance(result.get('Status'), dict):
            self.latest_status = result['Status']
        if isinstance(result.get('Attributes'), dict):
            self.latest_attributes = result['Attributes']
        return result

    def request(self, cmd, data=None, *, experimental_parameters=False):
        rid = self.send(cmd, data, experimental_parameters=experimental_parameters)
        end = time.monotonic() + self.timeout
        while time.monotonic() < end:
            message = self.receive()
            body = message.get('Data', {})
            if isinstance(body, dict) and body.get('RequestID') == rid:
                result = body.get('Data', {})
                if result.get('Ack') != 0:
                    raise RuntimeError(f'Printer rejected command {cmd} (code {result.get("Ack", "missing")}).')
                return result
        raise TimeoutError(f'Printer did not answer command {cmd}.')


def status_snapshot(printer):
    with SDCP(printer, timeout=4) as client:
        client.send(0)
        client.send(1)
        end = time.monotonic() + 5
        while time.monotonic() < end and not (client.latest_status and client.latest_attributes):
            client.receive()
        return {'status': client.latest_status, 'attributes': client.latest_attributes}


def ensure_idle(printer):
    snapshot = status_snapshot(printer)
    current = snapshot['status'].get('CurrentStatus')
    if current is None:
        raise RuntimeError('Could not confirm printer is idle. Try again after reconnecting.')
    codes = current if isinstance(current, list) else [current]
    if any(code != 0 for code in codes):
        raise RuntimeError('Printer is busy. File changes are available when it is idle.')
    return snapshot


def wait_transfer_idle(printer, cancel=None, seconds=15):
    end = time.monotonic() + seconds
    while True:
        check_cancel(cancel)
        snapshot = status_snapshot(printer)
        current = snapshot['status'].get('CurrentStatus')
        codes = current if isinstance(current, list) else [current]
        if codes and all(code == 0 for code in codes):
            return
        if any(code not in (0, 2) for code in codes) or time.monotonic() >= end:
            raise RuntimeError('Printer has not returned to idle after the transfer. File was uploaded; refresh before continuing.')
        time.sleep(0.5)


class FileDirectory(HTMLParser):
    def __init__(self):
        super().__init__()
        self.entries = {}
        self.row = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'tr':
            self.row = {'numbers': []}
        if self.row is not None:
            if tag == 'a' and 'href' in attrs:
                self.row['name'] = unquote(attrs['href'])
            if tag == 'td' and 'name' in attrs:
                try:
                    self.row['numbers'].append(int(attrs['name']))
                except ValueError:
                    pass

    def handle_endtag(self, tag):
        if tag != 'tr' or self.row is None:
            return
        name = self.row.get('name', '')
        nums = self.row['numbers']
        try:
            slice_name(name)
            if len(nums) == 2 and nums[1] > 0:
                if name.casefold() in {key.casefold() for key in self.entries}:
                    raise ValueError('Duplicate filenames in remote listing.')
                self.entries[name] = {'size': nums[1], 'modified': nums[0]}
        except ValueError:
            pass
        self.row = None


def volume_root(printer, volume='internal'):
    if volume == 'internal':
        return storage_path(printer.storage)
    if volume == 'usb':
        return storage_path(printer.usb_storage or (KNOWN_USB if 'saturn 4 ultra 16k' in printer.model.casefold() else ''))
    raise ValueError('Unknown printer storage.')


def relative_dir(directory=''):
    if not directory:
        return ''
    if directory.startswith('/'):
        raise ValueError('Folder must be relative to the selected storage.')
    parts = directory.rstrip('/').split('/')
    for part in parts:
        safe_name(part)
    return '/'.join(parts) + '/'


def protocol_root(volume):
    if volume not in {'internal', 'usb'}:
        raise ValueError('Unknown printer storage.')
    return '/local/' if volume == 'internal' else '/usb/'


def http_inventory(printer, volume='internal', directory=''):
    root = volume_root(printer, volume)
    if not root:
        return {}
    with http_session() as session:
        with session.get(printer.base + root + quote(relative_dir(directory), safe='/'), timeout=(4, 8), stream=True, allow_redirects=False) as response:
            if response.status_code != 200:
                raise RuntimeError(f'File storage is unavailable (HTTP {response.status_code}).')
            content = bytearray()
            for block in response.iter_content(65536):
                content.extend(block)
                if len(content) > 4 * 1024 * 1024:
                    raise ValueError('Remote listing is unexpectedly large.')
    parser = FileDirectory()
    parser.feed(content.decode('utf-8', 'replace'))
    return parser.entries


def list_files(printer, volume='internal', directory=''):
    directory = relative_dir(directory)
    prefix = protocol_root(volume) + directory
    with SDCP(printer) as client:
        result = client.request(258, {'Url': prefix})
    files = []
    http_error = ''
    try:
        details = http_inventory(printer, volume, directory)
    except Exception as error:
        details, http_error = {}, str(error)
    for item in result.get('FileList', []):
        path = item.get('name', '')
        if item.get('type') not in (0, 1):
            continue
        normalized = PurePosixPath(path)
        normalized_path = str(normalized)
        if normalized.parent != PurePosixPath(prefix) or '..' in normalized.parts:
            continue
        name = PurePosixPath(path).name
        try:
            safe_name(name) if item['type'] == 0 else slice_name(name)
        except ValueError:
            continue
        entry = {'name': name, 'path': normalized_path, 'volume': volume, 'directory': directory,
                 'is_dir': item['type'] == 0, 'size': None, 'modified': None, 'downloadable': False}
        if name in details:
            entry.update(details[name], downloadable=True)
        files.append(entry)
    return sorted(files, key=lambda f: (not f['is_dir'], f['name'].casefold())), http_error


def remote_url(printer, name, volume='internal', directory=''):
    root = volume_root(printer, volume)
    if not root:
        raise ValueError('This printer has no configured HTTP download folder.')
    return printer.base + root + quote(relative_dir(directory) + slice_name(name), safe='/')


def download(printer, item, folder, progress=lambda *args: None, cancel=None):
    """Resume one download, detect remote changes, and never overwrite local files."""
    name = slice_name(item['name'])
    if not item.get('downloadable') or not item.get('size'):
        raise ValueError('Download support is not available for this file/printer.')
    folder = Path(folder)
    if folder.is_symlink() or folder.is_junction():
        raise ValueError('Destination folder must not be a link.')
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    if target.exists():
        raise FileExistsError(f'{name} already exists. Choose a different destination folder.')
    partial = folder / (name + '.resinlink-part')
    meta = folder / (name + '.resinlink-part.json')
    if any(p.is_symlink() or p.is_junction() for p in (partial, meta)):
        raise ValueError('Partial download must not be a link.')
    url, size = remote_url(printer, name, item.get('volume', 'internal'), item.get('directory', '')), int(item['size'])
    info = {'url': url, 'size': size, 'modified': item['modified']}
    if partial.exists():
        if not meta.exists() or json.loads(meta.read_text(encoding='utf-8')) != info:
            raise ValueError('Existing partial download belongs to a different remote version.')
    else:
        if meta.exists():
            raise ValueError('Orphan download metadata. Choose a new destination folder.')
        with meta.open('x', encoding='utf-8') as out:
            json.dump(info, out)
        partial.touch(exist_ok=False)
    offset = partial.stat().st_size
    if offset > size:
        raise ValueError('Partial download is larger than the remote file.')
    if shutil.disk_usage(folder).free < size - offset + 32 * 1024 * 1024:
        raise IOError('Not enough free disk space for this download.')
    check_cancel(cancel)
    if offset < size:
        with http_session() as session:
            with session.get(url, headers={'Range': f'bytes={offset}-'}, timeout=(5, 15), stream=True, allow_redirects=False) as response:
                if response.status_code != 206 or response.headers.get('Content-Range') != f'bytes {offset}-{size-1}/{size}':
                    raise IOError('Server did not return the requested file range; nothing was appended.')
                expected_etag = f'"{item["modified"]}.{size}"'
                if response.headers.get('Etag') != expected_etag:
                    raise IOError('Remote file changed. Refresh the printer files before retrying.')
                if int(response.headers.get('Content-Length', -1)) != size-offset:
                    raise IOError('Remote content length does not match the file listing.')
                done = offset
                with partial.open('ab') as out:
                    for block in response.iter_content(256 * 1024):
                        check_cancel(cancel)
                        if done + len(block) > size:
                            raise IOError('Server returned more bytes than requested.')
                        out.write(block)
                        done += len(block)
                        progress(done, size, name)
                    out.flush()
                    os.fsync(out.fileno())
    if partial.stat().st_size != size:
        raise IOError('Incomplete download. Retry to resume it.')
    if name.lower().endswith('.ctb'):
        with partial.open('rb') as src:
            magic = src.read(4)
        if len(magic) != 4 or struct.unpack('<I', magic)[0] not in {0x12FD0107, 0x12FD0086}:
            raise ValueError('Unexpected CTB header; partial download retained for inspection.')
    digest = hash_file(partial, cancel=cancel)
    check_cancel(cancel)
    if target.exists():
        raise FileExistsError('A file appeared at the destination; it was not overwritten.')
    partial.rename(target)
    meta.unlink()
    record = {'filename': name, 'source': printer.ip, 'size': size, 'sha256': digest,
              'time': int(time.time()), 'verification': 'Remote size/ETag; local SHA-256'}
    with (folder / 'resinlink-downloads.jsonl').open('a', encoding='utf-8') as log:
        log.write(json.dumps(record) + '\n')
    progress(size, size, name)
    return target


def upload(printer, source, remote_name=None, progress=lambda *args: None, cancel=None):
    """Use SDCP's documented 1 MiB multipart transfer; never replace a remote name."""
    if not printer.resin:
        raise ValueError('Uploads currently support SDCP resin printers only.')
    source = Path(source)
    name = slice_name(remote_name or source.name)
    if not source.is_file() or source.is_symlink():
        raise ValueError('Choose a regular local sliced file.')
    before = source.stat()
    if before.st_size == 0:
        raise ValueError('Cannot upload an empty file.')
    snapshot = ensure_idle(printer)
    supported = snapshot['attributes'].get('SupportFileType', [])
    if supported and Path(name).suffix[1:].upper() not in {str(x).upper().lstrip('.') for x in supported}:
        raise ValueError(f'Printer does not report support for {Path(name).suffix}.')
    files, _ = list_files(printer)
    if name.casefold() in {f['name'].casefold() for f in files}:
        raise FileExistsError(f'{name} already exists on this printer. Rename the PC file first.')
    md5 = hash_file(source, 'md5', cancel)
    transfer_id = uuid.uuid4().hex
    offset = 0
    try:
        with http_session() as session, source.open('rb') as stream:
            while block := stream.read(1024 * 1024):
                check_cancel(cancel)
                data = {'S-File-MD5': md5, 'Check': '1', 'Offset': str(offset),
                        'Uuid': transfer_id, 'TotalSize': str(before.st_size)}
                with session.post(printer.base + '/uploadFile/upload', data=data,
                                  files={'File': (name, block, 'application/octet-stream')},
                                  timeout=(5, 30), allow_redirects=False) as response:
                    response.raise_for_status()
                    result = response.json()
                    if str(result.get('code')) != '000000' or result.get('success') is not True:
                        raise IOError('Printer rejected upload chunk: ' + str(result.get('messages')))
                offset += len(block)
                progress(offset, before.st_size, name)
        after = source.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise IOError('Local source changed during upload; remote result must be checked.')
        # The final accepted chunk may be followed by asynchronous firmware verification.
        for attempt in range(8):
            check_cancel(cancel)
            files, _ = list_files(printer)
            match = next((f for f in files if f['name'] == name), None)
            if match:
                if match['size'] is not None and match['size'] != before.st_size:
                    raise IOError('Uploaded file size differs from the source.')
                wait_transfer_idle(printer, cancel)
                return {'name': name, 'size': before.st_size, 'md5': md5}
            time.sleep(0.5)
        raise IOError('Upload accepted, but file did not appear in the printer inventory.')
    except BaseException:
        try:
            with SDCP(printer, timeout=3) as client:
                client.request(255, {'Uuid': transfer_id, 'FileName': name})
        except Exception:
            pass
        raise


def delete_files(printer, entries):
    ensure_idle(printer)
    paths = []
    for entry in entries:
        name = slice_name(entry['name'])
        volume, directory = entry.get('volume', 'internal'), relative_dir(entry.get('directory', ''))
        current, _ = list_files(printer, volume, directory)
        by_name = {f['name']: f for f in current}
        path = entry.get('path')
        if path != protocol_root(volume) + directory + name:
            raise ValueError('Deletion is restricted to selected slice files within the chosen storage.')
        latest = by_name.get(name)
        if not latest or any(entry.get(key) is not None and latest.get(key) != entry[key] for key in ('size', 'modified')):
            raise RuntimeError(f'{name} changed or disappeared. Refresh files before deleting.')
        paths.append(path)
    with SDCP(printer) as client:
        result = client.request(259, {'FileList': paths})
    if result.get('ErrData'):
        raise RuntimeError('Printer could not delete: ' + ', '.join(result['ErrData']))
    still_there = set()
    for entry in entries:
        remaining, _ = list_files(printer, entry.get('volume', 'internal'), entry.get('directory', ''))
        still_there |= {f['path'] for f in remaining} & set(paths)
    if still_there:
        raise RuntimeError('Some files still appear in the inventory. Refresh before retrying.')


def relay(source, destination, entry, staging, progress=lambda *args: None, cancel=None):
    if source.board == destination.board:
        raise ValueError('Choose a different destination printer.')
    if source.model.casefold() != destination.model.casefold():
        raise ValueError('Printer-to-printer transfers require the same model; sliced jobs are model-specific.')
    files, _ = list_files(destination)
    if entry['name'].casefold() in {f['name'].casefold() for f in files}:
        raise FileExistsError('The destination printer already contains this filename.')
    # Unique stage prevents collisions with stale or interrupted transfers.
    folder = Path(staging) / uuid.uuid4().hex
    folder.mkdir(parents=True, exist_ok=False)
    local = download(source, entry, folder, lambda n, total, name: progress(n, total*2, name), cancel)
    result = upload(destination, local, progress=lambda n, total, name: progress(total+n, total*2, name), cancel=cancel)
    # Retain the verified relay copy as a useful PC backup.
    result['pc_copy'] = str(local)
    return result


def camera_url(printer):
    # Verified on both Saturn 4 Ultra 16K firmwares. The RTSP service accepts
    # viewers directly; repeated Enable calls can exhaust firmware camera slots.
    if 'saturn 4 ultra 16k' in printer.model.casefold():
        return f'rtsp://{private_ip(printer.ip)}:554/video'
    with SDCP(printer) as client:
        result = client.request(386, {'Enable': 1})
    url = result.get('VideoUrl', '')
    parsed = urlsplit(url)
    if parsed.scheme not in {'rtsp', 'http', 'https'} or parsed.hostname != printer.ip:
        raise ValueError('Printer returned an unsupported camera URL.')
    return url


def machine_status(status):
    current = status.get('CurrentStatus')
    if current is None:
        return 'Waiting for status'
    codes = current if isinstance(current, list) else [current]
    names = {0: 'Idle', 1: 'Printing', 2: 'Transferring', 3: 'Exposure test', 4: 'Self-check'}
    active = [names.get(c, f'State {c}') for c in codes if c != 0]
    return ', '.join(active) or 'Idle'
