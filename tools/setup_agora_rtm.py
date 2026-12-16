"""Install the pinned Agora RTM web SDK used by ResinLink cloud control.

Downloads agora-rtm-sdk 2.2.4 from the public npm registry, checks the archive's SHA-256
and size, and extracts only agora-rtm.js (plus its package.json/README for licence
information) into engines/agora-rtm/. No account or printer is contacted.
"""
import argparse
import hashlib
import io
from pathlib import Path
import sys
import tarfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
ASSET = {
    'url': 'https://registry.npmjs.org/agora-rtm-sdk/-/agora-rtm-sdk-2.2.4.tgz',
    'size': 454434,
    'sha256': '13249c9d3b68a00c38da7c94d69e5bf64d02cd7d7e647da403403304583618e1',
    'sdk_sha256': 'ab88be7d970ad01b9fcc38ef533f5371ae5b828530f0d6c4925edec67542ab57',
}
KEEP = {'package/agora-rtm.js': 'agora-rtm.js', 'package/package.json': 'package.json', 'package/README.md': 'README.md'}


def download(asset=ASSET):
    request = urllib.request.Request(asset['url'], headers={'User-Agent': 'ResinLink-engine-setup'})
    with urllib.request.urlopen(request, timeout=60) as response:
        payload = response.read(asset['size'] + 1)
    return payload


def verify(payload, asset=ASSET):
    if len(payload) != asset['size'] or hashlib.sha256(payload).hexdigest() != asset['sha256']:
        raise ValueError('Downloaded Agora RTM archive failed size/SHA-256 validation.')


def extract(payload, destination, asset=ASSET):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    written = []
    with tarfile.open(fileobj=io.BytesIO(payload), mode='r:gz') as archive:
        for member in archive.getmembers():
            target_name = KEEP.get(member.name)
            if target_name is None or not member.isfile():
                continue
            data = archive.extractfile(member).read()
            if target_name == 'agora-rtm.js' and hashlib.sha256(data).hexdigest() != asset['sdk_sha256']:
                raise ValueError('agora-rtm.js failed SHA-256 validation.')
            (destination / target_name).write_bytes(data)
            written.append(target_name)
    if 'agora-rtm.js' not in written:
        raise ValueError('agora-rtm.js was not found in the archive.')
    return destination / 'agora-rtm.js'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--dest', type=Path, default=ROOT / 'engines' / 'agora-rtm')
    args = parser.parse_args(argv)
    existing = args.dest / 'agora-rtm.js'
    if existing.is_file() and hashlib.sha256(existing.read_bytes()).hexdigest() == ASSET['sdk_sha256']:
        print('Agora RTM SDK already installed:', existing)
        return 0
    payload = download()
    verify(payload)
    print('Installed', extract(payload, args.dest))
    return 0


if __name__ == '__main__':
    sys.exit(main())
