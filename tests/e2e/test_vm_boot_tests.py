"""End-to-end Boot tests: the web feature creates a real QEMU virtual machine and judges its boot from the server's evidence.

Starts olly_pxe.py as a subprocess, then talks to it only through its API, as the web page does:
POST /api/boot-tests (provider "qemu") -> OllyPXE launches QEMU on a private network -> the guest runs the real
iPXE first stage from the TFTP folder -> it skips the menu and boots the chosen profile -> the guest's own
requests decide the result.

Opt-in like the other QEMU tests (OLLY_PXE_E2E=1) and with the same prerequisites; see tests/e2e/test_qemu_boot.py.
The first-stage binaries come from OLLY_PXE_E2E_IPXE_DIR (default build/e2e); the container image ships suitable ones
in /usr/share/olly-pxe/defaults/tftp.
"""
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.e2e import test_qemu_boot as qemu_boot

PORT = qemu_boot.SERVER_PORT  # the first-stage binaries chain to this port
PASSWORD = 'e2e-only-password-123'
AUTH = {'Authorization': 'Basic ' + base64.b64encode(f'admin:{PASSWORD}'.encode()).decode(), 'Content-Type': 'application/json'}


@unittest.skipUnless(qemu_boot.ENABLED, qemu_boot.SKIP_REASON)
class VmBootTestFeature(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which('qemu-system-x86_64'):
            raise AssertionError('qemu-system-x86_64 not found')
        cls.accel = 'kvm' if qemu_boot.kvm_available() else 'tcg'
        cls.timeout = int(os.environ.get('OLLY_PXE_E2E_TIMEOUT', '240' if cls.accel == 'kvm' else '900'))
        kernel, initrd = qemu_boot.fetch_alpine()
        cls.work = Path(tempfile.mkdtemp(prefix='olly-pxe-vmtest-e2e-'))
        cls.addClassCleanup(shutil.rmtree, cls.work, True)
        root = cls.root = cls.work / 'data'
        (root / 'tftp').mkdir(parents=True)
        for name in ('undionly.kpxe', 'ipxe.efi'):
            source = qemu_boot.IPXE_DIR / name
            if not source.is_file():
                raise AssertionError(f'{source} is missing; build it (see tests/e2e/test_qemu_boot.py) or set OLLY_PXE_E2E_IPXE_DIR')
            shutil.copy(source, root / 'tftp' / name)
        target = root / 'bootfiles' / 'alpine-archiso'
        target.mkdir(parents=True)
        shutil.copy(kernel, target / 'vmlinuz')
        shutil.copy(initrd, target / 'initrd')
        (root / 'profiles.json').write_text(json.dumps([
            {'slug': 'alpine-archiso', 'filename': 'alpine.iso', 'kind': 'archiso', 'title': 'Alpine test kernel', 'enabled': False, 'args': ''},
        ]))
        (cls.work / 'isos').mkdir()
        log = open(cls.work / 'server.log', 'w')
        cls.addClassCleanup(log.close)
        cls.server = subprocess.Popen(
            [sys.executable, str(REPO_ROOT / 'olly_pxe.py')], cwd=REPO_ROOT, stdout=log, stderr=subprocess.STDOUT,
            env={**os.environ, 'OLLY_PXE_ROOT': str(root), 'OLLY_PXE_ISO_DIR': str(cls.work / 'isos'), 'OLLY_PXE_PORT': str(PORT),
                 'OLLY_PXE_NETCONSOLE_PORT': '16667', 'OLLY_PXE_PASSWORD': PASSWORD, 'OLLY_PXE_TFTP': 'off', 'OLLY_PXE_SMB': 'off',
                 'OLLY_PXE_HOST': os.environ.get('OLLY_PXE_E2E_HOST', qemu_boot.GUEST_HOST)},
        )
        cls.addClassCleanup(cls.stop_server)
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                urllib.request.urlopen(f'http://127.0.0.1:{PORT}/healthz', timeout=2).close()  # noqa: S310
                return
            except OSError:
                time.sleep(0.5)
        raise AssertionError('server did not start:\n' + (cls.work / 'server.log').read_text())

    @classmethod
    def stop_server(cls):
        cls.server.terminate()
        try:
            cls.server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            cls.server.kill()

    def api(self, path, body=None):
        request = urllib.request.Request(f'http://127.0.0.1:{PORT}{path}', data=json.dumps(body).encode() if body is not None else None, headers=AUTH)
        with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310
            return json.loads(response.read())

    def run_boot_test(self, firmware):
        started = self.api('/api/boot-tests', {'slug': 'alpine-archiso', 'provider': 'qemu', 'firmware': firmware, 'timeout': self.timeout, 'disk_gb': 8})
        deadline = time.time() + self.timeout + 60
        detail = started
        while time.time() < deadline:
            detail = self.api('/api/boot-tests/' + started['id'])
            if detail['state'] in ('passed', 'failed', 'cancelled', 'error'):
                break
            time.sleep(3)
        return detail

    def check(self, firmware):
        detail = self.run_boot_test(firmware)
        log = (self.work / 'server.log').read_text()[-3000:]
        self.assertEqual(detail['state'], 'passed', f'{firmware}: {detail["message"]}\n{json.dumps(detail.get("events", [])[-10:], indent=1)}\n{log}')
        stages = [e['stage'] for e in detail['events']]
        self.assertIn('select', stages)
        self.assertIn('transfer', stages)
        self.assertTrue(any('vmlinuz' in e['details'] for e in detail['events']), 'the kernel must have been fetched')
        self.assertTrue(all(m['done'] for m in detail['milestones'] if m['key'] != 'guest'))
        self.assertEqual(self.api('/api/boot-tests')['tests'][0]['id'], detail['id'])

    def test_uefi_virtual_machine_is_booted_through_the_api(self):
        self.check('uefi')

    def test_legacy_bios_virtual_machine_is_booted_through_the_api(self):
        self.check('bios')


if __name__ == '__main__':
    unittest.main()
