"""End-to-end PXE boots in QEMU: a real iPXE, a real kernel, legacy BIOS and UEFI.

Unlike tests/test_boot_chain.py, which simulates the iPXE client, this boots virtual machines:

  QEMU's built-in DHCP/TFTP -> iPXE (undionly.kpxe on SeaBIOS, ipxe.efi on OVMF) -> real OllyPXE server
  (olly_pxe.py as a subprocess) -> /boot.ipxe menu (keys are typed through the QEMU monitor) -> the
  profile's script -> kernel + initramfs over HTTP -> the kernel starts.

The guest is Alpine Linux's netboot kernel and initramfs, a real distribution kernel that is small enough to
download in CI. A boot passes when the serial console shows the kernel started and handed over to the
initramfs, and the kernel's command line contains what OllyPXE generated, including iPXE's own expansion
of ${netX/mac:hexhyp}. It proves the whole chain works on both firmware types; it does not install a
distribution (full installer images are multi-gigabyte).

Opt-in: set OLLY_PXE_E2E=1. Requirements (CI installs them, see .github/workflows/ci.yml):
  * qemu-system-x86_64, the SeaBIOS iPXE ROMs (Debian/Ubuntu: ipxe-qemu), and OVMF firmware
  * iPXE binaries that chain to QEMU's host address, built with:
        OLLY_PXE_BOOT_URL=http://10.0.2.2:16001/boot.ipxe OLLY_PXE_BUILD_DIR=build/e2e ./ipxe/build-ipxe.sh
  * network access once, to download and checksum the Alpine kernel and initramfs

Environment: OLLY_PXE_E2E_IPXE_DIR (default build/e2e), OLLY_PXE_E2E_CACHE (default build/e2e/cache),
OLLY_PXE_E2E_TIMEOUT seconds per boot (default 300 without KVM acceleration, 120 with).
"""
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
ENABLED = os.environ.get('OLLY_PXE_E2E') == '1'
IPXE_DIR = Path(os.environ.get('OLLY_PXE_E2E_IPXE_DIR', REPO_ROOT / 'build' / 'e2e'))
CACHE_DIR = Path(os.environ.get('OLLY_PXE_E2E_CACHE', REPO_ROOT / 'build' / 'e2e' / 'cache'))

GUEST_HOST = '10.0.2.2'  # QEMU user-mode networking: how the guest sees the machine running the tests
SERVER_PORT = 16001  # must match the URL the e2e iPXE binaries were built with
GUEST_MAC = '52:54:00:12:34:56'
ALPINE_BASE = 'https://dl-cdn.alpinelinux.org/alpine/v3.24/releases/x86_64/netboot-3.24.4/'
ALPINE_FILES = {
    'vmlinuz-virt': '1e8ac7aebfab3f0fcb443eae94ad320efbbda51be91b928c32ca1740b44ebe9d',
    'initramfs-virt': 'cf39ceb8bd232584851218bf827668e07818cba82aeea784b1cc03969d01c3a5',
}
KERNEL_STARTED = 'Run /init as init process'
OVMF_CANDIDATES = [  # (code, vars) pairs
    ('/usr/share/OVMF/OVMF_CODE_4M.fd', '/usr/share/OVMF/OVMF_VARS_4M.fd'),
    ('/usr/share/OVMF/OVMF_CODE.fd', '/usr/share/OVMF/OVMF_VARS.fd'),
    ('/usr/share/edk2/ovmf/OVMF_CODE.fd', '/usr/share/edk2/ovmf/OVMF_VARS.fd'),
    ('/usr/share/edk2-ovmf/x64/OVMF_CODE.fd', '/usr/share/edk2-ovmf/x64/OVMF_VARS.fd'),
    ('/opt/homebrew/share/qemu/edk2-x86_64-code.fd', '/opt/homebrew/share/qemu/edk2-i386-vars.fd'),
    ('/usr/local/share/qemu/edk2-x86_64-code.fd', '/usr/local/share/qemu/edk2-i386-vars.fd'),
]

SKIP_REASON = 'QEMU boot tests are opt-in: set OLLY_PXE_E2E=1 (see tests/e2e/test_qemu_boot.py)'


def kvm_available():
    return os.path.exists('/dev/kvm') and os.access('/dev/kvm', os.R_OK | os.W_OK)


def find_ovmf():
    for code, variables in OVMF_CANDIDATES:
        if Path(code).is_file() and Path(variables).is_file():
            return Path(code), Path(variables)
    return None


def fetch_alpine():
    """Download the pinned Alpine kernel and initramfs once, verifying their SHA-256."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    for name, digest in ALPINE_FILES.items():
        target = CACHE_DIR / name
        if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == digest:
            continue
        with urllib.request.urlopen(ALPINE_BASE + name, timeout=120) as response, tempfile.NamedTemporaryFile(dir=CACHE_DIR, delete=False) as out:  # noqa: S310
            shutil.copyfileobj(response, out)
        actual = hashlib.sha256(Path(out.name).read_bytes()).hexdigest()
        if actual != digest:
            Path(out.name).unlink()
            raise AssertionError(f'{name}: checksum mismatch ({actual}); refusing to boot an unexpected kernel')
        Path(out.name).replace(target)
    return CACHE_DIR / 'vmlinuz-virt', CACHE_DIR / 'initramfs-virt'


class Monitor:
    """Types into the guest through the QEMU human monitor (works with no display attached)."""

    def __init__(self, path):
        self.path = path
        self.sock = None

    def connect(self):
        if self.sock is None:
            sock = socket.socket(socket.AF_UNIX)
            sock.settimeout(5)
            try:
                sock.connect(str(self.path))
            except OSError:
                sock.close()
                raise
            self.sock = sock

    def send_keys(self, *keys):
        try:
            self.connect()
            for key in keys:
                self.sock.sendall(f'sendkey {key}\n'.encode())
                time.sleep(0.4)
            self.sock.recv(65536)
        except OSError:
            self.close()  # monitor socket not ready yet or QEMU exited; try again next round

    def close(self):
        if self.sock is not None:
            self.sock.close()
            self.sock = None


def profile(slug, kind, args):
    return {'slug': slug, 'filename': f'{slug}.iso', 'kind': kind, 'title': slug, 'enabled': True, 'args': args}


@unittest.skipUnless(ENABLED, SKIP_REASON)
class QemuBootTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qemu = shutil.which('qemu-system-x86_64')
        if not cls.qemu:
            raise AssertionError('qemu-system-x86_64 not found (apt install qemu-system-x86 ipxe-qemu ovmf)')
        cls.ovmf = find_ovmf()
        if not cls.ovmf:
            raise AssertionError('OVMF firmware not found (apt install ovmf); searched: ' + ', '.join(c for c, _ in OVMF_CANDIDATES))
        for name in ('undionly.kpxe', 'ipxe.efi'):
            if not (IPXE_DIR / name).is_file():
                raise AssertionError(
                    f'{IPXE_DIR / name} is missing. Build it with:\n  '
                    f'OLLY_PXE_BOOT_URL=http://{GUEST_HOST}:{SERVER_PORT}/boot.ipxe OLLY_PXE_BUILD_DIR={IPXE_DIR} ./ipxe/build-ipxe.sh')
        cls.kernel, cls.initrd = fetch_alpine()
        cls.accel = 'kvm' if kvm_available() else 'tcg'
        cls.timeout = int(os.environ.get('OLLY_PXE_E2E_TIMEOUT', '120' if cls.accel == 'kvm' else '300'))

        cls.work = Path(tempfile.mkdtemp(prefix='olly-pxe-e2e-'))
        cls.root, cls.isos = cls.work / 'data', cls.work / 'isos'
        for slug in ('alpine-archiso', 'alpine-casper'):
            target = cls.root / 'bootfiles' / slug
            target.mkdir(parents=True)
            shutil.copy(cls.kernel, target / 'vmlinuz')
            shutil.copy(cls.initrd, target / 'initrd')
        cls.isos.mkdir()
        cls.server_log = open(cls.work / 'server.log', 'w')
        cls.server = subprocess.Popen(
            [sys.executable, str(REPO_ROOT / 'olly_pxe.py')], cwd=REPO_ROOT, stdout=cls.server_log, stderr=subprocess.STDOUT,
            env={**os.environ, 'OLLY_PXE_ROOT': str(cls.root), 'OLLY_PXE_ISO_DIR': str(cls.isos), 'OLLY_PXE_HOST': GUEST_HOST,
                 'OLLY_PXE_PORT': str(SERVER_PORT), 'OLLY_PXE_NETCONSOLE_PORT': '16666', 'OLLY_PXE_PASSWORD': 'e2e-only-password-123'},
        )
        cls.addClassCleanup(cls.stop_server)
        cls.wait_for_server()

    @classmethod
    def stop_server(cls):
        cls.server.terminate()
        try:
            cls.server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            cls.server.kill()
        cls.server_log.close()
        shutil.rmtree(cls.work, ignore_errors=True)

    @classmethod
    def wait_for_server(cls):
        deadline = time.time() + 20
        while time.time() < deadline:
            if cls.server.poll() is not None:
                raise AssertionError('olly_pxe.py exited early:\n' + (cls.work / 'server.log').read_text())
            try:
                with urllib.request.urlopen(f'http://127.0.0.1:{SERVER_PORT}/healthz', timeout=2):  # noqa: S310
                    return
            except OSError:
                time.sleep(0.5)
        raise AssertionError('olly_pxe.py did not start on port %d:\n%s' % (SERVER_PORT, (cls.work / 'server.log').read_text()))

    def qemu_command(self, firmware, tftp_dir, serial, monitor):
        command = [
            self.qemu, '-accel', self.accel, '-cpu', 'max', '-m', '1024', '-smp', '2', '-display', 'none', '-no-reboot',
            '-serial', f'file:{serial}', '-monitor', f'unix:{monitor},server,nowait',
            '-netdev', f'user,id=n0,tftp={tftp_dir},bootfile={"ipxe.efi" if firmware == "uefi" else "undionly.kpxe"}',
            '-device', f'virtio-net-pci,netdev=n0,mac={GUEST_MAC}', '-boot', 'order=n',
        ]
        if firmware == 'uefi':
            code, variables = self.ovmf
            writable_vars = tftp_dir.parent / 'OVMF_VARS.fd'
            shutil.copy(variables, writable_vars)
            command += ['-machine', 'q35', '-drive', f'if=pflash,format=raw,unit=0,readonly=on,file={code}',
                        '-drive', f'if=pflash,format=raw,unit=1,file={writable_vars}']
        else:
            command += ['-machine', 'pc']
        return command

    def boot(self, firmware, profiles):
        """Boot a VM of the given firmware type through the PXE menu; return (serial log, server requests)."""
        (self.root / 'profiles.json').write_text(json.dumps(profiles))
        run_dir = Path(tempfile.mkdtemp(dir=self.work))
        tftp_dir = run_dir / 'tftp'
        tftp_dir.mkdir()
        for name in ('undionly.kpxe', 'ipxe.efi'):
            shutil.copy(IPXE_DIR / name, tftp_dir / name)
        serial, monitor = run_dir / 'serial.log', run_dir / 'monitor.sock'
        serial.touch()
        log_offset = (self.work / 'server.log').stat().st_size
        qemu_log = run_dir / 'qemu.log'
        keys = Monitor(monitor)
        with qemu_log.open('wb') as qemu_output:
            vm = subprocess.Popen(self.qemu_command(firmware, tftp_dir, serial, monitor), stdout=qemu_output, stderr=subprocess.STDOUT)
            try:
                deadline = time.time() + self.timeout
                while time.time() < deadline and KERNEL_STARTED not in serial.read_text(errors='replace'):
                    if vm.poll() is not None:
                        self.fail(f'QEMU exited early: {qemu_log.read_text(errors="replace")[-2000:]}')
                    keys.send_keys('1', 'o', 'ret')  # 1080p mode, Operating Systems, boot the first entry
                    time.sleep(3)
                log = serial.read_text(errors='replace')
            finally:
                keys.close()
                vm.kill()
                vm.wait()
        requests = (self.work / 'server.log').read_text()[log_offset:]
        self.assertIn(KERNEL_STARTED, log, f'{firmware}: the kernel never started within {self.timeout}s.\n--- serial ---\n{log[-3000:]}\n--- server ---\n{requests[-3000:]}')
        return log, requests

    @staticmethod
    def command_line(serial_log):
        return next(line.split('Kernel command line:', 1)[1].strip() for line in serial_log.splitlines() if 'Kernel command line:' in line)

    def check_archiso(self, firmware):
        log, requests = self.boot(firmware, [profile('alpine-archiso', 'archiso', 'console=ttyS0')])
        cmdline = self.command_line(log)
        self.assertIn(f'archiso_http_srv=http://{GUEST_HOST}:{SERVER_PORT}/bootfiles/alpine-archiso/', cmdline)
        self.assertIn('BOOTIF=01-52-54-00-12-34-56', cmdline, 'iPXE must expand ${netX/mac:hexhyp} to the NIC address')
        for path in ('/boot.ipxe', '/boot/alpine-archiso.ipxe', '/bootfiles/alpine-archiso/vmlinuz', '/bootfiles/alpine-archiso/initrd'):
            self.assertIn(f'GET {path} ', requests)

    def check_casper(self, firmware):
        args = f'boot=casper ip=dhcp cifsiso=//{GUEST_HOST}/raw-isos/alpine-casper.iso console=ttyS0 ---'
        log, requests = self.boot(firmware, [profile('alpine-casper', 'linux-casper', args)])
        cmdline = self.command_line(log)
        self.assertIn('boot=casper', cmdline)
        self.assertIn(f'cifsiso=//{GUEST_HOST}/raw-isos/alpine-casper.iso', cmdline)
        self.assertIn('GET /assets/casper-cifs-hook.cpio ', requests, 'the CIFS hook is appended as a second initrd')

    def test_uefi_boots_an_archiso_profile(self):
        self.check_archiso('uefi')

    def test_legacy_bios_boots_an_archiso_profile(self):
        self.check_archiso('bios')

    def test_uefi_boots_a_casper_profile_with_its_hook_initrd(self):
        self.check_casper('uefi')

    def test_legacy_bios_boots_a_casper_profile_with_its_hook_initrd(self):
        self.check_casper('bios')


if __name__ == '__main__':
    unittest.main()
