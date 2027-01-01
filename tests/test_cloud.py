"""Offline tests for ELEGOO cloud control: crypto, envelopes, validation, Matrix client and RTM link.

No network, no printer and no account: HTTP and RTM transports are fakes.
"""
import base64
import hashlib
import io
import json
from PySide6.QtCore import Qt
import os
import tarfile
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

import resinlink_cloud as cloud
from tools import setup_agora_rtm

KEY = bytes(range(32))
IV = bytes(range(16, 32))


def rsa_pair():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = private.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return private, base64.b64encode(public).decode()


class CryptoTests(unittest.TestCase):
    def test_pkcs7_round_trip_and_rejects_bad_padding(self):
        for size in range(0, 33):
            data = bytes(size)
            padded = cloud.pkcs7_pad(data)
            self.assertEqual(len(padded) % 16, 0)
            self.assertGreater(len(padded), size)
            self.assertEqual(cloud.pkcs7_unpad(padded), data)
        with self.assertRaises(ValueError):
            cloud.pkcs7_unpad(b'\x00' * 15 + b'\x05')
        with self.assertRaises(ValueError):
            cloud.pkcs7_unpad(b'abc')

    def test_aes_256_cbc_known_answer(self):
        # AES-256-CBC/PKCS7, key 00..1f, IV 10..1f, plaintext "hello" (computed with openssl enc).
        self.assertEqual(cloud.aes_encrypt('hello', KEY, IV), 'BGjxpSaepyRbuExk1FbpTQ==')
        self.assertEqual(cloud.aes_decrypt('BGjxpSaepyRbuExk1FbpTQ==', KEY, IV), b'hello')

    def test_login_payload_wraps_key_and_iv_with_rsa(self):
        private, public = rsa_pair()
        payload = cloud.build_login_payload(' user@example.com ', 'pä55word', public, KEY, IV)
        self.assertEqual(payload['clientId'], 'account')
        self.assertIs(payload['reEncode'], True)
        self.assertEqual(payload['email'], 'user@example.com')
        key = private.decrypt(base64.b64decode(payload['aesKey']), padding.PKCS1v15())
        iv = private.decrypt(base64.b64decode(payload['aesIv']), padding.PKCS1v15())
        self.assertEqual((key, iv), (KEY, IV))
        self.assertEqual(cloud.aes_decrypt(payload['password'], key, iv).decode(), 'pä55word')
        self.assertEqual(cloud.aes_decrypt(payload['encryptEmail'], key, iv).decode(), 'user@example.com')
        self.assertNotIn('pä55word', json.dumps(payload, ensure_ascii=False))

    def test_login_payload_random_key_each_time_and_validation(self):
        _, public = rsa_pair()
        a = cloud.build_login_payload('a@b.c', 'x', public)
        b = cloud.build_login_payload('a@b.c', 'x', public)
        self.assertNotEqual(a['password'], b['password'])
        for email, password in (('', 'x'), ('nope', 'x'), ('a@b.c', '')):
            with self.assertRaises(ValueError):
                cloud.build_login_payload(email, password, public)
        with self.assertRaises(ValueError):
            cloud.build_login_payload('a@b.c', 'x', public, KEY[:16], IV)

    def test_redact_truncates_tokens(self):
        out = cloud.redact({'accessToken': 'abcdefghijklmnop', 'nested': [{'rtmToken': '0123456789'}], 'Cmd': 0})
        self.assertEqual(out['accessToken'], 'abcdefgh…')
        self.assertEqual(out['nested'][0]['rtmToken'], '01234567…')
        self.assertEqual(out['Cmd'], 0)


class MessageTests(unittest.TestCase):
    def test_envelope_and_wire_format(self):
        wire = cloud.to_wire(cloud.move_z(1, True))
        self.assertEqual(wire, '{"Cmd":134,"Belong":"LCD","ProVer":"0.0.1","MachineType":"Saturn 4 Ultra 16K",'
                               '"Data":{"Axis":"Z","Dir":1,"Dist":1.0}}')
        self.assertIn('"Dir":0,"Dist":2.5', cloud.to_wire(cloud.move_z('2.5', False)))
        self.assertEqual(cloud.envelope(0, machine_type='Other')['MachineType'], 'Other')

    def test_move_limits(self):
        self.assertEqual(cloud.move_z(200, True)['Data']['Dist'], 200.0)
        for bad in (0, -1, 200.01, float('nan'), float('inf'), 'x', True, None):
            with self.assertRaises(ValueError):
                cloud.move_z(bad, True)
        self.assertFalse(cloud.move_needs_confirmation(10))
        self.assertTrue(cloud.move_needs_confirmation(10.01))

    def test_motion_light_and_print_commands(self):
        self.assertEqual(cloud.home_z()['Data'], {'Axis': ['Z']})
        self.assertEqual(cloud.stop_motion()['Cmd'], 146)
        self.assertEqual(cloud.stop_motion()['Data'], {'Axis': ['Z']})
        self.assertEqual(cloud.light(True)['Data'], {'ControlState': 1})
        self.assertEqual(cloud.light(False)['Data'], {'ControlState': 0})
        self.assertEqual([cloud.print_action(a)['Cmd'] for a in ('pause', 'resume', 'stop')], [129, 131, 130])
        with self.assertRaises(ValueError):
            cloud.print_action('cancel')
        start = cloud.start_print('/local/a b.ctb')
        self.assertEqual((start['Cmd'], start['Data']), (128, {'Filename': '/local/a b.ctb', 'StartLayer': 0}))
        with self.assertRaises(ValueError):
            cloud.start_print('/local/a.ctb', -1)

    def test_file_commands_and_path_safety(self):
        self.assertEqual(cloud.file_list('/')['Data'], {'Path': '/'})
        self.assertEqual(cloud.file_list('/usb', 2, 50)['Data'], {'Path': '/usb', 'Page': 2, 'PageSize': 50})
        self.assertEqual(cloud.file_info('/local/x.ctb')['Data'], {'FilePath': '/local/x.ctb'})
        self.assertEqual(cloud.delete_files(['/local/a.ctb', '/usb/b.ctb'])['Data'], {'FilePath': ['/local/a.ctb', '/usb/b.ctb']})
        for bad in ('', 'x.ctb', '/etc/passwd', '/local/../etc', '/local/', '/local//x', '/local/a\\b', '/local/a\nb'):
            with self.assertRaises(ValueError):
                cloud.file_info(bad)
        for bad in ([], ['/local/a.ctb', '/local/a.ctb'], ['/local/..']):
            with self.assertRaises(ValueError):
                cloud.delete_files(bad)
        with self.assertRaises(ValueError):
            cloud.file_list('/local', 0, 50)
        with self.assertRaises(ValueError):
            cloud.file_list('/local', 1, 500)

    def test_history_and_rename(self):
        self.assertEqual(cloud.history_detail('14c582a0-f899-11f1-9ebf-40f4c9fea16d')['Cmd'], 137)
        with self.assertRaises(ValueError):
            cloud.history_detail('../x')
        self.assertEqual(cloud.rename_printer('  Saturn A  ')['Data'], {'MachineName': 'Saturn A'})
        for bad in ('', ' ', 'x' * 33, 'a"b', 'a/b', 'a\x01'):
            with self.assertRaises(ValueError):
                cloud.rename_printer(bad)

    def test_exposure_seconds_to_milliseconds(self):
        message = cloud.change_exposure(normal_s=2.5, bottom_s=0.001, bottom_layers=4)
        self.assertEqual(message['Cmd'], 135)
        self.assertEqual(message['Data'], {'NormalExposureTime': 2500.0, 'BottomExposureTime': 1.0, 'BottomLayer': 4})
        self.assertIn('"NormalExposureTime":2500.0', cloud.to_wire(message))
        self.assertEqual(cloud.change_exposure(normal_s=99.999)['Data'], {'NormalExposureTime': 99999.0})
        for kwargs in ({}, {'normal_s': 0.0004}, {'normal_s': 100}, {'bottom_s': -1}, {'bottom_layers': 0},
                       {'bottom_layers': 2.5}, {'bottom_layers': 201}):
            with self.assertRaises(ValueError):
                cloud.change_exposure(**kwargs)

    def test_exposure_warnings(self):
        idle = cloud.exposure_warnings({'TaskUID': '', 'PrintState': 0}, 2.5)
        self.assertTrue(any('No print is running' in w for w in idle))
        job = {'TaskUID': 'x', 'PrintState': 1, 'ExposureTimeNormal': 2000, 'ExposureTimeBottom': 30000}
        warnings = cloud.exposure_warnings(job, normal_s=5, bottom_s=3)
        self.assertTrue(any('more than 2×' in w for w in warnings))
        self.assertTrue(any('Bottom exposure below 5 s' in w for w in warnings))
        self.assertFalse(any('No print is running' in w for w in warnings))

    def test_unsupported_commands_rejected(self):
        for cmd in (153, 154, 162, 403, 256, 257, 147, 140):
            with self.assertRaises(ValueError):
                cloud.envelope(cmd)
        self.assertTrue(cloud.READ_ONLY <= cloud.SUPPORTED)
        self.assertFalse({128, 134, 135, 145, 146, 150, 151, 152} & cloud.READ_ONLY)

    def test_parse_reply_and_summary(self):
        reply = cloud.parse_reply('{"Cmd":0,"Belong":"LCD","ProVer":"0.0.2","Ack":0,"Data":{"ZPost":178.85000610351562,"Light":100,'
                                  '"ReleaseFilm":20791}}')
        self.assertEqual(reply['Cmd'], 0)
        for bad in ('nope', '[]', '{"Cmd":"0"}', '{"Cmd":0,"Belong":"FDM"}', None):
            self.assertIsNone(cloud.parse_reply(bad))
        self.assertEqual(cloud.parse_reply('{"Cmd":2}')['Data'], {})
        job = {'TaskUID': 'u', 'PrintState': 1, 'CurrentLayer': 50, 'TotalLayer': 200, 'Filename': '/local/a.ctb',
               'ExposureTimeNormal': 2500, 'ExposureTimeBottom': 30000, 'BottomLayer': 4}
        s = cloud.summarize_status(reply['Data'], job, {'FirmwareVersion': 'V1.5.9', 'ReleaseFilmMax': 60000})
        self.assertAlmostEqual(s['z'], 178.85, places=2)
        self.assertTrue(s['light_on'] and s['printing'])
        self.assertEqual((s['progress'], s['normal_exposure_s'], s['bottom_exposure_s']), (25.0, 2.5, 30.0))
        idle = cloud.summarize_status({}, {'TaskUID': '', 'PrintState': 0}, {})
        self.assertFalse(idle['printing'])
        self.assertEqual(idle['state'], 'Idle')
        self.assertIn('Ack 1', cloud.format_ack(151, {'Ack': 1}))
        self.assertIn('accepted', cloud.format_ack(151, {'Ack': 0}))


class FakeResponse:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def json(self):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


class FakeHttp:
    def __init__(self):
        self.private, self.public = rsa_pair()
        self.calls = []
        self.now_ms = int(time.time() * 1000)
        self.refresh_ok = True
        self.sent_codes = []
        self.offline = False
        self.revoked = set()

    def tokens(self, n):
        return {'token': f'access{n:026d}', 'refreshToken': f'refresh{n:025d}', 'accountId': 'acct',
                'accessTokenExpireTime': self.now_ms + 7 * 86400000, 'refreshTokenExpireTime': self.now_ms + 30 * 86400000}

    def request(self, method, url, json=None, headers=None, timeout=None):
        path = url.split('matrix.example', 1)[1]
        self.calls.append((method, path, json, dict(headers or {})))
        if path.endswith('/account-auth/key'):
            return FakeResponse({'code': 0, 'data': {'publicKey': self.public}})
        if path.endswith('/login/email/password'):
            key = self.private.decrypt(base64.b64decode(json['aesKey']), padding.PKCS1v15())
            iv = self.private.decrypt(base64.b64decode(json['aesIv']), padding.PKCS1v15())
            if cloud.aes_decrypt(json['password'], key, iv) != b'secret-pw':
                return FakeResponse({'code': 10003, 'msg': 'password error'})
            return FakeResponse({'code': 0, 'data': self.tokens(1)})
        if path.endswith('/token/refresh'):
            return FakeResponse({'code': 0, 'data': self.tokens(2)} if self.refresh_ok else {'code': 10401, 'msg': 'expired'})
        if path.endswith('/verify-code/email'):
            self.sent_codes.append(json)
            return FakeResponse({'code': 0, 'data': None} if json.get('email') != 'blocked@example.com'
                                else {'code': 10021, 'msg': 'Verification code sent too frequently'})
        if path.endswith('/login_with_check/email/code'):
            if json.get('code') != '123456':
                return FakeResponse({'code': 10015, 'msg': 'verification code incorrect'})
            return FakeResponse({'code': 0, 'data': self.tokens(3)})
        if path.endswith('/account-info/account'):
            if self.offline:
                raise ConnectionError('offline')
            if headers.get('Authorization') in self.revoked:
                return FakeResponse({'code': 401, 'msg': 'token invalid'}, 401)
            return FakeResponse({'code': 0, 'data': {'email': 'user@example.com'}})
        if path.endswith('/device/list'):
            return FakeResponse({'code': 0, 'data': [
                {'serialNo': 'b020a33df5520100', 'userId': 2257, 'pcode': 'Saturn 4 Ultra 16K', 'deviceName': 'Saturn', 'bindStatus': 1},
                {'serialNo': 'old', 'userId': 2257, 'bindStatus': 0}]})
        if 'agora-token' in path:
            return FakeResponse({'code': 0, 'data': {'agoraToken': {'userId': 2257, 'rtmUserId': 'prodslicer2257',
                                                                     'rtmToken': 'rtm-token', 'rtmExpiresIn': 2000000000}}})
        return FakeResponse({'code': 500, 'msg': 'unknown'})


class MatrixClientTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name) / 'appdata' / cloud.SESSION_FILE
        self.http = FakeHttp()
        self.client = cloud.MatrixClient(cloud.SessionStore(self.path), self.http, base='https://matrix.example')

    def tearDown(self):
        self.folder.cleanup()

    def test_login_saves_tokens_but_never_password(self):
        self.client.login('user@example.com', 'secret-pw')
        saved = self.path.read_text(encoding='utf-8')
        self.assertNotIn('secret-pw', saved)
        data = json.loads(saved)
        self.assertEqual(data['accessToken'], 'access' + '0' * 25 + '1')
        self.assertEqual(data['email'], 'user@example.com')
        login_call = self.http.calls[1]
        self.assertNotIn('Authorization', login_call[3])
        self.assertNotIn('secret-pw', json.dumps(login_call[2]))
        if os.name != 'nt':
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_wrong_password_raises_and_saves_nothing(self):
        with self.assertRaises(cloud.CloudError):
            self.client.login('user@example.com', 'wrong')
        self.assertFalse(self.path.exists())
        self.assertFalse(self.client.signed_in)

    def test_devices_and_rtm_credentials_use_bearer_token(self):
        self.client.login('user@example.com', 'secret-pw')
        printers = self.client.printers()
        self.assertEqual(len(printers), 1)
        self.assertEqual(printers[0].device_uid, '2257b020a33df5520100')
        self.assertEqual(self.http.calls[-1][3]['Authorization'], 'Bearer access' + '0' * 25 + '1')
        creds = self.client.rtm_credentials()
        self.assertEqual((creds.uid, creds.user_id, creds.channel(), creds.app_id),
                         ('prodslicer2257', 2257, '2257', cloud.AGORA_APP_ID))

    def test_session_reloaded_and_refreshed_near_expiry(self):
        self.client.login('user@example.com', 'secret-pw')
        later = cloud.MatrixClient(cloud.SessionStore(self.path), self.http, base='https://matrix.example',
                                   clock=lambda: time.time() + 7 * 86400)
        self.assertTrue(later.signed_in)
        later.printers()
        self.assertTrue(any(c[1].endswith('/token/refresh') for c in self.http.calls))
        self.assertEqual(later.session['accessToken'], 'access' + '0' * 25 + '2')

    def test_failed_refresh_requires_sign_in(self):
        self.client.login('user@example.com', 'secret-pw')
        self.http.refresh_ok = False
        later = cloud.MatrixClient(cloud.SessionStore(self.path), self.http, base='https://matrix.example',
                                   clock=lambda: time.time() + 8 * 86400)
        with self.assertRaises(cloud.CloudAuthError):
            later.printers()
        self.assertFalse(self.path.exists())

    def test_logout_and_errors(self):
        self.client.login('user@example.com', 'secret-pw')
        self.client.logout()
        self.assertFalse(self.path.exists())
        with self.assertRaises(cloud.CloudAuthError):
            self.client.printers()
        self.http.request = lambda *a, **k: FakeResponse(ValueError('html'), 502)
        with self.assertRaises(cloud.CloudError):
            self.client.request('GET', '/x', auth=False)

    def test_corrupt_session_ignored(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text('{not json', encoding='utf-8')
        self.assertFalse(cloud.MatrixClient(cloud.SessionStore(self.path), self.http).signed_in)


class FakeTransport:
    def __init__(self, replies=None, fail_publish=0, publisher='2257dev'):
        self.published = []
        self.replies = replies or {}
        self.fail_publish = fail_publish
        self.publisher = publisher
        self.inbox = []
        self.closed = False

    def publish(self, text):
        if self.fail_publish:
            self.fail_publish -= 1
            raise RuntimeError('publish failed')
        self.published.append(text)
        cmd = json.loads(text)['Cmd']
        if cmd in self.replies:
            self.inbox.append({'publisher': 'someone-else', 'message': json.dumps({'Cmd': cmd, 'Ack': 9, 'Data': {}})})
            self.inbox.append({'publisher': self.publisher, 'message': json.dumps(self.replies[cmd])})

    def poll(self):
        items, self.inbox = self.inbox, []
        return items

    def is_open(self):
        return not self.closed

    def close(self):
        self.closed = True


class CloudLinkTests(unittest.TestCase):
    def make(self, transport, opens=None):
        opens = opens if opens is not None else []
        def factory(creds):
            opens.append(creds)
            return transport
        creds = lambda: cloud.RtmCredentials('uid', 'tok', time.time() + 86400, 2257)
        link = cloud.CloudLink(factory, creds, '2257dev', poll_interval=0.01)
        self.addCleanup(link.close)
        return link

    def test_reply_matched_by_cmd_from_printer_only(self):
        transport = FakeTransport({0: {'Cmd': 0, 'Belong': 'LCD', 'Ack': 0, 'Data': {'ZPost': 178.85}}})
        link = self.make(transport)
        reply = link.request(cloud.query(cloud.STATUS))
        self.assertEqual(reply['Data']['ZPost'], 178.85)
        self.assertEqual(reply['Ack'], 0)
        self.assertEqual(json.loads(transport.published[0])['Cmd'], 0)

    def test_read_only_timeout(self):
        link = self.make(FakeTransport())
        with self.assertRaises(cloud.CloudError) as caught:
            link.request(cloud.query(cloud.STATUS), timeout=0.2)
        self.assertNotIsInstance(caught.exception, cloud.CommandUncertain)

    def test_write_timeout_is_uncertain_and_sent_once(self):
        transport = FakeTransport()
        link = self.make(transport)
        with self.assertRaises(cloud.CommandUncertain):
            link.request(cloud.move_z(1, False), timeout=0.2)
        self.assertEqual(len(transport.published), 1)
        self.assertIn('"Dist":1.0', transport.published[0])

    def test_write_publish_failure_never_retried(self):
        transport = FakeTransport({151: {'Cmd': 151, 'Ack': 0}}, fail_publish=1)
        link = self.make(transport)
        with self.assertRaises(cloud.CommandUncertain):
            link.request(cloud.light(True), timeout=0.5)
        self.assertEqual(transport.published, [])

    def test_read_only_publish_failure_retried_once(self):
        transport = FakeTransport({2: {'Cmd': 2, 'Ack': 0, 'Data': {'FirmwareVersion': 'V1.5.9'}}}, fail_publish=1)
        opens = []
        link = self.make(transport, opens)
        transport.closed = False
        self.assertEqual(link.request(cloud.query(cloud.ATTRIBUTES))['Data']['FirmwareVersion'], 'V1.5.9')
        self.assertEqual(len(transport.published), 1)
        self.assertEqual(len(opens), 2)

    def test_auth_error_propagates(self):
        def creds():
            raise cloud.CloudAuthError('Sign in')
        link = cloud.CloudLink(lambda c: FakeTransport(), creds, '2257dev', poll_interval=0.01)
        self.addCleanup(link.close)
        with self.assertRaises(cloud.CloudAuthError):
            link.request(cloud.query(cloud.STATUS), timeout=0.5)

    def test_unsupported_rejected_before_sending(self):
        transport = FakeTransport()
        link = self.make(transport)
        with self.assertRaises(ValueError):
            link.request({'Cmd': 154, 'Data': {}})
        self.assertEqual(transport.published, [])


class AgoraSetupTests(unittest.TestCase):
    def archive(self, sdk=b'window.AgoraRTM={};'):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode='w:gz') as tar:
            for name, data in (('package/agora-rtm.js', sdk), ('package/package.json', b'{}'), ('../evil.js', b'x')):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return buffer.getvalue()

    def test_verified_extract_keeps_only_known_files(self):
        sdk = b'window.AgoraRTM={};'
        payload = self.archive(sdk)
        asset = {'size': len(payload), 'sha256': hashlib.sha256(payload).hexdigest(), 'sdk_sha256': hashlib.sha256(sdk).hexdigest()}
        setup_agora_rtm.verify(payload, asset)
        with tempfile.TemporaryDirectory() as folder:
            path = setup_agora_rtm.extract(payload, Path(folder) / 'agora', asset)
            self.assertEqual(path.read_bytes(), sdk)
            self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ['agora-rtm.js', 'package.json'])
            self.assertFalse((Path(folder) / 'evil.js').exists())

    def test_tampered_archive_rejected(self):
        payload = self.archive()
        with self.assertRaises(ValueError):
            setup_agora_rtm.verify(payload)
        asset = {'size': len(payload), 'sha256': hashlib.sha256(payload).hexdigest(), 'sdk_sha256': '0' * 64}
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(ValueError):
            setup_agora_rtm.extract(payload, folder, asset)


class MatrixSessionTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / cloud.SESSION_FILE
        self.http = FakeHttp()
        self.client = cloud.MatrixClient(cloud.SessionStore(self.path), self.http, base='https://matrix.example')

    def reopen(self, offset=0):
        return cloud.MatrixClient(cloud.SessionStore(self.path), self.http, base='https://matrix.example',
                                  clock=lambda: time.time() + offset)

    def test_send_email_code_payload(self):
        self.assertTrue(self.client.send_email_code(' user@example.com '))
        method, path, body, headers = self.http.calls[-1]
        self.assertEqual((method, path), ('POST', '/api/v1/account-center-server/verify-code/email'))
        self.assertEqual(body, {'email': 'user@example.com', 'useType': 2})
        self.assertNotIn('Authorization', headers)
        self.assertFalse(self.path.exists())

    def test_send_code_shows_server_message(self):
        with self.assertRaises(cloud.CloudError) as caught:
            self.client.send_email_code('blocked@example.com')
        self.assertIn('too frequently', str(caught.exception))
        self.assertEqual(caught.exception.code, 10021)
        with self.assertRaises(ValueError):
            self.client.send_email_code('not-an-email')
        self.assertEqual(self.http.sent_codes, [{'email': 'blocked@example.com', 'useType': 2}])

    def test_code_login_payload_and_session(self):
        self.client.login_with_code('user@example.com', ' 123456 ')
        method, path, body, _ = self.http.calls[-1]
        self.assertEqual(path, '/api/v1/account-center-server/account-auth/login_with_check/email/code')
        self.assertEqual(body, {'clientId': 'account', 'email': 'user@example.com', 'code': '123456'})
        saved = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertEqual(saved['accessToken'], 'access' + '0' * 25 + '3')
        self.assertEqual(saved['email'], 'user@example.com')
        self.assertNotIn('123456', self.path.read_text(encoding='utf-8'))

    def test_wrong_code_reports_server_message(self):
        with self.assertRaises(cloud.CloudError) as caught:
            self.client.login_with_code('user@example.com', '000000')
        self.assertIn('verification code incorrect', str(caught.exception))
        self.assertFalse(self.client.signed_in)
        for bad in ('', '12', '12 34', '123456789'):
            with self.assertRaises(ValueError):
                self.client.login_with_code('user@example.com', bad)

    def test_restore_without_password(self):
        self.client.login('user@example.com', 'secret-pw')
        restored = self.reopen()
        calls = len(self.http.calls)
        self.assertTrue(restored.restore())
        paths = [c[1] for c in self.http.calls[calls:]]
        self.assertEqual(paths, ['/api/v1/account-center-server/account-info/account'])
        self.assertFalse(any('password' in c[1] for c in self.http.calls[calls:]))

    def test_restore_refreshes_expired_access_token(self):
        self.client.login('user@example.com', 'secret-pw')
        restored = self.reopen(8 * 86400)
        restored.restore()
        self.assertTrue(any(c[1].endswith('/token/refresh') for c in self.http.calls))
        self.assertEqual(restored.session['accessToken'], 'access' + '0' * 25 + '2')
        self.assertEqual(json.loads(self.path.read_text())['accessToken'], 'access' + '0' * 25 + '2')

    def test_restore_refreshes_when_token_revoked(self):
        self.client.login('user@example.com', 'secret-pw')
        self.http.revoked.add('Bearer access' + '0' * 25 + '1')
        restored = self.reopen()
        self.assertTrue(restored.restore())
        self.assertEqual(restored.session['accessToken'], 'access' + '0' * 25 + '2')

    def test_offline_restore_keeps_session(self):
        self.client.login('user@example.com', 'secret-pw')
        self.http.offline = True
        restored = self.reopen()
        with self.assertRaises(cloud.CloudNetworkError):
            restored.restore()
        self.assertTrue(restored.signed_in)
        self.assertTrue(self.path.exists())

    def test_network_error_during_refresh_keeps_session(self):
        self.client.login('user@example.com', 'secret-pw')
        restored = self.reopen(8 * 86400)
        original = self.http.request
        def failing(method, url, **kwargs):
            if url.endswith('/token/refresh'):
                raise ConnectionError('offline')
            return original(method, url, **kwargs)
        self.http.request = failing
        with self.assertRaises(cloud.CloudNetworkError):
            restored.ensure_token()
        self.assertTrue(self.path.exists())

    def test_expired_refresh_token_signs_out(self):
        self.client.login('user@example.com', 'secret-pw')
        restored = self.reopen(31 * 86400)
        with self.assertRaises(cloud.CloudAuthError):
            restored.restore()
        self.assertFalse(self.path.exists())

    def test_proactive_refresh_margin(self):
        self.client.login('user@example.com', 'secret-pw')
        early = self.reopen(5 * 86400)
        self.assertFalse(early.ensure_token())
        self.assertTrue(early.ensure_token(margin=3 * 86400))


class KeepOpenLinkTests(unittest.TestCase):
    def wait(self, condition, seconds=3):
        end = time.time() + seconds
        while time.time() < end:
            if condition():
                return True
            time.sleep(0.01)
        return False

    def test_opens_in_background_and_reconnects_after_drop(self):
        transports, states = [], []
        def factory(creds):
            t = FakeTransport({0: {'Cmd': 0, 'Ack': 0, 'Data': {'ZPost': 1.0}}})
            transports.append(t)
            return t
        creds = lambda: cloud.RtmCredentials('uid', 'tok', time.time() + 86400, 2257)
        link = cloud.CloudLink(factory, creds, '2257dev', on_state=lambda s, t: states.append(s), poll_interval=0.01,
                               keep_open=True, retry_delays=(0.05,))
        self.addCleanup(link.close)
        self.assertTrue(self.wait(lambda: link.state == 'connected'))
        self.assertEqual(len(transports), 1)
        self.assertEqual(transports[0].published, [])
        transports[0].closed = True
        self.assertTrue(self.wait(lambda: len(transports) == 2 and link.state == 'connected'))
        self.assertIn('offline', states)
        self.assertEqual(link.request(cloud.query(cloud.STATUS))['Data']['ZPost'], 1.0)
        link.reconnect()
        self.assertTrue(self.wait(lambda: len(transports) == 3))
        self.assertTrue(transports[1].closed)

    def test_renews_before_rtm_token_expiry(self):
        transports, expiries = [], [time.time() + 100, time.time() + 86400]
        def factory(creds):
            transports.append(FakeTransport())
            return transports[-1]
        creds = lambda: cloud.RtmCredentials('uid', 'tok', expiries[min(len(transports), 1)], 2257)
        link = cloud.CloudLink(factory, creds, '2257dev', poll_interval=0.01, keep_open=True, retry_delays=(0.05,))
        self.addCleanup(link.close)
        self.assertTrue(self.wait(lambda: len(transports) >= 2))
        self.assertTrue(transports[0].closed)

    def test_backoff_and_auth_stop(self):
        attempts = []
        def creds():
            attempts.append(1)
            raise cloud.CloudAuthError('Sign in')
        states = []
        link = cloud.CloudLink(lambda c: FakeTransport(), creds, '2257dev', on_state=lambda s, t: states.append(s),
                               poll_interval=0.01, keep_open=True)
        self.addCleanup(link.close)
        self.assertTrue(self.wait(lambda: 'auth' in states))
        time.sleep(0.2)
        self.assertEqual(len(attempts), 1)


class FakeLink:
    def __init__(self, replies=None, state='connected'):
        self.sent = []
        self.replies = replies or {}
        self.closed = False
        self.state = state
        self.reconnects = 0

    def request(self, message, timeout=None, wait_reply=True):
        self.sent.append(message)
        return self.replies.get(message['Cmd'], {'Cmd': message['Cmd'], 'Ack': 0, 'Data': {}})

    def reconnect(self):
        self.reconnects += 1

    def close(self):
        self.closed = True


class FakeMatrix:
    def __init__(self, signed_in=True, printers=None, restore_error=None):
        self.signed_in = signed_in
        self.email = 'user@example.com' if signed_in else ''
        self._printers = printers or [cloud.CloudPrinter('b020a33df5520100', 'Saturn', 'Saturn 4 Ultra 16K', 2257)]
        self.restore_error = restore_error
        self.calls = []

    def restore(self):
        self.calls.append('restore')
        if self.restore_error:
            if isinstance(self.restore_error, cloud.CloudAuthError):
                self.signed_in = False
            raise self.restore_error
        return True

    def ensure_token(self, margin=600):
        self.calls.append(('ensure', margin))
        return False

    def printers(self):
        return list(self._printers)

    def send_email_code(self, email):
        self.calls.append(('send', email))
        return True

    def login_with_code(self, email, code):
        self.calls.append(('code', email, code))
        if code != '123456':
            raise cloud.CloudError('ELEGOO cloud error 10015: verification code incorrect', 10015, 'verification code incorrect')
        self.signed_in, self.email = True, email

    def login(self, email, password):
        self.calls.append(('password', email))
        self.signed_in, self.email = True, email

    def logout(self):
        self.signed_in = False


IDLE = {0: {'Cmd': 0, 'Data': {'ZPost': 178.85, 'Light': 100}},
        1: {'Cmd': 1, 'Data': {'TaskUID': '', 'PrintState': 0}},
        2: {'Cmd': 2, 'Data': {'FirmwareVersion': 'V1.5.9', 'MachineName': 'Saturn'}}}


class CloudUiBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def wait(self, condition, seconds=3):
        end = time.time() + seconds
        while time.time() < end:
            self.app.processEvents()
            if condition():
                return True
            time.sleep(0.01)
        return False

    def factory(self, replies=None):
        self.links = []
        self.opened = []
        def make(m, printer, on_state=None):
            link = FakeLink(dict(replies or IDLE))
            self.links.append(link)
            self.opened.append(printer.serial)
            return link
        return make

    @property
    def link(self):
        return self.links[-1]

    def sent_cmds(self):
        return [m['Cmd'] for m in self.link.sent]

    def controller(self, matrix=None, settings=None, replies=None):
        import resinlink_cloud_ui
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.saved = []
        settings = settings if settings is not None else {}
        with patch.object(resinlink_cloud_ui.rtm, 'runtime_problem', return_value=None):
            c = resinlink_cloud_ui.CloudController(Path(folder.name), settings, lambda: self.saved.append(dict(settings)),
                                                   matrix=matrix or FakeMatrix(), link_factory=self.factory(replies))
        self.addCleanup(c.shutdown)
        return c, resinlink_cloud_ui, settings

    def connected(self, c):
        self.assertTrue(self.wait(lambda: c.connected and c.status.get('z') == 178.85))


class CloudControllerTests(CloudUiBase):
    def test_restores_session_and_connects_without_clicks(self):
        c, ui, settings = self.controller()
        c.start()
        self.connected(c)
        self.assertEqual(self.opened, ['b020a33df5520100'])
        self.assertIn('restore', c.matrix.calls)
        self.assertEqual(settings['cloud_printer'], 'b020a33df5520100')
        self.assertTrue(c.poll_timer.isActive())
        self.assertTrue(c.token_timer.isActive())

    def test_signed_out_does_nothing(self):
        c, ui, _ = self.controller(FakeMatrix(signed_in=False))
        c.start()
        self.app.processEvents()
        self.assertEqual(c.state, 'signed-out')
        self.assertEqual(self.opened, [])

    def test_revoked_session_signs_out(self):
        c, ui, _ = self.controller(FakeMatrix(restore_error=cloud.CloudAuthError('gone', 401)))
        c.start()
        self.assertTrue(self.wait(lambda: c.state == 'signed-out'))
        self.assertFalse(c.signed_in)

    def test_network_failure_keeps_session_and_retries(self):
        c, ui, _ = self.controller(FakeMatrix(restore_error=cloud.CloudNetworkError('offline')))
        c.start()
        self.assertTrue(self.wait(lambda: c.state == 'offline'))
        self.assertTrue(c.signed_in)
        self.assertTrue(c.retry_timer.isActive())

    def test_uses_last_printer_when_several(self):
        printers = [cloud.CloudPrinter('aaa', 'A', 'Saturn 4 Ultra 16K', 1), cloud.CloudPrinter('bbb', 'B', 'Saturn 4 Ultra 16K', 2)]
        c, ui, _ = self.controller(FakeMatrix(printers=printers), {'cloud_printer': 'bbb'})
        c.start()
        self.assertTrue(self.wait(lambda: c.connected))
        self.assertEqual(self.opened, ['bbb'])
        c.want('aaa')
        self.assertTrue(self.wait(lambda: c.serial == 'aaa' and c.connected))
        self.assertTrue(self.links[0].closed or self.wait(lambda: self.links[0].closed))
        self.assertEqual(ui.choose_printer(printers, 'aaa', 'bbb'), 0)

    def test_sign_out_closes_link(self):
        c, ui, _ = self.controller()
        c.start()
        self.connected(c)
        c.sign_out()
        self.assertFalse(c.signed_in)
        self.assertEqual(c.printers, [])
        self.assertIsNone(c.link)
        self.assertTrue(self.wait(lambda: self.links[0].closed))


class SignInDialogTests(CloudUiBase):
    def test_password_tab_signs_in_and_closes(self):
        c, ui, _ = self.controller(FakeMatrix(signed_in=False))
        dialog = ui.SignInDialog(c)
        self.assertEqual([dialog.tabs.tabText(i) for i in range(dialog.tabs.count())], ['Password', 'Email code'])
        dialog.pw_email.setText('me@example.com')
        dialog.pw_password.setText('secret')
        dialog.sign_in_password()
        self.assertTrue(self.wait(lambda: dialog.result() == ui.QDialog.DialogCode.Accepted))
        self.assertTrue(c.signed_in)
        self.assertIn(('password', 'me@example.com'), c.matrix.calls)
        self.assertTrue(self.wait(lambda: c.connected))

    def test_email_code_with_cooldown(self):
        c, ui, _ = self.controller(FakeMatrix(signed_in=False))
        dialog = ui.SignInDialog(c)
        dialog.code_email.setText('me@example.com')
        dialog.send_code()
        self.assertTrue(self.wait(lambda: dialog.cooldown > 0))
        self.assertIn(('send', 'me@example.com'), c.matrix.calls)
        dialog._tick()
        self.assertFalse(dialog.send_code_button.isEnabled())
        self.assertIn('Resend in', dialog.send_code_button.text())
        dialog.code_value.setText('000000')
        dialog.sign_in_code()
        self.assertTrue(self.wait(lambda: dialog.code_button.isEnabled()))
        self.assertFalse(c.signed_in)
        self.assertNotEqual(dialog.result(), ui.QDialog.DialogCode.Accepted)
        dialog.code_value.setText('123456')
        dialog.sign_in_code()
        self.assertTrue(self.wait(lambda: dialog.result() == ui.QDialog.DialogCode.Accepted))
        self.assertTrue(c.signed_in)

    def test_account_dialog_sign_out_confirms(self):
        c, ui, _ = self.controller()
        c.start()
        self.connected(c)
        dialog = ui.AccountDialog(c)
        self.assertIn('user@example.com', dialog.who.text())
        with patch.object(ui, 'confirm', return_value=False):
            dialog.sign_out()
        self.assertTrue(c.signed_in)
        with patch.object(ui, 'confirm', return_value=True):
            dialog.sign_out()
        self.assertFalse(c.signed_in)


class CloudSectionTests(CloudUiBase):
    def section(self, matrix=None, replies=None, lan_printing=False, target='b020a33df5520100'):
        c, ui, _ = self.controller(matrix, replies=replies)
        self.opened_account = []
        section = ui.CloudSection(c, lambda: target, lambda: lan_printing, lambda: self.opened_account.append(1))
        return c, ui, section

    def test_disabled_with_hint_when_signed_out(self):
        c, ui, section = self.section(FakeMatrix(signed_in=False))
        c.start()
        section.update_view()
        self.assertFalse(section.hint_button.isHidden())
        self.assertEqual(section.hint_button.text(), 'Sign in to ELEGOO cloud to enable')
        self.assertTrue(all(not b.isEnabled() for b in section.controls))
        section.hint_button.click()
        self.assertEqual(self.opened_account, [1])

    def test_unmatched_printer_stays_disabled(self):
        c, ui, section = self.section(target='somethingelse')
        c.start()
        self.connected(c)
        self.assertEqual(section.state(), 'unmatched')
        self.assertTrue(all(not b.isEnabled() for b in section.controls))

    def test_move_rules(self):
        c, ui, section = self.section()
        c.start()
        self.connected(c)
        self.assertTrue(self.wait(lambda: section.up_button.isEnabled()))
        section.distance.setValue(1)
        section.move(True)
        self.assertTrue(self.wait(lambda: 134 in self.sent_cmds()))
        move = [m for m in self.link.sent if m['Cmd'] == 134][-1]
        self.assertEqual(move['Data']['Dir'], 1)
        self.assertEqual(move['Data']['Dist'], 1.0)
        self.app.processEvents()
        count = self.sent_cmds().count(134)
        section.distance.setValue(25)
        with patch.object(ui, 'confirm', return_value=False) as asked:
            section.move(False)
        asked.assert_called_once()
        self.app.processEvents()
        self.assertEqual(self.sent_cmds().count(134), count)
        self.assertEqual(section.distance.maximum(), cloud.MAX_MOVE_MM)
        with patch.object(ui, 'confirm', return_value=False) as asked:
            section.home()
        asked.assert_called_once()
        self.assertNotIn(145, self.sent_cmds())

    def test_blocked_while_printing(self):
        printing = dict(IDLE)
        printing[1] = {'Cmd': 1, 'Data': {'TaskUID': 'abc12345', 'PrintState': 1, 'ExposureTimeNormal': 2500}}
        c, ui, section = self.section(replies=printing)
        c.start()
        self.connected(c)
        self.assertTrue(self.wait(lambda: c.printing()))
        section.update_view()
        self.assertFalse(section.up_button.isEnabled())
        self.assertFalse(section.home_button.isEnabled())
        self.assertTrue(section.exposure_button.isEnabled())
        self.assertTrue(section.stop_motion_button.isEnabled())
        with patch.object(ui.QMessageBox, 'warning') as warned:
            section.move(True)
        warned.assert_called_once()
        self.assertNotIn(134, self.sent_cmds())

    def test_lan_printing_also_blocks(self):
        c, ui, section = self.section(lan_printing=True)
        c.start()
        self.connected(c)
        section.update_view()
        self.assertFalse(section.down_button.isEnabled())
        self.assertTrue(section.light_on_button.isEnabled())

    def test_exposure_confirms_and_sends_ms(self):
        printing = dict(IDLE)
        printing[1] = {'Cmd': 1, 'Data': {'TaskUID': 'abc12345', 'PrintState': 1, 'ExposureTimeNormal': 2500}}
        c, ui, section = self.section(replies=printing)
        c.start()
        self.assertTrue(self.wait(lambda: c.connected and c.printing()))
        dialog = ui.ExposureDialog(c)
        dialog.normal_check.setChecked(True)
        dialog.normal_box.setValue(3.2)
        with patch.object(ui, 'confirm', return_value=False):
            dialog.apply()
        self.app.processEvents()
        self.assertNotIn(135, self.sent_cmds())
        with patch.object(ui, 'confirm', return_value=True):
            dialog.apply()
        self.assertTrue(self.wait(lambda: 135 in self.sent_cmds()))
        sent = [m for m in self.link.sent if m['Cmd'] == 135][-1]
        self.assertEqual(sent['Data'], {'NormalExposureTime': 3200})


class MainWindowCloudTests(CloudUiBase):
    def window(self, settings=None, matrix=None, replies=None, offline=True):
        import resinlink
        import resinlink_cloud_ui
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        if settings:
            (Path(folder.name) / 'settings.json').write_text(json.dumps(settings))
        with patch.object(resinlink_cloud_ui.rtm, 'runtime_problem', return_value=None), \
             patch.object(resinlink_cloud_ui.cloud, 'MatrixClient', return_value=matrix or FakeMatrix()):
            window = resinlink.MainWindow(folder.name, offline=offline)
        window.cloud.link_factory = self.factory(replies)
        def close():
            window.cloud.shutdown()
            window.transfers.shutdown()
            window.transfers.worker.join(timeout=2)
            window.close()
        self.addCleanup(close)
        return window, resinlink, resinlink_cloud_ui

    def test_single_dashboard_with_cloud_section(self):
        from PySide6.QtWidgets import QStackedWidget
        window, rl, ui = self.window()
        self.assertFalse(hasattr(window, 'view_stack'))
        self.assertFalse(hasattr(ui, 'CloudPanel'))
        self.assertIsInstance(window.cloud_section, ui.CloudSection)
        self.assertIs(window.cloud_section.window(), window)
        for stack in window.findChildren(QStackedWidget):
            self.assertNotIn(window.cloud_section, stack.findChildren(ui.CloudSection))
        self.assertEqual(window.local_mode_button.text(), 'Local')
        self.assertEqual(window.cloud_mode_button.text(), 'Cloud')

    def test_cloud_button_opens_popup(self):
        window, rl, ui = self.window(matrix=FakeMatrix(signed_in=False))
        with patch.object(ui.SignInDialog, 'exec', return_value=0) as signin, patch.object(ui.AccountDialog, 'exec', return_value=0) as account:
            window.cloud_button.click()
        signin.assert_called_once()
        account.assert_not_called()
        window.cloud.matrix.signed_in = True
        with patch.object(ui.SignInDialog, 'exec', return_value=0) as signin, patch.object(ui.AccountDialog, 'exec', return_value=0) as account:
            window.cloud_button.click()
        account.assert_called_once()
        signin.assert_not_called()

    def test_cloud_mode_needs_sign_in_and_reverts(self):
        # Construct offline so startup timers cannot launch real discovery or update requests.
        window, rl, ui = self.window(matrix=FakeMatrix(signed_in=False))
        with patch.object(window, 'offline', False), patch.object(ui.SignInDialog, 'exec', return_value=0) as signin:
            window.cloud_mode_button.click()
        signin.assert_called_once()
        self.assertEqual(window.list_mode, 'local')
        self.assertTrue(window.local_mode_button.isChecked())

    def test_mode_is_remembered(self):
        window, rl, ui = self.window()
        window.set_list_mode('cloud')
        self.assertEqual(window.settings['printer_list_mode'], 'cloud')
        saved = json.loads((window.data_dir / 'settings.json').read_text())
        self.assertEqual(saved['printer_list_mode'], 'cloud')
        window2, _, _ = self.window({'printer_list_mode': 'cloud'})
        self.assertEqual(window2.list_mode, 'cloud')
        self.assertTrue(window2.cloud_mode_button.isChecked())

    def cloud_window(self, replies=None):
        files = {144: {'Cmd': 144, 'Data': {'FileList': [{'Name': '/local/cube.goo', 'Type': 1, 'TotalTicks': 100, 'LayerHeight': 0.05}]}}}
        window, rl, ui = self.window({'printer_list_mode': 'cloud'}, replies={**(replies or IDLE), **files})
        window.cloud.start()
        self.assertTrue(self.wait(lambda: window.device_list.count() == 1))
        window.device_list.setCurrentRow(0)
        self.assertTrue(self.wait(lambda: window.cloud.connected and window.cloud.status.get('z') == 178.85))
        self.assertTrue(self.wait(lambda: len(window.files) == 1))
        return window, rl, ui

    def test_cloud_telemetry_uses_only_fresh_matching_lan_readings(self):
        replies = dict(IDLE)
        replies[1] = {'Cmd': 1, 'Data': {'TaskUID': 'abc', 'PrintState': 1,
                      'CurrentTicks': 60000, 'TotalTicks': 240000}}
        window, rl, _ = self.cloud_window(replies)
        window.render_cloud_status()
        self.assertEqual(window.time_label.text(), 'Elapsed 1m 00s   ·   Remaining ~3m 00s')
        reading = {'online': True, 'status_at': time.monotonic(),
                   'status': {'TempOfTank': 26, 'TempOfUVLED': 37}}
        window.states['other'] = reading
        window.render_cloud_status()
        self.assertIn('unavailable', window.temp_label.text())
        window.states[window.cloud_serial()] = reading
        window.cloud.device = dict(window.cloud.device, TempOfTank=28)
        window.render_cloud_status()
        self.assertEqual(window.temp_label.text(), 'Tank 28 °C   ·   UV LED 37 °C (LAN)')
        reading['status_at'] -= 20
        window.render_cloud_status()
        self.assertEqual(window.temp_label.text(), 'Tank 28 °C   ·   UV LED —')
        window.cloud.device = {'status': {'TempOfResin': '18', 'TempOfUVLED': 28, 'TempOfResinTarget': 30}}
        window.render_cloud_status()
        self.assertEqual(window.temp_label.text(), 'Tank 18 °C   ·   UV LED 28 °C')
        self.assertIn('Remaining —', rl.print_times({'CurrentTicks': 60000}, True))
        self.assertIn('Elapsed —', rl.print_times(replies[1]['Data'], False))

    def test_cloud_selection_drives_dashboard(self):
        window, rl, ui = self.cloud_window()
        self.assertEqual(window.selected, 'cloud:b020a33df5520100')
        self.assertIsNone(window.current_printer())
        self.assertIn('ELEGOO cloud', window.device_list.item(0).text())
        self.assertIn('via ELEGOO cloud', window.printer_subtitle.text())
        self.assertEqual(window.files[0]['cloud_path'], '/local/cube.goo')
        self.assertEqual(window.state_label.text(), 'Idle')
        self.assertIn('ELEGOO cloud', window.connection_label.text())
        self.assertTrue(window.cloud_section.up_button.isEnabled())
        self.assertFalse(window.upload_button.isEnabled())
        self.assertTrue(window.history_button.isEnabled())
        window.remote_table.selectRow(0)
        self.app.processEvents()
        self.assertTrue(window.start_print_button.isEnabled())
        self.assertTrue(window.delete_button.isEnabled())
        with patch.object(ui, 'confirm', return_value=False) as asked:
            window.print_selected_remote()
            window.delete_selected()
        self.assertEqual(asked.call_count, 2)
        self.app.processEvents()
        self.assertNotIn(128, self.sent_cmds())
        self.assertNotIn(152, self.sent_cmds())
        with patch.object(ui, 'confirm', return_value=True):
            window.print_selected_remote()
        self.assertTrue(self.wait(lambda: 128 in self.sent_cmds()))

    def test_cloud_stop_print_confirms(self):
        printing = dict(IDLE)
        printing[1] = {'Cmd': 1, 'Data': {'TaskUID': 'abc12345', 'PrintState': 1, 'CurrentLayer': 10, 'TotalLayer': 100}}
        window, rl, ui = self.cloud_window(printing)
        self.assertTrue(self.wait(lambda: window.stop_button.isEnabled()))
        self.assertEqual(window.state_label.text(), 'Printing')
        with patch.object(ui, 'confirm', return_value=False):
            window.current_print_action('stop')
        self.app.processEvents()
        self.assertNotIn(130, self.sent_cmds())
        window.current_print_action('pause')
        self.assertTrue(self.wait(lambda: 129 in self.sent_cmds()))

    def test_matched_lan_printer_uses_cloud_section(self):
        import resinlink_core as core
        window, rl, ui = self.window()
        window.cloud.start()
        self.assertTrue(self.wait(lambda: window.cloud.connected))
        printer = core.Printer('192.168.1.50', 'b020a33df5520100', 'brand', 'Saturn LAN', 'Saturn 4 Ultra 16K', 'V1.5.9')
        window.printers[printer.board] = printer
        window.refresh_printer_list()
        self.assertIn('☁', window.device_list.item(0).text())
        window.device_list.setCurrentRow(0)
        self.assertEqual(window.selected, printer.board)
        self.assertEqual(window.cloud_serial(), 'b020a33df5520100')
        self.assertTrue(self.wait(lambda: window.cloud_section.state() == 'connected'))
        self.assertTrue(window.cloud_section.light_on_button.isEnabled())

    def test_offline_mode_does_not_start_cloud(self):
        window, rl, ui = self.window()
        self.app.processEvents()
        self.assertFalse(window.cloud.started)
        self.assertEqual(self.opened, [])



class CameraLayoutTests(MainWindowCloudTests):
    def frame(self, w, h):
        from PySide6.QtGui import QImage
        image = QImage(w, h, QImage.Format.Format_RGB888)
        image.fill(0x335566)
        return image

    def shown(self):
        window, rl, ui = self.window()
        window.resize(1500, 950)
        window.show()
        self.wait(lambda: False, 0.3)
        window.fit_camera()
        return window, rl

    def test_cloud_controls_live_in_current_print_section(self):
        window, rl = self.shown()
        panes = window.findChild(rl.QSplitter)
        self.assertIs(window.cloud_section.parentWidget(), window.camera_view.parentWidget())
        self.assertLess(window.cloud_section.mapTo(window, rl.QPoint(0, 0)).y() + window.cloud_section.height(),
                        panes.mapTo(window, rl.QPoint(0, 0)).y())
        self.assertGreater(window.cloud_section.mapTo(window, rl.QPoint(0, 0)).x(),
                           window.camera_view.mapTo(window, rl.QPoint(0, 0)).x() + window.camera_view.width())

    def test_cloud_block_sits_right_of_status_and_above_print_buttons(self):
        window, rl = self.shown()
        for size in ((1500, 950), (1280, 800)):
            window.resize(*size)
            self.wait(lambda: False, 0.3)
            section = window.cloud_section
            origin = section.mapTo(window, rl.QPoint(0, 0))
            for lab in (window.job_label, window.layer_label, window.time_label, window.temp_label,
                        window.memory_label, window.connection_label):
                right = lab.mapTo(window, rl.QPoint(lab.width(), 0)).x()
                self.assertLessEqual(right, origin.x(), (size, lab.text()))
            self.assertLessEqual(section.mapTo(window, rl.QPoint(0, section.height())).y(),
                                 window.pause_button.mapTo(window, rl.QPoint(0, 0)).y() + 2, size)
            for b in section.controls + [section.distance, section.reconnect_button, section.hint_button]:
                if b.isHidden():
                    continue
                corner = b.mapTo(section, rl.QPoint(b.width(), b.height()))
                self.assertLessEqual(corner.x(), section.width() + 1, b.text())
                self.assertLessEqual(corner.y(), section.height() + 1, b.text())
                self.assertGreater(b.width(), 10, b.text())

    def test_camera_view_matches_video_ratio(self):
        window, rl = self.shown()
        view = window.camera_view
        self.assertAlmostEqual(view.width() / view.height(), 16 / 9, delta=0.03)
        window.camera_worker = type('W', (), {'token': 't', 'stop': __import__('threading').Event()})()
        window.on_camera('t', self.frame(1280, 720))
        self.wait(lambda: False, 0.2)
        window.fit_camera()
        self.assertAlmostEqual(view.width() / view.height(), 16 / 9, delta=0.03)
        window.on_camera('t', self.frame(640, 480))
        self.wait(lambda: False, 0.2)
        window.fit_camera()
        self.assertAlmostEqual(view.width() / view.height(), 4 / 3, delta=0.03)
        pm = view.pixmap()
        self.assertAlmostEqual(pm.width() / pm.height(), 4 / 3, delta=0.03)
        self.assertGreaterEqual(pm.height(), view.height() - 3)
        window.camera_worker = None

    def test_popup_tracks_local_job_without_new_frames(self):
        window, rl = self.shown()
        window.selected = 'test'
        window.printer_title.setText('Saturn')
        popup = window.open_camera_popup()
        info = dict(CurrentLayer=4, TotalLayer=16, Filename='dial.ctb',
                    CurrentTicks=60000, TotalTicks=240000, Status=6)
        window.states['test'] = dict(online=True, status=dict(CurrentStatus=[1],
            TempOfTank=18, TempOfUVLED=28, PrintInfo=info))
        window.render_status()
        self.app.processEvents()
        self.assertEqual(popup.state.text(), 'Paused')
        self.assertEqual(popup.progress.value(), 25)
        self.assertIn('dial.ctb', popup.job.text())
        self.assertIn('Remaining ~3m 00s', popup.details.text())
        self.assertIn('Tank 18', popup.details.text())
        window.states.clear()
        window.render_status()
        self.assertTrue(popup.progress.isHidden())
        self.assertNotIn('dial.ctb', popup.job.text())
        self.assertFalse(popup.details.text())

    def test_popup_tracks_cloud_progress(self):
        replies = dict(IDLE)
        replies[1] = {'Cmd': 1, 'Data': dict(TaskUID='job', PrintState=1,
                      CurrentLayer=10, TotalLayer=20, Filename='test.ctb')}
        window, _, _ = self.cloud_window(replies)
        popup = window.open_camera_popup()
        self.assertIn('50%', popup.layers.text())
        self.assertEqual(popup.state.text(), 'Printing')
        window.cloud.job['CurrentTicks'] = 61000
        window.on_cloud_status()
        self.assertIn('Elapsed 1m 01s', popup.details.text())

    def test_enlarge_button_and_double_click_share_frames(self):
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtCore import QPointF
        window, rl = self.shown()
        window.camera_enlarge_button.click()
        popup = window.camera_popup
        self.assertIsNotNone(popup)
        self.assertTrue(popup.isVisible())
        self.assertIsNot(popup.window(), None)
        self.assertTrue(popup.isWindow())
        window.camera_worker = type('W', (), {'token': 't', 'stop': __import__('threading').Event()})()
        window.on_camera('t', self.frame(1280, 720))
        self.assertFalse(popup.view.pixmap().isNull())
        self.app.processEvents()
        self.assertIs(popup.overlay.parentWidget(), popup.view)
        self.assertTrue(popup.view.rect().contains(popup.overlay.geometry()))
        size = popup.view.size()
        popup.overlay_toggle.click()
        self.app.processEvents()
        self.assertFalse(popup.overlay.isVisible())
        self.assertEqual(size, popup.view.size())
        popup.overlay_toggle.click()
        self.assertTrue(popup.overlay.isVisible())
        popup.close()
        self.assertFalse(popup.isVisible())
        event = QMouseEvent(rl.QEvent.Type.MouseButtonDblClick, QPointF(5, 5), QPointF(5, 5), Qt.MouseButton.LeftButton,
                            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        rl.QApplication.sendEvent(window.camera_view, event)
        self.assertTrue(popup.isVisible())
        self.assertIs(window.camera_popup, popup)
        window.camera_worker = None

    def test_popup_fullscreen_and_escape(self):
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtCore import QEvent as E
        window, rl = self.shown()
        popup = window.open_camera_popup()
        def key(k):
            rl.QApplication.sendEvent(popup, QKeyEvent(E.Type.KeyPress, k, Qt.KeyboardModifier.NoModifier))
            self.app.processEvents()
        key(Qt.Key.Key_F11)
        self.assertTrue(popup.isFullScreen())
        key(Qt.Key.Key_Escape)
        self.assertFalse(popup.isFullScreen())
        self.assertTrue(popup.isVisible())
        key(Qt.Key.Key_Escape)
        self.assertFalse(popup.isVisible())




class CloudCameraTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def jpeg(self, w=1280, h=720):
        from PySide6.QtCore import QBuffer, QByteArray
        from PySide6.QtGui import QImage
        image = QImage(w, h, QImage.Format.Format_RGB888)
        image.fill(0x224466)
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QBuffer.OpenModeFlag.WriteOnly)
        image.save(buffer, 'JPG')
        return bytes(data)

    def test_rtc_credentials_use_slicer_identity(self):
        import resinlink_rtc
        client = cloud.MatrixClient.__new__(cloud.MatrixClient)
        client.clock = time.time
        client._slicer_tokens = lambda: {'agoraToken': {'rtcUserId': 2258, 'rtcToken': 'tok', 'rtcExpiresIn': time.time() + 3600}}
        creds = client.rtc_credentials('b020a33df5520100')
        self.assertEqual((creds.channel, creds.uid), ('b020a33df5520100', 2258))
        self.assertEqual(creds.app_id, cloud.AGORA_APP_ID)
        self.assertIn(2257, resinlink_rtc.FORBIDDEN_UIDS)
        self.assertIn("mode: 'live', codec: 'h264', role: 'audience'", resinlink_rtc._BOOT)
        self.assertIn('startProxyServer(5)', resinlink_rtc._BOOT)
        self.assertNotIn('162', resinlink_rtc._BOOT)

    def test_cloud_camera_emits_frames_and_renews(self):
        import resinlink_rtc
        jpeg = self.jpeg()
        viewer = mock.Mock()
        viewer.grab.return_value = jpeg
        viewer.state.return_value = {'renew': True, 'left': False, 'error': ''}
        frames, states = [], []
        events = mock.Mock()
        events.camera.emit.side_effect = lambda token, image: frames.append(image)
        events.camera_state.emit.side_effect = lambda token, text: states.append(text)
        source = mock.Mock(return_value=cloud.RtcCredentials('serial', 2258, 'tok', time.time() + 100))
        cam = resinlink_rtc.CloudCamera(source, events, viewer_factory=lambda creds: viewer)
        end = time.time() + 4
        while not frames and time.time() < end:
            time.sleep(0.02)
        time.sleep(2.3)
        cam.stop.set()
        cam.thread.join(timeout=3)
        self.assertTrue(frames)
        self.assertEqual((frames[0].width(), frames[0].height()), (1280, 720))
        self.assertTrue(any(s.startswith('Live (cloud) · 1280 × 720') for s in states))
        viewer.renew.assert_called()
        viewer.close.assert_called_once()
        self.assertEqual(states[-1], 'Camera stopped')

    def test_cloud_camera_reports_join_failure(self):
        import resinlink_rtc
        states = []
        events = mock.Mock()
        events.camera_state.emit.side_effect = lambda token, text: states.append(text)
        def factory(creds):
            raise cloud.CloudError('Cloud camera join failed')
        cam = resinlink_rtc.CloudCamera(lambda: cloud.RtcCredentials('s', 2258, 't', 0), events, viewer_factory=factory)
        cam.thread.join(timeout=3)
        self.assertTrue(any(s.startswith('Camera unavailable') for s in states))
        events.camera.emit.assert_not_called()

    def test_setup_rtc_rejects_bad_archive(self):
        from tools import setup_agora_rtc
        with self.assertRaises(ValueError):
            setup_agora_rtc.verify(b'not the archive')


class CloudCameraWindowTests(MainWindowCloudTests):
    def test_start_camera_for_cloud_printer_and_popup(self):
        import resinlink_rtc
        window, rl, ui = self.window({'printer_list_mode': 'cloud'})
        window.cloud.start()
        self.assertTrue(self.wait(lambda: window.device_list.count() == 1))
        window.device_list.setCurrentRow(0)
        self.assertTrue(window.is_cloud_selected())
        window.update_actions()
        self.assertTrue(window.camera_button.isEnabled())
        created = []
        class FakeCloudCamera:
            def __init__(self, source, events):
                self.token = 'cloudcam'
                self.stop = __import__('threading').Event()
                self.source = source
                created.append(self)
        with patch.object(resinlink_rtc, 'runtime_problem', return_value=None), \
             patch.object(resinlink_rtc, 'CloudCamera', FakeCloudCamera):
            window.toggle_camera()
        self.assertEqual(len(created), 1)
        self.assertEqual(window.camera_button.text(), 'Stop camera')
        self.assertEqual(window.camera_source, 'cloud')
        self.assertAlmostEqual(window.camera_ratio, 16 / 9, places=3)
        from PySide6.QtGui import QImage
        image = QImage(1280, 720, QImage.Format.Format_RGB888)
        image.fill(0x123456)
        window.on_camera('cloudcam', image)
        self.assertIs(window.camera_image, image)
        popup = window.open_camera_popup()
        self.assertFalse(popup.view.pixmap().isNull())
        self.assertEqual(len(created), 1)
        popup.close()
        window.toggle_camera()
        self.assertTrue(created[0].stop.is_set())
        self.assertIsNone(window.camera_worker)


class KickedLinkTests(unittest.TestCase):
    def test_same_uid_login_pauses_instead_of_fighting(self):
        transports, states = [], []
        def factory(creds):
            transports.append(FakeTransport())
            return transports[-1]
        creds = lambda: cloud.RtmCredentials('uid', 'tok', time.time() + 86400, 2257)
        link = cloud.CloudLink(factory, creds, '2257dev', on_state=lambda s, t: states.append(s), poll_interval=0.01,
                               keep_open=True, retry_delays=(0.01,))
        self.addCleanup(link.close)
        end = time.time() + 3
        while link.state != 'connected' and time.time() < end:
            time.sleep(0.01)
        transports[0].closed = True
        transports[0].kicked = True
        end = time.time() + 3
        while link.state != 'kicked' and time.time() < end:
            time.sleep(0.01)
        time.sleep(0.3)
        self.assertEqual(link.state, 'kicked')
        self.assertEqual(len(transports), 1)
        link.reconnect()
        end = time.time() + 3
        while len(transports) < 2 and time.time() < end:
            time.sleep(0.01)
        self.assertEqual(len(transports), 2)


class CloudControlsV7Tests(CloudUiBase):
    section = CloudSectionTests.section
    def test_up_and_down_triangles_share_one_column(self):
        c, ui, section = self.section()
        section.resize(260, 240)
        section.show()
        self.app.processEvents()
        up, down = section.up_button, section.down_button
        self.assertIsInstance(up, ui.ArrowButton)
        self.assertTrue(up.arrow_up)
        self.assertFalse(down.arrow_up)
        self.assertEqual((up.text(), down.text()), ('Up', 'Down'))
        self.assertEqual(up.width(), down.width())
        self.assertEqual(up.font(), down.font())
        up_left = up.mapTo(section, up.rect().topLeft()).x() + up.content_layout()[0]
        down_left = down.mapTo(section, down.rect().topLeft()).x() + down.content_layout()[0]
        self.assertAlmostEqual(up_left, down_left, places=3)
        self.assertEqual(up.content_layout()[1], down.content_layout()[1] + up.mapTo(section, up.rect().topLeft()).x()
                         - down.mapTo(section, down.rect().topLeft()).x())
        self.assertFalse(hasattr(section, 'light_off_button'))
        section.close()

    def lights(self):
        return [m for m in self.links[-1].sent if m['Cmd'] == cloud.LIGHT]

    def test_light_toggle_shows_state_and_sends_opposite(self):
        c, ui, section = self.section()
        c.start()
        self.connected(c)
        section.update_view()
        self.assertEqual(section.light_button.text(), 'Light: On')
        self.assertTrue(section.light_button.isEnabled())
        section.toggle_light()
        self.assertTrue(self.wait(lambda: len(self.lights()) == 1 and 'light' not in c.pending))
        self.assertEqual(self.lights()[0]['Data'], {'ControlState': 0})
        c.status['light_on'] = False
        section.update_view()
        self.assertEqual(section.light_button.text(), 'Light: Off')
        section.toggle_light()
        self.assertTrue(self.wait(lambda: len(self.lights()) == 2))
        self.assertEqual(self.lights()[1]['Data'], {'ControlState': 1})

    def test_light_toggle_disabled_when_unknown_or_disconnected(self):
        c, ui, section = self.section()
        section.update_view()
        self.assertFalse(section.light_button.isEnabled())
        self.assertEqual(section.light_button.text(), 'Light: —')
        c.start()
        self.connected(c)
        c.status['light_on'] = None
        section.update_view()
        self.assertFalse(section.light_button.isEnabled())
        section.toggle_light()
        self.assertEqual(self.lights(), [])
        c.status['light_on'] = True
        section.update_view()
        self.assertTrue(section.light_button.isEnabled())
        c.close_link()
        section.update_view()
        self.assertFalse(section.light_button.isEnabled())


if __name__ == '__main__':
    unittest.main()
