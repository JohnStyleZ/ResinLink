"""Offline tests for ELEGOO cloud control: crypto, envelopes, validation, Matrix client and RTM link.

No network, no printer and no account: HTTP and RTM transports are fakes.
"""
import base64
import hashlib
import io
import json
import os
import tarfile
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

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
        self.assertEqual(payload['clientId'], 'Graft')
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
        self.assertEqual(body, {'clientId': 'Graft', 'email': 'user@example.com', 'code': '123456'})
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


class CloudPanelTests(unittest.TestCase):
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

    def panel(self, matrix=None, settings=None):
        import resinlink_cloud_ui
        self.links = []
        self.opened = []
        def factory(m, printer, on_state=None):
            link = FakeLink(dict(IDLE))
            self.links.append(link)
            self.opened.append(printer.serial)
            return link
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.saved = []
        settings = settings if settings is not None else {}
        with patch.object(resinlink_cloud_ui.rtm, 'runtime_problem', return_value=None):
            panel = resinlink_cloud_ui.CloudPanel(Path(folder.name), settings=settings, save_settings=lambda: self.saved.append(dict(settings)),
                                                  matrix=matrix or FakeMatrix(), link_factory=factory)
        panel.set_page_visible(True)
        self.addCleanup(panel.shutdown)
        return panel, resinlink_cloud_ui, settings

    def ready(self, panel):
        self.assertTrue(self.wait(lambda: panel.link is not None and panel.values['z'].text() == '178.85 mm'))

    @property
    def link(self):
        return self.links[-1]

    def sent_cmds(self):
        return [m['Cmd'] for m in self.link.sent]

    def test_restores_session_and_connects_without_clicks(self):
        matrix = FakeMatrix()
        panel, _, settings = self.panel(matrix)
        self.ready(panel)
        self.assertEqual(matrix.calls[0], 'restore')
        self.assertEqual(panel.pages.currentIndex(), 1)
        self.assertEqual(set(self.sent_cmds()), {0, 1, 2})
        self.assertIn('Connected', panel.indicator.text())
        self.assertFalse(hasattr(panel, 'connect_button'))
        self.assertEqual(settings['cloud_printer'], 'b020a33df5520100')
        self.assertTrue(panel.printer_combo.isHidden())

    def test_not_signed_in_shows_inline_form_with_two_methods(self):
        panel, _, _ = self.panel(FakeMatrix(signed_in=False))
        self.assertTrue(self.wait(lambda: panel.pages.currentIndex() == 0))
        tabs = [panel.sign_in_tabs.tabText(i) for i in range(panel.sign_in_tabs.count())]
        self.assertEqual(tabs, ['Password', 'Email code'])
        self.assertEqual(self.links, [])

    def test_expired_session_returns_to_sign_in(self):
        panel, _, _ = self.panel(FakeMatrix(restore_error=cloud.CloudAuthError('expired')))
        self.assertTrue(self.wait(lambda: panel.pages.currentIndex() == 0))
        self.assertIn('expired', panel.sign_in_message.text())

    def test_offline_restore_keeps_session_and_retries(self):
        matrix = FakeMatrix(restore_error=cloud.CloudNetworkError('offline'))
        panel, _, _ = self.panel(matrix)
        self.assertTrue(self.wait(lambda: panel.retry_timer.isActive()))
        self.assertEqual(panel.pages.currentIndex(), 1)
        self.assertTrue(matrix.signed_in)

    def test_email_code_flow_then_auto_connect(self):
        matrix = FakeMatrix(signed_in=False)
        panel, _, _ = self.panel(matrix)
        self.wait(lambda: panel.pages.currentIndex() == 0)
        panel.sign_in_tabs.setCurrentIndex(1)
        panel.code_email.setText('user@example.com')
        panel.send_code()
        self.assertTrue(self.wait(lambda: 'Code sent' in panel.sign_in_message.text()))
        self.assertFalse(panel.send_code_button.isEnabled())
        self.assertIn('Resend', panel.send_code_button.text())
        panel.code_value.setText('000000')
        panel.sign_in_code()
        self.assertTrue(self.wait(lambda: 'incorrect' in panel.sign_in_message.text()))
        self.assertEqual(panel.pages.currentIndex(), 0)
        panel.code_value.setText('123456')
        panel.sign_in_code()
        self.ready(panel)
        self.assertIn(('code', 'user@example.com', '123456'), matrix.calls)

    def test_uses_last_printer_when_several(self):
        printers = [cloud.CloudPrinter('aaa', 'A', 'Saturn 4 Ultra 16K', 1), cloud.CloudPrinter('bbb', 'B', 'Saturn 4 Ultra 16K', 1)]
        panel, _, _ = self.panel(FakeMatrix(printers=printers), {'cloud_printer': 'bbb'})
        self.ready(panel)
        self.assertEqual(self.opened, ['bbb'])
        self.assertFalse(panel.printer_combo.isHidden())
        panel.printer_combo.setCurrentIndex(0)
        self.assertTrue(self.wait(lambda: self.opened == ['bbb', 'aaa']))
        self.assertTrue(self.links[0].closed)

    def test_reconnect_is_secondary_action(self):
        panel, _, _ = self.panel()
        self.ready(panel)
        panel.reconnect()
        self.assertEqual(self.link.reconnects, 1)

    def test_link_state_drives_indicator_and_controls(self):
        panel, _, _ = self.panel()
        self.ready(panel)
        panel._link_state(self.link, 'offline', 'Cloud connection lost; reconnecting')
        self.assertIn('Offline', panel.indicator.text())
        self.assertFalse(panel.up_button.isEnabled())
        self.assertTrue(panel.stop_motion_button.isEnabled())
        panel._link_state(self.link, 'connected', 'Connected through ELEGOO cloud')
        self.assertTrue(self.wait(lambda: panel.up_button.isEnabled()))

    def test_large_move_needs_confirmation(self):
        panel, ui, _ = self.panel()
        self.ready(panel)
        self.link.sent.clear()
        panel.distance.setValue(50)
        with patch.object(ui.QMessageBox, 'question', return_value=ui.QMessageBox.StandardButton.No) as asked:
            panel.move(True)
        self.assertTrue(asked.called)
        self.wait(lambda: False, 0.2)
        self.assertNotIn(134, self.sent_cmds())
        with patch.object(ui.QMessageBox, 'question', return_value=ui.QMessageBox.StandardButton.Yes):
            panel.move(False)
        self.assertTrue(self.wait(lambda: 134 in self.sent_cmds()))
        move = [m for m in self.link.sent if m['Cmd'] == 134][0]
        self.assertEqual(move['Data'], {'Axis': 'Z', 'Dir': 0, 'Dist': 50.0})

    def test_small_move_sends_without_prompt_but_blocked_while_printing(self):
        panel, ui, _ = self.panel()
        self.ready(panel)
        panel.distance.setValue(1)
        with patch.object(ui.QMessageBox, 'question') as asked:
            panel.move(True)
        self.assertFalse(asked.called)
        self.assertTrue(self.wait(lambda: 134 in self.sent_cmds()))
        self.link.sent.clear()
        panel.job = {'TaskUID': 'x', 'PrintState': 1}
        with patch.object(ui.QMessageBox, 'warning') as warned:
            panel.move(True)
        self.assertTrue(warned.called)
        self.assertNotIn(134, self.sent_cmds())

    def test_delete_requires_confirmation(self):
        panel, ui, _ = self.panel()
        self.ready(panel)
        self.link.replies[144] = {'Cmd': 144, 'Data': {'FileList': [{'Name': '/local/a.ctb', 'LayerHeight': 0.05, 'TotalTicks': 100}]}}
        panel.load_files()
        self.assertTrue(self.wait(lambda: panel.file_table.rowCount() == 1))
        panel.file_table.selectRow(0)
        with patch.object(ui.QMessageBox, 'question', return_value=ui.QMessageBox.StandardButton.No):
            panel.delete_files()
        self.wait(lambda: False, 0.2)
        self.assertNotIn(152, self.sent_cmds())
        with patch.object(ui.QMessageBox, 'question', return_value=ui.QMessageBox.StandardButton.Yes):
            panel.delete_files()
        self.assertTrue(self.wait(lambda: 152 in self.sent_cmds()))

    def test_exposure_change_converts_to_ms_after_confirmation(self):
        panel, ui, _ = self.panel()
        self.ready(panel)
        panel.normal_check.setChecked(True)
        panel.normal_box.setValue(2.5)
        with patch.object(ui.QMessageBox, 'question', return_value=ui.QMessageBox.StandardButton.Yes) as asked:
            panel.apply_exposure()
        self.assertIn('No print is running', asked.call_args[0][2])
        self.assertTrue(self.wait(lambda: 135 in self.sent_cmds()))
        message = [m for m in self.link.sent if m['Cmd'] == 135][0]
        self.assertEqual(message['Data'], {'NormalExposureTime': 2500.0})

    def test_sign_out_clears_and_shows_form(self):
        matrix = FakeMatrix()
        panel, ui, _ = self.panel(matrix)
        self.ready(panel)
        with patch.object(ui.QMessageBox, 'question', return_value=ui.QMessageBox.StandardButton.Yes):
            panel.sign_out()
        self.assertFalse(matrix.signed_in)
        self.assertEqual(panel.pages.currentIndex(), 0)
        self.assertTrue(self.links[0].closed)

    def test_choose_printer(self):
        import resinlink_cloud_ui as ui
        ps = [cloud.CloudPrinter(s, s, 'm', 1) for s in ('a', 'b', 'c')]
        self.assertEqual(ui.choose_printer(ps[:1]), 0)
        self.assertEqual(ui.choose_printer(ps, 'c'), 2)
        self.assertEqual(ui.choose_printer(ps, 'gone'), 0)


class MainWindowCloudTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_cloud_page_is_embedded_in_dashboard(self):
        import resinlink
        import resinlink_cloud_ui
        with tempfile.TemporaryDirectory() as folder:
            window = resinlink.MainWindow(folder, offline=True)
            try:
                self.assertEqual(window.cloud_button.text(), 'Cloud control (ELEGOO)')
                self.assertIsNone(window.cloud_panel)
                with patch.object(resinlink_cloud_ui.rtm, 'runtime_problem', return_value=None):
                    window.open_cloud()
                panel = window.cloud_panel
                self.assertIsInstance(panel, resinlink_cloud_ui.CloudPanel)
                self.assertIs(window.view_stack.currentWidget(), panel)
                self.assertFalse(panel.isWindow())
                self.assertIs(panel.window(), window)
                self.assertEqual(panel.pages.currentIndex(), 0)
                window.show_lan_view()
                self.assertIs(window.view_stack.currentWidget(), window.lan_view)
            finally:
                if window.cloud_panel:
                    window.cloud_panel.shutdown()
                window.transfers.shutdown()
                window.transfers.worker.join(timeout=2)
                window.close()

    def test_offline_mode_does_not_restore_cloud(self):
        import resinlink
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / cloud.SESSION_FILE).write_text('{"accessToken": "x"}')
            window = resinlink.MainWindow(folder, offline=True)
            try:
                window.restore_cloud_session()
                self.assertIsNone(window.cloud_panel)
            finally:
                window.transfers.shutdown()
                window.transfers.worker.join(timeout=2)
                window.close()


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


if __name__ == '__main__':
    unittest.main()
