"""Authenticated storage copies, restricted to slice files on configured volumes."""
import hashlib
import re
import shlex
import time
import uuid
from pathlib import Path

import resinlink_core as core


class PrinterConsole:
    """One normal console login. Credentials are supplied in memory, never persisted."""
    def __init__(self, printer, credentials):
        self.printer, self.credentials = printer, credentials
        self.connection = None

    def __enter__(self):
        import telnetlib
        username, password = self.credentials
        if any(c in username + password for c in '\r\n\x00'):
            raise ValueError('Console credentials contain unsupported characters.')
        self.connection = telnetlib.Telnet(core.private_ip(self.printer.ip), 23, 4)
        try:
            banner = self.connection.read_until(b'login:', 4)
            if b'login:' not in banner:
                raise RuntimeError('Printer did not present a console login.')
            self.connection.write(username.encode('utf-8') + b'\n')
            reply = self.connection.read_until(b'Password:', 3)
            if b'Password:' in reply:
                self.connection.write(password.encode('utf-8') + b'\n')
            self.run('printf RESINLINK_READY', timeout=5)
        except Exception:
            self.connection.close()
            raise RuntimeError('Console login failed. Check the printer console username and password.') from None
        return self

    def __exit__(self, *args):
        if self.connection:
            try:
                self.connection.write(b'exit\n')
            finally:
                self.connection.close()

    def run(self, command, timeout=600, cancel=None):
        marker = 'RL_' + uuid.uuid4().hex
        wrapped = f"( {command} ); printf '\\n{marker}:%d\\n' \"$?\"\n"
        self.connection.write(wrapped.encode('utf-8'))
        output = bytearray()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if cancel and cancel.is_set():
                self.connection.write(b'\x03')
                raise core.Cancelled('Cancelled. Source is preserved; check the destination for a partial copy.')
            output.extend(self.connection.read_until((marker + ':').encode(), 0.3))
            match = re.search(rb'(?:\r?\n)' + marker.encode() + rb':(\d+)(?:\r?\n)', output)
            if match:
                if int(match[1]) != 0:
                    raise RuntimeError('Printer file operation failed; source was preserved. Destination may already exist or USB may be read-only.')
                return bytes(output[:match.start()])
            if len(output) > 65536:
                raise RuntimeError('Unexpected console response.')
        raise TimeoutError('Printer file operation timed out. Source is preserved; inspect the destination before retrying.')


def remote_hash(printer, entry, cancel=None, progress=lambda *args: None):
    total = int(entry['size'])
    url = core.remote_url(printer, entry['name'], entry.get('volume', 'internal'), entry.get('directory', ''))
    digest, done = hashlib.sha256(), 0
    with core.http_session() as session:
        with session.get(url, headers={'Range': f'bytes=0-{total-1}'}, stream=True,
                         timeout=(4, 15), allow_redirects=False) as response:
            if response.status_code != 206 or response.headers.get('Content-Range') != f'bytes 0-{total-1}/{total}':
                raise IOError('Cannot verify remote copy size.')
            if response.headers.get('Etag') != f'"{entry["modified"]}.{total}"':
                raise IOError('File changed during copy verification.')
            for block in response.iter_content(256 * 1024):
                core.check_cancel(cancel)
                digest.update(block)
                done += len(block)
                progress(done, total, entry['name'])
    if done != total:
        raise IOError('Incomplete verification read.')
    return digest.hexdigest()


def copy_storage(printer, entry, destination_volume, credentials=None, move=False,
                 progress=lambda *args: None, cancel=None, staging=None):
    """Copy on the printer, compare both contents over HTTP, then optionally delete."""
    source_volume = entry.get('volume', 'internal')
    if source_volume == destination_volume:
        raise ValueError('Choose the other printer storage.')
    core.ensure_idle(printer)
    name = core.slice_name(entry['name'])
    source_directory = core.relative_dir(entry.get('directory', ''))
    source_root, destination_root = core.volume_root(printer, source_volume), core.volume_root(printer, destination_volume)
    if not source_root or not destination_root:
        raise ValueError('Configure both verified storage folders before copying.')
    current, error = core.list_files(printer, source_volume, source_directory)
    source = next((f for f in current if f['name'] == name), None)
    if error or not source or not source.get('downloadable'):
        raise ValueError('Source is not available for verification.')
    if any(source.get(k) != entry.get(k) for k in ('size', 'modified')):
        raise ValueError('Source file changed. Refresh the file list.')
    destination_files, error = core.list_files(printer, destination_volume)
    if error:
        raise RuntimeError(error)
    if any(f['name'].casefold() == name.casefold() for f in destination_files):
        raise FileExistsError('Destination already contains this filename. Nothing was changed.')
    source_path = source_root + source_directory + name
    destination_path = destination_root + name
    core.check_cancel(cancel)
    if destination_volume == 'internal':
        if staging is None:
            raise ValueError('A PC staging folder is required for USB-to-internal transfers.')
        folder = Path(staging) / uuid.uuid4().hex
        folder.mkdir(parents=True, exist_ok=False)
        local = core.download(printer, source, folder,
            lambda n,total,text: progress(n,total*3,text), cancel)
        core.upload(printer, local, progress=lambda n,total,text: progress(total+n,total*3,text), cancel=cancel)
        copied_files, _ = core.list_files(printer)
        copied = next((f for f in copied_files if f['name'] == name), None)
        if not copied or copied.get('size') != source['size']:
            raise IOError('Destination verification failed. USB source was preserved.')
        digest = remote_hash(printer,copied,cancel,lambda n,total,text: progress(total*2+n,total*3,'Verifying '+text))
        if digest != core.hash_file(local, cancel=cancel):
            raise IOError('Copied contents differ. USB source was preserved.')
        if move:
            core.check_cancel(cancel)
            core.delete_files(printer,[source])
        return {'name':name,'destination':'internal','sha256':digest,'source_deleted':bool(move),'pc_copy':str(local)}
    if credentials is None:
        raise RuntimeError('Copying to USB requires the printer console login.')
    progress(0, source['size'] * 2, 'Copying ' + name)
    # Shell noclobber uses exclusive creation; it cannot replace an existing file.
    # All paths are constructed from validated volume roots and slice basenames.
    command = f'set -C; cat < {shlex.quote(source_path)} > {shlex.quote(destination_path)}'
    with PrinterConsole(printer, credentials) as console:
        console.run(command, cancel=cancel)
    core.check_cancel(cancel)
    destination_files, _ = core.list_files(printer, destination_volume)
    copied = next((f for f in destination_files if f['name'] == name), None)
    if not copied or copied.get('size') != source['size']:
        raise IOError('Destination verification failed. Original source was preserved.')
    source_digest = remote_hash(printer, source, cancel, lambda n, total, text: progress(n, total * 2, 'Verifying source: ' + text))
    destination_digest = remote_hash(printer, copied, cancel, lambda n, total, text: progress(total+n, total * 2, 'Verifying copy: ' + text))
    if source_digest != destination_digest:
        raise IOError('Copied contents differ. Original source was preserved.')
    if move:
        core.check_cancel(cancel)
        core.delete_files(printer, [source])
    return {'name': name, 'destination': destination_volume, 'sha256': destination_digest,
            'operation': 'Moved' if move else 'Copied', 'source_deleted': bool(move)}


def rename_local(path, new_name):
    path=Path(path)
    core.slice_name(new_name)
    if Path(new_name).suffix.lower()!=path.suffix.lower():
        raise ValueError('Keep the same sliced-file extension.')
    if path.is_symlink() or not path.is_file():
        raise ValueError('Choose a regular slice file.')
    target=path.with_name(new_name)
    if str(target)==str(path):
        return target
    if target.exists() and not target.samefile(path):
        raise FileExistsError('A PC file with that name already exists.')
    path.rename(target)
    return target


def rename_remote(printer, entry, new_name, staging, credentials=None,
                  progress=lambda *args:None, cancel=None):
    name=core.slice_name(new_name)
    old=entry['name']
    if Path(name).suffix.lower()!=Path(old).suffix.lower():
        raise ValueError('Keep the same sliced-file extension.')
    if name==old:
        return {'name':name,'status':'unchanged'}
    if name.casefold()==old.casefold():
        raise ValueError('Printer renames must change more than letter case.')
    core.ensure_idle(printer)
    volume=entry.get('volume','internal')
    directory=core.relative_dir(entry.get('directory',''))
    files,error=core.list_files(printer,volume,directory)
    if error:
        raise RuntimeError(error)
    current=next((f for f in files if f['name']==old),None)
    if not current or any(current.get(k)!=entry.get(k) for k in ('size','modified')):
        raise ValueError('Source changed. Refresh before renaming.')
    if any(f['name'].casefold()==name.casefold() for f in files):
        raise FileExistsError('A printer file with that name already exists.')
    if volume=='internal' and not directory:
        folder=Path(staging)/uuid.uuid4().hex
        folder.mkdir(parents=True,exist_ok=False)
        local=core.download(printer,current,folder,lambda n,t,s:progress(n,t*3,'Reading original'),cancel)
        digest=core.hash_file(local,cancel=cancel)
        core.upload(printer,local,remote_name=name,progress=lambda n,t,s:progress(t+n,t*3,'Writing new name'),cancel=cancel)
        fresh,_=core.list_files(printer)
        renamed=next((f for f in fresh if f['name']==name),None)
        if not renamed or renamed.get('size')!=current['size']:
            raise IOError('New name could not be verified. Original was preserved.')
        actual=remote_hash(printer,renamed,cancel,lambda n,t,s:progress(t*2+n,t*3,'Verifying renamed copy'))
        if actual!=digest:
            raise IOError('New copy differs. Original was preserved.')
        core.check_cancel(cancel)
        core.delete_files(printer,[current])
        return {'old_name':old,'new_name':name,'sha256':digest,'pc_backup':str(local)}
    if credentials is None:
        raise RuntimeError('Renaming files on USB or inside printer folders requires the console login.')
    root=core.volume_root(printer,volume)+directory
    before=remote_hash(printer,current,cancel)
    # Copy with exclusive destination creation, verify contents, then remove source
    # through the scoped SDCP delete path. A failed step preserves the old file.
    with PrinterConsole(printer,credentials) as console:
        console.run(f'set -C; cat < {shlex.quote(root+old)} > {shlex.quote(root+name)}',cancel=cancel)
    fresh,_=core.list_files(printer,volume,directory)
    renamed=next((f for f in fresh if f['name']==name),None)
    if not renamed or remote_hash(printer,renamed,cancel)!=before:
        raise IOError('Renamed copy could not be verified. Original was preserved.')
    core.check_cancel(cancel)
    core.delete_files(printer,[current])
    progress(1,1,name)
    return {'old_name':old,'new_name':name,'sha256':before}
