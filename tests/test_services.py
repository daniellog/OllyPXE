import http.client
import json
import socket
import struct
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ollypxe import diagnostics, services
from tests import pxe_compat as pxe


class ServiceConfigTests(unittest.TestCase):
    def test_proxy_dhcp_config_keeps_file_extensions(self):
        text = services.render_dnsmasq(Path('/data'), '192.0.2.10', True)
        pxe_lines = [line for line in text.splitlines() if line.startswith('pxe-service=')]
        self.assertEqual(len(pxe_lines), 6)
        for line in pxe_lines:
            # dnsmasq appends ".0" to a bare name, which would not exist in the TFTP root
            self.assertRegex(line.rsplit(',', 1)[1], r'\.(kpxe|efi|ipxe)$', line)
        self.assertIn('dhcp-range=192.0.2.10,proxy', text)
        self.assertIn('pxe-prompt="OllyPXE",0', text)
        self.assertIn(f'dhcp-leasefile={services.RUN_DIR}/dnsmasq.leases', text, 'the image root filesystem is read-only')

    def test_tftp_only_config_never_answers_dhcp(self):
        text = services.render_dnsmasq(Path('/data'), '192.0.2.10', False)
        self.assertIn('enable-tftp', text)
        self.assertIn('tftp-root=/data/tftp', text)
        self.assertNotIn('dhcp', text)
        self.assertIn('port=0', text, 'dnsmasq must not become a DNS server')

    def test_interface_binding_is_optional(self):
        self.assertNotIn('interface=', services.render_dnsmasq(Path('/d'), '192.0.2.10', False))
        self.assertIn('interface=eth1\n', services.render_dnsmasq(Path('/d'), '192.0.2.10', False, 'eth1'))

    def test_samba_config_uses_local_paths_and_port_445(self):
        text = services.render_samba(Path('/srv/olly'), Path('/srv/isos'))
        self.assertIn('smb ports = 445', text)
        self.assertIn('acl allow execute always = yes', text)
        self.assertIn('/srv/olly', text)
        self.assertNotIn('/var/lib/olly-pxe', text)

    def test_unknown_mode_falls_back_to_default(self):
        with mock.patch.dict('os.environ', {'OLLY_PXE_TFTP': 'maybe', 'OLLY_PXE_SMB': ' OFF '}):
            self.assertEqual(services.mode('OLLY_PXE_TFTP'), 'auto')
            self.assertEqual(services.mode('OLLY_PXE_SMB'), 'off')

    def test_seeding_never_overwrites_files_the_user_provided(self):
        with tempfile.TemporaryDirectory() as tmp:
            defaults, root = Path(tmp) / 'defaults', Path(tmp) / 'data'
            (defaults / 'tftp').mkdir(parents=True)
            (defaults / 'assets').mkdir()
            (defaults / 'tftp' / 'ipxe.efi').write_bytes(b'bundled')
            (defaults / 'tftp' / 'undionly.kpxe').write_bytes(b'bundled')
            (defaults / 'assets' / 'wimboot').write_bytes(b'bundled')
            (root / 'tftp').mkdir(parents=True)
            (root / 'tftp' / 'ipxe.efi').write_bytes(b'custom build')
            copied = services.seed_defaults(root, defaults)
            self.assertEqual(sorted(copied), ['undionly.kpxe', 'wimboot'])
            self.assertEqual((root / 'tftp' / 'ipxe.efi').read_bytes(), b'custom build')
            self.assertEqual((root / 'assets' / 'wimboot').read_bytes(), b'bundled')
            self.assertEqual(services.seed_defaults(root, defaults), [])

    def test_stopping_survives_a_child_that_cannot_be_signalled(self):
        class Stubborn:
            pid = 42
            def poll(self): return None
            def terminate(self): raise PermissionError(1, 'Operation not permitted')

        with mock.patch.dict(services._PROCS, {'tftp': Stubborn()}, clear=True), mock.patch.object(services._STOP, 'set'):
            services.stop_all()

    def test_stub_chains_the_boot_menu(self):
        with tempfile.TemporaryDirectory() as tmp:
            stub = services.write_stub(Path(tmp), '192.0.2.10', 16001)
            self.assertEqual(stub.read_text(), '#!ipxe\nchain http://192.0.2.10:16001/boot.ipxe\n')


class FakeTftp:
    """Answers one read request: data for known names, an error otherwise."""

    def __init__(self, files):
        self.files = files
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(('127.0.0.1', 0))
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        try:
            data, peer = self.sock.recvfrom(1024)
        except OSError:
            return
        name = data[2:].split(b'\x00')[0].decode()
        reply = struct.pack('!HH', 3, 1) + self.files[name] if name in self.files else struct.pack('!HH', 5, 1) + b'File not found\x00'
        self.sock.sendto(reply, peer)

    def close(self):
        self.sock.close()
        self.thread.join(timeout=2)


class DiagnosticsTests(unittest.TestCase):
    def test_tftp_probe_reports_served_missing_and_silent(self):
        server = FakeTftp({'ipxe.efi': b'MZ'})
        try:
            self.assertEqual(diagnostics.tftp_read('127.0.0.1', 'ipxe.efi', server.port, 2), (True, 'served ipxe.efi'))
        finally:
            server.close()
        server = FakeTftp({})
        try:
            ok, detail = diagnostics.tftp_read('127.0.0.1', 'ipxe.efi', server.port, 2)
        finally:
            server.close()
        self.assertFalse(ok)
        self.assertIn('File not found', detail)
        silent = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        silent.bind(('127.0.0.1', 0))
        try:
            ok, detail = diagnostics.tftp_read('127.0.0.1', 'ipxe.efi', silent.getsockname()[1], 0.2)
        finally:
            silent.close()
        self.assertFalse(ok)
        self.assertIn('no answer', detail)

    def collect(self, populate=()):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for relative in populate:
                (root / relative).parent.mkdir(parents=True, exist_ok=True)
                (root / relative).write_bytes(b'x')
            with mock.patch.multiple(pxe, ROOT=root, ASSETS=root / 'assets', AUTH_DB=root / 'users.sqlite3', PASSWORD='secret'), \
                    mock.patch.object(diagnostics, 'tftp_read', return_value=(False, 'no answer')), \
                    mock.patch.object(diagnostics, 'tcp_open', return_value=False), \
                    mock.patch.dict(services.STATUS, {}, clear=True):
                return diagnostics.collect()

    def test_missing_boot_files_are_reported_in_plain_language(self):
        report = self.collect()
        self.assertFalse(report['files']['ipxe.efi'])
        self.assertFalse(report['pxe_client_seen'])
        joined = ' '.join(report['problems'])
        self.assertIn('first-stage boot files', joined)
        self.assertIn('TFTP is not answering', joined)
        self.assertIn('wimboot is missing', joined)

    def test_complete_install_has_no_file_problems(self):
        report = self.collect(['tftp/undionly.kpxe', 'tftp/ipxe.efi', 'assets/wimboot', 'assets/grub.efi'])
        self.assertTrue(all(report['files'].values()))
        self.assertFalse([p for p in report['problems'] if 'boot files' in p or 'wimboot' in p])

    def test_guessed_container_address_is_flagged_but_a_normal_host_is_not(self):
        from ollypxe import config
        for host, configured, suspect in (('192.168.1.20', False, False), ('172.17.0.5', False, True), ('127.0.0.1', False, True), ('172.17.0.5', True, False), ('pxe.example.net', False, False)):
            with self.subTest(host=host, configured=configured), mock.patch.multiple(config, HOST=host, HOST_CONFIGURED=configured):
                self.assertEqual(config.host_is_suspect(), suspect)

    def test_dhcp_values_match_the_served_files(self):
        values = self.collect()['dhcp']
        self.assertEqual((values['bios_file'], values['uefi_file']), ('undionly.kpxe', 'ipxe.efi'))
        self.assertTrue(values['boot_url'].endswith('/boot.ipxe'))


class FirstRunSetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.patch = mock.patch.multiple(pxe, ROOT=root, AUTH_DB=root / 'users.sqlite3', PASSWORD='')
        self.patch.start()
        pxe._db_mod._SCHEMA_READY.clear()
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), pxe.App)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown(); self.thread.join(); self.server.server_close()
        self.patch.stop()
        self.tmp.cleanup()
        pxe._db_mod._SCHEMA_READY.clear()
        for table in (pxe.SESSIONS, pxe.LOGIN_ATTEMPTS, pxe.IP_FAILURES, pxe.RATE_BUCKETS):
            table.clear()

    def request(self, path, method='GET', body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        data = ('&'.join(f'{k}={v}' for k, v in body.items())).encode() if body is not None else None
        conn.request(method, path, body=data, headers={**({'Content-Type': 'application/x-www-form-urlencoded'} if body is not None else {}), **(headers or {})})
        resp = conn.getresponse()
        payload = resp.read()
        conn.close()
        return resp.status, dict(resp.getheaders()), payload

    def code(self):
        return pxe._db_mod.setup_token()

    def form(self, **overrides):
        values = {'token': self.code(), 'username': 'admin', 'password': 'a-long-enough-password', 'confirm': 'a-long-enough-password'}
        values.update(overrides)
        return values

    def test_fresh_install_sends_everything_to_setup(self):
        status, headers, _ = self.request('/')
        self.assertEqual((status, headers['Location']), (303, '/setup'))
        status, _, body = self.request('/setup')
        self.assertEqual(status, 200)
        self.assertIn(b'name=token', body)
        self.assertEqual(self.request('/api/status')[0], 401)

    def test_setup_creates_the_first_admin_and_closes_itself(self):
        status, headers, _ = self.request('/setup', 'POST', self.form())
        self.assertEqual(status, 303)
        self.assertIn('olly=', headers['Set-Cookie'])
        self.assertIn('HttpOnly', headers['Set-Cookie'])
        self.assertFalse((Path(self.tmp.name) / 'first-run-code').exists(), 'the code must be single-use')
        self.assertFalse(pxe._db_mod.setup_needed())
        self.assertEqual(self.request('/setup')[:2][0], 303)
        status, _, body = self.request('/', headers={'Cookie': headers['Set-Cookie'].split(';')[0]})
        self.assertEqual(status, 200)
        self.assertIn(b'Network setup', body)
        # a second attempt cannot add another admin, even with a well-formed request
        status, _, _ = self.request('/setup', 'POST', {'token': 'x', 'username': 'mallory', 'password': 'a-long-enough-password', 'confirm': 'a-long-enough-password'})
        self.assertEqual(status, 303)
        self.assertEqual([u['username'] for u in pxe._db_mod.list_users()], ['admin'])

    def test_wrong_code_and_mismatched_passwords_create_nothing(self):
        self.assertEqual(self.request('/setup', 'POST', self.form(token='guess'))[0], 400)
        self.assertEqual(self.request('/setup', 'POST', self.form(confirm='different-password-1'))[0], 400)
        self.assertEqual(self.request('/setup', 'POST', self.form(password='short', confirm='short'))[0], 400)
        self.assertTrue(pxe._db_mod.setup_needed())

    def test_guessing_the_code_is_rate_limited(self):
        statuses = [self.request('/setup', 'POST', self.form(token=f'guess{i}'))[0] for i in range(pxe._db_mod.LOGIN_IP_RATE_LIMIT_MAX + 2)]
        self.assertEqual(statuses[0], 400)
        self.assertEqual(statuses[-1], 429)
        self.assertEqual(self.request('/setup', 'POST', self.form())[0], 429, 'even the right code is refused while throttled')

    def test_code_is_private_and_stable_until_used(self):
        first = self.code()
        self.assertEqual(first, self.code())
        path = Path(self.tmp.name) / 'first-run-code'
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertGreaterEqual(len(first), 12)

    def test_environment_password_skips_first_run_setup(self):
        with mock.patch.object(pxe, 'PASSWORD', 'bootstrap-secret'):
            self.assertFalse(pxe._db_mod.setup_needed())
            status, headers, _ = self.request('/setup')
            self.assertEqual((status, headers['Location']), (303, '/'))
            self.assertIn(b'action=/login', self.request('/')[2])

    def test_diagnostics_endpoint_requires_a_login(self):
        self.request('/setup', 'POST', self.form())
        self.assertEqual(self.request('/api/diagnostics')[0], 401)
        import base64
        auth = {'Authorization': 'Basic ' + base64.b64encode(b'admin:a-long-enough-password').decode()}
        with mock.patch.object(diagnostics, 'tftp_read', return_value=(True, 'ok')):
            status, _, body = self.request('/api/diagnostics', headers=auth)
        self.assertEqual(status, 200)
        report = json.loads(body)
        self.assertIn('problems', report)
        self.assertIn('dhcp', report)


if __name__ == '__main__':
    unittest.main()
