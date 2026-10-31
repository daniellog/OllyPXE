import base64
import contextlib
import http.client
import json
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.error import URLError
from urllib.request import urlopen

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import olly_pxe as pxe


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
        pxe.SESSIONS.clear()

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
            for method, path in (('POST', '/api/import'), ('POST', '/api/toggle'), ('POST', '/api/delete'), ('POST', '/api/scan'), ('POST', '/api/unimport'), ('POST', '/api/account/password'), ('POST', '/api/users'), ('POST', '/api/users/admin/password'), ('POST', '/api/users/admin/enabled'), ('POST', '/api/users/admin/delete'), ('POST', '/api/catalog/refresh'), ('POST', '/api/drivers/fetch'), ('PUT', '/api/isos/x.iso')):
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

    def test_favicon_is_served(self):
        status, headers, body = self.request('/favicon.png')
        self.assertEqual(status, 200)
        self.assertEqual(dict(headers).get('Content-Type'), 'image/png')
        self.assertTrue(body.startswith(b'\x89PNG'))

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
                pxe.bounded_run(['7z', 'l', 'x.iso'], 1024)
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
            for marker in (b'id=libFilter', b'id=catalogFilter', b'function filterLib', b'function filterCatalog', b'Clients booting now will fail', b'No ISOs yet'):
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
            body = json.dumps({'menu_timeout_ms': 60000, 'mode_timeout_ms': 5000, 'default_mode': 'mode-low', 'default_entry': 'firmware'})
            conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
            conn.request('POST', '/api/settings', body, {'Content-Type': 'application/json', 'Authorization': user})
            response = conn.getresponse(); self.assertEqual(response.status, 403); response.read(); conn.close()
            conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
            conn.request('POST', '/api/settings', body, {'Content-Type': 'application/json', 'Authorization': admin})
            response = conn.getresponse(); result = response.read(); conn.close()
            self.assertEqual(response.status, 200)
            saved = json.loads(result)
            self.assertEqual(saved['menu_timeout_ms'], 60000)
            self.assertEqual(saved['mode_timeout_ms'], 5000)
            self.assertEqual(saved['default_mode'], 'mode-low')
            self.assertEqual(saved['default_entry'], 'firmware')
            disk = json.loads((Path(directory) / 'settings.json').read_text())
            self.assertEqual(disk['menu_timeout_ms'], 60000)
            self.assertEqual(disk['mode_timeout_ms'], 5000)
            self.assertEqual(disk['default_mode'], 'mode-low')
            self.assertEqual(disk['default_entry'], 'firmware')

    def test_settings_cookie_post_requires_csrf(self):
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(pxe, 'ROOT', Path(directory)), \
             mock.patch.object(pxe, 'SETTINGS', Path(directory) / 'settings.json'), \
             mock.patch.object(pxe, 'AUTH_DB', Path(directory) / 'users.sqlite3'):
            pxe.create_user('olly-admin', 'local-admin-password')
            conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
            conn.request('POST', '/login', 'username=olly-admin&password=local-admin-password', {'Content-Type': 'application/x-www-form-urlencoded'})
            response = conn.getresponse(); cookie = dict(response.getheaders())['Set-Cookie'].split(';', 1)[0]; response.read()
            body = json.dumps({'menu_timeout_ms': 60000})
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
                ({'mode_timeout_ms': -5}, '0-3600000'),
                ({'mode_timeout_ms': 99999999}, '0-3600000'),
                ({'default_mode': 'mode-invalid'}, 'must be one of'),
                ({'default_entry': 'invalid;entry'}, 'valid identifier'),
                ({'menu_timeout_ms': 99999999}, '0-3600000'),
                ({'menu_resolution': 'banana'}, 'WIDTHxHEIGHT'),
                ({'colour_depth': '99'}, '0-32'),
                ({'menu_colour': 'red'}, '0xRRGGBB'),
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
            self.assertTrue(len(json.loads(body)) >= 12)
            conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
            conn.request('POST', '/api/catalog/refresh', '{}', {'Content-Type': 'application/json', 'Authorization': user})
            resp = conn.getresponse(); self.assertEqual(resp.status, 403); resp.read(); conn.close()
            with mock.patch('olly_pxe.refresh_catalog'):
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


if __name__ == '__main__':
    unittest.main()
