from contextlib import closing, contextmanager
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'runtime'))
from finova_v1.gate import ARMED_BYTES, SignalFlags, WriteGate
from finova_v2.trusted_device import TrustedDeviceOwner, TrustedDeviceServer


HOST = 'finance.test:28450'
ORIGIN = 'https://' + HOST
ACCOUNT = 'owner@example.test'
PHONE = '100.64.0.9'
LAPTOP = 'fd7a:115c:a1e0::10'
SESSION = '/api/ledger/auth/session'
TRANSACTIONS = '/api/ledger/transactions'


class FixtureProxyServer(TrustedDeviceServer):
    _proxy_uid = os.geteuid()


class UnixRequest(HTTPConnection):
    def __init__(self, path):
        super().__init__(HOST, timeout=2)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.path))


class FixtureStore:
    def __init__(self, path):
        self.path = path
        with self.reading() as db:
            db.execute('CREATE TABLE fixture_transactions (id INTEGER PRIMARY KEY, amount TEXT)')

    @contextmanager
    def reading(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            yield db

    def create(self, body, enabled, authorized):
        with self.reading() as db, authorized():
            db.execute('BEGIN IMMEDIATE')
            enabled()
            db.execute('INSERT INTO fixture_transactions(amount) VALUES (?)', (body['amount'],))
        return {'status': 'created'}


class FixtureProjection:
    @staticmethod
    def parse(payload):
        return payload

    @staticmethod
    def recent(db, query=''):
        return {'amounts': [row[0] for row in db.execute('SELECT amount FROM fixture_transactions')]}


class FixtureAssets:
    csp = "default-src 'none'"


@unittest.skipUnless(hasattr(socket, 'SO_PEERCRED'), 'Linux local peer credentials required')
class TrustedDeviceTest(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.store = FixtureStore(self.temp / 'fixture.sqlite3')
        self.marker = self.temp / 'write.enabled'
        self.marker.write_bytes(ARMED_BYTES)
        self.marker.chmod(0o644)
        self.gate = WriteGate(self.marker, os.geteuid(), SignalFlags())
        allowlist = self.temp / 'devices.json'
        allowlist.write_text(json.dumps([{'ip': PHONE, 'login': ACCOUNT}, {'ip': LAPTOP, 'login': ACCOUNT}]))
        allowlist.chmod(0o600)
        self.owner = TrustedDeviceOwner.from_file(HOST, allowlist)
        self.server = self.start_server(FixtureProxyServer, self.temp / 'trusted.sock')

    def start_server(self, server_type, path):
        server = server_type(path, self.owner, FixtureAssets(), self.store, self.gate, projection=FixtureProjection())
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .02})
        thread.start()

        def stop():
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.addCleanup(stop)
        return path

    def request(self, path=SESSION, *, method='GET', body=None, server=None, **overrides):
        headers = {'Host': 'localhost', 'X-Forwarded-Host': HOST, 'X-Forwarded-Proto': 'https',
                   'Tailscale-User-Login': ACCOUNT, 'X-Forwarded-For': PHONE}
        if method == 'POST':
            headers.update({'Origin': ORIGIN, 'Sec-Fetch-Site': 'same-origin', 'X-Ledger-CSRF': '1',
                            'Content-Type': 'application/json'})
        headers.update(overrides)
        with closing(UnixRequest(server or self.server)) as client:
            client.request(method, path, json.dumps(body) if body is not None else None,
                           {key: val for key, val in headers.items() if val is not None})
            response = client.getresponse()
            return response.status, json.loads(response.read()), response.getheader('Cache-Control')

    def test_two_designated_devices_use_web_transport_without_a_bearer(self):
        for device in (PHONE, LAPTOP):
            status, payload, cache = self.request(**{'X-Forwarded-For': device})
            self.assertEqual(status, 200)
            self.assertEqual(payload['data'], {'authenticated': True, 'mode': 'tailscale-device'})
            self.assertIn('no-store', cache)
        self.assertEqual(self.request(TRANSACTIONS, method='POST', body={'amount': '23.00'})[0], 200)
        status, payload, _ = self.request(TRANSACTIONS, **{'X-Forwarded-For': LAPTOP})
        self.assertEqual((status, payload['data']['amounts']), (200, ['23.00']))

    def test_only_the_allowlisted_device_and_account_pair_can_use_ledger(self):
        for headers in ({'X-Forwarded-For': '100.64.0.11'}, {'Tailscale-User-Login': 'other@example.test'},
                        {'Tailscale-User-Login': None}, {'X-Forwarded-For': None},
                        {'X-Forwarded-For': PHONE + ', 100.64.0.11'}, {'Tailscale-Funnel-Request': '?1'}):
            with self.subTest(headers=headers):
                self.assertEqual(self.request(TRANSACTIONS, **headers)[0], 403)
                self.assertEqual(self.request(TRANSACTIONS, method='POST', body={'amount': '1.00'}, **headers)[0], 403)
        self.assertEqual(self.request(TRANSACTIONS)[1]['data']['amounts'], [])

    def test_browser_origin_and_write_gate_are_still_required(self):
        for headers in ({'Origin': 'https://watch.test:28451'}, {'Sec-Fetch-Site': 'same-site'}, {'X-Ledger-CSRF': None}):
            self.assertEqual(self.request(TRANSACTIONS, method='POST', body={'amount': '1.00'}, **headers)[0], 403)
        self.marker.unlink()
        self.assertEqual(self.request(TRANSACTIONS, method='POST', body={'amount': '1.00'})[0], 405)
        self.assertEqual(self.request(TRANSACTIONS)[1]['data']['amounts'], [])

    def test_unix_upstream_does_not_override_an_invalid_browser_authority(self):
        for headers in ({'X-Forwarded-Host': 'localhost'}, {'X-Forwarded-Host': 'finance.test:18450'},
                        {'Host': 'unexpected.test'}, {'X-Forwarded-Proto': 'http'}):
            with self.subTest(headers=headers):
                self.assertEqual(self.request(**headers)[0], 403)

    @unittest.skipIf(os.geteuid() == 0, 'requires an unprivileged local client')
    def test_direct_local_client_cannot_supplant_tailscaled(self):
        path = self.start_server(TrustedDeviceServer, self.temp / 'serve.sock')
        with self.assertRaises((ConnectionError, OSError)):
            self.request(server=path)

    def test_invalid_private_config_cannot_enable_a_broad_identity(self):
        for entries in ([], [{'ip': '100.64.0.0/10', 'login': ACCOUNT}],
                        [{'ip': PHONE, 'login': '*'}], [{'ip': '127.0.0.1', 'login': ACCOUNT}]):
            with self.assertRaises(ValueError):
                TrustedDeviceOwner(HOST, entries)
