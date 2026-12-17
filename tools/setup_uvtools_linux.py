"""Install the pinned Linux UVtools portable engine and corresponding source."""
import json
from pathlib import Path
import platform
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.setup_uvtools import ROOT, extract_checked, obtain

VERSION = '7.2.1'
ASSETS = {
    'x86_64': ('x64', 94851890, 'cec3027ee742f778c3b865e71e61eb58f40cd542074fa780c3bda3d8bd2d1d7a'),
    'aarch64': ('arm64', 77343779, 'b4d901b69f3ee881f087ddf58a9514d366ffcd5fbc6c70689df2bfda7d44645f'),
}


def main():
    if sys.platform != 'linux':
        raise SystemExit('Run this setup on Linux.')
    if platform.machine() not in ASSETS:
        raise SystemExit('UVtools setup supports x86_64 and aarch64.')
    arch, size, sha256 = ASSETS[platform.machine()]
    asset = {'url': f'https://github.com/sn4k3/UVtools/releases/download/v{VERSION}/UVtools_linux-{arch}_v{VERSION}.zip',
             'size': size, 'sha256': sha256}
    manifest = json.loads((ROOT / 'tools/uvtools-assets.json').read_text(encoding='utf-8'))
    if manifest['version'] != VERSION:
        raise SystemExit('UVtools version mismatch.')
    cache = ROOT / 'work/downloads'
    engines = ROOT / 'engines'
    destination = engines / 'uvtools'
    if destination.exists():
        raise SystemExit('The UVtools folder already exists. Move it aside before installing.')
    binary = obtain(asset, cache)
    source = obtain(manifest['source'], cache)
    engines.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=engines) as folder:
        stage = Path(folder) / 'uvtools'
        stage.mkdir()
        extract_checked(binary, stage)
        command = stage / 'UVtoolsCmd'
        if not command.is_file() or not (stage / 'LICENSE').is_file():
            raise ValueError('Unexpected UVtools archive layout.')
        command.chmod(0o755)
        stage.rename(destination)
    sources = ROOT / 'vendor-source'
    sources.mkdir(exist_ok=True)
    shutil.copyfile(source, sources / f'UVtools-v{VERSION}-source.zip')
    (engines / 'uvtools-linux-manifest.json').write_text(json.dumps(asset, indent=2) + '\n', encoding='utf-8')
    print(f'Installed UVtools {VERSION} in {destination}')


if __name__ == '__main__':
    main()
