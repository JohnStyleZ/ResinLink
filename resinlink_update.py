"""GitHub release discovery and verified portable updates."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.parse import urlsplit
import zipfile

import requests

REPOSITORY = 'JohnStyleZ/ResinLink'
API = f'https://api.github.com/repos/{REPOSITORY}/releases'
MAX_DOWNLOAD = 2 * 1024**3
MAX_UNPACKED = 8 * 1024**3
VERSION_RE = re.compile(r'^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$')


class UpdateError(RuntimeError):
    pass


class UpdateCancelled(UpdateError):
    pass


def version_key(value):
    match = VERSION_RE.fullmatch(value)
    if not match:
        return None
    major, minor, patch, pre = match.groups()
    parts = tuple((0, int(x)) if x.isdigit() else (1, x) for x in pre.split('.')) if pre else ()
    return int(major), int(minor), int(patch), int(pre is None), parts


def is_prerelease(value):
    match = VERSION_RE.fullmatch(value)
    return bool(match and match.group(4))


@dataclass(frozen=True)
class Asset:
    name: str
    url: str
    size: int


@dataclass(frozen=True)
class Release:
    tag: str
    notes: str
    page: str
    package: Asset | None
    checksums: Asset | None


def platform_suffix(platform=None, machine=None):
    import platform as platform_info
    platform = sys.platform if platform is None else platform
    machine = (machine or platform_info.machine()).lower()
    if machine not in {'amd64', 'x86_64'}:
        return None
    if platform == 'win32':
        return '-Windows.zip'
    if platform.startswith('linux'):
        return '-Linux-x86_64.tar.gz'
    return None


def official_asset(raw, tag):
    name, url, size = raw.get('name'), raw.get('browser_download_url'), raw.get('size')
    if not isinstance(name, str) or not isinstance(url, str) or not isinstance(size, int):
        return None
    parsed = urlsplit(url)
    prefix = f'/{REPOSITORY}/releases/download/{tag}/'
    if (parsed.scheme != 'https' or parsed.hostname != 'github.com' or
            parsed.path != prefix + name or parsed.query or parsed.fragment or
            '/' in name or '\\' in name or not 0 < size <= MAX_DOWNLOAD):
        return None
    return Asset(name, url, size)


def select_release(records, current, include_prereleases, suffix):
    current_key = version_key(current)
    if current_key is None:
        raise UpdateError('The installed version cannot be compared.')
    candidates = []
    for row in records:
        if row.get('draft'):
            continue
        tag = row.get('tag_name', '')
        key = version_key(tag)
        if key is None or key <= current_key:
            continue
        if (row.get('prerelease') or is_prerelease(tag)) and not include_prereleases:
            continue
        assets = [a for raw in row.get('assets', []) if (a := official_asset(raw, tag))]
        version = tag.removeprefix('v')
        package = next((a for a in assets if suffix and a.name == f'ResinLink-{version}{suffix}'), None)
        sums = next((a for a in assets if a.name == f'ResinLink-{version}-SHA256SUMS.txt'), None)
        page = f'https://github.com/{REPOSITORY}/releases/tag/{tag}'
        candidates.append((key, Release(tag, str(row.get('body') or 'No release notes provided.'), page, package, sums)))
    return max(candidates, key=lambda x: x[0])[1] if candidates else None


def check_release(current, include_prereleases, session=requests):
    try:
        response = session.get(API, params={'per_page': 100}, timeout=(5, 20),
                               headers={'Accept': 'application/vnd.github+json',
                                        'User-Agent': 'ResinLink-Updater'})
        response.raise_for_status()
        rows = response.json()
        if not isinstance(rows, list):
            raise UpdateError('Unexpected GitHub release response.')
        return select_release(rows, current, include_prereleases, platform_suffix())
    except (requests.RequestException, ValueError) as exc:
        raise UpdateError('Could not check GitHub releases. Check your internet connection and try again.') from exc


def checksum_for(text, filename):
    import re
    matches = []
    for line in text.splitlines():
        match = re.fullmatch(r'\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*', line)
        if match and match.group(2) == filename:
            matches.append(match.group(1).lower())
    if len(matches) != 1:
        raise UpdateError('The release does not contain a unique checksum for this package.')
    return matches[0]


def download_asset(asset, destination, progress=lambda n, total: None, cancel=None, session=requests):
    digest = hashlib.sha256()
    received = 0
    try:
        with session.get(asset.url, stream=True, timeout=(10, 45),
                         headers={'User-Agent': 'ResinLink-Updater'}) as response:
            response.raise_for_status()
            with Path(destination).open('xb') as out:
                for chunk in response.iter_content(1024 * 1024):
                    if cancel and cancel.is_set():
                        raise UpdateCancelled('Update cancelled.')
                    if not chunk:
                        continue
                    received += len(chunk)
                    if received > asset.size or received > MAX_DOWNLOAD:
                        raise UpdateError('The download exceeds the announced size.')
                    digest.update(chunk)
                    out.write(chunk)
                    progress(received, asset.size)
        if received != asset.size:
            raise UpdateError('The download was incomplete.')
    except requests.RequestException as exc:
        raise UpdateError('Download failed. Check your internet connection and retry.') from exc
    return digest.hexdigest()


def download_verified(release, directory, progress=lambda n, total: None, cancel=None):
    if not release.package or not release.checksums:
        raise UpdateError('A matching package and checksum are required for automatic installation.')
    if release.checksums.size > 1024 * 1024:
        raise UpdateError('The checksum file is unexpectedly large.')
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    sums = directory / release.checksums.name
    download_asset(release.checksums, sums, cancel=cancel)
    expected = checksum_for(sums.read_text(encoding='utf-8'), release.package.name)
    package = directory / release.package.name
    if download_asset(release.package, package, progress, cancel) != expected:
        raise UpdateError('Checksum mismatch. The update will not be installed.')
    return package


def archive_parts(name):
    if '\\' in name or '\x00' in name:
        raise UpdateError('Unsafe archive path.')
    path = PurePosixPath(name)
    if path.is_absolute() or not path.parts or any(p in {'.', '..'} or ':' in p for p in path.parts):
        raise UpdateError('Unsafe archive path.')
    return path.parts


def unpack_package(package, destination, platform=None):
    """Extract one application tree into a new directory."""
    platform = sys.platform if platform is None else platform
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    roots = set()
    total = 0
    try:
        if platform == 'win32':
            with zipfile.ZipFile(package) as archive:
                for item in archive.infolist():
                    parts = archive_parts(item.filename)
                    roots.add(parts[0])
                    if stat.S_ISLNK(item.external_attr >> 16):
                        raise UpdateError('Links in Windows packages are unsupported.')
                    total += item.file_size
                    if total > MAX_UNPACKED:
                        raise UpdateError('The update expands beyond the size limit.')
                if len(roots) != 1 or not next(iter(roots)).startswith('ResinLink-'):
                    raise UpdateError('Unexpected package layout.')
                archive.extractall(destination)
        else:
            with tarfile.open(package, 'r:gz') as archive:
                members = archive.getmembers()
                for item in members:
                    parts = archive_parts(item.name)
                    roots.add(parts[0])
                    total += item.size
                    if total > MAX_UNPACKED or not (item.isfile() or item.isdir() or item.issym() or item.islnk()):
                        raise UpdateError('Unsupported or oversized archive member.')
                    if item.issym() or item.islnk():
                        target = (posixpath.join(posixpath.dirname(item.name), item.linkname)
                                  if item.issym() else item.linkname)
                        target_parts = archive_parts(posixpath.normpath(target))
                        if target_parts[0] != parts[0] or len(parts) == 1:
                            raise UpdateError('Archive link leaves the application tree.')
                if len(roots) != 1 or not next(iter(roots)).startswith('ResinLink-'):
                    raise UpdateError('Unexpected package layout.')
                archive.extractall(destination, filter='data')
        root = destination / next(iter(roots))
        executable = root / ('ResinLink.exe' if platform == 'win32' else 'ResinLink')
        if not executable.is_file() or not (root / '_internal').is_dir():
            raise UpdateError('The package is missing its application or runtime.')
        if platform != 'win32' and not os.access(executable, os.X_OK):
            raise UpdateError('The Linux application is not executable.')
        return root
    except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile) as exc:
        raise UpdateError('Could not unpack the update safely.') from exc


def install_location():
    if not getattr(sys, 'frozen', False):
        return None
    executable = Path(sys.executable).resolve()
    root = executable.parent
    # Only replace a dedicated portable application folder.
    if (not (root / '_internal').is_dir() or not (root / 'SOURCE.zip').is_file()
            or not (root / 'LICENSE').is_file()
            or not (root.name.lower() == 'resinlink' or
                    re.fullmatch(r'ResinLink-\d+\.\d+\.\d+(?:-[0-9A-Za-z._-]+)?', root.name, re.I))
            or executable.name.lower() not in {'resinlink', 'resinlink.exe'}):
        return None
    return root


BACKUP_MARKER = '.resinlink-backup.json'


def prune_backups(install):
    """Keep the newest updater-owned backup after the application starts."""
    install = Path(install)
    pattern = re.compile(re.escape(install.name) + r'\.backup-(\d{1,20})')
    candidates = []
    try:
        for path in install.parent.iterdir():
            match = pattern.fullmatch(path.name)
            if match:
                candidates.append((int(match.group(1)), path))
    except OSError:
        return
    candidates.sort(reverse=True, key=lambda item: item[0])

    def owned(path):
        try:
            marker = path / BACKUP_MARKER
            if (path.is_symlink() or path.is_junction() or not path.is_dir()
                    or marker.is_symlink() or marker.stat().st_size > 4096
                    or not (path / '_internal').is_dir() or not (path / 'SOURCE.zip').is_file()
                    or not (path / 'LICENSE').is_file()
                    or not any((path / name).is_file() for name in ('ResinLink.exe', 'ResinLink'))):
                return False
            return json.loads(marker.read_text(encoding='utf-8-sig')) == {
                'format': 1, 'installation': install.name, 'backup': path.name}
        except (OSError, ValueError):
            return False

    # An unrecognized newest folder may indicate an incomplete installation.
    # Leave everything alone in that case.
    if not candidates or not owned(candidates[0][1]):
        return
    for _, path in candidates[1:]:
        if owned(path):
            shutil.rmtree(path, ignore_errors=True)


def cleanup_after_startup():
    install = install_location()
    if install:
        prune_backups(install)


class ManualInstallRequired(UpdateError):
    def __init__(self, package):
        self.package = Path(package)
        super().__init__('The installation folder is not writable. The verified package was saved for manual installation.')


def stage_update(release, data_dir, progress=lambda n, total: None, cancel=None):
    install = install_location()
    if install is None:
        raise UpdateError('Automatic installation requires a portable ResinLink build.')
    cache_root = Path(data_dir) / 'updates'
    cache_root.mkdir(parents=True, exist_ok=True)
    cache = Path(tempfile.mkdtemp(prefix='download-', dir=cache_root))
    stage = None
    try:
        package = download_verified(release, cache, progress, cancel)
        if cancel and cancel.is_set():
            raise UpdateCancelled('Update cancelled.')
        try:
            stage = Path(tempfile.mkdtemp(prefix='.resinlink-update-', dir=install.parent))
        except OSError as exc:
            raise ManualInstallRequired(package) from exc
        root = unpack_package(package, stage / 'unpacked')
        if cancel and cancel.is_set():
            raise UpdateCancelled('Update cancelled.')
        # The verified files are now in staging. Avoid retaining a second
        # large archive alongside the installation and its backup.
        for file in (package, cache / release.checksums.name):
            try:
                file.unlink()
            except OSError:
                pass
        return install, root, stage, cache
    except ManualInstallRequired:
        raise
    except BaseException:
        if stage:
            shutil.rmtree(stage, ignore_errors=True)
        shutil.rmtree(cache, ignore_errors=True)
        raise


# The helper waits for the application to exit. It retains the previous
# installation and restores it if the replacement cannot be moved into place.
# Paths are passed as data rather than interpolated into shell commands.
WINDOWS_HELPER = r"""
$ErrorActionPreference = 'Stop'
$log = $env:RL_UPDATE_LOG
function Write-UpdateLog($message) {
    [IO.File]::AppendAllText($log, ([DateTime]::Now.ToString('o') + ' ' + $message + [Environment]::NewLine))
}
try {
    Wait-Process -Id ([int]$env:RL_UPDATE_PID) -ErrorAction SilentlyContinue
    $moved = $false
    for ($i=0; $i -lt 30; $i++) {
        try {
            Move-Item -LiteralPath $env:RL_UPDATE_INSTALL -Destination $env:RL_UPDATE_BACKUP -ErrorAction Stop
            $moved = $true
            break
        } catch { Start-Sleep -Seconds 1 }
    }
    if (-not $moved) { throw 'Could not move the existing installation.' }
    try {
        Move-Item -LiteralPath $env:RL_UPDATE_STAGE -Destination $env:RL_UPDATE_INSTALL -ErrorAction Stop
    } catch {
        Move-Item -LiteralPath $env:RL_UPDATE_BACKUP -Destination $env:RL_UPDATE_INSTALL -ErrorAction Stop
        throw
    }
    Write-UpdateLog 'Update installed; previous version retained in backup.'
    try {
        [IO.File]::WriteAllText((Join-Path $env:RL_UPDATE_BACKUP '.resinlink-backup.json'), $env:RL_UPDATE_MARKER)
    } catch { Write-UpdateLog 'Could not mark the backup for cleanup.' }
    try { Remove-Item -LiteralPath $env:RL_UPDATE_WORK -Recurse -Force -ErrorAction Stop } catch {}
    $exe = Join-Path $env:RL_UPDATE_INSTALL 'ResinLink.exe'
    if ($env:RL_UPDATE_ARGS) {
        Start-Process -FilePath $exe -WorkingDirectory $env:RL_UPDATE_INSTALL -ArgumentList $env:RL_UPDATE_ARGS
    } else {
        Start-Process -FilePath $exe -WorkingDirectory $env:RL_UPDATE_INSTALL
    }
} catch { Write-UpdateLog $_.Exception.Message }
"""

LINUX_HELPER = r"""
pid="$1"; install="$2"; stage="$3"; backup="$4"; log="$5"; work="$6"; marker="$7"; shift 7
while kill -0 "$pid" 2>/dev/null; do sleep 1; done
if ! mv -- "$install" "$backup" >>"$log" 2>&1; then
    echo "Could not move existing installation" >>"$log"
    exit 1
fi
if ! mv -- "$stage" "$install" >>"$log" 2>&1; then
    mv -- "$backup" "$install" >>"$log" 2>&1
    echo "Update failed; previous installation restored" >>"$log"
    exit 1
fi
echo "Update installed; previous version retained in backup" >>"$log"
printf '%s\n' "$marker" >"$backup/.resinlink-backup.json" || echo "Could not mark backup" >>"$log"
rm -rf -- "$work" >>"$log" 2>&1
cd "$install" || exit 1
"$install/ResinLink" "$@" >>"$log" 2>&1 &
"""


def launch_installer(staged):
    install, root, stage, cache = map(Path, staged)
    backup = install.with_name(install.name + '.backup-' + str(time.time_ns()))
    marker = json.dumps({'format': 1, 'installation': install.name, 'backup': backup.name})
    log = cache / 'install.log'
    env = os.environ.copy()
    # Start the new frozen application with its own PyInstaller environment.
    env['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
    if sys.platform.startswith('linux'):
        if 'LD_LIBRARY_PATH_ORIG' in env:
            env['LD_LIBRARY_PATH'] = env['LD_LIBRARY_PATH_ORIG']
        else:
            env.pop('LD_LIBRARY_PATH', None)
    if sys.platform == 'win32':
        powershell = shutil.which('powershell.exe')
        if not powershell:
            raise UpdateError('PowerShell is required to finish the update.')
        env.update(RL_UPDATE_PID=str(os.getpid()), RL_UPDATE_INSTALL=str(install),
                   RL_UPDATE_STAGE=str(root), RL_UPDATE_BACKUP=str(backup), RL_UPDATE_LOG=str(log),
                   RL_UPDATE_WORK=str(stage), RL_UPDATE_MARKER=marker,
                   RL_UPDATE_ARGS=subprocess.list2cmdline(sys.argv[1:]))
        return subprocess.Popen([powershell, '-NoProfile', '-NonInteractive', '-Command', WINDOWS_HELPER],
                                env=env, cwd=str(cache), stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
    return subprocess.Popen(['/bin/sh', '-c', LINUX_HELPER, 'resinlink-updater', str(os.getpid()),
                             str(install), str(root), str(backup), str(log), str(stage), marker, *sys.argv[1:]],
                            cwd=str(cache), stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, start_new_session=True)


def discard_stage(staged):
    _, _, stage, cache = staged
    shutil.rmtree(stage, ignore_errors=True)
    shutil.rmtree(cache, ignore_errors=True)
