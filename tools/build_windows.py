"""Build clean portable releases. Never import developer application data."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from tools.package_source import package_source
from tools.setup_uvtools import digest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--with-uvtools', action='store_true', help='Include the pinned engine and its source archive')
    args = parser.parse_args()
    if sys.platform != 'win32':
        raise SystemExit('Windows release builds must run on Windows.')
    from PySide6.QtWidgets import QApplication
    from PIL import Image
    from resinlink import app_icon
    from resinlink_core import VERSION
    output = ROOT/'dist'/f'ResinLink-{VERSION}'
    if output.exists():
        raise FileExistsError('Release already exists. Choose a new version or move the previous build aside.')
    manifest = json.loads((ROOT/'tools/uvtools-assets.json').read_text(encoding='utf-8'))
    source = ROOT/'vendor-source'/f'UVtools-v{manifest["version"]}-source.zip'
    if args.with_uvtools:
        marker = ROOT/'engines/uvtools-manifest.json'
        if (not (ROOT/'engines/uvtools/UVtoolsCmd.exe').is_file() or not marker.is_file()
                or json.loads(marker.read_text(encoding='utf-8')) != manifest
                or not source.is_file() or digest(source) != manifest['source']['sha256']):
            raise RuntimeError('Run tools/setup_uvtools.py before a full-engine build.')
    work = ROOT/'work/build'; work.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    png = work/'resinlink.png'; ico = work/'resinlink.ico'
    app_icon().pixmap(256, 256).save(str(png))
    Image.open(png).save(ico, sizes=[(16,16), (32,32), (48,48), (64,64), (128,128), (256,256)])
    metadata = [option for package in ('PySide6-Essentials', 'shiboken6', 'opencv-python-headless', 'numpy',
        'requests', 'websocket-client', 'psutil', 'urllib3', 'idna', 'charset-normalizer', 'certifi', 'Pillow')
        for option in ('--copy-metadata', package)]
    subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', '--windowed', '--onedir',
        '--name', 'ResinLink', '--icon', str(ico), '--distpath', str(work/'dist'),
        '--workpath', str(work/'pyinstaller'), '--specpath', str(work), '--paths', str(ROOT), '--hidden-import', 'resinlink_rtc',
        *metadata, str(ROOT/'resinlink.py')], check=True, cwd=ROOT)
    output.parent.mkdir(exist_ok=True)
    shutil.copytree(work/'dist/ResinLink', output)
    for name in ('README.md', 'LICENSE', 'NOTICE', 'THIRD-PARTY-NOTICES.txt', 'HISTORY.txt'):
        shutil.copy2(ROOT/name, output/name)
    shutil.copytree(ROOT/'LICENSES', output/'LICENSES')
    shutil.copytree(ROOT/'docs', output/'docs')
    package_source(output/'SOURCE.zip')
    if args.with_uvtools:
        shutil.copytree(ROOT/'engines/uvtools', output/'engines/uvtools')
        shutil.copy2(source, output/'engines'/source.name)
    agora = ROOT/'engines/agora-rtm'
    if (agora/'agora-rtm.js').is_file():
        shutil.copytree(agora, output/'engines/agora-rtm')
    rtc = ROOT/'engines/agora-rtc'
    if (rtc/'AgoraRTC_N-production.js').is_file():
        shutil.copytree(rtc, output/'engines/agora-rtc')
    else:
        raise RuntimeError('Run tools/setup_agora_rtc.py before building (cloud camera SDK).')
    if (output/'data').exists():
        raise RuntimeError('Unexpected application data in a clean build.')
    print('Clean release:', output)


if __name__ == '__main__':
    main()
