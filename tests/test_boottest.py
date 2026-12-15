import base64
import http.client
import json
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
import zlib
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ollypxe import boottest, config, vmprovider
from tests import pxe_compat as pxe

LAN = '192.0.2.50'
OTHER = '192.0.2.99'
UBUNTU = {'slug': 'ubuntu', 'title': 'Ubuntu Desktop 24.04', 'kind': 'linux-casper', 'filename': 'ubuntu.iso', 'enabled': False}
WINDOWS = {'slug': 'win11', 'title': 'Windows 11', 'kind': 'windows', 'filename': 'win11.iso', 'enabled': True}


class FakeProvider:
    """A provider with no machine behind it, so the engine can be driven from the test."""
    name = 'manual'
    manages_vm = False
    screenshots = False

    def __init__(self):
        self.started = self.stopped = False

    def available(self):
        return True, ''

    def start(self, test):
        self.started = True

    def waiting_message(self, test):
        return 'waiting'

    def alive(self):
        return True

    def screenshot(self):
        return None

    def stop(self):
        self.stopped = True


class FakeVm(FakeProvider):
    """A machine this server owns: it has a screen and a keyboard."""
    name = 'qemu'
    manages_vm = True
    screenshots = True

    def __init__(self):
        super().__init__()
        self.inputs, self.powers, self.frames = [], [], 0

    def screenshot(self, fast=False):
        self.frames += 1
        return b'\x89PNG frame %d' % self.frames

    def input(self, events):
        self.inputs.append(events)

    def power(self, action):
        self.powers.append(action)


class BootTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        patches = [
            mock.patch.multiple(pxe, ROOT=root, AUTH_DB=root / 'users.sqlite3', PASSWORD='secret'),
            mock.patch.object(pxe, 'profiles', side_effect=lambda: [dict(UBUNTU), dict(WINDOWS)]),
            mock.patch.object(boottest, 'POLL_SECONDS', 0.02),
            mock.patch.object(boottest, 'SETTLE_SECONDS', 0.2),
            mock.patch.object(boottest, 'ocr_available', return_value=False),
            mock.patch.object(config, 'HOST', '192.0.2.10'),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        pxe._db_mod._SCHEMA_READY.clear()
        boottest.TESTS.clear()
        boottest._ACTIVE = None
        boottest._LOADED = True
        self.addCleanup(self.reset)
        self.fake = FakeProvider()
        self.vm = FakeVm()
        make = mock.patch.object(vmprovider, 'make_provider', side_effect=lambda name: {'manual': self.fake, 'qemu': self.vm}.get(name))
        make.start()
        self.addCleanup(make.stop)

    def reset(self):
        for test in list(boottest.TESTS.values()):
            test.cancel.set()
        deadline = time.time() + 3
        while boottest._ACTIVE and time.time() < deadline:
            time.sleep(0.02)
        boottest.TESTS.clear()
        boottest._ACTIVE = None
        self.tmp.cleanup()
        pxe._db_mod._SCHEMA_READY.clear()
        for table in (pxe.SESSIONS, pxe.LOGIN_ATTEMPTS, pxe.IP_FAILURES, pxe.RATE_BUCKETS):
            table.clear()

    def begin(self, slug='ubuntu', **kwargs):
        test = boottest.start(slug, 'manual', kwargs.pop('firmware', 'uefi'), client_ip=kwargs.pop('client_ip', LAN), **kwargs)
        self.wait_for(lambda: test.state == 'waiting')
        return test

    @staticmethod
    def wait_for(condition, seconds=5):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if condition():
                return
            time.sleep(0.02)
        raise AssertionError('condition not reached in time')

    def client(self, ip, *events):
        """What a booting machine does: fetch the menu, then request files."""
        script = boottest.script_override(ip)
        pxe._db_mod.record_boot(ip, 'iPXE menu', stage='ipxe-menu', details='Loaded main menu')
        for stage, label, details in events:
            pxe._db_mod.record_boot(ip, label, stage=stage, details=details)
        return script


class ClientMatchingTests(BootTestCase):
    def test_only_the_target_client_skips_the_menu(self):
        test = self.begin()
        self.assertIsNone(boottest.script_override(OTHER), 'other machines must keep seeing the normal menu')
        script = boottest.script_override(LAN)
        self.assertEqual(script, '#!ipxe\nchain http://192.0.2.10:16001/boot/ubuntu.ipxe || exit\n')
        self.assertEqual((test.state, test.claimed_ip), ('running', LAN))
        self.assertIsNone(boottest.script_override(OTHER), 'once claimed, nobody else can join the test')
        self.assertIsNotNone(boottest.script_override(LAN), 'the same client may fetch the menu again')

    def test_next_client_mode_claims_the_first_machine_to_ask(self):
        test = boottest.start('ubuntu', 'manual', 'bios', client_ip=None)
        self.wait_for(lambda: test.state == 'waiting')
        self.assertIsNotNone(boottest.script_override(OTHER))
        self.assertEqual(test.claimed_ip, OTHER)

    def test_a_profile_that_is_not_in_the_menu_can_still_be_tested(self):
        self.begin()
        self.assertFalse(boottest.allows(LAN, 'ubuntu'), 'not yet claimed')
        boottest.script_override(LAN)
        self.assertTrue(boottest.allows(LAN, 'ubuntu'))
        self.assertFalse(boottest.allows(LAN, 'win11'))
        self.assertFalse(boottest.allows(OTHER, 'ubuntu'))

    def test_events_are_recorded_only_for_the_claimed_client(self):
        test = self.begin()
        self.client(OTHER, ('transfer', 'noise', 'x'))
        self.client(LAN, ('select', 'Ubuntu', 'Profile: linux-casper'), ('transfer', 'ubuntu', 'kernel/vmlinuz'))
        self.assertEqual([e['stage'] for e in test.events], ['ipxe-menu', 'select', 'transfer'])


class VerdictTests(BootTestCase):
    def test_delivery_without_a_screen_passes_after_the_client_goes_quiet(self):
        test = self.begin()
        self.client(LAN, ('select', 'Ubuntu', 'Profile'), ('transfer', 'ubuntu', 'kernel/vmlinuz'), ('transfer', 'ubuntu', 'kernel/initrd'))
        self.wait_for(lambda: test.state == 'passed')
        self.assertEqual(test.level, 'delivered')
        self.assertIn('could not be observed', test.message)
        self.wait_for(lambda: self.fake.stopped and boottest._ACTIVE is None)  # cleanup follows the verdict

    def test_an_unreadable_screen_does_not_fail_a_delivered_boot(self):
        self.fake.screenshots = True
        self.fake.screenshot = lambda: b'\x89PNG fake'
        with mock.patch.object(boottest, 'ocr_available', return_value=True), mock.patch.object(boottest, 'ocr', return_value=''), \
                mock.patch.object(boottest, 'CONFIRM_SECONDS', 0.3):
            test = self.begin()
            self.client(LAN, ('select', 'Ubuntu', 'Profile'), ('transfer', 'ubuntu', 'kernel/vmlinuz'))
            self.wait_for(lambda: test.state == 'passed')
        self.assertEqual(test.level, 'delivered')
        self.assertIn('not recognised', test.message)
        self.assertIsNotNone(test.screen, 'the screenshot is still available to look at')

    def test_a_readable_screen_upgrades_the_result_to_booted(self):
        self.fake.screenshots = True
        self.fake.screenshot = lambda: b'\x89PNG fake'
        with mock.patch.object(boottest, 'ocr_available', return_value=True), mock.patch.object(boottest, 'ocr', return_value='Starting systemd-udevd\nUbuntu 24.04'):
            test = self.begin()
            self.client(LAN, ('select', 'Ubuntu', 'Profile'), ('transfer', 'ubuntu', 'kernel/vmlinuz'))
            self.wait_for(lambda: test.state == 'passed')
        self.assertEqual(test.level, 'booted')

    def test_kernel_messages_prove_the_guest_started(self):
        test = self.begin()
        self.client(LAN, ('select', 'Ubuntu', 'Profile'), ('transfer', 'ubuntu', 'kernel/vmlinuz'))
        pxe._db_mod.record_kernel_log(LAN, '[    0.000000] Linux version 6.8')
        self.wait_for(lambda: test.state == 'passed')
        self.assertEqual(test.level, 'booted')

    def test_windows_needs_its_setup_scripts_as_well(self):
        test = boottest.start('win11', 'manual', 'uefi', client_ip=LAN, timeout=60)
        self.wait_for(lambda: test.state == 'waiting')
        self.client(LAN, ('select', 'Windows 11', 'Profile: windows'), ('transfer', 'wimboot', 'Windows PE bootloader'))
        time.sleep(0.5)
        self.assertEqual(test.state, 'running', 'wimboot alone is not a finished Windows boot')
        pxe._db_mod.record_boot(LAN, 'win11', stage='winpe', details='startup.bat requested')
        self.wait_for(lambda: test.state == 'passed')

    def test_a_machine_that_never_shows_up_fails_with_a_clear_reason(self):
        with mock.patch.object(boottest, 'MIN_TIMEOUT', 0):
            test = boottest.start('ubuntu', 'manual', 'uefi', client_ip=LAN, timeout=1)
        self.wait_for(lambda: test.state == 'failed', 5)
        self.assertIn('No client contacted OllyPXE', test.message)

    def test_a_client_that_stalls_names_the_step_it_stopped_at(self):
        with mock.patch.object(boottest, 'MIN_TIMEOUT', 0):
            test = boottest.start('ubuntu', 'manual', 'uefi', client_ip=LAN, timeout=1)
        self.wait_for(lambda: test.state == 'waiting')
        self.client(LAN)
        self.wait_for(lambda: test.state == 'failed', 5)
        self.assertIn('Installer boot script served', test.message)

    def test_cancelling_stops_the_machine_and_frees_the_slot(self):
        test = self.begin()
        boottest.cancel(test.id)
        self.wait_for(lambda: test.state == 'cancelled')
        self.wait_for(lambda: self.fake.stopped and boottest._ACTIVE is None)

    def test_a_fatal_screen_fails_the_test(self):
        test = self.begin()
        test.screen_text = 'Kernel panic - not syncing: VFS: unable to mount root'
        self.wait_for(lambda: test.state == 'failed')
        self.assertIn('fatal error', test.message)

    def test_a_screen_that_is_still_ipxe_is_not_a_booted_guest(self):
        """The real console of a virtual machine part-way through downloading its initrd (seen in a live run)."""
        screen = """net0: 52:54:00:12:34:56 using virtio-net on 0000:00:03.0 (open)
  [Link:up, TX:0 TXE:0 RX:0 RXE:0]
Configuring (net0 52:54:00:12:34:56)...... ok
Next server: 10.0.2.2
Filename: undionly.kpxe
tftp://10.0.2.2/undionly.kpxe... ok
undionly.kpxe : 83885 bytes [PXE-NBP]
PXE->EB: !PXE at 9C48:0720, entry point at 9C48:0160
iPXE initialising devices...
iPXE 2.0.0+ (g65450) -- Open Source Network Boot Firmware -- https://ipxe.org
Features: DNS HTTP iSCSI TFTP AoE ELF MBOOT PXE bzImage Menu PXEXT
http://10.0.2.2:16001/boot/alpine-demo.ipxe... ok
http://10.0.2.2:16001/bootfiles/alpine-demo/initrd... 89%"""
        test = BootTestStub('Alpine demo kernel', 'archiso')
        self.assertEqual(boottest.guest_text(screen).strip(), '', 'nothing on this screen came from the guest')
        self.assertFalse(any(w in boottest.guest_text(screen) for w in boottest.expected_words(test)))
        booted = screen + '\n[    0.000000] Linux version 6.6.8-0-virt (buildozer@build)\nRun /init as init process'
        self.assertTrue(any(w in boottest.guest_text(booted) for w in boottest.expected_words(test)))

    def test_ipxe_progress_lines_are_not_mistaken_for_a_booted_guest(self):
        test = BootTestStub('Ubuntu Desktop', 'linux-casper')
        screen = 'nttp://192.0.2.10:16001/boot/ubuntu-24-04.ipxe... ok\nnttp://192.0.2.10:16001/bootf iles/ubuntu/vml inuz... ok'
        self.assertFalse(any(w in boottest.guest_text(screen) for w in boottest.expected_words(test)))
        self.assertTrue(any(w in boottest.guest_text(screen + '\nStarting systemd-udevd') for w in boottest.expected_words(test)))


class BootTestStub:
    def __init__(self, title, kind):
        self.title, self.kind = title, kind


class StartValidationTests(BootTestCase):
    def test_bad_requests_are_refused_with_a_readable_message(self):
        cases = [
            (('nope', 'manual', 'uefi'), 'Unknown installer'),
            (('ubuntu', 'bogus', 'uefi'), 'Unknown test method'),
            (('ubuntu', 'manual', 'arm'), 'Firmware must be'),
            (('ubuntu', 'manual', 'uefi', 'not-an-ip'), 'IP address'),
        ]
        for args, message in cases:
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, message):
                boottest.start(*args[:3], client_ip=args[3] if len(args) > 3 else None)
        for field, value in (('timeout', 5), ('memory', 99999999), ('cpus', 0), ('memory', 'lots')):
            with self.subTest(field=field), self.assertRaises(ValueError):
                boottest.start('ubuntu', 'manual', 'uefi', **{field: value})

    def test_only_one_test_runs_at_a_time(self):
        self.begin()
        with self.assertRaisesRegex(ValueError, 'already running'):
            boottest.start('win11', 'manual', 'uefi')

    def test_an_unavailable_method_explains_why(self):
        self.fake.available = lambda: (False, 'QEMU is not installed')
        with self.assertRaisesRegex(ValueError, 'QEMU is not installed'):
            boottest.start('ubuntu', 'manual', 'uefi')

    def test_finished_tests_are_kept_across_restarts(self):
        test = self.begin()
        boottest.cancel(test.id)
        self.wait_for(lambda: test.state == 'cancelled')
        boottest.TESTS.clear()
        boottest._LOADED = False
        again = boottest.get(test.id)
        self.assertEqual((again.state, again.slug), ('cancelled', 'ubuntu'))


class InteractiveMachineTests(BootTestCase):
    LOCAL = '127.0.0.1'

    def run_vm(self, **kwargs):
        test = boottest.start('ubuntu', 'qemu', 'uefi', interactive=True, **kwargs)
        self.wait_for(lambda: test.state == 'waiting')
        return test

    def test_the_machine_keeps_running_after_the_boot_check_passes(self):
        test = self.run_vm()
        self.client(self.LOCAL, ('select', 'Ubuntu', 'Profile'), ('transfer', 'ubuntu', 'kernel/vmlinuz'))
        self.wait_for(lambda: test.verdict is not None)
        self.assertEqual(test.verdict['state'], 'passed')
        time.sleep(0.3)
        self.assertEqual(test.state, 'running', 'the user may still want to use it')
        self.assertFalse(self.vm.stopped)
        self.assertIn('still running', test.message)
        boottest.cancel(test.id)
        self.wait_for(lambda: test.state == 'passed' and self.vm.stopped)
        self.assertIn('stopped', test.message)

    def test_a_stuck_boot_is_reported_but_does_not_stop_the_machine(self):
        with mock.patch.object(boottest, 'MIN_TIMEOUT', 0):
            test = boottest.start('ubuntu', 'qemu', 'uefi', interactive=True, timeout=1)
        self.wait_for(lambda: test.verdict is not None, 6)
        self.assertEqual(test.verdict['state'], 'failed')
        self.assertFalse(self.vm.stopped, 'the user may be watching the stuck boot on the console')
        boottest.cancel(test.id)
        self.wait_for(lambda: test.state == 'failed' and self.vm.stopped)

    def test_a_late_success_replaces_an_earlier_timeout(self):
        with mock.patch.object(boottest, 'MIN_TIMEOUT', 0):
            test = boottest.start('ubuntu', 'qemu', 'bios', interactive=True, timeout=1)
        self.wait_for(lambda: test.verdict is not None and test.verdict['state'] == 'failed', 6)
        self.client(self.LOCAL, ('select', 'Ubuntu', 'Profile'), ('transfer', 'ubuntu', 'kernel/vmlinuz'))
        self.wait_for(lambda: test.verdict['state'] == 'passed')

    def test_a_machine_that_shuts_itself_down_ends_the_run(self):
        test = self.run_vm()
        self.vm.alive = lambda: False
        self.wait_for(lambda: test.state in boottest.FINISHED)
        self.assertEqual(test.state, 'cancelled')
        self.assertIn('shut down', test.message)

    def test_console_input_and_power_reach_only_a_running_interactive_machine(self):
        test = self.run_vm()
        boottest.console_input(test.id, [{'t': 'key', 'code': 'KeyA', 'down': True}])
        boottest.console_power(test.id, 'reset')
        self.assertEqual((self.vm.inputs, self.vm.powers), ([[{'t': 'key', 'code': 'KeyA', 'down': True}]], ['reset']))
        frame = boottest.console_frame(test.id)
        self.assertTrue(frame.startswith(b'\x89PNG'))
        boottest.cancel(test.id)
        self.wait_for(lambda: test.state in boottest.FINISHED)
        with self.assertRaisesRegex(ValueError, 'not running'):
            boottest.console_input(test.id, [])
        plain = boottest.start('ubuntu', 'manual', 'uefi', client_ip=LAN)
        with self.assertRaisesRegex(ValueError, 'not running'):
            boottest.console_power(plain.id, 'reset')

    def test_only_a_machine_created_here_can_be_interactive(self):
        with self.assertRaisesRegex(ValueError, 'created here'):
            boottest.start('ubuntu', 'manual', 'uefi', interactive=True)


class SandboxTests(unittest.TestCase):
    """The virtual machine runs arbitrary ISOs, so how it is launched is part of the product's security."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for name in ('ipxe.efi', 'undionly.kpxe'):
            (self.root / name).write_bytes(b'x')
        self.provider = vmprovider.LocalQemu()
        self.provider.work = self.root / 'work'
        self.provider.work.mkdir()

    def test_for(self, **overrides):
        values = {'firmware': 'bios', 'kind': 'linux-casper', 'memory': 2048, 'cpus': 2, 'network': 'isolated', 'boot_order': 'network-only', 'disk_gb': 32}
        values.update(overrides)
        return type('T', (), values)()

    def command(self, **overrides):
        with mock.patch.object(vmprovider.LocalQemu, 'binary', return_value='/usr/bin/qemu'), mock.patch.object(vmprovider.LocalQemu, 'accel', return_value='tcg'), \
                mock.patch.object(config, 'PORT', 16001), mock.patch.object(config, 'HOST', '192.0.2.10'):
            return self.provider.command(self.test_for(**overrides), self.root)

    def test_the_default_network_is_isolated_and_reaches_only_the_servers_ports(self):
        command = self.command()
        net = next(part for part in command if part.startswith('user,id=n0'))
        self.assertIn(',restrict=on', net, 'nothing on this host, the LAN or the internet except the explicit forwards')
        forwards = [piece for piece in net.replace(',,', '\0').split(',') if piece.startswith('guestfwd=')]
        self.assertEqual(len(forwards), 2)
        self.assertTrue(forwards[0].startswith(f'guestfwd=tcp:{vmprovider.GUEST_HOST}:16001-cmd:'))
        self.assertTrue(forwards[1].startswith(f'guestfwd=tcp:{vmprovider.GUEST_HOST}:445-cmd:'))
        self.assertIn('vmforward.py', forwards[0])
        self.assertIn('127.0.0.1 16001', forwards[0], 'the destination is fixed by OllyPXE, never chosen by the guest')

    def test_machine_files_go_where_vm_dir_says_and_a_refused_handover_explains_itself(self):
        elsewhere = self.root / 'local-volume'
        with mock.patch.dict(os.environ, {'OLLY_PXE_VM_DIR': str(elsewhere)}):
            self.assertEqual(vmprovider.LocalQemu.scratch_root(), elsewhere)
        with mock.patch.object(vmprovider.LocalQemu, 'scratch_root', return_value=self.root), mock.patch.object(vmprovider.LocalQemu, 'preflight'), \
                mock.patch.object(vmprovider.LocalQemu, 'own', side_effect=PermissionError(1, 'Operation not permitted')):
            with self.assertRaisesRegex(ValueError, 'OLLY_PXE_VM_DIR'):
                self.provider.start(self.test_for())

    def test_the_open_network_drops_only_the_isolation(self):
        net = next(part for part in self.command(network='open') if part.startswith('user,id=n0'))
        self.assertNotIn('restrict=on', net)
        self.assertIn('guestfwd=tcp:' + vmprovider.GUEST_HOST, net, 'the server is still reached through the forwards')

    def test_smb_is_forwarded_to_the_remote_share_when_there_is_no_local_one(self):
        with mock.patch.dict(vmprovider.services.STATUS, {'smb': {'state': 'external'}}):
            net = next(part for part in self.command() if part.startswith('user,id=n0'))
        self.assertIn('192.0.2.10 445', net)
        with mock.patch.dict(vmprovider.services.STATUS, {'smb': {'state': 'running'}}):
            net = next(part for part in self.command() if part.startswith('user,id=n0'))
        self.assertIn('127.0.0.1 445', net)

    def test_the_machine_has_a_minimal_device_list_and_a_syscall_filter(self):
        command = self.command()
        for flag in ('-nodefaults', '-no-user-config'):
            self.assertIn(flag, command)
        self.assertEqual(command[command.index('-display') + 1], 'none')
        for forbidden in ('-serial', '-monitor', '-parallel', '-soundhw', '-audiodev', '-cdrom', '-fda', '-usb'):
            self.assertNotIn(forbidden, command)
        sandbox = command[command.index('-sandbox') + 1]
        for rule in ('obsolete=deny', 'resourcecontrol=deny'):
            self.assertIn(rule, sandbox)
        with mock.patch.dict('os.environ', {'OLLY_PXE_VM_SANDBOX': 'off'}):
            self.assertNotIn('-sandbox', self.command())

    def test_disk_first_boot_is_chosen_by_the_user_not_assumed(self):
        self.assertIn('order=cn', self.command(boot_order='disk-first'))
        self.assertNotIn('-no-reboot', self.command(boot_order='disk-first'))
        self.assertIn('order=n', self.command(boot_order='network-only'))
        self.assertIn('-no-reboot', self.command(boot_order='network-only'))

    def test_launch_drops_privileges_scrubs_the_environment_and_limits_the_process(self):
        launched = {}

        class FakeProcess:
            pid = 4242

            def __init__(self, command, **kwargs):
                launched.update(command=command, **kwargs)
                work = Path(command[command.index('-qmp') + 1].split(',')[0].removeprefix('unix:')).parent
                (work / 'qmp.sock').write_text('')

            def poll(self):
                return None

        test = self.test_for(disk_gb=8)
        with mock.patch.object(tasks_module(), 'ROOT', self.root), mock.patch.object(vmprovider.LocalQemu, 'binary', return_value='/usr/bin/qemu'), \
                mock.patch.object(vmprovider.LocalQemu, 'accel', return_value='tcg'), mock.patch.object(vmprovider.LocalQemu, 'drop_target', return_value=(65534, 65534)), \
                mock.patch.object(vmprovider.LocalQemu, 'first_stage_dir', return_value=self.root), mock.patch.object(vmprovider.os, 'chown') as chown, \
                mock.patch.object(vmprovider.subprocess, 'Popen', FakeProcess), mock.patch.object(vmprovider.shutil, 'which', side_effect=lambda n: '/usr/bin/prlimit' if n == 'prlimit' else None), \
                mock.patch.object(vmprovider, 'meminfo_available_mb', return_value=64000), mock.patch.dict('os.environ', {'OLLY_PXE_PASSWORD': 'super-secret', 'SECRET_TOKEN': 'x'}):
            self.provider.start(test)
        self.assertEqual((launched['user'], launched['group']), (65534, 65534), 'never the server\'s own (root) identity')
        self.assertEqual(set(launched['env']), {'PATH', 'LANG', 'HOME'}, 'OllyPXE\'s environment holds its password and tokens')
        self.assertNotIn('super-secret', ' '.join(launched['env'].values()))
        self.assertTrue(launched['start_new_session'], 'one process group so the forwarders die with the machine')
        self.assertTrue(launched['close_fds'])
        command = launched['command']
        self.assertEqual(command[0], '/usr/bin/prlimit')
        self.assertIn('--core=0', command)
        self.assertIn(f'--fsize={8 * vmprovider.GIB + vmprovider.GIB}', command, 'a runaway guest cannot write more than its disk plus a little')
        self.assertIn(f'--nproc={vmprovider.SCRATCH_PROCESS_LIMIT}', command)
        self.assertEqual(oct(self.provider.work.stat().st_mode & 0o777), '0o700', 'the machine\'s folder is private')
        self.assertTrue(chown.called, 'its files are handed to the unprivileged user')
        stub = (self.provider.work / 'tftp' / 'olly.ipxe').read_text()
        self.assertEqual(stub, f'#!ipxe\nchain http://{vmprovider.GUEST_HOST}:{vmprovider.config.PORT}/boot.ipxe\n')
        self.assertEqual(sorted(p.name for p in (self.provider.work / 'tftp').iterdir()), ['ipxe.efi', 'olly.ipxe', 'undionly.kpxe'], 'it can read only a private copy of the boot files')

    def test_a_machine_that_will_not_fit_is_refused_before_anything_starts(self):
        test = self.test_for(memory=8192, disk_gb=32)
        with mock.patch.object(vmprovider, 'meminfo_available_mb', return_value=4000), self.assertRaisesRegex(ValueError, 'Not enough free memory'):
            self.provider.preflight(test, self.root)
        with mock.patch.object(vmprovider, 'meminfo_available_mb', return_value=64000), mock.patch.object(vmprovider.shutil, 'disk_usage', return_value=type('Usage', (), {'free': 5 * vmprovider.GIB})()), \
                self.assertRaisesRegex(ValueError, 'Not enough free disk space'):
            self.provider.preflight(test, self.root)

    def test_the_boot_files_come_from_the_bundled_copy_when_there_is_one(self):
        with tempfile.TemporaryDirectory() as bundle:
            (Path(bundle) / 'tftp').mkdir()
            (Path(bundle) / 'tftp' / 'ipxe.efi').write_bytes(b'x')
            with mock.patch.object(vmprovider.services, 'DEFAULTS_DIR', Path(bundle)):
                self.assertEqual(vmprovider.LocalQemu.first_stage_dir(), Path(bundle) / 'tftp')
        with mock.patch.object(vmprovider.services, 'DEFAULTS_DIR', self.root / 'nothing'), mock.patch.object(tasks_module(), 'ROOT', self.root):
            self.assertEqual(vmprovider.LocalQemu.first_stage_dir(), self.root / 'tftp')

    def test_without_root_the_machine_still_runs_but_says_so(self):
        with mock.patch.object(vmprovider.LocalQemu, 'binary', return_value='/usr/bin/qemu'), mock.patch.object(vmprovider.LocalQemu, 'drop_target', return_value=None), \
                mock.patch.object(vmprovider.os, 'geteuid', return_value=1000):
            described = vmprovider.LocalQemu().describe()
        self.assertTrue(described['available'])
        self.assertFalse(described['sandbox']['unprivileged_user'])
        self.assertTrue(any('not running as root' in note for note in described['notes']))


def tasks_module():
    from ollypxe import tasks
    return tasks


class AdvancedOptionTests(BootTestCase):
    def test_limits_are_enforced_with_readable_messages(self):
        for field, value, message in (('disk_gb', 4, 'Disk size'), ('disk_gb', 9999, 'Disk size'), ('max_minutes', 1, 'Run time'), ('max_minutes', 99999, 'Run time'), ('cpus', 64, 'CPUs'), ('memory', 100, 'Memory')):
            with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, message):
                boottest.start('ubuntu', 'qemu', 'uefi', **{field: value})
        for field, value in (('network', 'bridged'), ('boot_order', 'cd')):
            with self.subTest(field=field), self.assertRaises(ValueError):
                boottest.start('ubuntu', 'qemu', 'uefi', **{field: value})

    def test_defaults_are_safe_and_overrides_are_recorded(self):
        test = boottest.start('ubuntu', 'qemu', 'bios', interactive=True)
        self.assertEqual(test.summary()['settings'], {'memory': 2048, 'cpus': 2, 'disk_gb': 32, 'network': 'isolated', 'boot_order': 'disk-first', 'max_minutes': 120})
        self.wait_for(lambda: test.state == 'waiting')
        boottest.cancel(test.id)
        self.wait_for(lambda: test.state in boottest.FINISHED)
        boottest.TESTS.clear()
        cpus = 1 if vmprovider.limits()['cpus'][1] < 3 else 3
        custom = boottest.start('win11', 'qemu', 'uefi', interactive=True, memory=6144, cpus=cpus, disk_gb=100, network='open', boot_order='network-only', max_minutes=30)
        settings = custom.summary()['settings']
        self.assertEqual((settings['memory'], settings['cpus'], settings['disk_gb'], settings['network'], settings['boot_order'], settings['max_minutes']), (6144, cpus, 100, 'open', 'network-only', 30))
        self.assertEqual(custom.max_runtime, 30 * 60)

    def test_windows_gets_more_memory_and_disk_by_default(self):
        test = boottest.start('win11', 'qemu', 'uefi')
        self.assertEqual((test.memory, test.disk_gb), (4096, 64))

    def test_the_machine_is_stopped_when_its_time_limit_passes(self):
        with mock.patch.object(boottest, 'MIN_TIMEOUT', 0), mock.patch.dict(vmprovider.__dict__, {}):
            test = boottest.start('ubuntu', 'qemu', 'bios', interactive=True, max_minutes=5)
        test.max_runtime = 0.3
        self.wait_for(lambda: test.state in boottest.FINISHED, 6)
        self.assertIn('time limit', test.message)
        self.wait_for(lambda: self.vm.stopped, 3)


class GuestAddressTests(BootTestCase):
    def test_a_test_machine_is_told_the_address_it_can_reach_and_nobody_else_is(self):
        test = boottest.start('ubuntu', 'qemu', 'uefi', interactive=True)
        self.wait_for(lambda: test.state == 'waiting')
        self.assertIsNone(boottest.guest_host('127.0.0.1'), 'not claimed yet')
        script = boottest.script_override('127.0.0.1')
        self.assertEqual(script, f'#!ipxe\nchain http://{vmprovider.GUEST_HOST}:16001/boot/ubuntu.ipxe || exit\n', 'the isolated network cannot route the real address')
        self.assertEqual(boottest.guest_host('127.0.0.1'), vmprovider.GUEST_HOST)
        self.assertIsNone(boottest.guest_host(OTHER))
        self.assertIsNone(boottest.script_override(OTHER))

    def test_only_loopback_counts_as_the_machine(self):
        test = boottest.start('ubuntu', 'qemu', 'uefi', interactive=True)
        self.wait_for(lambda: test.state == 'waiting')
        self.assertEqual(test.target['ips'], ['127.0.0.1', '::1'])
        self.assertIsNone(boottest.script_override(LAN), 'a LAN machine can never claim a virtual machine test')

    def test_generated_scripts_name_the_guest_address_for_that_client_only(self):
        self.begin_vm = boottest.start('ubuntu', 'qemu', 'uefi', interactive=True)
        self.wait_for(lambda: self.begin_vm.state == 'waiting')
        server = ThreadingHTTPServer(('127.0.0.1', 0), pxe.App)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), thread.join(), server.server_close()))

        def get(path, client=None):
            conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=10)
            with mock.patch.object(pxe.App, 'client_ip', client, create=True) if client else mock.patch.object(pxe.App, 'extra', None, create=True):
                conn.request('GET', path)
                response = conn.getresponse()
                return response.status, response.read().decode()

        status, body = get('/boot.ipxe')
        self.assertIn(f'http://{vmprovider.GUEST_HOST}:16001/boot/ubuntu.ipxe', body)
        status, body = get('/boot/ubuntu.ipxe')
        self.assertEqual(status, 200)
        self.assertIn(f'http://{vmprovider.GUEST_HOST}:16001/', body)
        self.assertNotIn('192.0.2.10', body, 'the real address is unreachable from the isolated network')
        status, body = get('/boot.ipxe', client=OTHER)
        self.assertIn(':mode-select', body)
        self.assertNotIn(vmprovider.GUEST_HOST, body, 'everyone else keeps seeing the real address')


class ForwarderTests(unittest.TestCase):
    def test_the_bridge_connects_stdin_and_stdout_to_a_fixed_address(self):
        import os
        import socket as socket_module
        server = socket_module.socket()
        server.bind(('127.0.0.1', 0))
        server.listen(1)

        def echo():
            connection, _ = server.accept()
            with connection:
                connection.sendall(b'hello ' + connection.recv(100))

        threading.Thread(target=echo, daemon=True).start()
        read_end, write_end = os.pipe()
        out_read, out_write = os.pipe()
        os.write(write_end, b'world')
        os.close(write_end)
        upstream = socket_module.create_connection(server.getsockname(), timeout=5)
        from ollypxe import vmforward
        vmforward.bridge(upstream, stdin_fd=read_end, stdout_fd=out_write)
        os.close(out_write)
        self.assertEqual(os.read(out_read, 100), b'hello world')
        server.close()

    def test_wrong_usage_or_an_unreachable_destination_fails_quietly(self):
        from ollypxe import vmforward
        self.assertEqual(vmforward.main(['vmforward']), 2)
        self.assertEqual(vmforward.main(['vmforward', '127.0.0.1', '1']), 1)
        self.assertEqual(vmforward.main(['vmforward', '127.0.0.1', 'not-a-port']), 1)


class ConsoleInputTests(unittest.TestCase):
    def test_keys_pointer_buttons_and_wheel_become_qmp_events(self):
        events = vmprovider.qmp_input_events([
            {'t': 'key', 'code': 'KeyA', 'down': True}, {'t': 'key', 'code': 'Enter', 'down': False},
            {'t': 'move', 'x': 0.5, 'y': 1}, {'t': 'button', 'button': 'left', 'down': True}, {'t': 'wheel', 'dir': 'up'},
        ])
        self.assertEqual(events[0], {'type': 'key', 'data': {'down': True, 'key': {'type': 'qcode', 'data': 'a'}}})
        self.assertEqual(events[1]['data']['key']['data'], 'ret')
        self.assertEqual([e['data'] for e in events[2:4]], [{'axis': 'x', 'value': 16383}, {'axis': 'y', 'value': 32767}])
        self.assertEqual(events[4], {'type': 'btn', 'data': {'down': True, 'button': 'left'}})
        self.assertEqual([e['data']['button'] for e in events[5:]], ['wheel-up', 'wheel-up'])

    def test_the_pointer_is_clamped_to_the_screen(self):
        events = vmprovider.qmp_input_events([{'t': 'move', 'x': -4, 'y': 99}])
        self.assertEqual([e['data']['value'] for e in events], [0, 32767])

    def test_only_known_keys_and_well_formed_events_are_forwarded(self):
        self.assertEqual(vmprovider.qmp_input_events([{'t': 'key', 'code': 'MediaPlayPause', 'down': True}]), [], 'unmapped keys are dropped')
        for bad in ([{'t': 'exec', 'cmd': 'x'}], [{'t': 'button', 'button': 'back', 'down': True}], [{'t': 'wheel', 'dir': 'left'}], [{'t': 'move', 'x': 'a', 'y': 0}], ['key'], 'KeyA', [{'t': 'move', 'x': True, 'y': 0}]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                vmprovider.qmp_input_events(bad)
        with self.assertRaises(ValueError):
            vmprovider.qmp_input_events([{'t': 'key', 'code': 'KeyA', 'down': True}] * (vmprovider.INPUT_EVENT_LIMIT + 1))

    def test_every_mapped_key_is_a_real_qemu_qcode_shape(self):
        for code, qcode in vmprovider.KEYS.items():
            self.assertRegex(qcode, r'^[a-z0-9_]+$', code)


class QemuProviderTests(unittest.TestCase):
    def test_command_never_uses_a_shell_and_boots_from_the_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            tftp = Path(tmp) / 'tftp'
            tftp.mkdir()
            for name in ('ipxe.efi', 'undionly.kpxe'):
                (tftp / name).write_bytes(b'x')
            provider = vmprovider.LocalQemu()
            provider.work = Path(tmp) / 'work'
            provider.work.mkdir()
            ovmf = (Path(tmp) / 'CODE.fd', Path(tmp) / 'VARS.fd')
            for path in ovmf:
                path.write_bytes(b'fw')
            test = type('T', (), {'firmware': 'uefi', 'kind': 'windows', 'memory': 4096, 'cpus': 2, 'network': 'isolated', 'boot_order': 'network-only', 'disk_gb': 64})()
            with mock.patch.object(vmprovider.LocalQemu, 'binary', return_value='/usr/bin/qemu-system-x86_64'), mock.patch.object(vmprovider.LocalQemu, 'ovmf', return_value=ovmf):
                uefi = provider.command(test, tftp)
                test.firmware, test.kind = 'bios', 'linux-casper'
                bios = provider.command(test, tftp)
        self.assertTrue(all(isinstance(part, str) for part in uefi + bios))
        self.assertTrue(next(p for p in uefi if p.startswith('user,id=n0')).endswith('') and f'tftp={tftp},bootfile=ipxe.efi' in next(p for p in uefi if p.startswith('user,id=n0')))
        self.assertIn(f'tftp={tftp},bootfile=undionly.kpxe', next(p for p in bios if p.startswith('user,id=n0')))
        self.assertIn('q35', uefi)
        self.assertIn('pc', bios)
        self.assertIn('e1000e,netdev=n0,mac=52:54:00:12:34:56', uefi, 'Windows PE has an inbox driver for e1000e')
        self.assertIn('virtio-net-pci,netdev=n0,mac=52:54:00:12:34:56', bios)
        self.assertEqual(uefi[uefi.index('-m') + 1], '4096')
        self.assertIn('order=n', bios)
        self.assertEqual(bios[bios.index('-display') + 1], 'none')

    def test_an_interactive_machine_boots_from_disk_first_and_may_reboot(self):
        with tempfile.TemporaryDirectory() as tmp:
            tftp = Path(tmp) / 'tftp'
            tftp.mkdir()
            (tftp / 'undionly.kpxe').write_bytes(b'x')
            provider = vmprovider.LocalQemu()
            provider.work = Path(tmp)
            plain = type('T', (), {'firmware': 'bios', 'kind': '', 'memory': 2048, 'cpus': 2, 'network': 'isolated', 'boot_order': 'network-only', 'disk_gb': 32})()
            live = type('T', (), {'firmware': 'bios', 'kind': '', 'memory': 2048, 'cpus': 2, 'network': 'isolated', 'boot_order': 'disk-first', 'disk_gb': 32})()
            with mock.patch.object(vmprovider.LocalQemu, 'binary', return_value='/usr/bin/qemu'):
                one_shot, interactive = provider.command(plain, tftp), provider.command(live, tftp)
        self.assertIn('order=n', one_shot)
        self.assertIn('-no-reboot', one_shot)
        self.assertIn('order=cn', interactive, 'after an install the machine must boot what it installed')
        self.assertNotIn('-no-reboot', interactive)
        for command in (one_shot, interactive):
            self.assertIn('usb-tablet', command, 'an absolute pointer keeps the console mouse aligned')

    def test_missing_first_stage_file_is_explained(self):
        provider = vmprovider.LocalQemu()
        provider.work = Path('/nonexistent')
        test = type('T', (), {'firmware': 'bios', 'kind': '', 'memory': 2048, 'cpus': 1, 'network': 'isolated', 'boot_order': 'network-only', 'disk_gb': 8})()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(vmprovider.LocalQemu, 'binary', return_value='/usr/bin/qemu'):
            with self.assertRaisesRegex(ValueError, 'undionly.kpxe is missing'):
                provider.command(test, Path(tmp))

    def test_unavailable_without_qemu(self):
        with mock.patch.object(vmprovider.LocalQemu, 'binary', return_value=None):
            ok, reason = vmprovider.LocalQemu().available()
        self.assertFalse(ok)
        self.assertIn('QEMU is not installed', reason)

    def test_local_guests_are_recognised_by_addresses_that_lan_machines_never_have(self):
        addresses = vmprovider.local_addresses()
        self.assertIn('127.0.0.1', addresses)
        self.assertNotIn(LAN, addresses)

    def test_screendump_is_converted_to_a_valid_png(self):
        pixels = bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 10, 20, 30])
        png = vmprovider.ppm_to_png(b'P6\n# made by qemu\n2 2\n255\n' + pixels)
        self.assertEqual(png[:8], b'\x89PNG\r\n\x1a\n')
        width, height = struct.unpack('>II', png[16:24])
        self.assertEqual((width, height), (2, 2))
        data = png[png.index(b'IDAT') + 4:png.index(b'IEND') - 8]
        rows = zlib.decompress(data)
        self.assertEqual(rows, b'\x00' + pixels[:6] + b'\x00' + pixels[6:])
        with self.assertRaises(ValueError):
            vmprovider.ppm_to_png(b'P6\n2 2\n255\nshort')


class ApiTests(BootTestCase):
    def setUp(self):
        super().setUp()
        pxe.create_user('operator', 'operator-password-1', 'user')
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), pxe.App)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(lambda: (self.server.shutdown(), self.thread.join(), self.server.server_close()))

    def request(self, path, method='GET', body=None, user='admin', password='secret'):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        headers = {'Authorization': 'Basic ' + base64.b64encode(f'{user}:{password}'.encode()).decode()} if user else {}
        data = json.dumps(body).encode() if body is not None else (b'' if method == 'POST' else None)
        if method == 'POST':
            headers['Content-Type'] = 'application/json'
        conn.request(method, path, body=data, headers=headers)
        response = conn.getresponse()
        payload = response.read()
        conn.close()
        return response.status, dict(response.getheaders()), payload

    def test_everything_requires_a_login_and_starting_requires_an_admin(self):
        for method, path in (('GET', '/api/boot-tests'), ('POST', '/api/boot-tests'), ('GET', '/api/boot-tests/0123456789ab')):
            self.assertEqual(self.request(path, method, {} if method == 'POST' else None, user=None)[0], 401, path)
        operator = dict(user='operator', password='operator-password-1')
        self.assertEqual(self.request('/api/boot-tests', **operator)[0], 200, 'read-only users may look')
        self.assertEqual(self.request('/api/boot-tests', 'POST', {'slug': 'ubuntu', 'provider': 'manual', 'firmware': 'uefi'}, **operator)[0], 403)
        self.assertEqual(self.request('/api/boot-tests/0123456789ab/cancel', 'POST', **operator)[0], 403)

    def test_start_inspect_and_cancel_over_http(self):
        status, _, body = self.request('/api/boot-tests', 'POST', {'slug': 'ubuntu', 'provider': 'manual', 'firmware': 'bios', 'client_ip': LAN})
        self.assertEqual(status, 202, body)
        test_id = json.loads(body)['id']
        self.wait_for(lambda: boottest.get(test_id).state == 'waiting')
        listing = json.loads(self.request('/api/boot-tests')[2])
        self.assertEqual([t['id'] for t in listing['tests']], [test_id])
        self.assertEqual({p['slug'] for p in listing['profiles']}, {'ubuntu', 'win11'})
        self.assertIn('manual', {p['name'] for p in listing['capabilities']['providers']})
        detail = json.loads(self.request('/api/boot-tests/' + test_id)[2])
        self.assertEqual((detail['state'], detail['firmware']), ('waiting', 'bios'))
        self.assertEqual(self.request('/api/boot-tests/' + test_id + '/screen.png')[0], 404, 'no screenshot yet')
        self.assertEqual(self.request('/api/boot-tests', 'POST', {'slug': 'win11', 'provider': 'manual', 'firmware': 'uefi'})[0], 400, 'second concurrent test')
        self.assertEqual(self.request('/api/boot-tests/' + test_id + '/cancel', 'POST')[0], 202)
        self.wait_for(lambda: boottest.get(test_id).state == 'cancelled')

    def test_the_menu_is_replaced_only_for_the_test_client(self):
        self.begin()
        status, _, body = self.request('/boot.ipxe', user=None)
        self.assertIn(b':mode-select', body, 'a client that is not the target gets the normal menu')
        with mock.patch.object(pxe.App, 'client_ip', LAN, create=True):
            status, _, body = self.request('/boot.ipxe', user=None)
        self.assertEqual(body, b'#!ipxe\nchain http://192.0.2.10:16001/boot/ubuntu.ipxe || exit\n')

    def test_the_console_over_http(self):
        status, _, body = self.request('/api/boot-tests', 'POST', {'slug': 'ubuntu', 'provider': 'qemu', 'firmware': 'uefi', 'interactive': True})
        self.assertEqual(status, 202, body)
        test_id = json.loads(body)['id']
        self.wait_for(lambda: boottest.get(test_id).state == 'waiting')
        self.assertTrue(json.loads(body)['interactive'])
        status, headers, png = self.request(f'/api/boot-tests/{test_id}/screen.png')
        self.assertEqual((status, headers['Content-Type'], png[:4]), (200, 'image/png', b'\x89PNG'))
        events = [{'t': 'key', 'code': 'KeyA', 'down': True}]
        self.assertEqual(self.request(f'/api/boot-tests/{test_id}/input', 'POST', {'events': events})[0], 200)
        self.assertEqual(self.request(f'/api/boot-tests/{test_id}/power', 'POST', {'action': 'ctrl-alt-del'})[0], 200)
        self.assertEqual((self.vm.inputs, self.vm.powers), ([events], ['ctrl-alt-del']))
        self.assertEqual(self.request(f'/api/boot-tests/{test_id}/input', 'POST', {'events': [{'t': 'bogus'}]}.copy())[0], 200, 'the fake machine accepts anything; validation is the provider\'s')
        operator = dict(user='operator', password='operator-password-1')
        self.assertEqual(self.request(f'/api/boot-tests/{test_id}/input', 'POST', {'events': events}, **operator)[0], 403)
        self.assertEqual(self.request(f'/api/boot-tests/{test_id}/power', 'POST', {'action': 'reset'}, **operator)[0], 403)
        self.assertEqual(self.request(f'/api/boot-tests/{test_id}/input', 'POST', {'events': events}, user=None)[0], 401)
        self.assertEqual(self.request(f'/api/boot-tests/{test_id}/cancel', 'POST')[0], 202)
        self.wait_for(lambda: boottest.get(test_id).state in boottest.FINISHED)
        self.assertEqual(self.request(f'/api/boot-tests/{test_id}/input', 'POST', {'events': events})[0], 400, 'a stopped machine takes no input')

    def test_ids_and_paths_are_validated(self):
        for path in ('/api/boot-tests/../users', '/api/boot-tests/zzzzzzzzzzzz', '/api/boot-tests/0123456789ab/other', '/api/boot-tests/0123456789ab'):
            self.assertEqual(self.request(path)[0], 404, path)
        self.assertEqual(self.request('/api/boot-tests', 'POST', {'slug': 'ubuntu', 'provider': 'manual', 'firmware': 'uefi', 'memory': 'x' * 50})[0], 400)


if __name__ == '__main__':
    unittest.main()
