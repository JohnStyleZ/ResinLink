"""Desktop controls for the GitHub release updater."""
from pathlib import Path
import threading

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QLabel, QMessageBox, QProgressDialog,
    QPushButton, QTextEdit, QVBoxLayout,
)

import resinlink_update as updates

CHECK_INTERVAL_MS = 6 * 60 * 60 * 1000


class UpdateController(QObject):
    checked = Signal(object, object, bool)
    progress = Signal(object, object)
    prepared = Signal(object, object)

    def __init__(self, window, data_dir, settings, save_settings, version, offline=False):
        super().__init__(window)
        self.window = window
        self.data_dir = Path(data_dir)
        self.settings = settings
        self.save_settings = save_settings
        self.version = version
        self.offline = offline
        self.checking = False
        self.downloading = False
        self.cancel = None
        self.progress_dialog = None
        self.staged = None
        self.closing = False
        self.close_when_ready = False
        self.checked.connect(self.on_checked)
        self.progress.connect(self.on_progress)
        self.prepared.connect(self.on_prepared)
        self.dismissed_tag = None
        self.check_timer = QTimer(self)
        self.check_timer.setSingleShot(True)
        self.check_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.check_timer.timeout.connect(self.scheduled_check)
        self.update_schedule()

    def automatic_enabled(self):
        return not self.closing and not self.offline and self.settings.get('auto_check_updates', True)

    def update_schedule(self):
        if not self.automatic_enabled():
            self.check_timer.stop()
        elif not self.check_timer.isActive():
            self.check_timer.start(5000)

    def scheduled_check(self):
        if self.automatic_enabled():
            self.check_timer.start(CHECK_INTERVAL_MS)
            self.check(False)

    def include_prereleases(self):
        return bool(self.settings.get('include_prerelease_updates', updates.is_prerelease(self.version)))

    def preferences(self):
        dialog = QDialog(self.window)
        dialog.setWindowTitle('ResinLink updates')
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel('Installed version  ' + self.version))
        automatic = QCheckBox('Check GitHub at startup and every 6 hours')
        automatic.setChecked(bool(self.settings.get('auto_check_updates', True)))
        prerelease = QCheckBox('Include prereleases')
        prerelease.setChecked(self.include_prereleases())
        layout.addWidget(automatic)
        layout.addWidget(prerelease)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        check = QPushButton('Check now')
        buttons.addButton(check, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.rejected.connect(dialog.reject)

        def save():
            self.settings['auto_check_updates'] = automatic.isChecked()
            self.settings['include_prerelease_updates'] = prerelease.isChecked()
            self.update_schedule()
            self.save_settings()

        def check_now():
            save()
            dialog.accept()
            self.check(True)

        automatic.toggled.connect(lambda _: save())
        prerelease.toggled.connect(lambda _: save())
        check.clicked.connect(check_now)
        layout.addWidget(buttons)
        dialog.exec()

    def check(self, manual=False):
        if self.closing or (not manual and not self.automatic_enabled()):
            return
        if self.staged:
            if manual:
                self.offer_restart()
            return
        if self.checking or self.downloading:
            if manual:
                self.window.statusBar().showMessage('An update operation is already running.', 5000)
            return
        self.checking = True
        include = self.include_prereleases()
        if manual:
            self.window.statusBar().showMessage('Checking GitHub releases…')

        def work():
            try:
                release, error = updates.check_release(self.version, include), None
            except Exception as exc:
                release, error = None, str(exc)
            try:
                self.checked.emit(release, error, manual)
            except RuntimeError:
                pass

        threading.Thread(target=work, daemon=True, name='resinlink-update-check').start()

    def on_checked(self, release, error, manual):
        self.checking = False
        if self.closing or (not manual and not self.automatic_enabled()):
            return
        if error:
            if manual:
                QMessageBox.warning(self.window, 'Update check', error)
            return
        if release is None:
            if manual:
                QMessageBox.information(self.window, 'Update check', 'No newer release was found on the selected channel.')
            return
        if not manual and self.dismissed_tag == release.tag:
            return
        dialog = QDialog(self.window)
        dialog.setWindowTitle('ResinLink update available')
        dialog.resize(580, 420)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(f'ResinLink {release.tag} is available. Installed version  {self.version}'))
        notes = QTextEdit()
        notes.setReadOnly(True)
        notes.setPlainText(release.notes)
        layout.addWidget(notes)
        buttons = QDialogButtonBox()
        can_install = bool(updates.install_location() and release.package and release.checksums)
        install = buttons.addButton('Download and install' if can_install else 'View release',
                                    QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton('Later', QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        self.checking = True
        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            self.checking = False
        if not accepted:
            self.dismissed_tag = release.tag
            return
        if not can_install:
            QDesktopServices.openUrl(QUrl(release.page))
            return
        self.download(release)

    def download(self, release):
        if self.downloading:
            return
        self.downloading = True
        self.cancel = threading.Event()
        dialog = QProgressDialog('Downloading and verifying the update…', 'Cancel', 0, 100, self.window)
        dialog.setWindowTitle('ResinLink update')
        dialog.setMinimumDuration(0)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        dialog.canceled.connect(self.cancel.set)
        self.progress_dialog = dialog
        dialog.show()

        def work():
            try:
                staged = updates.stage_update(release, self.data_dir,
                    lambda n, total: self.progress.emit(n, total), self.cancel)
                error = None
            except Exception as exc:
                staged, error = None, exc
            try:
                self.prepared.emit(staged, error)
            except RuntimeError:
                if staged:
                    updates.discard_stage(staged)

        threading.Thread(target=work, daemon=True, name='resinlink-update-download').start()

    def on_progress(self, received, total):
        if self.progress_dialog:
            self.progress_dialog.setValue(int(100 * received / max(1, total)))
            if received == total:
                self.progress_dialog.setLabelText('Verifying and preparing the update…')

    def on_prepared(self, staged, error):
        self.downloading = False
        if self.progress_dialog:
            self.progress_dialog.close()
            self.progress_dialog = None
        if self.close_when_ready:
            if staged:
                updates.discard_stage(staged)
            self.window.close()
            return
        if self.closing:
            if staged:
                updates.discard_stage(staged)
            return
        if isinstance(error, updates.UpdateCancelled):
            return
        if isinstance(error, updates.ManualInstallRequired):
            QMessageBox.information(self.window, 'Manual installation required',
                                    str(error) + '\n\n' + str(error.package))
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(error.package.parent)))
            return
        if error:
            QMessageBox.warning(self.window, 'Update failed', str(error))
            return
        self.staged = staged
        self.offer_restart()

    def offer_restart(self):
        if not self.staged:
            return
        if any(job['status'] in {'Queued', 'Running'} for job in self.window.transfers.snapshot()):
            QMessageBox.information(self.window, 'Update ready',
                                    'Finish active transfers, then open Updates and check again to restart.')
            return
        answer = QMessageBox.question(self.window, 'Restart ResinLink',
            'The update is verified and ready. Restart ResinLink to install it?',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            helper = updates.launch_installer(self.staged)
        except (OSError, updates.UpdateError) as exc:
            QMessageBox.warning(self.window, 'Could not start installation', str(exc))
            return
        staged, self.staged = self.staged, None
        if not self.window.close():
            helper.terminate()
            self.staged = staged

    def request_close(self):
        if not self.downloading:
            return True
        if not self.close_when_ready:
            answer = QMessageBox.question(self.window, 'Update in progress',
                'Cancel the update and close ResinLink?',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return False
            self.close_when_ready = True
            self.cancel.set()
            if self.progress_dialog:
                self.progress_dialog.setLabelText('Cancelling update…')
        return False

    def shutdown(self):
        self.closing = True
        self.check_timer.stop()
        if self.cancel:
            self.cancel.set()
        if self.staged:
            updates.discard_stage(self.staged)
            self.staged = None
