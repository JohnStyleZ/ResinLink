"""Offline tests for PIN pairing ("Add printer to cloud"): validation, request bodies, signing, 30007, polling.

No network and no printer: HTTP is a fake. Nothing here binds a real printer.
"""
import hashlib
import hmac
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

import resinlink_cloud as cloud

SERIAL = '10a99fab80520100'
OTHER = 'b020a33df5520100'
MODEL = 'Saturn 4 Ultra 16K'


class Response:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def json(self):
        return self.body


class PairHttp:
    """Matrix fake: PIN detail, bind, force bind, mqtt-client secret and a device list that changes after bind."""

    def __init__(self):
        self.calls = []
        self.bound = {OTHER}
        self.bind_code = 0
        self.force_code = 0
        self.appear_after = 2          # device-list polls after the bind before the printer shows up
        self.after_bind = None
        self.pin_serial = SERIAL
        self.pin_code = 0

    def request(self, method, url, json=None, data=None, headers=None, timeout=None):
        split = urlsplit(url)
        path = split.path
        body = json if data is None else __import__('json').loads(data.decode('utf-8'))
        self.calls.append({'method': method, 'path': path, 'query': parse_qs(split.query), 'json': json, 'data': data,
                           'body': body, 'headers': dict(headers or {})})
        if path == cloud.DEVICE_LIST_PATH:
            rows = [{'serialNo': s, 'userId': 2257, 'pcode': MODEL, 'deviceName': 'Saturn', 'bindStatus': 1}
                    for s in sorted(self.bound)]
            if self.after_bind is not None:
                self.after_bind += 1
                if self.after_bind > self.appear_after:
                    rows.append({'serialNo': SERIAL, 'userId': 2257, 'pcode': MODEL, 'deviceName': 'Garage', 'bindStatus': 1})
                else:
                    rows.append({'serialNo': SERIAL, 'userId': 2257, 'pcode': MODEL, 'bindStatus': 0})
            return Response({'code': 0, 'data': rows})
        if path == cloud.PINCODE_DETAIL_PATH:
            if self.pin_code:
                return Response({'code': self.pin_code, 'msg': 'pincode error'})
            return Response({'code': 0, 'data': {'serialNo': self.pin_serial, 'pcode': MODEL,
                                                 'pincode': parse_qs(split.query)['pincode'][0], 'expiresIn': 300}})
        if path == cloud.BIND_PATH:
            if self.bind_code:
                return Response({'code': self.bind_code, 'msg': 'server says no'})
            self.after_bind = 0
            return Response({'code': 0, 'data': None})
        if path == cloud.FORCE_BIND_PATH:
            if self.force_code:
                return Response({'code': self.force_code, 'msg': 'signature invalid'})
            self.after_bind = 0
            return Response({'code': 0, 'data': None})
        if path == cloud.MQTT_CLIENT_PATH:
            return Response({'code': 0, 'data': {'secret': 'sign-secret', 'mqttClientId': parse_qs(split.query)['mqttClientId'][0]}})
        if 'agora-token' in path:
            return Response({'code': 0, 'data': {'agoraToken': {'userId': 2257}}})
        return Response({'code': 500, 'msg': 'unknown ' + path})

    def paths(self):
        return [c['path'] for c in self.calls]


def signed_in_client(http, clock=time.time):
    folder = tempfile.TemporaryDirectory()
    path = Path(folder.name) / cloud.SESSION_FILE
    path.write_text(json.dumps({'email': 'user@example.com', 'accessToken': 'access-token', 'refreshToken': 'refresh',
                                'accessExpires': time.time() + 86400, 'refreshExpires': time.time() + 86400 * 20}))
    client = cloud.MatrixClient(cloud.SessionStore(path), http, base='https://matrix.example', clock=clock)
    return client, folder


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class ValidationTests(unittest.TestCase):
    def test_pin_is_six_letters_uppercased(self):
        self.assertEqual(cloud.check_pin(' abc def '), 'ABCDEF')
        self.assertEqual(cloud.check_pin('ab-cd-ef'), 'ABCDEF')
        for bad in ('', 'ABCDE', 'ABCDEFG', 'ABC12F', 'ÄBCDEF', None):
            with self.assertRaises(ValueError):
                cloud.check_pin(bad)

    def test_serial_model_and_name(self):
        self.assertEqual(cloud.check_serial(' 10a99fab80520100 '), SERIAL)
        for bad in ('short', 'x' * 33, '10a99fab-80520100', '10a99fab80520100é'):
            with self.assertRaises(ValueError):
                cloud.check_serial(bad)
        self.assertEqual(cloud.check_pcode(''), cloud.DEFAULT_MACHINE_TYPE)
        self.assertEqual(cloud.check_pcode(' Saturn 4 Ultra 16K '), MODEL)
        with self.assertRaises(ValueError):
            cloud.check_pcode('x' * 65)
        self.assertEqual(cloud.check_device_name('  Garage '), 'Garage')
        with self.assertRaises(ValueError):
            cloud.check_device_name('n' * 33)

    def test_bind_payload_matches_slicer_body(self):
        payload = cloud.bind_payload(SERIAL, MODEL, 'abcdef', 'Garage')
        self.assertEqual(list(payload), ['serialNo', 'pcode', 'pincode', 'deviceName', 'manualConfirm'])
        self.assertEqual(payload, {'serialNo': SERIAL, 'pcode': MODEL, 'pincode': 'ABCDEF', 'deviceName': 'Garage',
                                   'manualConfirm': True})
        force = cloud.bind_payload(SERIAL, MODEL, 'ABCDEF', include_name=False)
        self.assertEqual(list(force), ['serialNo', 'pcode', 'pincode', 'manualConfirm'])
        self.assertEqual(cloud.compact_json(force),
                         '{"serialNo":"10a99fab80520100","pcode":"Saturn 4 Ultra 16K","pincode":"ABCDEF","manualConfirm":true}')


class SigningTests(unittest.TestCase):
    def test_signing_key_is_hkdf_sha256(self):
        expected = HKDF(algorithm=hashes.SHA256(), length=32, salt=bytes(32), info=b'device-management-sign').derive(b'sign-secret')
        self.assertEqual(cloud.signing_key('sign-secret'), expected)

    def test_headers_follow_app_signer(self):
        body = '{"a":1}'
        headers = cloud.api_signing_headers(body, 'sign-secret', '/x?b=2&a=1&X-Signature=zz', 1700000000123, 'aabbccddeeff0011')
        self.assertEqual(set(headers), {'X-Timestamp', 'X-Nonce', 'X-Sign-Alg', 'X-Signature'})
        self.assertEqual((headers['X-Timestamp'], headers['X-Nonce'], headers['X-Sign-Alg']),
                         ('1700000000123', 'aabbccddeeff0011', 'MD5'))
        text = 'a=1&b=2\n' + hashlib.md5(body.encode()).hexdigest() + '\n1700000000123\naabbccddeeff0011'
        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=bytes(32), info=b'device-management-sign').derive(b'sign-secret')
        self.assertEqual(headers['X-Signature'], hashlib.md5(key + b'\n' + text.encode()).hexdigest())
        self.assertEqual(cloud.canonical_query('/p'), '')
        self.assertEqual(len(cloud.create_nonce()), 16)
        self.assertNotEqual(cloud.create_nonce(), cloud.create_nonce())
        with self.assertRaises(cloud.CloudError):
            cloud.api_signing_headers(body, '', '/p', 1)

    def test_mqtt_client_id_format(self):
        self.assertEqual(cloud.mqtt_client_id(2257, 1700000000123), 'elegooapp2257-1700000000123')


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.http = PairHttp()
        self.client, folder = signed_in_client(self.http)
        self.addCleanup(folder.cleanup)

    def test_pincode_detail_is_get_with_encoded_query(self):
        detail = self.client.pincode_detail(MODEL, 'abcdef')
        call = self.http.calls[-1]
        self.assertEqual((call['method'], call['path']), ('GET', cloud.PINCODE_DETAIL_PATH))
        self.assertEqual(call['query'], {'pcode': [MODEL], 'pincode': ['ABCDEF']})
        self.assertEqual(detail['serialNo'], SERIAL)

    def test_bind_posts_body_with_bearer(self):
        self.client.bind_printer(SERIAL, MODEL, 'ABCDEF', 'Garage')
        call = self.http.calls[-1]
        self.assertEqual((call['method'], call['path']), ('POST', cloud.BIND_PATH))
        self.assertEqual(call['json'], {'serialNo': SERIAL, 'pcode': MODEL, 'pincode': 'ABCDEF', 'deviceName': 'Garage',
                                        'manualConfirm': True})
        self.assertEqual(call['headers']['Authorization'], 'Bearer access-token')
        self.assertNotIn('X-Signature', call['headers'])

    def test_bind_errors_are_explained(self):
        self.http.bind_code = 30010
        with self.assertRaises(cloud.CloudError) as caught:
            self.client.bind_printer(SERIAL, MODEL, 'ABCDEF')
        self.assertIn('Wrong or expired PIN', str(caught.exception))
        self.assertEqual(caught.exception.code, 30010)
        self.http.bind_code = 30007
        with self.assertRaises(cloud.BindNeedsForce):
            self.client.bind_printer(SERIAL, MODEL, 'ABCDEF')
        self.http.bind_code = 12345
        with self.assertRaises(cloud.CloudError) as caught:
            self.client.bind_printer(SERIAL, MODEL, 'ABCDEF')
        self.assertNotIsInstance(caught.exception, cloud.BindNeedsForce)
        self.assertIn('12345', str(caught.exception))

    def test_force_bind_is_signed_with_session_secret(self):
        with mock.patch.object(cloud, 'create_nonce', return_value='0011223344556677'):
            self.client.force_bind_printer(SERIAL, MODEL, 'ABCDEF', user_id=2257)
        secret_call, force_call = self.http.calls[-2], self.http.calls[-1]
        self.assertEqual(secret_call['path'], cloud.MQTT_CLIENT_PATH)
        self.assertRegex(secret_call['query']['mqttClientId'][0], r'^elegooapp2257-\d{13}$')
        self.assertEqual((force_call['method'], force_call['path']), ('POST', cloud.FORCE_BIND_PATH))
        raw = force_call['data'].decode('utf-8')
        self.assertEqual(raw, '{"serialNo":"10a99fab80520100","pcode":"Saturn 4 Ultra 16K","pincode":"ABCDEF","manualConfirm":true}')
        self.assertIsNone(force_call['json'])
        h = force_call['headers']
        self.assertEqual(h['Authorization'], 'Bearer access-token')
        self.assertEqual((h['X-Sign-Alg'], h['X-Nonce']), ('MD5', '0011223344556677'))
        expected = cloud.api_signing_headers(raw, 'sign-secret', cloud.FORCE_BIND_PATH, int(h['X-Timestamp']), '0011223344556677')
        self.assertEqual(h['X-Signature'], expected['X-Signature'])

    def test_force_bind_reads_user_id_when_missing_and_maps_errors(self):
        self.http.force_code = 30010
        with self.assertRaises(cloud.CloudError) as caught:
            self.client.force_bind_printer(SERIAL, MODEL, 'ABCDEF')
        self.assertIn('Wrong or expired PIN', str(caught.exception))
        self.assertIn('agora-token', ' '.join(self.http.paths()))


class PairFlowTests(unittest.TestCase):
    def setUp(self):
        self.http = PairHttp()
        self.client, folder = signed_in_client(self.http)
        self.addCleanup(folder.cleanup)
        self.clock = FakeClock()
        self.messages = []

    def pair(self, serial=SERIAL, **kw):
        return cloud.pair_printer(self.client, serial, MODEL, 'abcdef', kw.pop('name', 'Garage'), progress=self.messages.append,
                                  sleep=self.clock.sleep, clock=self.clock, **kw)

    def test_pairs_and_polls_device_list_every_3s(self):
        result = self.pair()
        self.assertFalse(result.already)
        self.assertEqual((result.printer.serial, result.printer.name), (SERIAL, 'Garage'))
        self.assertEqual(self.clock.sleeps, [3.0, 3.0])
        paths = self.http.paths()
        self.assertLess(paths.index(cloud.PINCODE_DETAIL_PATH), paths.index(cloud.BIND_PATH))
        self.assertNotIn(cloud.FORCE_BIND_PATH, paths)
        self.assertTrue(any('Confirm on the printer' in m for m in self.messages))

    def test_serial_resolved_from_pin_when_empty(self):
        result = self.pair(serial='')
        self.assertEqual(result.printer.serial, SERIAL)
        bind = [c for c in self.http.calls if c['path'] == cloud.BIND_PATH][0]
        self.assertEqual(bind['json']['serialNo'], SERIAL)

    def test_pin_for_another_printer_is_refused_before_binding(self):
        self.http.pin_serial = 'ffffffffffff0000'
        with self.assertRaises(cloud.CloudError) as caught:
            self.pair()
        self.assertIn('different printer', str(caught.exception))
        self.assertNotIn(cloud.BIND_PATH, self.http.paths())

    def test_wrong_pin_from_detail(self):
        self.http.pin_code = 30010
        with self.assertRaises(cloud.CloudError) as caught:
            self.pair()
        self.assertIn('Wrong or expired PIN', str(caught.exception))
        self.assertNotIn(cloud.BIND_PATH, self.http.paths())

    def test_already_on_account_skips_bind(self):
        self.http.bound.add(SERIAL)
        result = self.pair()
        self.assertTrue(result.already)
        self.assertEqual(self.http.paths(), [cloud.DEVICE_LIST_PATH])

    def test_timeout_after_two_minutes(self):
        self.http.appear_after = 10 ** 6
        with self.assertRaises(cloud.BindTimeout):
            self.pair()
        self.assertEqual(sum(self.clock.sleeps), 120.0)
        self.assertEqual(set(self.clock.sleeps), {3.0})

    def test_30007_needs_explicit_force(self):
        self.http.bind_code = 30007
        with self.assertRaises(cloud.BindNeedsForce):
            self.pair()
        self.assertNotIn(cloud.FORCE_BIND_PATH, self.http.paths())
        result = self.pair(force=True)
        self.assertTrue(result.forced)
        self.assertIn(cloud.FORCE_BIND_PATH, self.http.paths())

    def test_30008_pending_keeps_waiting(self):
        self.http.bind_code = 30008
        self.http.after_bind = 0
        result = self.pair()
        self.assertEqual(result.printer.serial, SERIAL)

    def test_cancel_stops_polling(self):
        self.http.appear_after = 10 ** 6
        with self.assertRaises(cloud.CloudError) as caught:
            self.pair(cancelled=lambda: len(self.clock.sleeps) >= 2)
        self.assertIn('cancelled', str(caught.exception))
        self.assertEqual(len(self.clock.sleeps), 2)

    def test_invalid_input_sends_nothing(self):
        with self.assertRaises(ValueError):
            cloud.pair_printer(self.client, SERIAL, MODEL, 'abc')
        with self.assertRaises(ValueError):
            cloud.pair_printer(self.client, 'bad', MODEL, 'ABCDEF')
        self.assertEqual(self.http.calls, [])


class PairDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def controller(self, signed_in=True):
        from PySide6.QtCore import QObject, Signal

        class Controller(QObject):
            pair_progress = Signal(str)

            def __init__(self):
                super().__init__()
                self.signed_in = signed_in
                self.calls = []

            def serials(self):
                return [OTHER]

            def pair_printer(self, *args, **kw):
                self.calls.append((args, kw))
                return True
        return Controller()

    def printers(self):
        P = type('P', (), {})
        a, b = P(), P()
        a.board, a.model, a.name, a.ip = SERIAL, 'Saturn 4 Ultra 16K', 'Saturn B', '10.0.0.247'
        b.board, b.model, b.name, b.ip = OTHER, 'Saturn 4 Ultra 16K', 'Saturn A', '10.0.0.199'
        return [a, b]

    def test_prefill_uppercase_and_request(self):
        from resinlink_cloud_ui import PairPrinterDialog
        c = self.controller()
        d = PairPrinterDialog(c, self.printers())
        self.addCleanup(d.deleteLater)
        self.assertEqual(d.printer_box.count(), 3)
        self.assertIn('already on this account', d.printer_box.itemText(1))
        self.assertEqual((d.serial_edit.text(), d.model_edit.text()), (SERIAL, MODEL))
        self.assertFalse(d.serial_edit.isEnabled())
        d.pin_edit.setFocus()
        d.pin_edit.textEdited.emit('abcdef')
        self.assertEqual(d.pin_edit.text(), 'ABCDEF')
        d.name_edit.setText('Garage')
        d.pair()
        args, kw = c.calls[-1]
        self.assertEqual(args[:4], (SERIAL, MODEL, 'ABCDEF', 'Garage'))
        self.assertFalse(kw['force'])
        self.assertTrue(d.busy)
        c.pair_progress.emit('Waiting for the printer.')
        self.assertIn('Waiting', d.status.text())
        d._paired(cloud.PairResult(cloud.CloudPrinter(SERIAL, 'Garage', MODEL, 2257)))
        self.assertIn('Paired', d.status.text())
        self.assertFalse(d.busy)

    def test_manual_serial_and_validation(self):
        from resinlink_cloud_ui import PairPrinterDialog
        c = self.controller()
        d = PairPrinterDialog(c, self.printers())
        self.addCleanup(d.deleteLater)
        d.printer_box.setCurrentIndex(d.printer_box.count() - 1)
        self.assertTrue(d.serial_edit.isEnabled())
        self.assertEqual(d.serial_edit.text(), '')
        d.pin_edit.setText('ABC')
        d.pair()
        self.assertEqual(c.calls, [])
        self.assertIn('6-letter PIN', d.status.text())
        d.pin_edit.setText('ABCDEF')
        d.pair()
        self.assertEqual(c.calls[-1][0][0], '')

    def test_signed_out_disables_pair(self):
        from resinlink_cloud_ui import PairPrinterDialog
        d = PairPrinterDialog(self.controller(False), [])
        self.addCleanup(d.deleteLater)
        self.assertFalse(d.pair_button.isEnabled())
        self.assertEqual(d.printer_box.count(), 1)

    def test_30007_asks_before_force(self):
        import resinlink_cloud_ui as ui
        c = self.controller()
        d = ui.PairPrinterDialog(c, self.printers())
        self.addCleanup(d.deleteLater)
        d.pin_edit.setText('ABCDEF')
        d.pair()
        error = cloud.BindNeedsForce(cloud.BIND_ERRORS[30007], 30007)
        with mock.patch.object(ui, 'confirm', return_value=False) as asked:
            d._failed(error)
        asked.assert_called_once()
        self.assertIn('force bind?', asked.call_args[0][2])
        self.assertEqual(len(c.calls), 1)
        with mock.patch.object(ui, 'confirm', return_value=True):
            d._failed(error)
        self.assertTrue(c.calls[-1][1]['force'])


class DashboardButtonTests(unittest.TestCase):
    def test_pair_button_only_in_cloud_mode_and_needs_sign_in(self):
        from PySide6.QtWidgets import QApplication
        import resinlink
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            window = resinlink.MainWindow(Path(folder), offline=True)
            try:
                window.set_list_mode('local', ask=False)
                self.assertTrue(window.pair_button.isHidden())
                self.assertFalse(window.add_ip_button.isHidden())
                window.set_list_mode('cloud', ask=False)
                self.assertFalse(window.pair_button.isHidden())
                self.assertTrue(window.add_ip_button.isHidden())
                self.assertEqual(window.pair_button.text(), 'Add printer to cloud…')
                with mock.patch.object(window, 'open_cloud') as sign_in:
                    self.assertIsNone(window.open_pair())   # offline and signed out: no dialog, no network
                sign_in.assert_not_called()
            finally:
                window.transfers.shutdown()
                window.transfers.worker.join(timeout=2)
                window.close()
                app.processEvents()


if __name__ == '__main__':
    unittest.main()
