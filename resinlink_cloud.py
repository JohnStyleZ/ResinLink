"""ELEGOO cloud control for stock-firmware printers (Matrix account API + Agora RTM).

Stock Saturn 4 Ultra 16K firmware accepts motion, light, print and file commands only
through ELEGOO's cloud: the printer and this PC both need internet access, and the
printer must be bound to the ELEGOO account used here. There is no LAN path for these
commands.

This module has no Qt dependency. It contains:
  * the Matrix login encryption (AES-256-CBC + RSA PKCS#1 v1.5 key wrapping),
  * a small Matrix HTTPS client with a token cache kept in the user's app-data folder,
  * RTM message envelopes and validated command builders,
  * CloudLink, which serialises requests over a transport and matches replies.

Credentials are never stored: the password is used once to obtain tokens. Only the
access/refresh tokens are cached (see SessionStore) and they can be cleared with sign-out.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import queue
import re
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, unquote_plus, urlencode, urlsplit

MATRIX_BASE = 'https://matrix.elegoo.com'
CLIENT_ID = 'account'
USER_AGENT = 'ElegooMatrix/1.3.0'
AGORA_APP_ID = 'd035320941e34cd5bc4ec106eff05580'
BELONG = 'LCD'
PROTOCOL_VERSION = '0.0.1'
DEFAULT_MACHINE_TYPE = 'Saturn 4 Ultra 16K'
SESSION_FILE = 'cloud-session.json'

MAX_MOVE_MM = 200.0
CONFIRM_MOVE_MM = 10.0
MIN_EXPOSURE_S = 0.001
MAX_EXPOSURE_S = 99.999
MAX_BOTTOM_LAYERS = 200
MAX_NAME_LENGTH = 32

# Commands present in the firmware RTM table that ResinLink exposes.
STATUS, PRINT_STATUS, ATTRIBUTES = 0, 1, 2
START_PRINT, PAUSE_PRINT, STOP_PRINT, RESUME_PRINT = 128, 129, 130, 131
MOVE, CHANGE_PARAMETERS = 134, 135
HISTORY_LIST, HISTORY_DETAIL, FILE_INFO, FILE_LIST = 136, 137, 138, 144
HOME, MOTOR_STOP, RENAME, LIGHT, DELETE_FILES = 145, 146, 150, 151, 152

COMMAND_NAMES = {
    STATUS: 'device status', PRINT_STATUS: 'print status', ATTRIBUTES: 'attributes',
    START_PRINT: 'start print', PAUSE_PRINT: 'pause print', STOP_PRINT: 'stop print',
    RESUME_PRINT: 'resume print', MOVE: 'move Z', CHANGE_PARAMETERS: 'change print parameters',
    HISTORY_LIST: 'history list', HISTORY_DETAIL: 'history detail', FILE_INFO: 'file info',
    FILE_LIST: 'file list', HOME: 'home Z', MOTOR_STOP: 'stop motion', RENAME: 'rename printer',
    LIGHT: 'light', DELETE_FILES: 'delete files',
}
READ_ONLY = frozenset({STATUS, PRINT_STATUS, ATTRIBUTES, HISTORY_LIST, HISTORY_DETAIL, FILE_INFO, FILE_LIST})
SUPPORTED = frozenset(COMMAND_NAMES)
# Sent by the ELEGOO app but absent from this firmware's dispatcher (no reply, no effect).
UNSUPPORTED = {153: 'auto resin feed', 154: 'tank heater', 155: 'unknown', 156: 'unknown',
               162: 'stream control', 403: 'unknown'}
SLOW_REPLIES = {FILE_INFO: 20.0, HISTORY_LIST: 12.0, FILE_LIST: 12.0}

SECRET_KEYS = ('token', 'secret', 'password', 'aeskey', 'aesiv', 'license')


class CloudError(Exception):
    """A cloud request failed with a readable message (server code/message kept when known)."""

    def __init__(self, message='', code=None, server_message=''):
        super().__init__(message)
        self.code = code
        self.server_message = server_message


class CloudNetworkError(CloudError):
    """ELEGOO could not be reached. The session is kept; retry later."""


class CloudAuthError(CloudError):
    """Tokens are missing or rejected; the user needs to sign in."""


AUTH_ERROR_CODES = (401, 10401, 'A0230', 'A0231')


class CommandUncertain(CloudError):
    """A state-changing command may or may not have reached the printer. Never retried."""


def redact(value):
    """Copy of value with token-like strings truncated to 8 characters."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if isinstance(item, str) and any(word in key.lower() for word in SECRET_KEYS):
                out[key] = item[:8] + '…' if item else item
            else:
                out[key] = redact(item)
        return out
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


# ---------------------------------------------------------------- login encryption

def pkcs7_pad(data: bytes, block: int = 16) -> bytes:
    count = block - len(data) % block
    return data + bytes([count]) * count


def pkcs7_unpad(data: bytes, block: int = 16) -> bytes:
    if not data or len(data) % block:
        raise ValueError('Invalid padded length.')
    count = data[-1]
    if not 1 <= count <= block or data[-count:] != bytes([count]) * count:
        raise ValueError('Invalid PKCS#7 padding.')
    return data[:-count]


def aes_encrypt(text, key: bytes, iv: bytes) -> str:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    raw = text.encode('utf-8') if isinstance(text, str) else bytes(text)
    encryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return base64.b64encode(encryptor.update(pkcs7_pad(raw)) + encryptor.finalize()).decode('ascii')


def aes_decrypt(encoded: str, key: bytes, iv: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    return pkcs7_unpad(decryptor.update(base64.b64decode(encoded)) + decryptor.finalize())


def rsa_wrap(public_key_b64: str, data: bytes) -> str:
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.hazmat.primitives.serialization import load_der_public_key
    key = load_der_public_key(base64.b64decode(public_key_b64))
    return base64.b64encode(key.encrypt(data, padding.PKCS1v15())).decode('ascii')


def build_login_payload(email, password, public_key_b64, key=None, iv=None, client_id=CLIENT_ID):
    """Matrix e-mail/password login body. key (32 B) and iv (16 B) are random unless injected for tests."""
    email = (email or '').strip()
    if not email or '@' not in email:
        raise ValueError('Enter the e-mail address of your ELEGOO account.')
    if not password:
        raise ValueError('Enter your ELEGOO account password.')
    key = key if key is not None else secrets.token_bytes(32)
    iv = iv if iv is not None else secrets.token_bytes(16)
    if len(key) != 32 or len(iv) != 16:
        raise ValueError('AES-256-CBC needs a 32-byte key and a 16-byte IV.')
    return {'clientId': client_id, 'email': email, 'encryptEmail': aes_encrypt(email, key, iv),
            'password': aes_encrypt(password, key, iv), 'aesIv': rsa_wrap(public_key_b64, iv),
            'aesKey': rsa_wrap(public_key_b64, key), 'reEncode': True}


# ---------------------------------------------------------------- token cache

class SessionStore:
    """Token cache in the per-user app-data folder (never in the repository)."""

    def __init__(self, path):
        self.path = Path(path)

    def load(self):
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and data.get('accessToken') else None

    def save(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix('.tmp')
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream)
        tmp.replace(self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def clear(self):
        self.path.unlink(missing_ok=True)


@dataclass
class CloudPrinter:
    serial: str
    name: str
    model: str
    user_id: int

    @property
    def device_uid(self):
        return f'{self.user_id}{self.serial}'


@dataclass
class RtmCredentials:
    uid: str
    token: str
    expires: float
    user_id: int
    app_id: str = AGORA_APP_ID

    def channel(self):
        return str(self.user_id)


@dataclass
class RtcCredentials:
    """Agora RTC viewer credentials for the cloud camera (slicer rtcUserId 2258, never the app's 2257)."""
    channel: str
    uid: int
    token: str
    expires: float
    app_id: str = AGORA_APP_ID


class MatrixClient:
    """ELEGOO Matrix HTTPS API: login (password or e-mail code), token refresh, devices and RTM tokens.

    The session (tokens only, never the password) is restored from the SessionStore on start.
    Access tokens last about 7 days and refresh tokens about 30; ensure_token() refreshes ahead
    of expiry. Network failures never sign the user out; only a rejected refresh does.
    """

    ACCOUNT_PATH = '/api/v1/account-center-server/account-info/account'
    SEND_EMAIL_CODE_PATH = '/api/v1/account-center-server/verify-code/email'
    EMAIL_CODE_LOGIN_PATH = '/api/v1/account-center-server/account-auth/login_with_check/email/code'
    REFRESH_PATH = '/api/v1/account-center-server/account-auth/token/refresh'
    LOGIN_USE_TYPE = 2  # Matrix app: 2 = login, 3 = reset password, 4 = verify e-mail

    def __init__(self, store: SessionStore, http=None, base=MATRIX_BASE, clock=time.time):
        self.store = store
        self.base = base
        self.clock = clock
        if http is None:
            import requests
            http = requests.Session()
        self.http = http
        self.lock = threading.RLock()
        self.session = store.load()

    # -- low level
    def request(self, method, path, payload=None, auth=True, body=None, extra_headers=None):
        """JSON request. body (str) sends those exact bytes instead of payload, for signed requests."""
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json', 'User-Agent': USER_AGENT}
        if auth:
            session = self.session
            if not session:
                raise CloudAuthError('Sign in to your ELEGOO account.')
            headers['Authorization'] = 'Bearer ' + session['accessToken']
        headers.update(extra_headers or {})
        try:
            if body is None:
                response = self.http.request(method, self.base + path, json=payload, headers=headers, timeout=20)
            else:
                response = self.http.request(method, self.base + path, data=body.encode('utf-8'), headers=headers, timeout=20)
        except Exception as error:
            raise CloudNetworkError('Cannot reach the ELEGOO cloud: ' + type(error).__name__) from None
        try:
            body = response.json()
        except ValueError:
            if response.status_code >= 500:
                raise CloudNetworkError(f'ELEGOO cloud returned HTTP {response.status_code}.') from None
            raise CloudError(f'ELEGOO cloud returned HTTP {response.status_code} without JSON.') from None
        code = body.get('code') if isinstance(body, dict) else None
        message = (body.get('msg') or '') if isinstance(body, dict) else ''
        if response.status_code == 401 or code in AUTH_ERROR_CODES:
            raise CloudAuthError(f'ELEGOO sign-in rejected ({code}: {message or "unauthorized"}).', code, message)
        if code != 0:
            raise CloudError(f'ELEGOO cloud error {code}: {message or "request rejected"}', code, message)
        return body.get('data')

    @property
    def signed_in(self):
        return bool(self.session)

    @property
    def email(self):
        return (self.session or {}).get('email', '')

    def _store_tokens(self, data, email=None):
        if isinstance(data, dict) and isinstance(data.get('loginRespVO'), dict):
            data = data['loginRespVO']
        if not isinstance(data, dict) or not (data.get('token') or data.get('accessToken')):
            raise CloudError('ELEGOO cloud did not return a session token.')
        previous = self.session or {}
        now = self.clock()
        access_ms = float(data.get('accessTokenExpireTime') or 0)
        refresh_ms = float(data.get('refreshTokenExpireTime') or 0)
        self.session = {
            'email': email or previous.get('email', ''),
            'accessToken': data.get('token') or data.get('accessToken'),
            'refreshToken': data.get('refreshToken') or previous.get('refreshToken', ''),
            'accessExpires': access_ms / 1000 if access_ms else now + 7 * 86400,
            'refreshExpires': refresh_ms / 1000 if refresh_ms else previous.get('refreshExpires', now + 30 * 86400),
            'accountId': data.get('accountId') or previous.get('accountId', ''),
            'savedAt': now,
        }
        self.store.save(self.session)

    # -- account
    def login(self, email, password):
        key_data = self.request('POST', '/api/v1/account-center-server/account-auth/key', {'clientId': CLIENT_ID}, auth=False)
        public_key = (key_data or {}).get('publicKey')
        if not public_key:
            raise CloudError('ELEGOO cloud did not return a login key.')
        key, iv = secrets.token_bytes(32), secrets.token_bytes(16)
        payload = build_login_payload(email, password, public_key, key, iv)
        try:
            data = self.request('POST', '/api/v1/account-center-server/account-auth/login/email/password', payload, auth=False)
        except CloudAuthError as error:
            raise CloudAuthError('ELEGOO rejected the e-mail or password' + (f': {error.server_message}' if error.server_message else '.'),
                                 error.code, error.server_message) from None
        if isinstance(data, str):
            data = json.loads(aes_decrypt(data, key, iv))
        with self.lock:
            self._store_tokens(data, email.strip())
        return self.session

    def send_email_code(self, email):
        """Ask ELEGOO to e-mail a one-time sign-in code (Matrix: verify-code/email, useType 2)."""
        email = check_email(email)
        self.request('POST', self.SEND_EMAIL_CODE_PATH, {'email': email, 'useType': self.LOGIN_USE_TYPE}, auth=False)
        return True

    def login_with_code(self, email, code):
        """Sign in with the e-mailed code (Matrix: login_with_check/email/code)."""
        email = check_email(email)
        code = str(code or '').strip()
        if not re.fullmatch(r'[0-9A-Za-z]{4,8}', code):
            raise ValueError('Enter the verification code from the e-mail.')
        try:
            data = self.request('POST', self.EMAIL_CODE_LOGIN_PATH, {'clientId': CLIENT_ID, 'email': email, 'code': code}, auth=False)
        except CloudAuthError as error:
            raise CloudAuthError('ELEGOO rejected the code' + (f': {error.server_message}' if error.server_message else '.'),
                                 error.code, error.server_message) from None
        with self.lock:
            self._store_tokens(data, email)
        return self.session

    def refresh(self):
        with self.lock:
            session = self.session
            if not session or not session.get('refreshToken'):
                raise CloudAuthError('Sign in to your ELEGOO account.')
            if session.get('refreshExpires') and session['refreshExpires'] <= self.clock():
                self._forget()
                raise CloudAuthError('Your ELEGOO sign-in expired (30 days). Sign in again.')
            try:
                data = self.request('POST', self.REFRESH_PATH, {'refreshToken': session['refreshToken'], 'clientId': CLIENT_ID})
            except CloudNetworkError:
                raise
            except CloudError:
                self._forget()
                raise CloudAuthError('Your ELEGOO sign-in expired. Sign in again.') from None
            self._store_tokens(data)

    def ensure_token(self, margin=600):
        """Refresh when the access token expires within margin seconds. Network errors keep the session."""
        with self.lock:
            if not self.session:
                raise CloudAuthError('Sign in to your ELEGOO account.')
            if self.session.get('accessExpires', 0) - self.clock() > margin:
                return False
            self.refresh()
            return True

    def restore(self):
        """Validate the cached session without a password: refresh if needed, then read the account.

        Returns True when signed in. Raises CloudAuthError (session cleared) only when ELEGOO rejects it,
        CloudNetworkError when offline (session kept for a later retry)."""
        if not self.session:
            raise CloudAuthError('Sign in to your ELEGOO account.')
        self.ensure_token()
        try:
            account = self.request('GET', self.ACCOUNT_PATH) or {}
        except CloudAuthError:
            self.refresh()
            account = self.request('GET', self.ACCOUNT_PATH) or {}
        if isinstance(account, dict) and account.get('email') and not self.session.get('email'):
            with self.lock:
                self.session['email'] = account['email']
                self.store.save(self.session)
        return True

    def _forget(self):
        self.session = None
        self.store.clear()

    def logout(self):
        with self.lock:
            self._forget()

    def call(self, method, path, payload=None):
        self.ensure_token()
        try:
            return self.request(method, path, payload)
        except CloudAuthError:
            self.refresh()
            return self.request(method, path, payload)

    # -- devices and RTM
    def _slicer_tokens(self):
        return self.call('GET', '/api/v1/device-management-server/device/list/agora-token?source=slicer') or {}

    def device_rows(self):
        data = self.call('GET', DEVICE_LIST_PATH) or []
        return data if isinstance(data, list) else []

    def printers(self):
        return parse_printers(self.device_rows())

    def rtm_credentials(self):
        token = self._slicer_tokens().get('agoraToken') or {}
        if not token.get('rtmUserId') or not token.get('rtmToken'):
            raise CloudError('ELEGOO cloud did not return messaging credentials for this account.')
        return RtmCredentials(uid=str(token['rtmUserId']), token=token['rtmToken'],
                              expires=float(token.get('rtmExpiresIn') or self.clock() + 3600),
                              user_id=int(token['userId']))

    def rtc_credentials(self, serial):
        token = self._slicer_tokens().get('agoraToken') or {}
        if not token.get('rtcUserId') or not token.get('rtcToken'):
            raise CloudError('ELEGOO cloud did not return camera credentials for this account.')
        return RtcCredentials(channel=str(serial), uid=int(token['rtcUserId']), token=token['rtcToken'],
                              expires=float(token.get('rtcExpiresIn') or self.clock() + 3600))

    # -- pairing: bind a printer to this account with the PIN from its "Bind device" screen
    def pincode_detail(self, pcode, pin):
        """Read-only: which printer a PIN belongs to (serialNo, pcode, pincode, expiresIn)."""
        query = urlencode({'pcode': check_pcode(pcode), 'pincode': check_pin(pin)}, quote_via=quote)
        data = self.call('GET', PINCODE_DETAIL_PATH + '?' + query)
        return data if isinstance(data, dict) else {}

    def bind_printer(self, serial, pcode, pin, name='', manual_confirm=True):
        """Ask ELEGOO to bind the printer (slicer API). Raises BindNeedsForce on 30007 (bound elsewhere)."""
        payload = bind_payload(serial, pcode, pin, name, manual_confirm)
        try:
            return self.call('POST', BIND_PATH, payload)
        except CloudAuthError:
            raise
        except CloudError as error:
            raise bind_error(error) from None

    def api_signing_secret(self, user_id=None):
        """Per-session secret the ELEGOO app uses for signed requests (mqtt-link/mqtt-client 'secret')."""
        if user_id is None:
            token = self._slicer_tokens().get('agoraToken') or {}
            user_id = token.get('userId')
        if not user_id:
            raise CloudError('ELEGOO cloud did not return the account id needed to sign the request.')
        client_id = mqtt_client_id(user_id, int(self.clock() * 1000))
        data = self.call('GET', MQTT_CLIENT_PATH + '?mqttClientId=' + quote(client_id, safe=''))
        secret = (data or {}).get('secret') if isinstance(data, dict) else None
        if not secret:
            raise CloudError('ELEGOO cloud did not return a signing secret, so force bind is not possible.')
        return str(secret)

    def force_bind_printer(self, serial, pcode, pin, manual_confirm=True, user_id=None):
        """Signed force bind (ELEGOO app: device-management-server/device/bind/force) after error 30007."""
        payload = bind_payload(serial, pcode, pin, '', manual_confirm, include_name=False)
        body = compact_json(payload)
        def attempt():
            secret = self.api_signing_secret(user_id)
            headers = api_signing_headers(body, secret, FORCE_BIND_PATH, int(self.clock() * 1000))
            return self.request('POST', FORCE_BIND_PATH, auth=True, body=body, extra_headers=headers)
        self.ensure_token()
        try:
            try:
                return attempt()
            except CloudAuthError:
                self.refresh()
                return attempt()
        except CloudAuthError:
            raise
        except CloudError as error:
            raise bind_error(error) from None

    def bound_row(self, serial):
        for row in self.device_rows():
            if isinstance(row, dict) and str(row.get('serialNo')) == serial and row.get('bindStatus', 1) == 1:
                return row
        return None


# ---------------------------------------------------------------- pairing

DEVICE_LIST_PATH = '/api/v1/device-management-server/device/list'
BIND_PATH = '/api/v1/device-management-server/device/bind'
FORCE_BIND_PATH = '/api/v1/device-management-server/device/bind/force'
PINCODE_DETAIL_PATH = '/api/v1/device-management-server/device/pincode/detail'
MQTT_CLIENT_PATH = '/api/v1/device-management-server/mqtt-link/mqtt-client'
SIGNING_INFO = b'device-management-sign'
BIND_WAIT_S = 120.0
BIND_POLL_S = 3.0
# Error codes and texts from the ELEGOO app (api_util.dart handlerError).
CODE_BAD_SERIAL, CODE_BOUND_ELSEWHERE, CODE_BIND_PENDING, CODE_BAD_PIN, CODE_MODEL_MISMATCH = 30003, 30007, 30008, 30010, 30012
CODE_MODEL_UNKNOWN = 60210
BIND_ERRORS = {
    CODE_BAD_SERIAL: 'ELEGOO does not recognise that serial number. Check the MainboardID.',
    CODE_BOUND_ELSEWHERE: 'This printer is already bound to another ELEGOO account.',
    CODE_BAD_PIN: 'Wrong or expired PIN. Open Bind device on the printer again and type the new 6 letters.',
    CODE_MODEL_MISMATCH: 'The printer model and PIN do not match. Check the model and the PIN.',
    CODE_MODEL_UNKNOWN: 'ELEGOO does not know this printer model.',
}


class BindNeedsForce(CloudError):
    """Bind refused with 30007: the printer is bound to another account; a force bind can take it over."""


class BindTimeout(CloudError):
    """The bind was accepted but the printer never appeared on the account."""


def bind_error(error):
    text = BIND_ERRORS.get(error.code)
    if error.code == CODE_BOUND_ELSEWHERE:
        return BindNeedsForce(text, error.code, error.server_message)
    if text:
        detail = f' (ELEGOO {error.code}' + (f': {error.server_message})' if error.server_message else ')')
        return CloudError(text + detail, error.code, error.server_message)
    return error


def check_pin(pin):
    value = re.sub(r'[\s-]', '', str(pin or '')).upper()
    if not re.fullmatch(r'[A-Z]{6}', value):
        raise ValueError('Enter the 6-letter PIN shown on the printer (Settings → Bind device).')
    return value


def check_serial(serial):
    value = str(serial or '').strip()
    if not re.fullmatch(r'\w{12,32}', value, re.ASCII):
        raise ValueError('Enter the printer serial (MainboardID): 12–32 letters and digits.')
    return value


def check_pcode(pcode):
    value = str(pcode or '').strip() or DEFAULT_MACHINE_TYPE
    if len(value) > 64 or any(ord(c) < 32 for c in value):
        raise ValueError('Enter the printer model, for example "Saturn 4 Ultra 16K".')
    return value


def check_device_name(name):
    value = str(name or '').strip()
    if len(value) > MAX_NAME_LENGTH or any(ord(c) < 32 for c in value):
        raise ValueError(f'Printer name: at most {MAX_NAME_LENGTH} characters.')
    return value


def bind_payload(serial, pcode, pin, name='', manual_confirm=True, include_name=True):
    """Body for device/bind (slicer SDK field order). manualConfirm=True: PIN typed by hand."""
    payload = {'serialNo': check_serial(serial), 'pcode': check_pcode(pcode), 'pincode': check_pin(pin)}
    name = check_device_name(name)
    if include_name:
        payload['deviceName'] = name
    payload['manualConfirm'] = bool(manual_confirm)
    return payload


def compact_json(payload):
    """Same bytes as Dart's jsonEncode: no spaces, non-ASCII kept."""
    return json.dumps(payload, separators=(',', ':'), ensure_ascii=False)


def mqtt_client_id(user_id, now_ms):
    return f'elegooapp{user_id}-{int(now_ms)}'


def canonical_query(path):
    """Sorted 'key=value' pairs of the query, without any signature parameter (ApiRequestSigner.canonicalQuery)."""
    query = urlsplit(path).query
    pairs = []
    for part in query.split('&') if query else []:
        key, _, value = part.partition('=')
        key = unquote_plus(key)
        if key.lower() in ('signature', 'x-signature'):
            continue
        pairs.append(f'{key}={unquote_plus(value)}')
    return '&'.join(sorted(pairs))


def create_nonce():
    return secrets.token_bytes(8).hex()


def signing_key(secret):
    """HKDF-SHA256 (zero salt, info 'device-management-sign', 32 bytes) of the session secret."""
    prk = hmac.new(bytes(32), str(secret).encode('utf-8'), hashlib.sha256).digest()
    return hmac.new(prk, SIGNING_INFO + b'\x01', hashlib.sha256).digest()


def api_signing_headers(body, secret, path, timestamp_ms, nonce=None):
    """X-Timestamp / X-Nonce / X-Sign-Alg / X-Signature, as the ELEGOO app's ApiRequestSigner.headers builds them."""
    if not secret:
        raise CloudError('API signing secret is missing.')
    nonce = nonce or create_nonce()
    stamp = str(int(timestamp_ms))
    body_md5 = hashlib.md5(body.encode('utf-8')).hexdigest()
    text = f'{canonical_query(path)}\n{body_md5}\n{stamp}\n{nonce}'
    signature = hashlib.md5(signing_key(secret) + b'\n' + text.encode('utf-8')).hexdigest()
    return {'X-Timestamp': stamp, 'X-Nonce': nonce, 'X-Sign-Alg': 'MD5', 'X-Signature': signature}


@dataclass
class PairResult:
    printer: CloudPrinter
    already: bool = False
    forced: bool = False


def pair_printer(client, serial, pcode, pin, name='', force=False, progress=None, cancelled=None,
                 wait=BIND_WAIT_S, interval=BIND_POLL_S, sleep=time.sleep, clock=time.monotonic):
    """PIN pairing: check the PIN (read-only), bind, then poll the device list until the printer appears.

    serial may be empty: the PIN detail says which printer it belongs to. Raises BindNeedsForce (30007)
    when force is False, BindTimeout when the printer never shows up (not confirmed, rejected, or offline)."""
    say = progress or (lambda text: None)
    cancelled = cancelled or (lambda: False)
    pin = check_pin(pin)
    pcode = check_pcode(pcode)
    name = check_device_name(name)
    serial = check_serial(serial) if str(serial or '').strip() else ''
    if serial:
        row = client.bound_row(serial)
        if row:
            return PairResult(parse_printers([row])[0], already=True)
    say('Checking the PIN with ELEGOO…')
    try:
        detail = client.pincode_detail(pcode, pin)
    except CloudAuthError:
        raise
    except CloudError as error:
        raise bind_error(error) from None
    pin_serial = str(detail.get('serialNo') or '')
    if serial and pin_serial and pin_serial != serial:
        raise CloudError(f'That PIN belongs to a different printer (serial {pin_serial}), not {serial}. '
                         'Check which printer shows it.')
    serial = serial or pin_serial
    if not serial:
        raise CloudError('ELEGOO did not say which printer this PIN belongs to. Choose the printer or type its serial.')
    serial = check_serial(serial)
    pcode = check_pcode(detail.get('pcode') or pcode)
    say('Sending the bind request…')
    pending = False
    try:
        if force:
            client.force_bind_printer(serial, pcode, pin)
        else:
            client.bind_printer(serial, pcode, pin, name)
    except BindNeedsForce:
        raise
    except CloudError as error:
        if error.code != CODE_BIND_PENDING:
            raise
        pending = True
    say('Waiting for the printer. Confirm on the printer screen if it asks.')
    end = clock() + wait
    while True:
        if cancelled():
            raise CloudError('Pairing cancelled. If you already confirmed on the printer, press Refresh in the Cloud list.')
        try:
            row = client.bound_row(serial)
        except CloudNetworkError:
            row = None
        if row:
            return PairResult(parse_printers([row])[0], forced=force)
        if clock() >= end:
            raise BindTimeout('The printer did not appear on your account within 2 minutes. If the printer asked you to '
                              'confirm, tap Confirm there and try again; if you pressed Reject, or the PIN expired, open '
                              'Bind device again for a new PIN.' + (' (ELEGOO reported the bind as pending.)' if pending else ''))
        sleep(interval)


def check_email(email):
    email = str(email or '').strip()
    if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', email):
        raise ValueError('Enter the e-mail address of your ELEGOO account.')
    return email


def parse_printers(rows):
    printers = []
    for row in rows or []:
        if not isinstance(row, dict) or not row.get('serialNo') or row.get('bindStatus', 1) != 1:
            continue
        model = row.get('pcode') or DEFAULT_MACHINE_TYPE
        printers.append(CloudPrinter(serial=str(row['serialNo']), name=row.get('deviceName') or model,
                                     model=model, user_id=int(row.get('userId') or 0)))
    return printers


# ---------------------------------------------------------------- messages

def envelope(cmd, data=None, machine_type=DEFAULT_MACHINE_TYPE):
    if cmd not in SUPPORTED:
        name = UNSUPPORTED.get(cmd)
        raise ValueError(f'Cmd {cmd} ({name}) is not supported by this firmware.' if name
                         else f'Cmd {cmd} is not supported by ResinLink cloud control.')
    return {'Cmd': int(cmd), 'Belong': BELONG, 'ProVer': PROTOCOL_VERSION,
            'MachineType': machine_type or DEFAULT_MACHINE_TYPE, 'Data': dict(data or {})}


def to_wire(message):
    """Compact JSON string as published over RTM (the SDK must receive a string, not an object)."""
    return json.dumps(message, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def parse_reply(text):
    try:
        message = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(message, dict) or not isinstance(message.get('Cmd'), int):
        return None
    if message.get('Belong', BELONG) != BELONG:
        return None
    if not isinstance(message.get('Data'), dict):
        message['Data'] = {}
    return message


def _number(value, name):
    if isinstance(value, bool):
        raise ValueError(name + ' must be a number.')
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(name + ' must be a number.') from None
    if number != number or number in (float('inf'), float('-inf')):
        raise ValueError(name + ' must be a finite number.')
    return number


def move_needs_confirmation(distance_mm):
    return _number(distance_mm, 'Distance') > CONFIRM_MOVE_MM


def move_z(distance_mm, up, machine_type=DEFAULT_MACHINE_TYPE):
    distance = round(_number(distance_mm, 'Distance'), 3)
    if not 0 < distance <= MAX_MOVE_MM:
        raise ValueError(f'Distance must be more than 0 and at most {MAX_MOVE_MM:g} mm.')
    # Dist must be a double on the wire (1.0, not 1); Dir 1 = up, 0 = down.
    return envelope(MOVE, {'Axis': 'Z', 'Dir': 1 if up else 0, 'Dist': float(distance)}, machine_type)


def home_z(machine_type=DEFAULT_MACHINE_TYPE):
    return envelope(HOME, {'Axis': ['Z']}, machine_type)


def stop_motion(machine_type=DEFAULT_MACHINE_TYPE):
    return envelope(MOTOR_STOP, {'Axis': ['Z']}, machine_type)


def light(on, machine_type=DEFAULT_MACHINE_TYPE):
    return envelope(LIGHT, {'ControlState': 1 if on else 0}, machine_type)


def query(cmd, machine_type=DEFAULT_MACHINE_TYPE):
    if cmd not in (STATUS, PRINT_STATUS, ATTRIBUTES, HISTORY_LIST):
        raise ValueError('Use the dedicated builder for this command.')
    return envelope(cmd, {}, machine_type)


def check_printer_path(path, allow_root=False):
    path = str(path or '')
    roots = ('/local', '/usb')
    if allow_root and path in ('/',) + roots:
        return path
    if not path.startswith(tuple(root + '/' for root in roots)) or path.endswith('/'):
        raise ValueError('Choose a file on /local or /usb.')
    if '\\' in path or any(part in ('', '.', '..') for part in path.split('/')[2:]) or any(ord(c) < 32 for c in path):
        raise ValueError('Printer path contains an unsafe component.')
    return path


def file_list(path='/local', page=1, page_size=50, machine_type=DEFAULT_MACHINE_TYPE):
    path = check_printer_path(path, allow_root=True)
    data = {'Path': path}
    if path != '/':
        if not (isinstance(page, int) and page >= 1 and isinstance(page_size, int) and 1 <= page_size <= 100):
            raise ValueError('Page must be at least 1 and page size between 1 and 100.')
        data.update(Page=page, PageSize=page_size)
    return envelope(FILE_LIST, data, machine_type)


def file_info(path, machine_type=DEFAULT_MACHINE_TYPE):
    return envelope(FILE_INFO, {'FilePath': check_printer_path(path)}, machine_type)


def history_detail(task_uid, machine_type=DEFAULT_MACHINE_TYPE):
    if not re.fullmatch(r'[0-9A-Za-z-]{8,64}', str(task_uid or '')):
        raise ValueError('Invalid history task id.')
    return envelope(HISTORY_DETAIL, {'TaskUID': str(task_uid)}, machine_type)


def start_print(path, start_layer=0, machine_type=DEFAULT_MACHINE_TYPE):
    if not isinstance(start_layer, int) or isinstance(start_layer, bool) or start_layer < 0:
        raise ValueError('Start layer must be zero or a positive whole number.')
    return envelope(START_PRINT, {'Filename': check_printer_path(path), 'StartLayer': start_layer}, machine_type)


def print_action(action, machine_type=DEFAULT_MACHINE_TYPE):
    commands = {'pause': PAUSE_PRINT, 'resume': RESUME_PRINT, 'stop': STOP_PRINT}
    if action not in commands:
        raise ValueError('Unknown print action.')
    return envelope(commands[action], {}, machine_type)


def rename_printer(name, machine_type=DEFAULT_MACHINE_TYPE):
    name = str(name or '').strip()
    if not name or len(name) > MAX_NAME_LENGTH:
        raise ValueError(f'Printer name must be 1-{MAX_NAME_LENGTH} characters.')
    if any(ord(c) < 32 for c in name) or any(c in name for c in '"\\/'):
        raise ValueError('Printer name cannot contain quotes, slashes or control characters.')
    return envelope(RENAME, {'MachineName': name}, machine_type)


def delete_files(paths, machine_type=DEFAULT_MACHINE_TYPE):
    paths = [check_printer_path(p) for p in (paths or [])]
    if not paths:
        raise ValueError('Choose at least one file to delete.')
    if len(set(paths)) != len(paths):
        raise ValueError('The same file was selected twice.')
    return envelope(DELETE_FILES, {'FilePath': paths}, machine_type)


def seconds_to_ms(seconds, name):
    value = round(_number(seconds, name), 3)
    if not MIN_EXPOSURE_S <= value <= MAX_EXPOSURE_S:
        raise ValueError(f'{name} must be between {MIN_EXPOSURE_S} and {MAX_EXPOSURE_S} seconds.')
    return float(round(value * 1000, 3))


def change_exposure(normal_s=None, bottom_s=None, bottom_layers=None, machine_type=DEFAULT_MACHINE_TYPE):
    """Cmd 135 for the running print. UI values are seconds; the firmware expects milliseconds."""
    data = {}
    if normal_s is not None:
        data['NormalExposureTime'] = seconds_to_ms(normal_s, 'Normal exposure')
    if bottom_s is not None:
        data['BottomExposureTime'] = seconds_to_ms(bottom_s, 'Bottom exposure')
    if bottom_layers is not None:
        if not isinstance(bottom_layers, int) or isinstance(bottom_layers, bool) or not 1 <= bottom_layers <= MAX_BOTTOM_LAYERS:
            raise ValueError(f'Bottom layers must be a whole number from 1 to {MAX_BOTTOM_LAYERS}.')
        data['BottomLayer'] = bottom_layers
    if not data:
        raise ValueError('Change at least one value.')
    return envelope(CHANGE_PARAMETERS, data, machine_type)


def exposure_warnings(current, normal_s=None, bottom_s=None):
    """Human warnings for a proposed live exposure change. current is a Cmd 1 Data dict."""
    warnings = []
    active = print_active(current)
    if not active:
        warnings.append('No print is running. The firmware applies Cmd 135 to the running job; the effect while idle is untested.')
    old_normal = float(current.get('ExposureTimeNormal') or 0) / 1000 if current else 0
    old_bottom = float(current.get('ExposureTimeBottom') or 0) / 1000 if current else 0
    for label, new, old in (('Normal', normal_s, old_normal), ('Bottom', bottom_s, old_bottom)):
        if new is None:
            continue
        if old and (new > old * 2 or new < old / 2):
            warnings.append(f'{label} exposure changes by more than 2× ({old:.3f} s → {new:.3f} s).')
        if label == 'Normal' and new > 15:
            warnings.append('Normal exposure above 15 s is unusual and can fuse details or stick to the film.')
        if label == 'Bottom' and new < 5:
            warnings.append('Bottom exposure below 5 s risks poor plate adhesion.')
    warnings.append('Live exposure change is not yet hardware-verified on this firmware. Watch the print; the change may last only for this job.')
    return warnings


# ---------------------------------------------------------------- status helpers

PRINT_STATES = {0: 'Idle'}


def print_active(print_status):
    data = print_status or {}
    return bool(data.get('TaskUID')) and int(data.get('PrintState') or 0) != 0


def summarize_status(device=None, print_status=None, attributes=None):
    device, job, attrs = device or {}, print_status or {}, attributes or {}
    summary = {
        'z': device.get('ZPost'), 'light_on': bool(device.get('Light')) if 'Light' in device else None,
        'release_film': device.get('ReleaseFilm'), 'release_film_max': attrs.get('ReleaseFilmMax'),
        'firmware': attrs.get('FirmwareVersion'), 'name': attrs.get('MachineName') or attrs.get('Name'),
        'printing': print_active(job), 'file': job.get('Filename') or '',
        'layer': int(job.get('CurrentLayer') or 0), 'layers': int(job.get('TotalLayer') or 0),
        'state': PRINT_STATES.get(int(job.get('PrintState') or 0), f'State {job.get("PrintState")}') if job else '—',
        'normal_exposure_s': float(job.get('ExposureTimeNormal') or 0) / 1000,
        'bottom_exposure_s': float(job.get('ExposureTimeBottom') or 0) / 1000,
        'bottom_layers': int(job.get('BottomLayer') or 0),
    }
    summary['progress'] = round(100 * summary['layer'] / summary['layers'], 1) if summary['layers'] else 0.0
    return summary


def format_ack(cmd, reply):
    ack = (reply or {}).get('Ack')
    name = COMMAND_NAMES.get(cmd, f'Cmd {cmd}')
    if ack in (0, None):
        return f'{name}: accepted by printer'
    return f'{name}: printer answered Ack {ack} (not applied or not allowed in the current state)'


# ---------------------------------------------------------------- request/response link

class _Waiter:
    def __init__(self, cmd, deadline):
        self.cmd, self.deadline = cmd, deadline
        self.event = threading.Event()
        self.reply = None
        self.error = None


class CloudLink:
    """Serialises RTM requests on one worker thread and matches replies by Cmd.

    transport_factory(credentials) returns an object with publish(text), poll() -> list[str],
    is_open() and close(). It is created and used only on the worker thread (Playwright needs that).
    State-changing commands are published at most once: if delivery is uncertain they fail with
    CommandUncertain and are never retried automatically.
    """

    def __init__(self, transport_factory, credentials, device_uid, on_message=None, on_state=None,
                 clock=time.monotonic, wall_clock=time.time, poll_interval=0.12, keep_open=False,
                 retry_delays=(2, 5, 10, 20, 30)):
        self.transport_factory = transport_factory
        self.credentials = credentials
        self.device_uid = device_uid
        self.on_message = on_message
        self.on_state = on_state
        self.clock = clock
        self.wall_clock = wall_clock
        self.poll_interval = poll_interval
        self.jobs = queue.Queue()
        self.waiters = []
        self.transport = None
        self.expires = 0.0
        self.running = True
        self.sent_count = 0
        self.keep_open = keep_open
        self.retry_delays = tuple(retry_delays)
        self.failures = 0
        self.next_attempt = 0.0
        self.auth_failed = False
        self.paused = False
        self.force_reconnect = threading.Event()
        self.state = 'connecting' if keep_open else 'idle'
        self.worker = threading.Thread(target=self._loop, daemon=True, name='resinlink-cloud-rtm')
        self.worker.start()

    def request(self, message, timeout=None, wait_reply=True):
        cmd = message['Cmd']
        if cmd not in SUPPORTED:
            raise ValueError(f'Cmd {cmd} is not supported.')
        timeout = timeout or SLOW_REPLIES.get(cmd, 8.0)
        waiter = _Waiter(cmd, None)
        self.jobs.put((to_wire(message), waiter, timeout, wait_reply))
        if not waiter.event.wait(timeout + 60):
            raise CloudError(f'{COMMAND_NAMES.get(cmd, cmd)}: no response from the cloud link.')
        if waiter.error:
            raise waiter.error
        return waiter.reply

    def reconnect(self):
        """Drop the current session and connect again now (manual retry)."""
        self.auth_failed = False
        self.force_reconnect.set()
        self.jobs.put(('__wake__',))

    def close(self):
        self.running = False
        self.jobs.put(None)
        self.worker.join(timeout=10)

    # -- worker side
    def _state(self, state, text):
        self.state = state
        if self.on_state:
            try:
                self.on_state(state, text)
            except Exception:
                pass

    def _ensure_open(self):
        if self.transport is not None and self.transport.is_open() and self.expires - self.wall_clock() > 300:
            return
        self._drop()
        last = None
        for attempt in range(1, 4):
            self._state('connecting', 'Connecting to ELEGOO cloud…' if attempt == 1 else f'Reconnecting (attempt {attempt})…')
            try:
                creds = self.credentials()
                self.transport = self.transport_factory(creds)
                self.expires = float(getattr(creds, 'expires', self.wall_clock() + 3600))
                self.failures = 0
                self.auth_failed = False
                self._state('connected', 'Connected through ELEGOO cloud')
                return
            except CloudAuthError:
                self.auth_failed = True
                self._state('auth', 'Sign-in required')
                raise
            except Exception as error:
                last = error
                self._drop()
        self._state('offline', 'Cloud connection failed; retrying automatically')
        raise CloudError('Could not connect to the ELEGOO cloud: ' + str(last))

    def _drop(self):
        if self.transport is not None:
            try:
                self.transport.close()
            except Exception:
                pass
        self.transport = None

    def _pump(self):
        if self.transport is None:
            return
        try:
            incoming = self.transport.poll()
        except Exception:
            self._drop()
            for waiter in self.waiters:
                waiter.error = (CloudError('Cloud connection dropped before the printer answered.')
                                if waiter.cmd in READ_ONLY else
                                CommandUncertain('Connection dropped after sending; check printer status before retrying.'))
                waiter.event.set()
            self.waiters.clear()
            self._state('offline', 'Cloud connection lost; reconnecting')
            return
        for item in incoming:
            text = item.get('message') if isinstance(item, dict) else item
            publisher = item.get('publisher') if isinstance(item, dict) else None
            if publisher and publisher != self.device_uid:
                continue
            message = parse_reply(text)
            if message is None:
                continue
            for waiter in self.waiters:
                if waiter.cmd == message['Cmd']:
                    waiter.reply = message
                    waiter.event.set()
                    self.waiters.remove(waiter)
                    break
            if self.on_message:
                try:
                    self.on_message(message)
                except Exception:
                    pass

    def _expire(self):
        now = self.clock()
        for waiter in list(self.waiters):
            if waiter.deadline is not None and now >= waiter.deadline:
                self.waiters.remove(waiter)
                name = COMMAND_NAMES.get(waiter.cmd, waiter.cmd)
                if waiter.cmd in READ_ONLY:
                    waiter.error = CloudError(f'{name}: the printer did not answer. Is it online?')
                else:
                    waiter.error = CommandUncertain(f'{name}: sent, but the printer did not confirm. Check status before retrying.')
                waiter.event.set()

    def _send(self, wire, waiter, timeout, wait_reply):
        retries = 2 if waiter.cmd in READ_ONLY else 1
        for attempt in range(retries):
            try:
                self._ensure_open()
            except CloudError as error:
                waiter.error = error
                waiter.event.set()
                return
            try:
                self.sent_count += 1
                self.transport.publish(wire)
            except Exception as error:
                self._drop()
                if waiter.cmd in READ_ONLY and attempt + 1 < retries:
                    continue
                waiter.error = (CloudError('Could not send the request: ' + str(error)) if waiter.cmd in READ_ONLY else
                                CommandUncertain('Sending failed part-way; the printer may or may not have received it. '
                                                 'Check status before retrying.'))
                waiter.event.set()
                return
            if not wait_reply:
                waiter.event.set()
                return
            waiter.deadline = self.clock() + timeout
            self.waiters.append(waiter)
            return

    def _maintain(self):
        """Keep the session open in the background (keep_open), with backoff; renew before RTM token expiry."""
        forced = self.force_reconnect.is_set()
        if forced:
            self.force_reconnect.clear()
            self._drop()
            self.failures = 0
            self.next_attempt = 0.0
        if not (self.keep_open or forced) or self.auth_failed or self.waiters:
            return
        if self.transport is not None and getattr(self.transport, 'kicked', False):
            # Same RTM user signed in elsewhere: reconnecting would kick the other client back and forth.
            self._drop()
            self.paused = True
            self._state('kicked', 'Cloud connection taken over by another ELEGOO client (ElegooSlicer or another '
                                  'ResinLink). Close it, then click Reconnect.')
            return
        if self.paused and not forced:
            return
        self.paused = False
        healthy = self.transport is not None and self.transport.is_open() and self.expires - self.wall_clock() > 300
        if healthy or self.clock() < self.next_attempt:
            return
        if self.transport is not None and not self.transport.is_open():
            self._state('offline', 'Cloud connection lost; reconnecting')
        try:
            self._ensure_open()
        except CloudAuthError:
            pass
        except CloudError:
            delay = self.retry_delays[min(self.failures, len(self.retry_delays) - 1)] if self.retry_delays else 30
            self.failures += 1
            self.next_attempt = self.clock() + delay

    def _loop(self):
        while self.running:
            try:
                job = self.jobs.get(timeout=self.poll_interval)
            except queue.Empty:
                job = None
            if job is None and not self.running:
                break
            if job is not None and job[0] == '__wake__':
                job = None
            self._maintain()
            self._pump()
            if job is not None:
                self._send(*job)
            self._expire()
        for waiter in self.waiters:
            waiter.error = CloudError('Cloud link closed.')
            waiter.event.set()
        self.waiters.clear()
        self._drop()
        try:
            while True:
                job = self.jobs.get_nowait()
                if job and len(job) > 1:
                    job[1].error = CloudError('Cloud link closed.')
                    job[1].event.set()
        except queue.Empty:
            pass
