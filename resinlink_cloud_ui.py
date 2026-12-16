"""ELEGOO cloud integration for the ResinLink dashboard.

Stock-firmware printers accept Z motion, light and job commands only through ELEGOO's cloud.
This module adds that to the existing LAN dashboard instead of a separate view:

* CloudController: session restore, proactive token refresh, printer list, background RTM
  connection with auto-reconnect, status polling and command dispatch (no widgets).
* SignInDialog / AccountDialog: popups opened from the sidebar button.
* CloudSection: the "ELEGOO CLOUD" strip inside the dashboard (Z, home, stop, light,
  live exposure, rename) with a connection indicator.
* ExposureDialog / CloudHistoryDialog: popups used by the dashboard.
* PairPrinterDialog: "Add printer to cloud" with the PIN from the printer's Bind device screen.
"""
from __future__ import annotations

import os
import threading
from datetime import datetime

from PySide6.QtCore import QObject, QPointF, QRectF, QRegularExpression, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPalette, QPolygonF, QRegularExpressionValidator
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
    QStyle, QStyleOptionButton, QFrame, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton, QSpinBox,
    QTabWidget, QSizePolicy, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

import resinlink_cloud as cloud
import resinlink_rtm as rtm

POLL_MS = 5000
TOKEN_CHECK_MS = 30 * 60 * 1000
PROACTIVE_REFRESH_S = 24 * 3600
RETRY_MS = 30000
CODE_COOLDOWN_S = 60
SETTING_PRINTER = 'cloud_printer'
INDICATOR = {'connected': ('#8fd7a6', 'Cloud connected'), 'connecting': ('#e8c66a', 'Cloud connecting…'),
             'offline': ('#f0a49a', 'Cloud offline — retrying'), 'auth': ('#f0a49a', 'Cloud sign-in required'),
             'kicked': ('#e8c66a', 'Cloud paused — in use elsewhere'), 'signed-out': ('#7d8a90', 'Cloud: not signed in'),
             'idle': ('#7d8a90', 'Cloud: not connected'), 'unmatched': ('#7d8a90', 'Cloud: printer not on this account')}


def _button(text, action, kind=None):
    result = QPushButton(text)
    result.clicked.connect(lambda checked=False: action())
    if kind:
        result.setObjectName(kind)
    return result


def _label(text='', kind=None):
    result = QLabel(text)
    if kind:
        result.setObjectName(kind)
    return result


def _when(epoch):
    try:
        return datetime.fromtimestamp(float(epoch)).strftime('%Y-%m-%d %H:%M') if epoch else '—'
    except (OverflowError, OSError, ValueError):
        return '—'


def _minutes(seconds):
    seconds = int(seconds or 0)
    return f'{seconds // 3600}h {seconds % 3600 // 60:02d}m' if seconds >= 3600 else f'{seconds // 60}m {seconds % 60:02d}s'


def indicator_html(state):
    colour, text = INDICATOR.get(state, INDICATOR['idle'])
    return f'<span style="color:{colour}">●</span> {text}'


def choose_printer(printers, preferred=None, last_serial=None):
    """Index of the printer to connect: the preferred (selected) one, else the last used, else the first."""
    for wanted in (preferred, last_serial):
        for index, printer in enumerate(printers):
            if wanted and printer.serial == wanted:
                return index
    return 0


def confirm(parent, title, text):
    answer = QMessageBox.question(parent, title, text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                  QMessageBox.StandardButton.No)
    return answer == QMessageBox.StandardButton.Yes


ARROW_W, ARROW_H, ARROW_GAP, ARROW_SLOT_TEXT = 11.0, 8.0, 6.0, 'Down'


class ArrowButton(QPushButton):
    """Button with a drawn up/down triangle before its text.

    The triangle and the text block are centred together, and the text block is always as wide as
    "Down", so the triangles of the Up and Down buttons sit on one vertical line with the same size."""

    def __init__(self, text, up, action):
        super().__init__(text)
        self.arrow_up = up
        self.clicked.connect(lambda checked=False: action())

    def content_layout(self):
        """(triangle left x, text left x, text block width) in button coordinates."""
        fm = self.fontMetrics()
        slot = float(fm.horizontalAdvance(ARROW_SLOT_TEXT))
        total = ARROW_W + ARROW_GAP + slot
        left = (self.width() - total) / 2
        return left, left + ARROW_W + ARROW_GAP, slot

    def paintEvent(self, event):
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.text = ''
        painter = QPainter(self)
        self.style().drawControl(QStyle.ControlElement.CE_PushButton, option, painter, self)
        group = QPalette.ColorGroup.Disabled if not self.isEnabled() else QPalette.ColorGroup.Active
        colour = self.palette().color(group, QPalette.ColorRole.ButtonText)
        if not self.isEnabled() and self.objectName() != 'danger':
            colour = QColor('#637077')
        left, text_left, slot = self.content_layout()
        mid = self.height() / 2
        top, bottom = mid - ARROW_H / 2, mid + ARROW_H / 2
        if self.arrow_up:
            points = [QPointF(left, bottom), QPointF(left + ARROW_W, bottom), QPointF(left + ARROW_W / 2, top)]
        else:
            points = [QPointF(left, top), QPointF(left + ARROW_W, top), QPointF(left + ARROW_W / 2, bottom)]
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(colour)
        painter.drawPolygon(QPolygonF(points))
        painter.setPen(colour)
        painter.drawText(QRectF(text_left, 0, slot + 2, self.height()),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.text())
        painter.end()


class CloudController(QObject):
    """Owns the ELEGOO session and the printer connection. All network work runs on threads."""

    account_changed = Signal()
    printers_changed = Signal()
    state_changed = Signal(str, str)
    status_changed = Signal()
    message = Signal(str)
    pair_progress = Signal(str)
    _done = Signal(str, object, object)
    _link_state = Signal(object, str, str)

    def __init__(self, data_dir, settings=None, save_settings=None, matrix=None, link_factory=None, parent=None):
        super().__init__(parent)
        self.settings = settings if settings is not None else {}
        self.save_settings = save_settings or (lambda: None)
        self.matrix = matrix or cloud.MatrixClient(cloud.SessionStore(data_dir / cloud.SESSION_FILE))
        self.link_factory = link_factory or rtm.open_link
        self.problem = rtm.runtime_problem()
        self.pending = {}
        self.printers = []
        self.printer = None
        self.link = None
        self.state = 'signed-out' if not self.matrix.signed_in else 'idle'
        self.state_text = ''
        self.preferred = None
        self.device, self.job, self.attrs, self.status = {}, {}, {}, {}
        self.restoring = False
        self.started = False
        self._done.connect(self._finished)
        self._link_state.connect(self._on_link_state)
        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self.poll)
        self.token_timer = QTimer(self)
        self.token_timer.timeout.connect(self.check_tokens)
        self.retry_timer = QTimer(self)
        self.retry_timer.setSingleShot(True)
        self.retry_timer.timeout.connect(self.start)

    # ------------------------------------------------------------------ helpers
    @property
    def signed_in(self):
        return self.matrix.signed_in

    @property
    def email(self):
        return self.matrix.email

    @property
    def serial(self):
        return self.printer.serial if self.printer else None

    @property
    def connected(self):
        return self.link is not None and self.state == 'connected'

    def serials(self):
        return {p.serial for p in self.printers}

    def find(self, serial):
        return next((p for p in self.printers if p.serial == serial), None)

    def model(self):
        return self.printer.model if self.printer else cloud.DEFAULT_MACHINE_TYPE

    def printing(self):
        return cloud.print_active(self.job)

    def run(self, key, work, callback=None, on_error=None):
        if key in self.pending:
            return False
        self.pending[key] = (callback, on_error)
        def worker():
            try:
                self._done.emit(key, work(), None)
            except Exception as error:
                self._done.emit(key, None, error)
        threading.Thread(target=worker, daemon=True, name='cloud-' + key).start()
        return True

    def _finished(self, key, value, error):
        callback, on_error = self.pending.pop(key, (None, None))
        if error is not None:
            if isinstance(error, cloud.CloudAuthError) and not self.matrix.signed_in:
                self._signed_out('Your ELEGOO session ended. Sign in again.')
            if on_error:
                on_error(error)
            else:
                self.message.emit(str(error) or type(error).__name__)
            return
        if callback:
            callback(value)

    def _set_state(self, state, text=''):
        self.state, self.state_text = state, text
        self.state_changed.emit(state, text)

    # ------------------------------------------------------------------ session
    def start(self):
        """Restore the cached session in the background (no password). Safe to call repeatedly."""
        self.started = True
        if self.problem or not self.matrix.signed_in or self.restoring:
            if not self.matrix.signed_in:
                self._set_state('signed-out')
            return
        self.restoring = True
        self._set_state('connecting', 'Restoring ELEGOO session…')
        def done(_):
            self.restoring = False
            self.message.emit('ELEGOO session restored')
            self._after_sign_in()
        def failed(error):
            self.restoring = False
            if isinstance(error, cloud.CloudAuthError):
                self._signed_out('Your saved ELEGOO session ended (expired, or signed in elsewhere). Sign in again.')
            else:
                self._set_state('offline', 'ELEGOO cloud unreachable; retrying in 30 s')
                self.retry_timer.start(RETRY_MS)
        self.run('restore', self.matrix.restore, done, failed)

    def _after_sign_in(self):
        self.account_changed.emit()
        self.token_timer.start(TOKEN_CHECK_MS)
        self.load_printers()

    def _signed_out(self, text=''):
        self.close_link()
        self.token_timer.stop()
        self.printers = []
        self.printers_changed.emit()
        self.account_changed.emit()
        self._set_state('signed-out', text)
        if text:
            self.message.emit(text)

    def check_tokens(self):
        if not self.matrix.signed_in:
            return
        def failed(error):
            if isinstance(error, cloud.CloudAuthError):
                self._signed_out('Your ELEGOO session could not be renewed. Sign in again.')
        self.run('token', lambda: self.matrix.ensure_token(PROACTIVE_REFRESH_S), None, failed)

    def sign_in_password(self, email, password, done, failed):
        self.run('login', lambda: self.matrix.login(email, password), lambda _: (self._after_sign_in(), done()), failed)

    def send_code(self, email, done, failed):
        self.run('send-code', lambda: self.matrix.send_email_code(email), lambda _: done(), failed)

    def sign_in_code(self, email, code, done, failed):
        self.run('login', lambda: self.matrix.login_with_code(email, code), lambda _: (self._after_sign_in(), done()), failed)

    def sign_out(self):
        self.matrix.logout()
        self._signed_out()
        self.message.emit('Signed out of ELEGOO cloud; cached session removed')

    def pair_printer(self, serial, pcode, pin, name, done, failed, force=False, cancelled=None):
        """PIN pairing on a worker thread; progress text arrives through pair_progress."""
        def work():
            return cloud.pair_printer(self.matrix, serial, pcode, pin, name, force=force,
                                      progress=self.pair_progress.emit, cancelled=cancelled)
        def finished(result):
            self.load_printers()
            done(result)
        return self.run('pair', work, finished, failed)

    # ------------------------------------------------------------------ printers and link
    def load_printers(self):
        def done(printers):
            self.printers = printers
            self.printers_changed.emit()
            if not printers:
                self._set_state('idle', 'No printer is bound to this ELEGOO account')
                return
            index = choose_printer(printers, self.preferred, self.settings.get(SETTING_PRINTER))
            self.connect(printers[index].serial)
        def failed(error):
            if self.matrix.signed_in:
                self._set_state('offline', 'Could not list cloud printers; retrying in 30 s')
                QTimer.singleShot(RETRY_MS, lambda: self.matrix.signed_in and self.load_printers())
        self.run('printers', self.matrix.printers, done, failed)

    def want(self, serial):
        """The dashboard selected this printer; connect to it if it is on the account."""
        self.preferred = serial
        if serial and serial != self.serial and self.find(serial):
            self.connect(serial)

    def connect(self, serial):
        printer = self.find(serial)
        if printer is None or (self.link is not None and self.serial == serial):
            return
        self.close_link()
        self.printer = printer
        if self.settings.get(SETTING_PRINTER) != serial:
            self.settings[SETTING_PRINTER] = serial
            self.save_settings()
        self.device, self.job, self.attrs, self.status = {}, {}, {}, {}
        holder = {}
        def on_state(state, text):
            self._link_state.emit(holder.get('link'), state, text)
        link = self.link_factory(self.matrix, printer, on_state=on_state)
        holder['link'] = link
        self.link = link
        self._set_state('connecting', f'Connecting to {printer.name}…')
        if getattr(link, 'state', '') == 'connected':
            self._on_link_state(link, 'connected', 'Connected through ELEGOO cloud')
        self.status_changed.emit()

    def _on_link_state(self, link, state, text):
        if link is None or link is not self.link:
            return
        self._set_state(state, text)
        if state == 'connected':
            self.poll(include_attributes=True)
            self.poll_timer.start(POLL_MS)
        else:
            self.poll_timer.stop()
            if state == 'auth':
                self.start()

    def reconnect(self):
        if self.link is not None:
            self._set_state('connecting', 'Reconnecting…')
            self.link.reconnect()
        elif self.matrix.signed_in:
            self.start()

    def close_link(self):
        self.poll_timer.stop()
        link, self.link = self.link, None
        self.printer = None if link else self.printer
        if link is not None:
            threading.Thread(target=link.close, daemon=True).start()
        if self.state in ('connected', 'connecting', 'offline', 'kicked'):
            self._set_state('idle')

    # ------------------------------------------------------------------ status and commands
    def poll(self, include_attributes=False):
        if not self.connected:
            return
        link, model = self.link, self.model()
        want_attrs = include_attributes or not self.attrs
        def work():
            result = {'device': link.request(cloud.query(cloud.STATUS, model))['Data'],
                      'job': link.request(cloud.query(cloud.PRINT_STATUS, model))['Data']}
            if want_attrs:
                result['attrs'] = link.request(cloud.query(cloud.ATTRIBUTES, model))['Data']
            return result
        def done(values):
            if link is not self.link:
                return
            self.device, self.job = values['device'], values['job']
            if 'attrs' in values:
                self.attrs = values['attrs']
            self.status = cloud.summarize_status(self.device, self.job, self.attrs)
            self.status_changed.emit()
        self.run('poll', work, done, lambda error: None)

    def request(self, key, message, after=None, on_error=None):
        """Send one command over the cloud. State-changing commands are logged and never retried."""
        if self.link is None:
            self.message.emit('The printer is not connected to ELEGOO cloud yet.')
            return False
        cmd, link = message['Cmd'], self.link
        if cmd not in cloud.READ_ONLY:
            self.message.emit(f'Cloud: sending {cloud.COMMAND_NAMES[cmd]}…')
        def done(reply):
            if cmd not in cloud.READ_ONLY:
                self.message.emit('Cloud: ' + cloud.format_ack(cmd, reply))
                QTimer.singleShot(700, self.poll)
            if after:
                after(reply)
        return self.run(key, lambda: link.request(message), done, on_error)

    def list_files(self, path, done, failed=None):
        if self.link is None:
            return False
        link, model = self.link, self.model()
        def work():
            files = []
            for page in range(1, 41):
                batch = link.request(cloud.file_list(path, page, 50, model))['Data'].get('FileList') or []
                files += batch
                if len(batch) < 50:
                    break
            return files
        return self.run('files', work, done, failed)

    def shutdown(self):
        for timer in (self.poll_timer, self.token_timer, self.retry_timer):
            timer.stop()
        link, self.link = self.link, None
        if link is not None:
            link.close()


class SignInDialog(QDialog):
    """Popup sign-in: Password or Email code. Closes itself after a successful sign-in."""

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.setWindowTitle('Sign in to ELEGOO cloud')
        self.setModal(True)
        self.setMinimumWidth(460)
        self.cooldown = 0
        layout = QVBoxLayout(self)
        note = _label('Use the ELEGOO account your printer is bound to (the one in the ELEGOO app). The password is '
                      'encrypted and sent only to ELEGOO; it is never saved. You stay signed in until you choose Sign out.', 'muted')
        note.setWordWrap(True)
        layout.addWidget(note)
        self.tabs = QTabWidget()
        pw = QWidget()
        form = QFormLayout(pw)
        self.pw_email = QLineEdit(controller.email or os.environ.get('ELEGOO_EMAIL', ''))
        self.pw_email.setPlaceholderText('you@example.com')
        self.pw_password = QLineEdit(os.environ.get('ELEGOO_PASSWORD', ''))
        self.pw_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.pw_password.returnPressed.connect(self.sign_in_password)
        form.addRow('E-mail', self.pw_email)
        form.addRow('Password', self.pw_password)
        self.pw_button = _button('Sign in', self.sign_in_password, 'primary')
        form.addRow('', self.pw_button)
        self.tabs.addTab(pw, 'Password')
        code = QWidget()
        cform = QFormLayout(code)
        row = QHBoxLayout()
        self.code_email = QLineEdit(controller.email or os.environ.get('ELEGOO_EMAIL', ''))
        self.code_email.setPlaceholderText('you@example.com')
        row.addWidget(self.code_email, 1)
        self.send_code_button = _button('Send code', self.send_code)
        row.addWidget(self.send_code_button)
        cform.addRow('E-mail', row)
        self.code_value = QLineEdit()
        self.code_value.setPlaceholderText('Code from the e-mail')
        self.code_value.setMaxLength(8)
        self.code_value.returnPressed.connect(self.sign_in_code)
        cform.addRow('Code', self.code_value)
        self.code_button = _button('Sign in', self.sign_in_code, 'primary')
        cform.addRow('', self.code_button)
        self.tabs.addTab(code, 'Email code')
        layout.addWidget(self.tabs)
        self.status = _label('')
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        if controller.problem:
            self.say(controller.problem, True)
            self.pw_button.setEnabled(False)
            self.code_button.setEnabled(False)
            self.send_code_button.setEnabled(False)
        elif controller.state_text and controller.state == 'signed-out':
            self.say(controller.state_text, True)

    def say(self, text, error=False):
        self.status.setStyleSheet('color:#f0b4ac' if error else 'color:#97a4aa')
        self.status.setText(text)

    def _failed(self, error):
        self.pw_button.setEnabled(True)
        self.code_button.setEnabled(True)
        self.say(str(error) or type(error).__name__, True)

    def _success(self):
        self.pw_password.clear()
        self.code_value.clear()
        self.accept()

    def sign_in_password(self):
        email, password = self.pw_email.text().strip(), self.pw_password.text()
        if not email or not password:
            self.say('Enter your e-mail and password.', True)
            return
        self.pw_button.setEnabled(False)
        self.say('Signing in…')
        self.controller.sign_in_password(email, password, self._success, self._failed)

    def send_code(self):
        email = self.code_email.text().strip()
        try:
            cloud.check_email(email)
        except ValueError as error:
            self.say(str(error), True)
            return
        self.send_code_button.setEnabled(False)
        self.say('Asking ELEGOO to e-mail a code…')
        def done():
            self.say(f'Code sent to {email}. Check your inbox (and spam), then enter it below.')
            self.cooldown = CODE_COOLDOWN_S
            self._tick()
            self.timer.start(1000)
            self.code_value.setFocus()
        def failed(error):
            self.send_code_button.setEnabled(True)
            self.say('Could not send the code: ' + (str(error) or type(error).__name__), True)
        self.controller.send_code(email, done, failed)

    def _tick(self):
        if self.cooldown <= 0:
            self.timer.stop()
            self.send_code_button.setText('Send code')
            self.send_code_button.setEnabled(True)
            return
        self.send_code_button.setEnabled(False)
        self.send_code_button.setText(f'Resend in {self.cooldown}s')
        self.cooldown -= 1

    def sign_in_code(self):
        email, code = self.code_email.text().strip(), self.code_value.text().strip()
        self.code_button.setEnabled(False)
        self.say('Signing in…')
        self.controller.sign_in_code(email, code, self._success, self._failed)


class PairPrinterDialog(QDialog):
    """Add printer to cloud: bind a printer to the signed-in account with the 6-letter PIN from its screen."""

    MANUAL = '__manual__'

    def __init__(self, controller, lan_printers=(), parent=None):
        super().__init__(parent)
        self.controller = controller
        self.cancel_event = threading.Event()
        self.busy = False
        self.setWindowTitle('Add printer to ELEGOO cloud')
        self.setModal(True)
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        note = _label('On the printer, open <b>Settings → Bind device</b>. It shows a 6-letter PIN. Type it here instead '
                      'of scanning the QR code with the ELEGOO app. The printer needs internet access.', 'muted')
        note.setWordWrap(True)
        layout.addWidget(note)
        form = QFormLayout()
        self.printer_box = QComboBox()
        bound = set(controller.serials()) if controller.signed_in else set()
        for p in lan_printers:
            board = str(getattr(p, 'board', '') or '')
            if not board:
                continue
            model = str(getattr(p, 'model', '') or cloud.DEFAULT_MACHINE_TYPE)
            name = str(getattr(p, 'name', '') or model)
            ip = str(getattr(p, 'ip', '') or '')
            suffix = ' · already on this account' if board in bound else ''
            self.printer_box.addItem(f'{name} · {ip} · {board}{suffix}', (board, model, name))
        self.printer_box.addItem('Other printer (type the serial, or leave it empty)', self.MANUAL)
        self.printer_box.currentIndexChanged.connect(self._choose)
        form.addRow('Printer', self.printer_box)
        self.serial_edit = QLineEdit()
        self.serial_edit.setPlaceholderText('MainboardID, or empty to look it up from the PIN')
        self.serial_edit.setMaxLength(32)
        self.serial_edit.setValidator(QRegularExpressionValidator(QRegularExpression(r'[A-Za-z0-9_]{0,32}'), self))
        form.addRow('Serial', self.serial_edit)
        self.model_edit = QLineEdit(cloud.DEFAULT_MACHINE_TYPE)
        self.model_edit.setMaxLength(64)
        form.addRow('Model', self.model_edit)
        self.pin_edit = QLineEdit()
        self.pin_edit.setPlaceholderText('ABCDEF')
        self.pin_edit.setMaxLength(6)
        self.pin_edit.setValidator(QRegularExpressionValidator(QRegularExpression(r'[A-Za-z]{0,6}'), self))
        self.pin_edit.textEdited.connect(self._upper)
        self.pin_edit.returnPressed.connect(self.pair)
        font = self.pin_edit.font()
        font.setPointSize(font.pointSize() + 6)
        font.setLetterSpacing(font.SpacingType.AbsoluteSpacing, 4)
        self.pin_edit.setFont(font)
        form.addRow('PIN', self.pin_edit)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText('Optional, e.g. Saturn (garage)')
        self.name_edit.setMaxLength(cloud.MAX_NAME_LENGTH)
        form.addRow('Name', self.name_edit)
        layout.addLayout(form)
        self.status = _label('Confirm on the printer screen if it asks. Pairing waits up to 2 minutes.', 'muted')
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.status)
        row = QHBoxLayout()
        row.addStretch()
        self.pair_button = _button('Pair', self.pair, 'primary')
        row.addWidget(self.pair_button)
        self.close_button = _button('Cancel', self.reject)
        row.addWidget(self.close_button)
        layout.addLayout(row)
        controller.pair_progress.connect(self._progress)
        self.result_printer = None
        self._choose()
        if not controller.signed_in:
            self.say('Sign in to ELEGOO cloud first.', True)
            self.pair_button.setEnabled(False)

    def _choose(self, *_):
        data = self.printer_box.currentData()
        manual = data == self.MANUAL
        self.serial_edit.setEnabled(manual and not self.busy)
        if manual:
            self.serial_edit.clear()
        else:
            board, model, _name = data
            self.serial_edit.setText(board)
            self.model_edit.setText(model)

    def _upper(self, text):
        upper = text.upper()
        if upper != text:
            pos = self.pin_edit.cursorPosition()
            self.pin_edit.setText(upper)
            self.pin_edit.setCursorPosition(pos)

    def say(self, text, error=False):
        self.status.setStyleSheet('color:#f0b4ac' if error else 'color:#97a4aa')
        self.status.setText(text)

    def _progress(self, text):
        if self.busy:
            self.say(text)

    def _set_busy(self, busy):
        self.busy = busy
        for widget in (self.printer_box, self.model_edit, self.pin_edit, self.name_edit):
            widget.setEnabled(not busy)
        self.serial_edit.setEnabled(not busy and self.printer_box.currentData() == self.MANUAL)
        self.pair_button.setEnabled(not busy)
        self.close_button.setText('Stop waiting' if busy else ('Done' if self.result_printer else 'Cancel'))

    def values(self):
        """Validated (serial, pcode, pin, name); serial may be '' (looked up from the PIN)."""
        serial = self.serial_edit.text().strip()
        if serial:
            serial = cloud.check_serial(serial)
        return serial, cloud.check_pcode(self.model_edit.text()), cloud.check_pin(self.pin_edit.text()), \
            cloud.check_device_name(self.name_edit.text())

    def pair(self, force=False):
        if self.busy or not self.controller.signed_in:
            return
        try:
            serial, pcode, pin, name = self.values()
        except ValueError as error:
            self.say(str(error), True)
            return
        self.cancel_event.clear()
        self._set_busy(True)
        self.say('Force binding…' if force else 'Checking the PIN with ELEGOO…')
        started = self.controller.pair_printer(serial, pcode, pin, name, self._paired, self._failed, force=force,
                                               cancelled=self.cancel_event.is_set)
        if not started:
            self._set_busy(False)
            self.say('Pairing is already running.', True)

    def _paired(self, result):
        self.result_printer = result.printer
        self._set_busy(False)
        self.pin_edit.clear()
        self.pair_button.setEnabled(False)
        if result.already:
            self.say(f'{result.printer.name} ({result.printer.serial}) is already on your ELEGOO account.')
        else:
            self.say(f'Paired: {result.printer.name} ({result.printer.serial}) is on your account and appears in the Cloud list.')
        self.close_button.setText('Done')

    def _failed(self, error):
        self._set_busy(False)
        if isinstance(error, cloud.BindNeedsForce):
            self.say(str(error), True)
            if confirm(self, 'Force bind?', 'This printer may be bound to another account; force bind?\n\n'
                       'Force binding moves it to your account and removes it from the other one. Only do this for a '
                       'printer you own.'):
                self.pair(force=True)
            return
        self.say(str(error) or type(error).__name__, True)

    def reject(self):
        if self.busy:
            self.cancel_event.set()
            self.say('Stopping…')
            return
        super().reject()

    def done(self, code):
        self.cancel_event.set()
        try:
            self.controller.pair_progress.disconnect(self._progress)
        except (RuntimeError, TypeError):
            pass
        super().done(code)


class AccountDialog(QDialog):
    """Small popup for a signed-in account: who, connection, Reconnect and Sign out."""

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.setWindowTitle('ELEGOO cloud account')
        self.setMinimumWidth(380)
        layout = QVBoxLayout(self)
        layout.addWidget(_label('SIGNED IN', 'eyebrow'))
        self.who = _label(controller.email or 'ELEGOO account', 'metric')
        layout.addWidget(self.who)
        names = ', '.join(f'{p.name} ({p.serial[:8]}…)' for p in controller.printers) or 'none loaded yet'
        printers = _label('Printers on this account: ' + names, 'muted')
        printers.setWordWrap(True)
        layout.addWidget(printers)
        self.state = _label(indicator_html(controller.state))
        layout.addWidget(self.state)
        note = _label('You stay signed in: the session is renewed automatically. Signing out removes the saved session from this PC.', 'muted')
        note.setWordWrap(True)
        layout.addWidget(note)
        row = QHBoxLayout()
        row.addWidget(_button('Reconnect', controller.reconnect))
        row.addStretch()
        self.sign_out_button = _button('Sign out', self.sign_out, 'danger')
        row.addWidget(self.sign_out_button)
        row.addWidget(_button('Close', self.accept))
        layout.addLayout(row)

    def sign_out(self):
        if confirm(self, 'Sign out', 'Sign out of ELEGOO cloud? Cloud controls stop until you sign in again.'):
            self.controller.sign_out()
            self.accept()


class ExposureDialog(QDialog):
    """Live exposure for the running print (Cmd 135): seconds in the UI, milliseconds on the wire."""

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.setWindowTitle('Live exposure (ELEGOO cloud)')
        layout = QVBoxLayout(self)
        info = _label('Changes the running print only; the slice file is not changed. Not yet hardware-verified on this '
                      'firmware. Tick the values to change.', 'muted')
        info.setWordWrap(True)
        layout.addWidget(info)
        s = cloud.summarize_status(controller.device, controller.job, controller.attrs)
        self.current = _label(f"Current job: normal {s['normal_exposure_s']:.3f} s · bottom {s['bottom_exposure_s']:.3f} s · "
                              f"{s['bottom_layers']} bottom layers" if s['printing'] else 'No print is running.')
        layout.addWidget(self.current)
        form = QFormLayout()
        def seconds(value):
            box = QDoubleSpinBox()
            box.setRange(cloud.MIN_EXPOSURE_S, cloud.MAX_EXPOSURE_S)
            box.setDecimals(3)
            box.setSingleStep(0.1)
            box.setSuffix(' s')
            box.setValue(value)
            return box
        self.normal_check, self.normal_box = QCheckBox('Normal exposure'), seconds(s['normal_exposure_s'] or 2.5)
        self.bottom_check, self.bottom_box = QCheckBox('Bottom exposure'), seconds(s['bottom_exposure_s'] or 30)
        self.layers_check, self.layers_box = QCheckBox('Bottom layers'), QSpinBox()
        self.layers_box.setRange(1, cloud.MAX_BOTTOM_LAYERS)
        self.layers_box.setValue(s['bottom_layers'] or 4)
        form.addRow(self.normal_check, self.normal_box)
        form.addRow(self.bottom_check, self.bottom_box)
        form.addRow(self.layers_check, self.layers_box)
        layout.addLayout(form)
        buttons = QDialogButtonBox()
        self.apply_button = buttons.addButton('Apply to running print…', QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.apply)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def message(self):
        normal = round(self.normal_box.value(), 3) if self.normal_check.isChecked() else None
        bottom = round(self.bottom_box.value(), 3) if self.bottom_check.isChecked() else None
        layers = self.layers_box.value() if self.layers_check.isChecked() else None
        return normal, bottom, layers, cloud.change_exposure(normal, bottom, layers, self.controller.model())

    def apply(self):
        try:
            normal, bottom, layers, message = self.message()
        except ValueError as error:
            QMessageBox.warning(self, 'Live exposure', str(error))
            return
        changes = []
        if normal is not None:
            changes.append(f'Normal exposure → {normal:.3f} s ({message["Data"]["NormalExposureTime"]:g} ms)')
        if bottom is not None:
            changes.append(f'Bottom exposure → {bottom:.3f} s ({message["Data"]["BottomExposureTime"]:g} ms)')
        if layers is not None:
            changes.append(f'Bottom layers → {layers}')
        warnings = cloud.exposure_warnings(self.controller.job, normal, bottom)
        text = '\n'.join(changes) + '\n\nWarnings:\n• ' + '\n• '.join(warnings) + '\n\nSend this change to the printer?'
        if confirm(self, 'Change exposure on the running print', text):
            self.controller.request('exposure', message)
            self.accept()


class CloudHistoryDialog(QDialog):
    """Print history over the cloud (used when the printer is selected in Cloud mode)."""

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.setWindowTitle('Print history (ELEGOO cloud)')
        self.resize(760, 520)
        layout = QVBoxLayout(self)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(['Job', 'Started', 'Duration', 'Status'])
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self.detail)
        layout.addWidget(self.table, 1)
        self.detail_label = _label('Loading history…', 'muted')
        self.detail_label.setWordWrap(True)
        self.detail_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.detail_label)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        controller.request('history', cloud.query(cloud.HISTORY_LIST, controller.model()), self.fill,
                           lambda error: self.detail_label.setText(str(error)))

    def fill(self, reply):
        data = reply['Data']
        samples = {s.get('TaskUID'): s for s in data.get('HistorySampleInfo') or [] if isinstance(s, dict)}
        rows = [samples.get(uid, {'TaskUID': uid}) for uid in data.get('HistoryList') or []]
        self.table.setRowCount(len(rows))
        for row, item in enumerate(rows):
            name = QTableWidgetItem(item.get('TaskName') or item.get('TaskUID', ''))
            name.setData(Qt.ItemDataRole.UserRole, item.get('TaskUID'))
            self.table.setItem(row, 0, name)
            self.table.setItem(row, 1, QTableWidgetItem(_when(item.get('BeginTime'))))
            self.table.setItem(row, 2, QTableWidgetItem(_minutes((item.get('PrintTime') or 0) / 1000) if item.get('PrintTime') else '—'))
            self.table.setItem(row, 3, QTableWidgetItem(str(item.get('TaskStatus', '—'))))
        self.detail_label.setText(f'{len(rows)} job(s). Select one for details.')

    def detail(self):
        rows = {index.row() for index in self.table.selectedIndexes()}
        if len(rows) != 1:
            return
        uid = self.table.item(rows.pop(), 0).data(Qt.ItemDataRole.UserRole)
        try:
            message = cloud.history_detail(uid, self.controller.model())
        except ValueError:
            return
        def done(reply):
            d = reply['Data']
            self.detail_label.setText(
                f"{d.get('TaskName', uid)}\nStarted {_when(d.get('BeginTime'))} · ended {_when(d.get('EndTime'))} · "
                f"{_minutes((d.get('PrintTime') or 0) / 1000)} · layers printed {d.get('AlreadyPrintLayer', '?')} · "
                f"layer height {float(d.get('LayerHeight') or 0):.3f} mm · resin {d.get('ResinName') or '—'} · "
                f"status {d.get('TaskStatus', '—')}")
        self.controller.request('history-detail', message, done, lambda error: None)


class CloudSection(QFrame):
    """ELEGOO CLOUD strip inside the dashboard: indicator, Z motion, light, exposure and rename.

    target() returns the cloud serial for the selected dashboard printer (or None);
    lan_printing() tells whether the LAN status reports an active print."""

    def __init__(self, controller, target, lan_printing=lambda: False, open_account=None, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.target = target
        self.lan_printing = lan_printing
        self.open_account = open_account or (lambda: None)
        self.setObjectName('cloudSection')
        self.setStyleSheet('QFrame#cloudSection { border:none; border-left:1px solid #303a40; }'
                           'QFrame#cloudSection QPushButton { padding:3px 6px; }'
                           'QFrame#cloudSection QDoubleSpinBox { padding:2px 4px; }'
                           'QFrame#cloudSection QPushButton#link { background:transparent; border:none; color:#b9e4c7;'
                           ' text-decoration:underline; padding:1px 2px; text-align:left; }')
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 0, 0, 0)
        layout.setSpacing(3)

        def pair(left, right):
            row = QHBoxLayout()
            row.setSpacing(4)
            row.addWidget(left, 1)
            row.addWidget(right, 1)
            return row

        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(_label('CLOUD', 'eyebrow'))
        self.indicator = _label('')
        top.addWidget(self.indicator, 1)
        self.reconnect_button = _button('Reconnect', controller.reconnect)
        self.reconnect_button.setToolTip('Drop the cloud connection and connect again.')
        top.addWidget(self.reconnect_button)
        layout.addLayout(top)
        self.hint_button = _button('Sign in to ELEGOO cloud to enable', self.open_account)
        self.hint_button.setObjectName('link')
        self.hint_button.setCursor(Qt.CursorShape.PointingHandCursor)
        layout.addWidget(self.hint_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.z_label = _label('Z —', 'metric')
        layout.addWidget(self.z_label)
        self.distance = QDoubleSpinBox()
        self.distance.setRange(0.01, cloud.MAX_MOVE_MM)
        self.distance.setDecimals(2)
        self.distance.setSingleStep(0.1)
        self.distance.setValue(1.0)
        self.distance.setSuffix(' mm')
        self.distance.setToolTip(f'Move distance, up to {cloud.MAX_MOVE_MM:g} mm; moves over {cloud.CONFIRM_MOVE_MM:g} mm ask first.')
        self.up_button = ArrowButton('Up', True, lambda: self.move(True))
        self.down_button = ArrowButton('Down', False, lambda: self.move(False))
        layout.addLayout(pair(self.distance, self.up_button))
        self.home_button = _button('Home Z…', self.home)
        layout.addLayout(pair(self.home_button, self.down_button))
        self.stop_motion_button = _button('■ STOP', self.stop_motion, 'danger')
        self.stop_motion_button.setToolTip('Emergency stop for the Z motor.')
        self.light_button = _button('Light: —', self.toggle_light)
        self.light_button.setToolTip('Printer light. Click to switch it off or on.')
        self.light_on_button = self.light_button   # kept for older callers
        layout.addLayout(pair(self.stop_motion_button, self.light_button))
        self.exposure_button = _button('Exposure…', self.exposure)
        self.exposure_button.setToolTip('Change exposure of the running print (cloud).')
        self.rename_button = _button('Rename…', self.rename)
        layout.addLayout(pair(self.exposure_button, self.rename_button))
        layout.addStretch()
        self.controls = [self.up_button, self.down_button, self.home_button, self.stop_motion_button,
                         self.light_button, self.exposure_button, self.rename_button]
        for signal in (controller.state_changed, controller.status_changed, controller.account_changed, controller.printers_changed):
            signal.connect(lambda *args: self.update_view())
        self.update_view()

    def state(self):
        c = self.controller
        if not c.signed_in:
            return 'signed-out'
        serial = self.target()
        if not serial:
            return 'unmatched'
        if c.serial != serial:
            return 'connecting' if c.find(serial) else 'unmatched'
        return c.state

    def active(self):
        return self.state() == 'connected'

    def printing(self):
        return self.controller.printing() or bool(self.lan_printing())

    def update_view(self):
        state = self.state()
        self.indicator.setText(indicator_html(state))
        self.indicator.setToolTip(self.controller.state_text or '')
        signed = self.controller.signed_in
        self.hint_button.setVisible(not signed)
        self.reconnect_button.setVisible(signed and state not in ('unmatched', 'signed-out'))
        active = state == 'connected'
        printing = self.printing()
        for b in self.controls:
            b.setEnabled(active)
        for b in (self.up_button, self.down_button, self.home_button):
            b.setEnabled(active and not printing)
        self.exposure_button.setEnabled(active and printing)
        self.light_state = self.controller.status.get('light_on') if active else None
        if self.light_state is not None:
            self.light_state = bool(self.light_state)
        self.light_button.setEnabled(active and self.light_state is not None)
        self.light_button.setText('Light: —' if self.light_state is None else ('Light: On' if self.light_state else 'Light: Off'))
        self.stop_motion_button.setEnabled(signed and self.controller.link is not None and state != 'unmatched')
        z = self.controller.status.get('z') if active else None
        self.z_label.setText(f'Z {z:.2f} mm' if isinstance(z, (int, float)) else 'Z —')
        hint = '' if active else ('Sign in to ELEGOO cloud to enable Z, light, exposure and rename.' if not signed else
                                  'This printer is not bound to the signed-in ELEGOO account.' if state == 'unmatched' else
                                  self.controller.state_text or 'Waiting for the cloud connection.')
        self.setToolTip(hint)

    # ------------------------------------------------------------------ actions
    def _model(self):
        return self.controller.model()

    def move(self, up):
        if self.printing():
            QMessageBox.warning(self, 'Move Z', 'A print is active. Stop the print before moving the Z axis.')
            return
        distance = round(self.distance.value(), 2)
        try:
            message = cloud.move_z(distance, up, self._model())
        except ValueError as error:
            QMessageBox.warning(self, 'Move Z', str(error))
            return
        if cloud.move_needs_confirmation(distance) and not confirm(
                self, 'Confirm large move', f'Move the build plate {"up" if up else "down"} by {distance:g} mm?\n\n'
                'Check that nothing blocks the plate. Moving down onto the vat or a cured part can damage the film or screen.'):
            return
        self.controller.request('motion', message)

    def home(self):
        if self.printing():
            QMessageBox.warning(self, 'Home Z', 'A print is active. Stop the print before homing.')
            return
        if confirm(self, 'Home Z', 'Home the Z axis now? The plate moves to its home position.'):
            self.controller.request('motion', cloud.home_z(self._model()))

    def stop_motion(self):
        self.controller.request('stop-motion', cloud.stop_motion(self._model()))

    def set_light(self, on):
        self.controller.request('light', cloud.light(on, self._model()))

    def toggle_light(self):
        """One light button: send the opposite of the light state last reported by the printer."""
        if not self.active():
            return
        state = self.controller.status.get('light_on')
        if state is None:
            return
        self.set_light(not bool(state))

    def exposure(self):
        ExposureDialog(self.controller, self).exec()

    def rename(self):
        current = self.controller.status.get('name') or (self.controller.printer.name if self.controller.printer else '')
        name, ok = QInputDialog.getText(self, 'Rename printer', f'New printer name (max {cloud.MAX_NAME_LENGTH} characters):',
                                        text=current or '')
        if not ok:
            return
        try:
            message = cloud.rename_printer(name, self._model())
        except ValueError as error:
            QMessageBox.warning(self, 'Rename printer', str(error))
            return
        def done(_):
            self.controller.attrs = {}
            QTimer.singleShot(800, lambda: self.controller.poll(include_attributes=True))
            QTimer.singleShot(1500, self.controller.load_printers)
        self.controller.request('rename', message, done)
