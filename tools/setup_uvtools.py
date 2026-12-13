"""Install pinned official UVtools archives. No printer or cloud account is used."""
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def obtain(asset, cache):
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / (asset['sha256']+'.zip')
    if path.exists():
        if path.stat().st_size != asset['size'] or digest(path) != asset['sha256']:
            raise ValueError('Cached archive failed SHA-256 validation: '+path.name)
        return path
    partial = path.with_suffix('.part')
    request = urllib.request.Request(asset['url'], headers={'User-Agent': 'ResinLink-engine-setup'})
    try:
        with urllib.request.urlopen(request, timeout=60) as response, partial.open('wb') as output:
            count = 0
            while block := response.read(1024*1024):
                count += len(block)
                if count > asset['size']:
                    raise ValueError('Downloaded archive exceeds the pinned size.')
                output.write(block)
        if partial.stat().st_size != asset['size'] or digest(partial) != asset['sha256']:
            raise ValueError('Downloaded archive failed SHA-256 validation.')
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)
    return path


def extract_checked(archive, destination):
    destination = Path(destination).resolve()
    with zipfile.ZipFile(archive) as package:
        for member in package.infolist():
            name = member.filename.replace('\\', '/')
            target = (destination/name).resolve()
            if (not target.is_relative_to(destination) or name.startswith('/')
                    or ':' in name or (member.external_attr >> 16) & 0o170000 == 0o120000):
                raise ValueError('Unsafe archive member: '+member.filename)
        package.extractall(destination)


def main():
    if sys.platform != 'win32':
        raise SystemExit('This setup helper installs the Windows x64 engine only.')
    manifest = json.loads((ROOT/'tools/uvtools-assets.json').read_text(encoding='utf-8'))
    cache = ROOT/'work/downloads'
    binary = obtain(manifest['windows_x64'], cache)
    source = obtain(manifest['source'], cache)
    engines = ROOT/'engines'; engines.mkdir(exist_ok=True)
    destination = engines/'uvtools'
    marker = engines/'uvtools-manifest.json'
    if destination.exists():
        if not marker.is_file() or json.loads(marker.read_text(encoding='utf-8')) != manifest:
            raise FileExistsError('An unrecognized engine already exists. Move it aside before setup.')
        if not (destination/'UVtoolsCmd.exe').is_file():
            raise RuntimeError('Existing engine is incomplete. Move it aside before setup.')
    else:
        with tempfile.TemporaryDirectory(prefix='uvtools-', dir=engines) as folder:
            stage = Path(folder)/'uvtools'; stage.mkdir()
            extract_checked(binary, stage)
            if not (stage/'UVtoolsCmd.exe').is_file() or not (stage/'LICENSE').is_file():
                raise ValueError('Unexpected UVtools archive layout.')
            stage.rename(destination)
        marker.write_text(json.dumps(manifest, indent=2)+'\n', encoding='utf-8')
    sources = ROOT/'vendor-source'; sources.mkdir(exist_ok=True)
    shutil.copyfile(source, sources/f'UVtools-v{manifest["version"]}-source.zip')
    print(f'UVtools {manifest["version"]} installed; binary and source archives verified.')


if __name__ == '__main__':
    main()
