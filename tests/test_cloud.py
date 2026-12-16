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


class FakeLink:
    def __init__(self, replies=None):
        self.sent = []
        self.replies = replies or {}
        self.closed = False

    def request(self, message, timeout=None, wait_reply=True):
        self.sent.append(message)
        return self.replies.get(message['Cmd'], {'Cmd': message['Cmd'], 'Ack': 0, 'Data': {}})

    def close(self):
        self.closed = True


class FakeMatrix:
    signed_in = True
    email = 'user@example.com'

    def __init__(self):
        self.printer = cloud.CloudPrinter('b020a33df5520100', 'Saturn', 'Saturn 4 Ultra 16K', 2257)

    def printers(self):
        return [self.printer]

    def logout(self):
        self.signed_in = False


class CloudWindowTests(unittest.TestCase):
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

    def window(self):
        import resinlink_cloud_ui
        idle = {0: {'Cmd': 0, 'Data': {'ZPost': 178.85, 'Light': 100}},
                1: {'Cmd': 1, 'Data': {'TaskUID': '', 'PrintState': 0}},
                2: {'Cmd': 2, 'Data': {'FirmwareVersion': 'V1.5.9', 'MachineName': 'Saturn'}}}
        self.link = FakeLink(idle)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with patch.object(resinlink_cloud_ui.rtm, 'runtime_problem', return_value=None):
            window = resinlink_cloud_ui.CloudWindow(Path(folder.name), matrix=FakeMatrix(),
                                                    link_factory=lambda matrix, printer, on_state=None: self.link)
        window.auto_refresh.setChecked(False)
        self.addCleanup(window.close)
        self.assertTrue(self.wait(lambda: window.link is not None and window.values['z'].text() == '178.85 mm'))
        return window, resinlink_cloud_ui

    def sent_cmds(self):
        return [m['Cmd'] for m in self.link.sent]

    def test_connects_and_shows_read_only_status(self):
        window, _ = self.window()
        self.assertEqual(set(self.sent_cmds()), {0, 1, 2})
        self.assertEqual(window.values['firmware'].text(), 'V1.5.9')
        self.assertEqual(window.values['light'].text(), 'On')

    def test_large_move_needs_confirmation(self):
        window, ui = self.window()
        self.link.sent.clear()
        window.distance.setValue(50)
        with patch.object(ui.QMessageBox, 'question', return_value=ui.QMessageBox.StandardButton.No) as asked:
            window.move(True)
        self.assertTrue(asked.called)
        self.wait(lambda: False, 0.2)
        self.assertNotIn(134, self.sent_cmds())
        with patch.object(ui.QMessageBox, 'question', return_value=ui.QMessageBox.StandardButton.Yes):
            window.move(False)
        self.assertTrue(self.wait(lambda: 134 in self.sent_cmds()))
        move = [m for m in self.link.sent if m['Cmd'] == 134][0]
        self.assertEqual(move['Data'], {'Axis': 'Z', 'Dir': 0, 'Dist': 50.0})

    def test_small_move_sends_without_prompt_but_blocked_while_printing(self):
        window, ui = self.window()
        window.distance.setValue(1)
        with patch.object(ui.QMessageBox, 'question') as asked:
            window.move(True)
        self.assertFalse(asked.called)
        self.assertTrue(self.wait(lambda: 134 in self.sent_cmds()))
        self.link.sent.clear()
        window.job = {'TaskUID': 'x', 'PrintState': 1}
        with patch.object(ui.QMessageBox, 'warning') as warned:
            window.move(True)
        self.assertTrue(warned.called)
        self.assertNotIn(134, self.sent_cmds())

    def test_delete_requires_confirmation(self):
        window, ui = self.window()
        window.link.replies[144] = {'Cmd': 144, 'Data': {'FileList': [{'Name': '/local/a.ctb', 'LayerHeight': 0.05, 'TotalTicks': 100}]}}
        window.load_files()
        self.assertTrue(self.wait(lambda: window.file_table.rowCount() == 1))
        window.file_table.selectRow(0)
        with patch.object(ui.QMessageBox, 'question', return_value=ui.QMessageBox.StandardButton.No):
            window.delete_files()
        self.wait(lambda: False, 0.2)
        self.assertNotIn(152, self.sent_cmds())
        with patch.object(ui.QMessageBox, 'question', return_value=ui.QMessageBox.StandardButton.Yes):
            window.delete_files()
        self.assertTrue(self.wait(lambda: 152 in self.sent_cmds()))

    def test_exposure_change_converts_to_ms_after_confirmation(self):
        window, ui = self.window()
        window.normal_check.setChecked(True)
        window.normal_box.setValue(2.5)
        with patch.object(ui.QMessageBox, 'question', return_value=ui.QMessageBox.StandardButton.Yes) as asked:
            window.apply_exposure()
        self.assertIn('No print is running', asked.call_args[0][2])
        self.assertTrue(self.wait(lambda: 135 in self.sent_cmds()))
        message = [m for m in self.link.sent if m['Cmd'] == 135][0]
        self.assertEqual(message['Data'], {'NormalExposureTime': 2500.0})

    def test_main_window_has_cloud_entry(self):
        import resinlink
        with tempfile.TemporaryDirectory() as folder:
            window = resinlink.MainWindow(folder, offline=True)
            try:
                self.assertEqual(window.cloud_button.text(), 'Cloud control (ELEGOO)…')
                self.assertIsNone(window.cloud_window)
            finally:
                window.transfers.shutdown()
                window.transfers.worker.join(timeout=2)
                window.close()


if __name__ == '__main__':
    unittest.main()
