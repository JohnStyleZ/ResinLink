"""Install the pinned Agora RTC web SDK used by the ResinLink cloud camera.

Downloads agora-rtc-sdk-ng 4.23.0 from the public npm registry, checks the archive's SHA-256
and size, and extracts only AgoraRTC_N-production.js (plus its package.json/README for licence
information) into engines/agora-rtc/. No account or printer is contacted.
"""
import argparse
import hashlib
import io
from pathlib import Path
import tarfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
ASSET = {
    'url': 'https://registry.npmjs.org/agora-rtc-sdk-ng/-/agora-rtc-sdk-ng-4.23.0.tgz',
    'size': 982907,
    'sha256': 'b468a040bcc64040283fe85944a9f247029de42625fa892a5622f18b88aa8cc4',
    'sdk_sha256': '9b9c27e3bf86393d4e5db7e78fd1f96599a2dc40bfe46495b98771874e5edb54',
}
KEEP = {'package/AgoraRTC_N-production.js': 'AgoraRTC_N-production.js', 'package/package.json': 'package.json',
        'package/README.md': 'README.md'}


def verify(payload, asset=ASSET):
    if len(payload) != asset['size'] or hashlib.sha256(payload).hexdigest() != asset['sha256']:
        raise ValueError('Downloaded Agora RTC archive failed size/SHA-256 validation.')


def extract(payload, destination, asset=ASSET):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(payload), mode='r:gz') as archive:
        for member in archive.getmembers():
            target_name = KEEP.get(member.name)
            if target_name is None or not member.isfile():
                continue
            data = archive.extractfile(member).read()
            if target_name == 'AgoraRTC_N-production.js' and hashlib.sha256(data).hexdigest() != asset['sdk_sha256']:
                raise ValueError('AgoraRTC_N-production.js failed SHA-256 validation.')
            (destination / target_name).write_bytes(data)
    sdk = destination / 'AgoraRTC_N-production.js'
    if not sdk.is_file():
        raise ValueError('AgoraRTC_N-production.js was not found in the archive.')
    return sdk


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--dest', type=Path, default=ROOT / 'engines' / 'agora-rtc')
    args = parser.parse_args(argv)
    existing = args.dest / 'AgoraRTC_N-production.js'
    if existing.is_file() and hashlib.sha256(existing.read_bytes()).hexdigest() == ASSET['sdk_sha256']:
        print('Agora RTC web SDK already installed:', existing)
        return 0
    request = urllib.request.Request(ASSET['url'], headers={'User-Agent': 'ResinLink-engine-setup'})
    with urllib.request.urlopen(request, timeout=60) as response:
        payload = response.read(ASSET['size'] + 1)
    verify(payload)
    print('Agora RTC web SDK installed:', extract(payload, args.dest))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
