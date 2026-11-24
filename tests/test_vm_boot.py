"""Hardware boot tests: real VMs on Proxmox, one per firmware type.

Skipped unless OLLY_PXE_VM_TESTS=1, because they take SSH access to the Proxmox host and the PXE host and
minutes per installer. Run them from infra.example.lan (see tests/README.md):

    OLLY_PXE_VM_TESTS=1 OLLY_PXE_PASSWORD=... python3 -m unittest tests.test_vm_boot -v

Environment:
    OLLY_PXE_VM_TESTS=1        enable these tests
    OLLY_PXE_VM_IDS=129,131,132  VM IDs to use (default: all three); firmware comes from each VM's `qm config`.
                               129 and 131 are UEFI (OVMF), 132 is legacy BIOS (SeaBIOS).
    OLLY_PXE_VM_SLUGS=a,b      only these target slugs (default: all)
    OLLY_PXE_USER/PASSWORD     credentials for /api/boots so the server-side boot milestones are checked

Each installer test passes only when the installer appears on screen (OCR) AND the server saw the client
pull the chain. UEFI-only entries are skipped on BIOS VMs.
"""
import importlib.util
import os
import re
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location('vm_harness_runtime', REPO_ROOT / 'scripts' / 'test_vm129_distros.py')
harness = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(harness)

ENABLED = os.environ.get('OLLY_PXE_VM_TESTS') == '1'
VM_IDS = [v.strip() for v in os.environ.get('OLLY_PXE_VM_IDS', harness.DEFAULT_VMIDS).split(',') if v.strip()]
SLUGS = {s.strip() for s in os.environ.get('OLLY_PXE_VM_SLUGS', '').split(',') if s.strip()}
SKIP_REASON = 'hardware boot tests are opt-in: set OLLY_PXE_VM_TESTS=1 (needs SSH to the Proxmox and PXE hosts)'


def _identifier(text):
    return re.sub(r'\W+', '_', text).strip('_')


@unittest.skipUnless(ENABLED, SKIP_REASON)
class HardwareBootTests(unittest.TestCase):
    """One test per (VM, installer) plus one first-stage test per VM, generated below."""

    firmware = {}
    original_profiles = None

    @classmethod
    def setUpClass(cls):
        problems = harness.preflight(VM_IDS, [t for t in harness.TARGETS if not SLUGS or t['slug'] in SLUGS])
        if problems:
            raise AssertionError('preflight failed (run scripts/test_vm129_distros.py --dry-run):\n  ' + '\n  '.join(problems))
        cls.original_profiles = harness.get_remote_profiles()
        # Always leave the PXE host's profiles and the VMs as we found them, even when a test fails.
        cls.addClassCleanup(lambda: harness.save_remote_profiles(cls.original_profiles))
        cls.addClassCleanup(lambda: [harness.stop_vm(v) for v in VM_IDS])
        cls.firmware = {vmid: harness.vm_firmware(vmid) for vmid in VM_IDS}
        if not os.environ.get('OLLY_PXE_PASSWORD'):
            print('NOTE: OLLY_PXE_PASSWORD is not set; installer tests are OCR-only (no server-side milestone check).', file=sys.stderr)

    @unittest.skipIf(os.environ.get('OLLY_PXE_VM_IDS'), 'VM IDs were chosen explicitly')
    def test_both_firmware_types_are_covered(self):
        # Legacy BIOS and UEFI use different first-stage binaries and different iPXE paths; one VM type is not enough.
        self.assertEqual(sorted(set(self.firmware.values())), ['bios', 'uefi'], f'VM firmware by id: {self.firmware}. Add a SeaBIOS VM (qm create ... --bios seabios) and list it in DEFAULT_VMIDS.')

    def first_stage_check(self, vmid):
        firmware = self.firmware[vmid]
        # Every profile enabled, nothing selected: the menu must come up on its own.
        harness.save_remote_profiles([{**p, 'enabled': True} for p in self.original_profiles])
        reached, ocr, events = harness.reach_menu(vmid)
        self.assertTrue(reached, f'{firmware.upper()} VM {vmid} never showed the iPXE menu.\nLast OCR: {ocr[:400]!r}')
        stages = {e['stage'] for e in events}
        if events:
            self.assertIn('ipxe-menu', stages, f'server never served /boot.ipxe to the {firmware.upper()} VM: {sorted(stages)}')

    def installer_check(self, vmid, target):
        firmware = self.firmware[vmid]
        if not harness.target_applies(target, firmware):
            self.skipTest(target.get('firmware_note', f'not supported on {firmware.upper()}'))
        result = harness.test_target(vmid, firmware, target, self.original_profiles)
        self.assertEqual(result['status'], 'PASS', f"{target['name']} on {firmware.upper()} VM {vmid}: matched={result['matched']} milestones={result['milestones']}\nLast OCR: {result['last_ocr']}")


def _add_tests():
    for vmid in VM_IDS:
        setattr(HardwareBootTests, f'test_vm{vmid}_first_stage_reaches_menu', lambda self, v=vmid: self.first_stage_check(v))
        for target in harness.TARGETS:
            if SLUGS and target['slug'] not in SLUGS:
                continue
            setattr(HardwareBootTests, f"test_vm{vmid}_boots_{_identifier(target['slug'])}", lambda self, v=vmid, t=target: self.installer_check(v, t))


_add_tests()


if __name__ == '__main__':
    unittest.main()
