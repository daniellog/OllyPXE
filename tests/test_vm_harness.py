"""Tests for the hardware boot-verification harness (scripts/test_vm129_distros.py).

The harness drives real Proxmox VMs, so these tests cover its decision logic (firmware detection, what
counts as a pass, preflight, exit status) and keep its target list in step with the boot adapters.
"""
import importlib.util
import io
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

_spec = importlib.util.spec_from_file_location('vm_harness', REPO_ROOT / 'scripts' / 'test_vm129_distros.py')
harness = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(harness)

from tests import test_boot_chain  # noqa: E402

BIOS_VM = 'name: pxe-test\nmemory: 4096\nnet0: virtio=BC:24:11:00:00:01,bridge=vmbr0\n'
UEFI_VM = 'bios: ovmf\nefidisk0: local-lvm:vm-131-disk-0,size=4M\nname: legion-s7-16arha7\n'
IPXE_MENU = 'OllyPXE - Select Display Mode  Categories: All ISOs  Return to firmware'
UBUNTU_BOOT = 'systemd[1]: Started ubuntu installer welcome'


class FirmwareDetectionTests(unittest.TestCase):
    def test_ovmf_is_uefi_and_default_is_seabios(self):
        self.assertEqual(harness.parse_vm_firmware(UEFI_VM), 'uefi')
        self.assertEqual(harness.parse_vm_firmware(BIOS_VM), 'bios')
        self.assertEqual(harness.parse_vm_firmware('bios: seabios\n'), 'bios')

    def test_only_the_bios_key_counts(self):
        self.assertEqual(harness.parse_vm_firmware('name: bios: ovmf\nnet0: x\n'), 'bios')


class ScreenClassificationTests(unittest.TestCase):
    def test_menu_text_is_never_a_pass_even_if_it_names_the_distro(self):
        self.assertIsNone(harness.match_expected(IPXE_MENU + ' ubuntu desktop', ['ubuntu']))

    def test_installer_text_matches_expected_keyword(self):
        self.assertEqual(harness.match_expected(UBUNTU_BOOT, ['subiquity', 'ubuntu']), 'ubuntu')

    def test_guest_markers_beat_menu_markers(self):
        at_menu, in_guest = harness.ocr_state(IPXE_MENU + ' vmlinuz decompressing')
        self.assertFalse(at_menu)
        self.assertTrue(in_guest)

    def test_blank_screen_matches_nothing(self):
        self.assertIsNone(harness.match_expected('', ['ubuntu']))

    def test_fatal_errors_are_detected(self):
        self.assertTrue(harness.fatal_boot_error('Kernel panic - not syncing'))
        self.assertTrue(harness.fatal_boot_error('You are in the DRACUT EMERGENCY SHELL'))
        self.assertFalse(harness.fatal_boot_error(UBUNTU_BOOT))


class MilestoneTests(unittest.TestCase):
    def events(self, *stages, timestamp=1000):
        return [{'stage': stage, 'timestamp': timestamp, 'label': 'x', 'details': ''} for stage in stages]

    def test_complete_chain_passes(self):
        self.assertEqual(harness.evaluate_milestones(self.events('ipxe-menu', 'select', 'transfer'), 900), (True, []))

    def test_windows_chain_counts_winpe_as_a_transfer(self):
        self.assertTrue(harness.evaluate_milestones(self.events('ipxe-menu', 'select', 'winpe'), 900)[0])

    def test_each_missing_stage_is_reported(self):
        ok, missing = harness.evaluate_milestones(self.events('ipxe-menu'), 900)
        self.assertFalse(ok)
        self.assertEqual(len(missing), 2)
        ok, missing = harness.evaluate_milestones([], 900)
        self.assertEqual(len(missing), 3)

    def test_events_from_before_the_run_are_ignored(self):
        self.assertFalse(harness.evaluate_milestones(self.events('ipxe-menu', 'select', 'transfer', timestamp=500), 900)[0])


class TargetTableTests(unittest.TestCase):
    def test_every_target_is_well_formed(self):
        slugs = set()
        for target in harness.TARGETS:
            with self.subTest(target=target['slug']):
                self.assertNotIn(target['slug'], slugs)
                slugs.add(target['slug'])
                self.assertTrue(target['expected'])
                self.assertTrue(all(k == k.lower() for k in target['expected']), 'OCR text is lower-cased before matching')
                self.assertGreater(target['timeout'], 0)
                self.assertIn(target['category_key'], 'ou')
                self.assertTrue(set(target.get('firmware', harness.FIRMWARES)) <= set(harness.FIRMWARES))

    def test_installer_families_all_have_hardware_targets(self):
        adapters = {t['adapter'] for t in harness.TARGETS}
        for required in ('linux-casper', 'dracut-cifs', 'debian-installer', 'archiso', 'pve-native', 'clonezilla-live', 'windows'):
            self.assertIn(required, adapters)

    def test_every_hardware_adapter_is_also_covered_by_the_hermetic_chain_tests(self):
        chain_kinds = {p['kind'] for p in test_boot_chain.PROFILES}
        for adapter in {t['adapter'] for t in harness.TARGETS}:
            self.assertTrue(adapter in chain_kinds or adapter + '-nbd' in chain_kinds, adapter)

    def test_uefi_only_targets_are_skipped_on_bios(self):
        cachy = next(t for t in harness.TARGETS if t['adapter'] == 'archiso')
        self.assertFalse(harness.target_applies(cachy, 'bios'))
        self.assertTrue(harness.target_applies(cachy, 'uefi'))
        ubuntu = next(t for t in harness.TARGETS if t['adapter'] == 'linux-casper')
        self.assertTrue(harness.target_applies(ubuntu, 'bios') and harness.target_applies(ubuntu, 'uefi'))

    def test_skipped_targets_do_not_touch_the_vm(self):
        cachy = next(t for t in harness.TARGETS if t['adapter'] == 'archiso')
        with mock.patch.object(harness, 'save_remote_profiles') as save, mock.patch.object(harness, 'start_vm') as start:
            result = harness.test_target('129', 'bios', cachy, [])
        self.assertEqual(result['status'], 'SKIP')
        save.assert_not_called()
        start.assert_not_called()


class ExitCodeTests(unittest.TestCase):
    def test_any_failure_fails_the_run_but_skips_do_not(self):
        self.assertEqual(harness.overall_exit_code([{'status': 'PASS'}, {'status': 'SKIP'}]), 0)
        self.assertEqual(harness.overall_exit_code([{'status': 'PASS'}, {'status': 'FAIL'}]), 1)
        self.assertEqual(harness.overall_exit_code([]), 0)


class PreflightTests(unittest.TestCase):
    def run_preflight(self, profiles, missing_binary=None, healthy=True, vm_config=UEFI_VM, stopped_container=None):
        def fake_ssh(host, cmd, check=True, timeout=30):
            result = mock.Mock(returncode=0, stdout='')
            if cmd.startswith('qm config'):
                result.stdout = vm_config
            elif cmd.startswith('docker ps'):
                result.stdout = '\n'.join(c for c in harness.STACK_CONTAINERS if c != stopped_container)
            elif missing_binary and cmd.startswith('test -s') and cmd.endswith(missing_binary):
                result.returncode = 1
            elif 'healthz' in cmd and not healthy:
                result.returncode = 1
            return result
        with mock.patch.object(harness, 'run_ssh', fake_ssh), mock.patch.object(harness, 'get_remote_profiles', return_value=profiles):
            return harness.preflight(['131'], harness.TARGETS[:2])

    def deployed(self):
        return [{'slug': t['slug']} for t in harness.TARGETS]

    def test_healthy_environment_has_no_problems(self):
        self.assertEqual(self.run_preflight(self.deployed()), [])

    def test_undeployed_profile_is_reported(self):
        problems = self.run_preflight(self.deployed()[1:])
        self.assertEqual(len(problems), 1)
        self.assertIn(harness.TARGETS[0]['slug'], problems[0])

    def test_missing_first_stage_binary_is_reported_per_firmware(self):
        self.assertIn('undionly.kpxe', ' '.join(self.run_preflight(self.deployed(), missing_binary='undionly.kpxe')), 'BIOS clients need undionly.kpxe')
        self.assertIn('ipxe.efi', ' '.join(self.run_preflight(self.deployed(), missing_binary='ipxe.efi')), 'UEFI clients need ipxe.efi')

    def test_stopped_stack_container_is_reported(self):
        for container in harness.STACK_CONTAINERS:
            self.assertIn(container, ' '.join(self.run_preflight(self.deployed(), stopped_container=container)))

    def test_unhealthy_server_is_reported(self):
        self.assertTrue(any('healthz' in p for p in self.run_preflight(self.deployed(), healthy=False)))

    def test_dry_run_never_starts_a_vm_and_reports_status_in_the_exit_code(self):
        with mock.patch.object(harness, 'preflight', return_value=[]), mock.patch.object(harness, 'start_vm') as start:
            self.assertEqual(harness.main(['--dry-run']), 0)
        with mock.patch.object(harness, 'preflight', return_value=['broken']), mock.patch.object(harness, 'start_vm') as start:
            self.assertEqual(harness.main(['--dry-run']), 1)
        start.assert_not_called()

    def test_unknown_slug_is_rejected(self):
        self.assertEqual(harness.main(['--slug', 'nope']), 1)


class VmTestModuleWiringTests(unittest.TestCase):
    """tests/test_vm_boot.py generates one test per VM and installer; check the wiring without any VM."""

    def load(self, env):
        spec = importlib.util.spec_from_file_location('vm_boot_under_test', REPO_ROOT / 'tests' / 'test_vm_boot.py')
        module = importlib.util.module_from_spec(spec)
        with mock.patch.dict(os.environ, env, clear=False):
            spec.loader.exec_module(module)
        return module

    def run_class(self, module):
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(module.HardwareBootTests)
        return unittest.TextTestRunner(stream=io.StringIO()).run(suite)

    def patch_harness(self, module, test_target_status='PASS'):
        h = module.harness
        original = [{'slug': 'a', 'enabled': True}]
        patches = [
            mock.patch.object(h, 'preflight', return_value=[]),
            mock.patch.object(h, 'get_remote_profiles', return_value=original),
            mock.patch.object(h, 'save_remote_profiles'),
            mock.patch.object(h, 'stop_vm'),
            mock.patch.object(h, 'vm_firmware', side_effect=lambda vmid: 'bios' if vmid == '129' else 'uefi'),  # 129 stands in for the BIOS VM
            mock.patch.object(h, 'reach_menu', return_value=(True, '', [{'stage': 'ipxe-menu'}])),
            mock.patch.object(h, 'test_target', side_effect=lambda vmid, fw, t, p: {'status': test_target_status, 'matched': 'x', 'milestones': 'ok', 'last_ocr': ''}),
        ]
        mocks = [p.start() for p in patches]
        self.addCleanup(lambda: [p.stop() for p in patches])
        return dict(zip(['preflight', 'get', 'save', 'stop', 'fw', 'menu', 'target'], mocks)), original

    def selected_env(self):
        slugs = [t['slug'] for t in harness.TARGETS if t['adapter'] in ('linux-casper', 'archiso')][:3]
        return {'OLLY_PXE_VM_TESTS': '1', 'OLLY_PXE_VM_IDS': '129,131', 'OLLY_PXE_VM_SLUGS': ','.join(slugs)}, slugs

    def test_disabled_by_default(self):
        env = {k: v for k, v in os.environ.items() if k != 'OLLY_PXE_VM_TESTS'}
        with mock.patch.dict(os.environ, env, clear=True):
            module = self.load({})
            result = self.run_class(module)
        self.assertEqual((result.failures, result.errors), ([], []))
        self.assertEqual(len(result.skipped), result.testsRun)

    def test_generates_one_test_per_vm_and_installer_and_skips_uefi_only_on_bios(self):
        env, slugs = self.selected_env()
        module = self.load(env)
        mocks, original = self.patch_harness(module)
        result = self.run_class(module)
        self.assertEqual(result.testsRun, 2 * (1 + len(slugs)) + 1)  # + the firmware-coverage test, skipped because IDs are explicit
        self.assertEqual((result.failures, result.errors), ([], []))
        uefi_only = [t for t in harness.TARGETS if t['slug'] in slugs and 'bios' not in t.get('firmware', harness.FIRMWARES)]
        self.assertEqual(len(result.skipped), len(uefi_only) + 1)
        mocks['save'].assert_called_with(original)

    def run_coverage_test(self, firmware_by_vm):
        env = {k: v for k, v in os.environ.items() if k != 'OLLY_PXE_VM_IDS'}
        env.update({'OLLY_PXE_VM_TESTS': '1', 'OLLY_PXE_VM_SLUGS': harness.TARGETS[0]['slug']})
        with mock.patch.dict(os.environ, env, clear=True):
            module = self.load({})
        self.patch_harness(module)
        with mock.patch.object(module.harness, 'vm_firmware', side_effect=lambda vmid: firmware_by_vm[vmid]):
            suite = unittest.defaultTestLoader.loadTestsFromName('HardwareBootTests.test_both_firmware_types_are_covered', module)
            return unittest.TextTestRunner(stream=io.StringIO()).run(suite)

    def test_two_uefi_vms_do_not_count_as_legacy_bios_coverage(self):
        result = self.run_coverage_test({'129': 'uefi', '131': 'uefi', '132': 'uefi'})
        self.assertEqual(len(result.failures), 1)
        self.assertIn('SeaBIOS', result.failures[0][1])

    def test_one_vm_of_each_firmware_type_satisfies_coverage(self):
        result = self.run_coverage_test({'129': 'uefi', '131': 'uefi', '132': 'bios'})
        self.assertTrue(result.wasSuccessful(), result.failures)

    def test_a_failing_installer_fails_its_test_with_the_ocr_context(self):
        env, _ = self.selected_env()
        module = self.load(env)
        self.patch_harness(module, test_target_status='FAIL')
        result = self.run_class(module)
        self.assertTrue(result.failures)
        self.assertIn('Last OCR', result.failures[0][1])

    def test_failed_preflight_stops_the_run_before_any_vm_is_touched(self):
        env, _ = self.selected_env()
        module = self.load(env)
        mocks, _ = self.patch_harness(module)
        mocks['preflight'].return_value = ['TFTP first-stage binary ipxe.efi is missing']
        result = self.run_class(module)
        self.assertTrue(result.errors)
        mocks['target'].assert_not_called()
        mocks['menu'].assert_not_called()


if __name__ == '__main__':
    unittest.main()
