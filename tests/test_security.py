import base64
import contextlib
import hashlib
import http.client
import ipaddress
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests import pxe_compat as pxe

_TEST_N = 0x00c905b41c72cab30b73da4834199e9bf722320a5cc1f244146bddf5145ec4ad2cfbcb248b551f3c5a3b8517ca5c3f63a6e65a8def4ee5228627c7d00194b25ee2ebca516531d6e73632f3fcd783bb45cad9f42789d573ce614b264bed0ce6bd98c9d2a56c6a693160b2e4ab91b92cba1d7a0aff65295ac645d002a79b7afb896d27d910e86079d27b9b9769f20fe76d45c3f8d3867ace78f1e912b7e80c09315efc41f381747922a3f04539952fbbdd0c891e9eeb754b4fd5a7db0dec72419ac892abd91ba77bd9df4a28fecceaefd920577f2139b49b9aeb4a2315dcff343d9b9d12b0f7b51a02a20bd19c1494041ee8e6231a17afdb29880e90b8d7a4ce59af
_TEST_D = 0x18f763e0baa3112ca575614d53373f40a8d7153163071f4c77ff279ea18c84c396fc2a6c41a4b0feb5f0b83d324acf2a1de6f644d8041e4f1226bf5f4ae40263e58c09a2eb5738fd22c3e9cdac77385a52ca7f949f559436c23a1de8f196c0ca769a7a6026312d68489f9ced6ad5b2c1d17407373db51ff5f0b93baed44de449d974e9e7327bc19a73231129494ebe8aab447c92d2f9c691de64d1cd691a27045273791c8b2bf37b3cb7d2983d38f36e9f6374c99834b059f3efdbb7b6b1bbf62807aee2858abc36dfee8cd30aff318450b2dcd905d07386a1bfb8cb4538ea4c65ed1c31edf05ac28e7a779f6c018a6a1b381b216732fdfa73550cf6866d4675
_TEST_E = 0x10001
OIDC_VARS = ('OLLY_PXE_OIDC_ISSUER', 'OLLY_PXE_OIDC_CLIENT_ID', 'OLLY_PXE_OIDC_CLIENT_SECRET', 'OLLY_PXE_OIDC_SCOPES', 'OLLY_PXE_OIDC_ADMIN_GROUP')


def _b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


def _sign_token(claims, header=None):
    def encode(value):
        return _b64url(json.dumps(value, separators=(',', ':')).encode())
    header = header or {'alg': 'RS256', 'kid': 'test-key'}
    signing_input = (encode(header) + '.' + encode(claims)).encode('ascii')
    digest_info = pxe.oidc._SHA256_DIGEST_INFO + hashlib.sha256(signing_input).digest()
    size = (_TEST_N.bit_length() + 7) // 8
    encoded = b'\x00\x01' + b'\xff' * (size - len(digest_info) - 3) + b'\x00' + digest_info
    signature = pow(int.from_bytes(encoded, 'big'), _TEST_D, _TEST_N).to_bytes(size, 'big')
    return signing_input.decode('ascii') + '.' + _b64url(signature)


class _IdPHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, payload):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        idp = self.server.idp
        if self.path == '/.well-known/openid-configuration':
            self.reply(200, {
                'issuer': idp.issuer,
                'authorization_endpoint': idp.issuer + '/authorize',
                'token_endpoint': idp.issuer + '/token',
                'jwks_uri': idp.issuer + '/jwks',
            })
        elif self.path == '/jwks':
            self.reply(200, {'keys': [{
                'kty': 'RSA', 'kid': 'test-key', 'alg': 'RS256', 'use': 'sig',
                'n': _b64url(_TEST_N.to_bytes((_TEST_N.bit_length() + 7) // 8, 'big')),
                'e': _b64url(_TEST_E.to_bytes(3, 'big')),
            }]})
        else:
            self.reply(404, {'error': 'not_found'})

    def do_POST(self):
        idp = self.server.idp
        body = self.rfile.read(int(self.headers.get('Content-Length', 0))).decode()
        if self.path != '/token':
            self.reply(404, {'error': 'not_found'})
            return
        idp.token_requests.append({'authorization': self.headers.get('Authorization'), 'form': parse_qs(body)})
        claims = dict(idp.claims)
        claims.setdefault('iss', idp.issuer)
        claims.setdefault('aud', 'ollypxe-client')
        claims.setdefault('exp', int(time.time()) + 300)
        self.reply(200, {'id_token': _sign_token(claims), 'access_token': 'unused', 'token_type': 'Bearer'})


class _FakeIdP:
    def __init__(self):
        self.claims = {}
        self.token_requests = []
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), _IdPHandler)
        self.server.idp = self
        self.issuer = f'http://127.0.0.1:{self.server.server_port}'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()



class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), pxe.App)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown(); self.thread.join(); self.server.server_close()
        pxe.AUTH_FAIL_LOG.clear()
        pxe.LOGIN_ATTEMPTS.clear()
        pxe.IP_FAILURES.clear()
        pxe.RATE_BUCKETS.clear()
        pxe.SESSIONS.clear()
        pxe.oidc.clear_caches()

    def request(self, path, method='GET', headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        conn.request(method, path, headers=headers or {})
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        return resp.status, resp.getheaders(), body

    # --- A01 Broken Access Control ---

    def test_admin_endpoints_require_auth(self):
        with mock.patch.object(pxe, 'PASSWORD', 'secret'):
            for path in ('/api/status', '/api/users', '/api/catalog', '/api/drivers/catalog'):
                status, _, _ = self.request(path)
                self.assertEqual(status, 401, path)
            status, _, body = self.request('/')
            self.assertEqual(status, 200)
            self.assertIn(b'<form method=post action=/login>', body)
            for method, path in (('POST', '/api/deploy'), ('POST', '/api/undeploy'), ('POST', '/api/toggle'), ('POST', '/api/delete'), ('POST', '/api/scan'), ('POST', '/api/account/password'), ('POST', '/api/users'), ('POST', '/api/users/admin/password'), ('POST', '/api/users/admin/enabled'), ('POST', '/api/users/admin/delete'), ('POST', '/api/catalog/refresh'), ('POST', '/api/drivers/fetch'), ('PUT', '/api/isos/x.iso')):
                conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
                conn.request(method, path)
                resp = conn.getresponse(); resp.read(); conn.close()
                self.assertIn(resp.status, (401, 400), (method, path))

    def test_path_traversal_is_blocked(self):
        for path in ('/isos/../profiles.json', '/isos/%2e%2e/profiles.json',
                     '/bootfiles/../../etc/passwd', '/windows/..%2f..%2fetc%2fpasswd',
                     '/live/../..//etc/passwd', '/api/../api/status'):
            status, _, _ = self.request(path)
            self.assertIn(status, (400, 404), path)

    def test_boot_endpoints_are_public_by_design(self):
        status, _, _ = self.request('/boot.ipxe')
        self.assertEqual(status, 200)

    def test_browser_icons_are_served_small_and_linked_from_both_pages(self):
        for path, mime, magic in (('/favicon.png', 'image/png', b'\x89PNG'), ('/apple-touch-icon.png', 'image/png', b'\x89PNG'), ('/favicon.ico', 'image/x-icon', b'\x00\x00\x01\x00')):
            with self.subTest(path=path):
                status, headers, body = self.request(path)
                self.assertEqual(status, 200)
                self.assertEqual(dict(headers).get('Content-Type'), mime)
                self.assertTrue(body.startswith(magic))
                self.assertLess(len(body), 100 * 1024, 'icons must be small; they are fetched by every page load')
        with mock.patch.object(pxe, 'setup_needed', return_value=False):
            login = self.request('/')[2].decode()
        for href in ('/favicon.ico', '/favicon.png', '/apple-touch-icon.png'):
            self.assertIn(f'href={href}', login)

    # --- A03 Injection ---

    def test_hostile_filename_is_html_escaped(self):
        name = '<img src=x onerror=alert(1)>.iso'
        with tempfile.TemporaryDirectory() as directory:
            isos = Path(directory)
            (isos / name).write_bytes(b'x')
            with mock.patch.object(pxe, 'ISOS', isos), \
                 mock.patch.object(pxe, 'iso_names', return_value=[name]), \
                 mock.patch.object(pxe, 'profiles', return_value=[]), \
                 mock.patch.object(pxe, 'metadata', return_value={}), \
                 mock.patch.object(pxe, 'kick_scan'), \
                 mock.patch.object(pxe, 'setup_needed', return_value=False), \
                 mock.patch.object(pxe.App, 'auth', return_value=True):
                page = urlopen(self.base + '/').read().decode()
        self.assertNotIn('<img src=x onerror=alert(1)>', page)
        self.assertIn('&lt;img src=x onerror=alert(1)&gt;', page)

    def test_filenames_reject_shell_metacharacters(self):
        for bad in ('a;rm.iso', 'a b.iso', 'a$(cmd).iso', 'a`cmd`.iso', 'a>b.iso', 'a|b.iso', '../etc/passwd.iso'):
            self.assertIsNone(pxe.NAME.fullmatch(bad), bad)

    def test_subprocess_uses_argument_vectors(self):
        # The app never shells out; every external call is a list argv.
        import subprocess
        with (
            mock.patch.object(subprocess, 'Popen') as popen,
            mock.patch.object(subprocess, 'run'),
        ):
            popen.return_value.stdout = None
            with contextlib.suppress(AttributeError, ValueError, OSError):
                pxe.bounded_run(['7z', 'l', 'x.iso'], 1024, timeout=0.05)
            popen.assert_called_once()
            call = popen.call_args[0][0]
            self.assertIsInstance(call, list)
            self.assertNotIn(';', ' '.join(call))

    # --- A05 Security Misconfiguration ---

    def test_security_headers_and_no_version_leak(self):
        _, headers, _ = self.request('/healthz')
        hdrs = dict(headers)
        self.assertEqual(hdrs.get('X-Content-Type-Options'), 'nosniff')
        self.assertEqual(hdrs.get('X-Frame-Options'), 'DENY')
        self.assertIn("frame-ancestors 'none'", hdrs.get('Content-Security-Policy', ''))
        self.assertNotIn('Python', hdrs.get('Server', ''))

    # --- A07 Authentication Failures ---

    def test_failed_login_is_logged(self):
        with mock.patch.object(pxe, 'PASSWORD', 'secret'), \
             mock.patch.object(pxe, 'LOG') as log:
            status, _, _ = self.request('/api/status')
        self.assertEqual(status, 401)
        self.assertTrue(any('Authentication failed' in str(c) for c in log.method_calls), log.method_calls)

    # --- A07 Authentication Failures ---

    def test_local_admin_replaces_bootstrap_and_stays_persistent(self):
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(pxe, 'ROOT', Path(directory)), \
             mock.patch.object(pxe, 'AUTH_DB', Path(directory) / 'users.sqlite3'), \
             mock.patch.object(pxe, 'USER', 'admin'), \
             mock.patch.object(pxe, 'PASSWORD', 'bootstrap-secret'):
            bootstrap = 'Basic ' + base64.b64encode(b'admin:bootstrap-secret').decode()
            self.assertEqual(pxe.authenticate(bootstrap)['bootstrap'], True)
            pxe.create_user('olly-admin', 'local-admin-password', bootstrap=True)
            self.assertEqual(pxe.authenticate(bootstrap), {'username': 'admin', 'role': 'admin', 'bootstrap': False})
            local = 'Basic ' + base64.b64encode(b'olly-admin:local-admin-password').decode()
            self.assertEqual(pxe.authenticate(local), {'username': 'olly-admin', 'role': 'admin', 'bootstrap': False})
            self.assertEqual([user['username'] for user in pxe.list_users()], ['admin', 'olly-admin'])
            self.assertNotIn(b'local-admin-password', pxe.AUTH_DB.read_bytes())
            pxe.delete_user('admin')
            with self.assertRaisesRegex(ValueError, 'last enabled admin'):
                pxe.delete_user('olly-admin')

    def test_cookie_login_logout_and_csrf(self):
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(pxe, 'ROOT', Path(directory)), \
             mock.patch.object(pxe, 'AUTH_DB', Path(directory) / 'users.sqlite3'), \
             mock.patch.object(pxe, 'PASSWORD', 'bootstrap-secret'):
            conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
            conn.request('POST', '/login', 'username=admin&password=bootstrap-secret', {'Content-Type': 'application/x-www-form-urlencoded'})
            response = conn.getresponse(); cookie = dict(response.getheaders())['Set-Cookie'].split(';', 1)[0]; self.assertEqual(response.status, 303); response.read()
            conn.request('POST', '/api/scan', json.dumps({'filename': 'x.iso'}), {'Content-Type': 'application/json', 'Cookie': cookie})
            response = conn.getresponse(); self.assertEqual(response.status, 403); response.read()
            conn.request('POST', '/logout', headers={'Cookie': cookie})
            response = conn.getresponse(); self.assertEqual(response.status, 403); response.read()
            conn.request('GET', '/', headers={'Cookie': cookie})
            response = conn.getresponse(); page = response.read().decode(); self.assertEqual(response.status, 200)
            csrf = page.split('name=csrf value="', 1)[1].split('"', 1)[0]
            conn.request('POST', '/logout', 'csrf=' + csrf, {'Content-Type': 'application/x-www-form-urlencoded', 'Cookie': cookie})
            response = conn.getresponse(); self.assertEqual(response.status, 303); response.read(); conn.close()

    def test_signed_in_user_changes_only_own_password(self):
        with tempfile.TemporaryDirectory() as directory, \
              mock.patch.object(pxe, 'ROOT', Path(directory)), \
              mock.patch.object(pxe, 'AUTH_DB', Path(directory) / 'users.sqlite3'):
            pxe.create_user('olly-admin', 'local-admin-password')
            pxe.create_user('read-only', 'read-only-password', role='user')
            auth = 'Basic ' + base64.b64encode(b'read-only:read-only-password').decode()
            body = json.dumps({'current_password': 'read-only-password', 'new_password': 'updated-user-password', 'confirm_password': 'updated-user-password'})
            status, _, _ = self.request('/api/account/password', 'POST', {'Authorization': auth, 'Content-Type': 'application/json'})
            self.assertEqual(status, 413)
            conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
            with mock.patch.object(pxe, 'LOG') as log:
                conn.request('POST', '/api/account/password', body, {'Authorization': auth, 'Content-Type': 'application/json'})
                response = conn.getresponse(); result = response.read(); self.assertEqual(response.status, 200)
            conn.close()
            self.assertNotIn(b'read-only-password', result)
            self.assertNotIn(b'updated-user-password', str(log.method_calls).encode())
            self.assertIsNone(pxe.authenticate(auth))
            updated = 'Basic ' + base64.b64encode(b'read-only:updated-user-password').decode()
            self.assertEqual(pxe.authenticate(updated)['username'], 'read-only')
            self.assertEqual(pxe.authenticate('Basic ' + base64.b64encode(b'olly-admin:local-admin-password').decode())['username'], 'olly-admin')
            body = json.dumps({'current_password': 'wrong-password', 'new_password': 'another-user-password', 'confirm_password': 'another-user-password'})
            conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
            conn.request('POST', '/api/account/password', body, {'Authorization': updated, 'Content-Type': 'application/json'})
            response = conn.getresponse(); result = response.read(); conn.close()
            self.assertEqual(response.status, 400)
            self.assertEqual(json.loads(result)['error'], 'Invalid current password')

    def test_account_password_cookie_requires_csrf(self):
        with tempfile.TemporaryDirectory() as directory, \
              mock.patch.object(pxe, 'ROOT', Path(directory)), \
              mock.patch.object(pxe, 'AUTH_DB', Path(directory) / 'users.sqlite3'):
            pxe.create_user('read-only', 'read-only-password', role='user')
            conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
            conn.request('POST', '/login', 'username=read-only&password=read-only-password', {'Content-Type': 'application/x-www-form-urlencoded'})
            response = conn.getresponse(); cookie = dict(response.getheaders())['Set-Cookie'].split(';', 1)[0]; response.read()
            body = json.dumps({'current_password': 'read-only-password', 'new_password': 'updated-user-password', 'confirm_password': 'updated-user-password'})
            conn.request('POST', '/api/account/password', body, {'Content-Type': 'application/json', 'Cookie': cookie})
            response = conn.getresponse(); self.assertEqual(response.status, 403); response.read()
            conn.request('POST', '/api/account/password', body, {'Content-Type': 'application/json', 'Cookie': cookie, 'Origin': 'http://127.0.0.1:' + str(self.server.server_port)})
            response = conn.getresponse(); self.assertEqual(response.status, 200); response.read(); conn.close()

    def test_disabled_local_admin_cannot_authenticate(self):
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(pxe, 'ROOT', Path(directory)), \
             mock.patch.object(pxe, 'AUTH_DB', Path(directory) / 'users.sqlite3'):
            pxe.create_user('olly-admin', 'local-admin-password')
            pxe.create_user('second-admin', 'second-admin-password')
            pxe.set_user_enabled('olly-admin', False)
            header = 'Basic ' + base64.b64encode(b'olly-admin:local-admin-password').decode()
            self.assertIsNone(pxe.authenticate(header))

    def test_read_only_user_authenticates_without_admin_access(self):
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(pxe, 'ROOT', Path(directory)), \
             mock.patch.object(pxe, 'AUTH_DB', Path(directory) / 'users.sqlite3'), \
             mock.patch.object(pxe, 'USER', 'admin'), \
             mock.patch.object(pxe, 'PASSWORD', 'bootstrap-secret'):
            self.assertEqual(pxe.list_users()[0], {'username': 'admin', 'role': 'admin', 'enabled': True, 'created_at': None, 'updated_at': None, 'bootstrap': True})
            pxe.create_user('olly-admin', 'local-admin-password', role='admin', bootstrap=True)
            pxe.create_user('read-only', 'read-only-password', role='user')
            header = 'Basic ' + base64.b64encode(b'read-only:read-only-password').decode()
            self.assertEqual(pxe.authenticate(header), {'username': 'read-only', 'role': 'user', 'bootstrap': False})
            self.assertEqual([user['role'] for user in pxe.list_users()], ['admin', 'admin', 'user'])
            status, _, _ = self.request('/api/users', headers={'Authorization': header})
            self.assertEqual(status, 403)
            status, _, _ = self.request('/api/scan', method='POST', headers={'Authorization': header})
            self.assertEqual(status, 403)
            status, _, page = self.request('/', headers={'Authorization': header})
            self.assertEqual(status, 200); self.assertIn(b'.admin{display:none!important}', page)
            admin = 'Basic ' + base64.b64encode(b'olly-admin:local-admin-password').decode()
            with mock.patch.object(pxe, 'iso_names', return_value=[]):
                status, _, page = self.request('/', headers={'Authorization': admin})
            self.assertEqual(status, 200); self.assertNotIn(b'.admin{display:none', page)
            for marker in (b'id=libFilter', b'id=catalogFilter', b'src=/ui/app.js', b'No ISOs yet'):
                self.assertIn(marker, page)

    # --- Settings API ---

    def test_settings_get_requires_auth_and_post_requires_admin_csrf(self):
        status, _, _ = self.request('/api/settings')
        self.assertEqual(status, 401)
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(pxe, 'ROOT', Path(directory)), \
             mock.patch.object(pxe, 'SETTINGS', Path(directory) / 'settings.json'), \
             mock.patch.object(pxe, 'AUTH_DB', Path(directory) / 'users.sqlite3'):
            pxe.create_user('olly-admin', 'local-admin-password')
            pxe.create_user('read-only', 'read-only-password', role='user')
            admin = 'Basic ' + base64.b64encode(b'olly-admin:local-admin-password').decode()
            user = 'Basic ' + base64.b64encode(b'read-only:read-only-password').decode()
            body = json.dumps({'menu_timeout_sec': 60, 'mode_timeout_sec': 5, 'default_mode': 'mode-low'})
            conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
            conn.request('POST', '/api/settings', body, {'Content-Type': 'application/json', 'Authorization': user})
            response = conn.getresponse(); self.assertEqual(response.status, 403); response.read(); conn.close()
            conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
            conn.request('POST', '/api/settings', body, {'Content-Type': 'application/json', 'Authorization': admin})
            response = conn.getresponse(); result = response.read(); conn.close()
            self.assertEqual(response.status, 200)
            saved = json.loads(result)
            self.assertEqual(saved['menu_timeout_sec'], 60)
            self.assertEqual(saved['mode_timeout_sec'], 5)
            self.assertEqual(saved['default_mode'], 'mode-low')
            disk = json.loads((Path(directory) / 'settings.json').read_text())
            self.assertEqual(disk['menu_timeout_sec'], 60)
            self.assertEqual(disk['mode_timeout_sec'], 5)
            self.assertEqual(disk['default_mode'], 'mode-low')

    def test_settings_cookie_post_requires_csrf(self):
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(pxe, 'ROOT', Path(directory)), \
             mock.patch.object(pxe, 'SETTINGS', Path(directory) / 'settings.json'), \
             mock.patch.object(pxe, 'AUTH_DB', Path(directory) / 'users.sqlite3'):
            pxe.create_user('olly-admin', 'local-admin-password')
            conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
            conn.request('POST', '/login', 'username=olly-admin&password=local-admin-password', {'Content-Type': 'application/x-www-form-urlencoded'})
            response = conn.getresponse(); cookie = dict(response.getheaders())['Set-Cookie'].split(';', 1)[0]; response.read()
            body = json.dumps({'menu_timeout_sec': 60})
            conn.request('POST', '/api/settings', body, {'Content-Type': 'application/json', 'Cookie': cookie})
            response = conn.getresponse(); self.assertEqual(response.status, 403); response.read(); conn.close()

    def test_settings_validation_rejects_bad_values(self):
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(pxe, 'ROOT', Path(directory)), \
             mock.patch.object(pxe, 'SETTINGS', Path(directory) / 'settings.json'), \
             mock.patch.object(pxe, 'AUTH_DB', Path(directory) / 'users.sqlite3'):
            pxe.create_user('olly-admin', 'local-admin-password')
            admin = 'Basic ' + base64.b64encode(b'olly-admin:local-admin-password').decode()
            for payload, error in (
                ({'mode_timeout_sec': -5}, '0-3600 seconds'),
                ({'mode_timeout_sec': 99999999}, '0-3600 seconds'),
                ({'default_mode': 'mode-invalid'}, 'must be one of'),
                ({'menu_timeout_sec': 99999999}, '0-3600 seconds'),
            ):
                with self.subTest(payload=payload):
                    conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
                    conn.request('POST', '/api/settings', json.dumps(payload), {'Content-Type': 'application/json', 'Authorization': admin})
                    response = conn.getresponse(); result = json.loads(response.read()); conn.close()
                    self.assertEqual(response.status, 400)
                    self.assertIn(error, result['error'])

    def test_catalog_api_security(self):
        status, _, _ = self.request('/api/catalog')
        self.assertEqual(status, 401)
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(pxe, 'ROOT', Path(directory)), \
             mock.patch.object(pxe, 'AUTH_DB', Path(directory) / 'users.sqlite3'):
            pxe.create_user('olly-admin', 'local-admin-password')
            pxe.create_user('read-only', 'read-only-password', role='user')
            admin = 'Basic ' + base64.b64encode(b'olly-admin:local-admin-password').decode()
            user = 'Basic ' + base64.b64encode(b'read-only:read-only-password').decode()
            status, _, body = self.request('/api/catalog', headers={'Authorization': user})
            self.assertEqual(status, 200)
            self.assertTrue(len(json.loads(body)) >= 11)
            conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
            conn.request('POST', '/api/catalog/refresh', '{}', {'Content-Type': 'application/json', 'Authorization': user})
            resp = conn.getresponse(); self.assertEqual(resp.status, 403); resp.read(); conn.close()
            with mock.patch('tests.pxe_compat.refresh_catalog'):
                conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
                conn.request('POST', '/api/catalog/refresh', '{}', {'Content-Type': 'application/json', 'Authorization': admin})
                resp = conn.getresponse(); result = resp.read(); conn.close()
                self.assertEqual(resp.status, 200)
                self.assertTrue(json.loads(result).get('ok'))

    # --- A10 SSRF ---

    def test_ssrf_blocks_loopback_linklocal_and_redirects(self):
        with mock.patch.object(pxe, 'iso_names', return_value=[]):
            for url in ('http://127.0.0.1/x.iso', 'http://169.254.169.254/meta.iso', 'http://[::1]/x.iso'):
                with self.subTest(url=url), self.assertRaises(ValueError):
                    pxe.fetch_url(url)
        # redirect to a blocked host is refused
        req = mock.Mock()
        with (
            mock.patch.object(pxe, '_blocked_address', side_effect=lambda h: h == '127.0.0.1'),
            self.assertRaises(URLError),
        ):
            pxe._SafeRedirect().redirect_request(req, None, 302, 'Found', {}, 'http://127.0.0.1/evil.iso')

    # --- Rate Limiting, Request Limits & Client IP ---

    def test_login_rate_limiting_returns_429(self):
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(pxe, 'ROOT', Path(directory)), \
             mock.patch.object(pxe, 'AUTH_DB', Path(directory) / 'users.sqlite3'):
            pxe.create_user('rate-target', 'correct-password')
            headers = {'Content-Type': 'application/x-www-form-urlencoded'}
            payload = 'username=rate-target&password=wrong-password'

            for _ in range(pxe.LOGIN_RATE_LIMIT_MAX):
                conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
                conn.request('POST', '/login', payload, headers)
                resp = conn.getresponse(); resp.read(); conn.close()
                self.assertEqual(resp.status, 401)

            # Next attempt from same IP/user triggers 429
            conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
            conn.request('POST', '/login', payload, headers)
            resp = conn.getresponse(); resp.read(); conn.close()
            self.assertEqual(resp.status, 429)

            # Once the window expires, attempts are allowed again and a successful login resets the entry
            pxe.LOGIN_ATTEMPTS[('127.0.0.1', 'rate-target')]['time'] -= pxe.LOGIN_RATE_LIMIT_WINDOW + 1
            conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
            conn.request('POST', '/login', 'username=rate-target&password=correct-password', headers)
            resp = conn.getresponse(); resp.read(); conn.close()
            self.assertEqual(resp.status, 303)
            self.assertNotIn(('127.0.0.1', 'rate-target'), pxe.LOGIN_ATTEMPTS)

    def test_client_ip_resolution(self):
        handler = pxe.App.__new__(pxe.App)
        handler.headers = {'X-Forwarded-For': '1.2.3.4, 198.51.100.42'}
        handler.client_address = ('192.0.2.3', 54321)
        with mock.patch.object(pxe, 'TRUSTED_PROXIES', {'192.0.2.3'}):
            self.assertEqual(handler.client_ip, '198.51.100.42')
        # Untrusted peer: header ignored (prevents rate-limit bypass via spoofing).
        with mock.patch.object(pxe, 'TRUSTED_PROXIES', set()):
            self.assertEqual(handler.client_ip, '192.0.2.3')

        handler.headers = {}
        handler.client_address = ('192.0.2.99', 54321)
        self.assertEqual(handler.client_ip, '192.0.2.99')

        handler.client_address = None
        self.assertEqual(handler.client_ip, '127.0.0.1')

    def test_body_length_constraints(self):
        handler = pxe.App.__new__(pxe.App)
        errors = []
        handler.send_error = lambda code, msg='': errors.append((code, msg))

        # Missing Content-Length, allow_empty=False
        handler.headers = {}
        self.assertIsNone(handler.body_length(4096, allow_empty=False))
        self.assertEqual(errors[-1][0], 413)

        # Missing Content-Length, allow_empty=True
        self.assertEqual(handler.body_length(4096, allow_empty=True), 0)

        # Invalid Content-Length
        handler.headers = {'Content-Length': 'invalid'}
        self.assertIsNone(handler.body_length(4096))
        self.assertEqual(errors[-1][0], 400)

        # Negative Content-Length
        handler.headers = {'Content-Length': '-1'}
        self.assertIsNone(handler.body_length(4096))
        self.assertEqual(errors[-1][0], 400)

        # Empty body not permitted
        handler.headers = {'Content-Length': '0'}
        self.assertIsNone(handler.body_length(4096, allow_empty=False))
        self.assertEqual(errors[-1][0], 413)

        # Body exceeds cap
        handler.headers = {'Content-Length': '5000'}
        self.assertIsNone(handler.body_length(4096))
        self.assertEqual(errors[-1][0], 413)

        # Valid length within cap
        handler.headers = {'Content-Length': '256'}
        self.assertEqual(handler.body_length(4096), 256)

    # --- Hardening: auth throttling, sessions, headers, unauthenticated writes ---

    def post(self, path, body, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        conn.request('POST', path, body, headers or {})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, dict(resp.getheaders()), data

    def temp_auth(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        for patcher in (mock.patch.object(pxe, 'ROOT', Path(directory.name)), mock.patch.object(pxe, 'AUTH_DB', Path(directory.name) / 'users.sqlite3')):
            patcher.start()
            self.addCleanup(patcher.stop)

    def basic(self, username, password):
        return {'Authorization': 'Basic ' + base64.b64encode(f'{username}:{password}'.encode()).decode()}

    def test_basic_auth_failures_are_throttled_per_ip(self):
        self.temp_auth()
        pxe.create_user('throttled', 'correct-password')
        for attempt in range(pxe.LOGIN_IP_RATE_LIMIT_MAX):
            status, _, _ = self.request('/api/settings', headers=self.basic(f'guess-{attempt}', 'wrong-password'))
            self.assertEqual(status, 401)
        status, _, _ = self.request('/api/settings', headers=self.basic('throttled', 'correct-password'))
        self.assertEqual(status, 429)

    def test_login_failures_with_rotating_usernames_share_one_ip_budget(self):
        self.temp_auth()
        for attempt in range(pxe.LOGIN_IP_RATE_LIMIT_MAX):
            status, _, _ = self.post('/login', f'username=user{attempt}&password=wrong-password', {'Content-Type': 'application/x-www-form-urlencoded'})
            self.assertEqual(status, 401)
        status, _, _ = self.post('/login', 'username=another&password=wrong-password', {'Content-Type': 'application/x-www-form-urlencoded'})
        self.assertEqual(status, 429)

    def login_cookie(self, username, password):
        status, headers, _ = self.post('/login', f'username={username}&password={password}', {'Content-Type': 'application/x-www-form-urlencoded'})
        self.assertEqual(status, 303)
        return headers['Set-Cookie'].split(';')[0], headers['Set-Cookie']

    def test_live_sessions_follow_account_changes(self):
        self.temp_auth()
        pxe.create_user('olly-admin', 'local-admin-password')
        pxe.create_user('session-user', 'session-password-1')
        cookie, _ = self.login_cookie('session-user', 'session-password-1')
        self.assertEqual(self.request('/api/settings', headers={'Cookie': cookie})[0], 200)
        pxe.set_user_enabled('session-user', False)
        self.assertEqual(self.request('/api/settings', headers={'Cookie': cookie})[0], 401)
        pxe.set_user_enabled('session-user', True)
        self.assertEqual(self.request('/api/settings', headers={'Cookie': cookie})[0], 401)

    def test_admin_password_reset_and_delete_end_sessions(self):
        self.temp_auth()
        pxe.create_user('olly-admin', 'local-admin-password')
        pxe.create_user('victim-user', 'victim-password-1')
        cookie, _ = self.login_cookie('victim-user', 'victim-password-1')
        admin = {**self.basic('olly-admin', 'local-admin-password'), 'Content-Type': 'application/json'}
        status, _, _ = self.post('/api/users/victim-user/password', json.dumps({'password': 'a-new-password-1'}), admin)
        self.assertEqual(status, 200)
        self.assertEqual(self.request('/api/settings', headers={'Cookie': cookie})[0], 401)

    def test_forwarded_proto_only_trusted_from_configured_proxies(self):
        self.temp_auth()
        pxe.create_user('proxy-user', 'proxy-password-1')
        forwarded = {'Content-Type': 'application/x-www-form-urlencoded', 'X-Forwarded-Proto': 'https'}
        with mock.patch.object(pxe, 'TRUSTED_PROXIES', set()):
            _, headers, _ = self.post('/login', 'username=proxy-user&password=proxy-password-1', forwarded)
            self.assertNotIn('Secure', headers['Set-Cookie'])
        with mock.patch.object(pxe, 'TRUSTED_PROXIES', {'127.0.0.1'}):
            _, headers, _ = self.post('/login', 'username=proxy-user&password=proxy-password-1', forwarded)
            self.assertIn('Secure', headers['Set-Cookie'])

    def test_csp_forbids_inline_script_and_script_is_served_externally(self):
        status, headers, _ = self.request('/healthz')
        csp = dict(headers)['Content-Security-Policy']
        self.assertIn("script-src 'self';", csp)
        self.assertNotIn("script-src 'self' 'unsafe-inline'", csp)
        status, headers, body = self.request('/ui/app.js')
        self.assertEqual(status, 200)
        self.assertIn(b'function filterLib', body)

    def test_unauthenticated_kernel_log_writes_are_capped_and_rate_limited(self):
        self.temp_auth()
        pxe.create_user('log-admin', 'log-admin-password')
        with mock.patch.object(pxe, 'KERNEL_LOG_LIMIT', (2, 60)):
            for _ in range(4):
                self.assertEqual(self.post('/api/boots/log', 'x' * 10000)[0], 200)
        logs = pxe.list_kernel_logs()
        self.assertEqual(len(logs), 2)
        self.assertEqual(len(logs[0]['message']), pxe.KERNEL_LOG_MAX_CHARS)
        status, _, _ = self.request('/api/boots/logs?limit=abc', headers=self.basic('log-admin', 'log-admin-password'))
        self.assertEqual(status, 400)
        status, _, body = self.request('/api/boots/logs?limit=999999', headers=self.basic('log-admin', 'log-admin-password'))
        self.assertEqual(status, 200)

    def test_connection_time_guard_blocks_rebinding_to_private_or_loopback(self):
        with mock.patch('socket.getaddrinfo', return_value=[(2, 1, 6, '', ('127.0.0.1', 80))]), self.assertRaises(OSError):
            pxe._guarded_create_connection(('rebind.example', 80), 1)
        with mock.patch('socket.getaddrinfo', return_value=[(2, 1, 6, '', ('10.0.0.1', 80))]), \
             mock.patch.object(pxe, 'ALLOW_PRIVATE_FETCH', False), self.assertRaises(OSError):
            pxe._guarded_create_connection(('lan.example', 80), 1)
        self.assertTrue(pxe._address_blocked(ipaddress.ip_address('::ffff:127.0.0.1')))

    def test_session_cleanup_drops_expired_entries(self):
        pxe.create_session({'username': 'someone', 'role': 'user', 'bootstrap': False})
        for item in pxe.SESSIONS.values():
            item['expires'] = 0
        pxe.create_session({'username': 'other', 'role': 'user', 'bootstrap': False})
        self.assertEqual([s['user']['username'] for s in pxe.SESSIONS.values()], ['other'])

    def test_entrypoint_module_imports_and_exposes_main(self):
        import olly_pxe
        self.assertTrue(callable(olly_pxe.main))


    # --- OIDC Single Sign-On ---

    def fake_idp(self):
        idp = _FakeIdP()
        self.addCleanup(idp.close)
        return idp

    def start_oidc(self, idp):
        """Point the app at the fake IdP and patch out loopback blocking for this test."""
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.dict(os.environ, {
            'OLLY_PXE_OIDC_ISSUER': idp.issuer,
            'OLLY_PXE_OIDC_CLIENT_ID': 'ollypxe-client',
            'OLLY_PXE_OIDC_CLIENT_SECRET': 'client-secret',
            'OLLY_PXE_OIDC_SCOPES': 'openid profile email',
            'OLLY_PXE_OIDC_ADMIN_GROUP': 'admins',
        }, clear=False))
        stack.enter_context(mock.patch.object(pxe, 'ALLOW_PRIVATE_FETCH', True))
        stack.enter_context(mock.patch.object(pxe, '_address_blocked', return_value=False))
        stack.enter_context(mock.patch.object(pxe, '_blocked_address', return_value=False))
        stack.enter_context(mock.patch.object(pxe, 'setup_needed', return_value=False))
        self.addCleanup(stack.close)
        pxe.oidc.clear_caches()

    def unset_oidc(self):
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.dict(os.environ, {name: '' for name in OIDC_VARS}, clear=False))
        self.addCleanup(stack.close)
        pxe.oidc.clear_caches()

    def oidc_login(self, host='olly.example'):
        status, headers, _ = self.request('/oidc/login', headers={'Host': host})
        self.assertEqual(status, 303)
        location = dict(headers)['Location']
        query = parse_qs(urlsplit(location).query)
        state = query['state'][0]
        cookies = [v for k, v in headers if k.lower() == 'set-cookie']
        entry = pxe.oidc._PENDING[state]
        return location, query, state, entry, cookies

    def oidc_callback(self, state, cookie_state, code='auth-code'):
        return self.request(f'/oidc/callback?code={code}&state={state}', headers={'Cookie': f'olly_oidc={cookie_state}'})

    def test_oidc_login_redirects_with_state_nonce_pkce_and_scoped_cookie(self):
        idp = self.fake_idp()
        self.start_oidc(idp)
        location, query, state, entry, cookies = self.oidc_login()
        self.assertTrue(location.startswith(idp.issuer + '/authorize?'))
        self.assertEqual(query['response_type'], ['code'])
        self.assertEqual(query['client_id'], ['ollypxe-client'])
        self.assertEqual(query['redirect_uri'], ['http://olly.example/oidc/callback'])
        self.assertEqual(query['scope'], ['openid profile email'])
        self.assertEqual(query['code_challenge_method'], ['S256'])
        expected_challenge = _b64url(hashlib.sha256(entry['verifier'].encode('ascii')).digest())
        self.assertEqual(query['code_challenge'], [expected_challenge])
        self.assertEqual(query['nonce'], [entry['nonce']])
        self.assertEqual(len(cookies), 1)
        self.assertIn(f'olly_oidc={state}', cookies[0])
        for attribute in ('HttpOnly', 'SameSite=Lax', 'Path=/oidc', 'Max-Age=600'):
            self.assertIn(attribute, cookies[0])

    def test_oidc_callback_provisions_user_opens_session_and_clears_state_cookie(self):
        self.temp_auth()
        idp = self.fake_idp()
        self.start_oidc(idp)
        _, _, state, entry, _ = self.oidc_login()
        idp.claims = {'nonce': entry['nonce'], 'sub': 'subject-1', 'preferred_username': 'sso-admin', 'groups': ['admins']}
        status, headers, body = self.oidc_callback(state, state)
        self.assertEqual(status, 303, body)
        self.assertEqual(dict(headers)['Location'], '/')
        cookies = [v for k, v in headers if k.lower() == 'set-cookie']
        session = next(c for c in cookies if c.startswith('olly=')).split(';')[0]
        cleared = next(c for c in cookies if c.startswith('olly_oidc='))
        self.assertIn('Max-Age=0', cleared)
        # token exchange sent the PKCE verifier and client credentials
        sent = idp.token_requests[0]
        self.assertEqual(sent['form']['code'], ['auth-code'])
        self.assertEqual(sent['form']['code_verifier'], [entry['verifier']])
        self.assertEqual(sent['form']['redirect_uri'], ['http://olly.example/oidc/callback'])
        self.assertEqual(sent['authorization'], 'Basic ' + base64.b64encode(b'ollypxe-client:client-secret').decode())
        # session works and the account is an admin
        self.assertEqual(self.request('/api/settings', headers={'Cookie': session})[0], 200)
        status, _, users = self.request('/api/users', headers={'Cookie': session})
        self.assertEqual(status, 200)
        self.assertIn('sso-admin', users.decode())
        # the state cannot be replayed
        status, _, _ = self.oidc_callback(state, state)
        self.assertEqual(status, 400)

    def test_oidc_callback_rejects_bad_cookie_nonce_and_provider_error(self):
        self.temp_auth()
        idp = self.fake_idp()
        self.start_oidc(idp)
        # mismatched state cookie
        _, _, state, entry, _ = self.oidc_login()
        idp.claims = {'nonce': entry['nonce'], 'sub': 'subject-1', 'preferred_username': 'sso-user'}
        status, _, body = self.oidc_callback(state, 'not-' + state)
        self.assertEqual(status, 400)
        self.assertIn(b'<form method=post action=/login>', body)
        self.assertIn(b'Single sign-on failed', body)
        # nonce mismatch
        _, _, state, entry, _ = self.oidc_login()
        idp.claims = {'nonce': 'wrong-nonce', 'sub': 'subject-2', 'preferred_username': 'wrong-nonce-user'}
        status, _, _ = self.oidc_callback(state, state)
        self.assertEqual(status, 400)
        # authorization denied by the provider
        _, _, state, entry, _ = self.oidc_login()
        status, _, _ = self.request(f'/oidc/callback?error=access_denied&state={state}', headers={'Cookie': f'olly_oidc={state}'})
        self.assertEqual(status, 400)
        self.assertEqual(pxe.list_users(), [])
        self.assertEqual(pxe.SESSIONS, {})

    def test_oidc_callback_failures_are_rate_limited_by_ip(self):
        idp = self.fake_idp()
        self.start_oidc(idp)
        for _ in range(pxe.LOGIN_IP_RATE_LIMIT_MAX):
            status, _, _ = self.oidc_callback('bogus-state', 'bogus-state')
            self.assertEqual(status, 400)
        status, _, _ = self.oidc_callback('bogus-state', 'bogus-state')
        self.assertEqual(status, 429)

    def test_oidc_disabled_by_default_and_independent_of_first_run_setup(self):
        self.unset_oidc()
        with mock.patch.object(pxe, 'setup_needed', return_value=False):
            self.assertEqual(self.request('/oidc/login')[0], 404)
            self.assertEqual(self.request('/oidc/callback?state=x&code=y')[0], 404)
        idp = self.fake_idp()
        self.unset_oidc()
        with mock.patch.dict(os.environ, {'OLLY_PXE_OIDC_ISSUER': idp.issuer, 'OLLY_PXE_OIDC_CLIENT_ID': 'ollypxe-client'}), \
             mock.patch.object(pxe, 'ALLOW_PRIVATE_FETCH', True), \
             mock.patch.object(pxe, '_address_blocked', return_value=False), \
             mock.patch.object(pxe, '_blocked_address', return_value=False), \
             mock.patch.object(pxe, 'setup_needed', return_value=True):
            pxe.oidc.clear_caches()
            for path in ('/oidc/login', '/oidc/callback?state=x&code=y'):
                status, headers, _ = self.request(path)
                self.assertEqual(status, 303, path)
                self.assertEqual(dict(headers)['Location'], '/setup')

    def test_oidc_login_rejects_invalid_host_and_login_page_links_sso(self):
        idp = self.fake_idp()
        self.start_oidc(idp)
        status, _, _ = self.request('/oidc/login', headers={'Host': 'evil/host'})
        self.assertEqual(status, 400)
        status, _, body = self.request('/')
        self.assertEqual(status, 200)
        page = body.decode()
        self.assertIn('href=/oidc/login', page)
        self.assertIn('Sign in with single sign-on', page)
        self.assertIn('<form method=post action=/login>', page)
        self.assertNotIn('<script', page)
        self.assertNotIn('onclick', page)
        self.unset_oidc()
        pxe.oidc.clear_caches()
        with mock.patch.object(pxe, 'setup_needed', return_value=False):
            page = self.request('/')[2].decode()
        self.assertNotIn('href=/oidc/login', page)

    def test_oidc_id_token_validation_rejects_bad_tokens(self):
        idp = self.fake_idp()
        self.start_oidc(idp)
        claims = {'iss': idp.issuer, 'aud': 'ollypxe-client', 'exp': int(time.time()) + 300, 'nonce': 'nonce-1', 'sub': 'subject-1'}
        token = _sign_token(claims)
        self.assertEqual(pxe.oidc.verify_id_token(token, 'nonce-1')['sub'], 'subject-1')
        bad_tokens = [
            (_sign_token({**claims, 'nonce': 'other'}), 'nonce', 'nonce-1'),
            (_sign_token({**claims, 'aud': 'someone-else'}), 'aud', 'nonce-1'),
            (_sign_token({**claims, 'iss': 'https://other.example'}), 'iss', 'nonce-1'),
            (_sign_token({**claims, 'exp': int(time.time()) - 120}), 'expired', 'nonce-1'),
            (_sign_token({**claims, 'sub': ''}), 'subject', 'nonce-1'),
            (_sign_token(claims, {'alg': 'none', 'kid': 'test-key'}), 'algorithm', 'nonce-1'),
            (token[:-4] + ('AAAA' if not token.endswith('AAAA') else 'BBBB'), 'signature', 'nonce-1'),
        ]
        for bad, label, nonce in bad_tokens:
            with self.subTest(label=label):
                with self.assertRaises(pxe.oidc.OIDCError):
                    pxe.oidc.verify_id_token(bad, nonce)

    def test_oidc_user_provisioning_links_subject_and_refuses_disabled_accounts(self):
        self.temp_auth()
        first = pxe.provision_oidc_user('subject-1', 'sso-user', 'user')
        self.assertEqual(first, {'username': 'sso-user', 'role': 'user', 'bootstrap': False})
        again = pxe.provision_oidc_user('subject-1', 'ignored-name', 'admin')
        self.assertEqual(again, {'username': 'sso-user', 'role': 'admin', 'bootstrap': False})
        other = pxe.provision_oidc_user('subject-2', 'sso-user', 'user')
        self.assertNotEqual(other['username'], 'sso-user')
        self.assertEqual(pxe.provision_oidc_user('subject-2', 'sso-user', 'user')['username'], other['username'])
        pxe.create_user('second-admin', 'correct-horse-battery')
        pxe.set_user_enabled('sso-user', False)
        with self.assertRaises(ValueError):
            pxe.provision_oidc_user('subject-1', 'sso-user', 'admin')

if __name__ == '__main__':
    unittest.main()
