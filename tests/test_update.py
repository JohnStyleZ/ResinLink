import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import resinlink_update as update


def record(tag, prerelease=False, draft=False):
    version = tag.removeprefix('v')
    base = f'https://github.com/JohnStyleZ/ResinLink/releases/download/{tag}/'
    names = [f'ResinLink-{version}-Windows.zip', f'ResinLink-{version}-SHA256SUMS.txt']
    return {'tag_name': tag, 'prerelease': prerelease, 'draft': draft, 'body': 'Changes',
            'assets': [{'name': n, 'browser_download_url': base + n, 'size': 10} for n in names]}


class UpdateTests(unittest.TestCase):
    def test_version_order_and_channels(self):
        versions = ['0.7.2-alpha.2', '0.7.2-beta.2', '0.7.2-beta.10', '0.7.2-rc.1', '0.7.2', '0.8.0-beta.1']
        self.assertEqual(sorted(versions, key=update.version_key), versions)
        rows = [record('v0.7.2-beta.5', True), record('v0.7.2'), record('v9.0.0', draft=True)]
        self.assertEqual(update.select_release(rows, '0.7.2-beta.4', True, '-Windows.zip').tag, 'v0.7.2')
        self.assertIsNone(update.select_release(rows[:1], '0.7.2-beta.4', False, '-Windows.zip'))
        self.assertIsNone(update.select_release(rows, '0.7.2', True, '-Windows.zip'))

    def test_assets_are_restricted_to_project(self):
        row = record('v0.8.0')
        row['assets'][0]['browser_download_url'] = 'https://evil.example/file.zip'
        release = update.select_release([row], '0.7.2', True, '-Windows.zip')
        self.assertIsNone(release.package)
        self.assertIsNotNone(release.checksums)

    def test_checksum_requires_unique_exact_filename(self):
        digest = 'a' * 64
        self.assertEqual(update.checksum_for(f'{digest}  file.zip\n', 'file.zip'), digest)
        with self.assertRaises(update.UpdateError):
            update.checksum_for(f'{digest}  file.zip\n{digest}  file.zip', 'file.zip')
        with self.assertRaises(update.UpdateError):
            update.checksum_for(f'{digest}  other.zip', 'file.zip')

    def test_download_checks_size_and_cancellation(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.iter_content.return_value = [b'abc']
        session = MagicMock()
        session.get.return_value = response
        with tempfile.TemporaryDirectory() as tmp:
            asset = update.Asset('x', 'https://example.invalid/x', 3)
            result = update.download_asset(asset, Path(tmp) / 'x', session=session)
            self.assertEqual(result, hashlib.sha256(b'abc').hexdigest())
            with self.assertRaises(update.UpdateError):
                update.download_asset(update.Asset('y', asset.url, 2), Path(tmp) / 'y', session=session)
            cancel = threading.Event()
            cancel.set()
            with self.assertRaises(update.UpdateCancelled):
                update.download_asset(asset, Path(tmp) / 'z', cancel=cancel, session=session)

    def test_verified_download_rejects_mismatch(self):
        release = update.select_release([record('v0.8.0')], '0.7.2', True, '-Windows.zip')
        def fake_download(asset, path, *args, **kwargs):
            Path(path).write_text('a' * 64 + '  ' + release.package.name, encoding='utf-8')
            return 'b' * 64
        with tempfile.TemporaryDirectory() as tmp, patch.object(update, 'download_asset', side_effect=fake_download):
            with self.assertRaisesRegex(update.UpdateError, 'Checksum mismatch'):
                update.download_verified(release, tmp)

    def test_windows_archive_and_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            good = tmp / 'good.zip'
            with zipfile.ZipFile(good, 'w') as z:
                z.writestr('ResinLink-1/ResinLink.exe', b'exe')
                z.writestr('ResinLink-1/_internal/runtime', b'runtime')
            root = update.unpack_package(good, tmp / 'stage', 'win32')
            self.assertTrue((root / 'ResinLink.exe').is_file())
            bad = tmp / 'bad.zip'
            with zipfile.ZipFile(bad, 'w') as z:
                z.writestr('ResinLink-1/../../escape', b'bad')
            with self.assertRaises(update.UpdateError):
                update.unpack_package(bad, tmp / 'bad-stage', 'win32')
            self.assertFalse((tmp / 'escape').exists())

    def test_linux_archive_rejects_external_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            bad = tmp / 'bad.tar.gz'
            with tarfile.open(bad, 'w:gz') as tar:
                link = tarfile.TarInfo('ResinLink-1/link')
                link.type = tarfile.SYMTYPE
                link.linkname = '../../outside'
                tar.addfile(link)
            with self.assertRaises(update.UpdateError):
                update.unpack_package(bad, tmp / 'stage', 'linux')

    def test_source_mode_cannot_install(self):
        with patch.object(update, 'install_location', return_value=None):
            with self.assertRaisesRegex(update.UpdateError, 'portable'):
                update.stage_update(None, Path('.'))

    def test_install_location_requires_dedicated_portable_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'ResinLink-0.7.2-beta.4'
            root.mkdir()
            (root / '_internal').mkdir()
            (root / 'SOURCE.zip').touch()
            (root / 'LICENSE').touch()
            with patch.object(sys, 'frozen', True, create=True), patch.object(sys, 'executable', str(root / 'ResinLink.exe')):
                self.assertEqual(update.install_location(), root.resolve())
            with patch.object(sys, 'frozen', True, create=True), patch.object(sys, 'executable', str(Path(tmp) / 'ResinLink.exe')):
                self.assertIsNone(update.install_location())

    def test_prune_only_older_owned_backups(self):
        with tempfile.TemporaryDirectory() as tmp:
            install = Path(tmp) / 'ResinLink-0.7.2'
            install.mkdir()

            def backup(number, owned=True):
                path = install.with_name(install.name + '.backup-' + str(number))
                path.mkdir()
                (path / '_internal').mkdir()
                for name in ('ResinLink.exe', 'SOURCE.zip', 'LICENSE'):
                    (path / name).touch()
                if owned:
                    (path / update.BACKUP_MARKER).write_text(json.dumps({
                        'format': 1, 'installation': install.name, 'backup': path.name}), encoding='utf-8')
                return path

            old, newest, unrelated = backup(1), backup(2), backup(3, False)
            update.prune_backups(install)
            self.assertTrue(old.exists())  # An unrecognized newest backup blocks cleanup.
            unrelated.rename(unrelated.with_name('unrelated'))
            update.prune_backups(install)
            self.assertFalse(old.exists())
            self.assertTrue(newest.exists())
            self.assertTrue(unrelated.with_name('unrelated').exists())

    @unittest.skipUnless(sys.platform == 'win32' and shutil.which('powershell.exe'), 'Windows helper')
    def test_windows_installer_swap_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            install, stage, backup, log = (tmp / n for n in ('installed', 'stage', 'backup', 'install.log'))
            install.mkdir()
            (install / 'version').write_text('old')
            stage.mkdir()
            (stage / 'version').write_text('new')
            work = tmp / 'work'
            work.mkdir()
            # Suppress only the restart of the synthetic executable.
            helper = update.WINDOWS_HELPER.replace(
                'Start-Process -FilePath $exe -WorkingDirectory $env:RL_UPDATE_INSTALL -ArgumentList $env:RL_UPDATE_ARGS',
                "Write-UpdateLog 'Test restart'").replace(
                'Start-Process -FilePath $exe -WorkingDirectory $env:RL_UPDATE_INSTALL',
                "Write-UpdateLog 'Test restart'")
            env = dict(os.environ, RL_UPDATE_PID='2147483647', RL_UPDATE_INSTALL=str(install),
                       RL_UPDATE_STAGE=str(stage), RL_UPDATE_BACKUP=str(backup),
                       RL_UPDATE_LOG=str(log), RL_UPDATE_ARGS='', RL_UPDATE_WORK=str(work),
                       RL_UPDATE_MARKER='{"format": 1}')
            def run_helper():
                subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', helper],
                               env=env, cwd=tmp, check=True, capture_output=True, timeout=45)
            run_helper()
            self.assertEqual((install / 'version').read_text(), 'new')
            self.assertEqual((backup / 'version').read_text(), 'old')
            self.assertIn('Update installed', log.read_text(encoding='utf-8'))
            self.assertEqual(json.loads((backup / update.BACKUP_MARKER).read_text(encoding='utf-8')), {'format': 1})
            self.assertFalse(work.exists())
            env['RL_UPDATE_BACKUP'] = str(tmp / 'rollback-backup')
            run_helper()  # The stage no longer exists, so the current install is restored.
            self.assertEqual((install / 'version').read_text(), 'new')
            self.assertFalse((tmp / 'rollback-backup').exists())


if __name__ == '__main__':
    unittest.main()
