import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests import pxe_compat as pxe

FIXTURES = {
    'pbs': {
        'paths': {'boot/linux26':'boot/linux26','boot/initrd.img':'boot/initrd.img','pbs-installer.squashfs':'pbs-installer.squashfs','.disk/info':'.disk/info'},
        'header': {'volume':'PBS'},
        'files': {'.disk/info':"RELEASE='4.2'\nISORELEASE='1'\nISONAME='proxmox-backup-server'\nPRODUCT='pbs'\nPRODUCTLONG='Proxmox Backup Server'\n"},
    },
    'casper': {
        'paths': {'casper/vmlinuz':'casper/vmlinuz','casper/initrd':'casper/initrd','.disk/info':'.disk/info'},
        'header': {},
        'files': {'.disk/info':'Ubuntu-Server 24.04.4 LTS "Noble Numbat" - Release amd64 (20260210)\n'},
    },
    'windows': {
        'paths': {'sources/boot.wim':'sources/boot.wim','setup.exe':'setup.exe','sources/cversion.ini':'sources/cversion.ini'},
        'header': {'implementation_id':'*Microsoft CDIMAGE UDF::Windows NT'},
        'files': {'sources/cversion.ini':'[HostBuild]\nMinClient=9458.0\nMinServer=9458.0\n'},
    },
    'unknown': {
        'paths': {'images/pxeboot/vmlinuz':'images/pxeboot/vmlinuz'},
        'header': {'volume':'Bazzite-Live'},
        'files': {},
    },
    'bazzite': {
        'paths': {
            'images/pxeboot/vmlinuz': 'images/pxeboot/vmlinuz',
            'images/pxeboot/initrd.img': 'images/pxeboot/initrd.img',
            'LiveOS/squashfs.img': 'LiveOS/squashfs.img',
        },
        'header': {'volume': 'Bazzite-Live'},
        'files': {},
    },
    'fedora44': {
        'paths': {
            'boot/x86_64/loader/linux': 'boot/x86_64/loader/linux',
            'boot/x86_64/loader/initrd': 'boot/x86_64/loader/initrd',
            'liveos/squashfs.img': 'LiveOS/squashfs.img',
        },
        'header': {'volume': 'Fedora-WS-Live-44'},
        'files': {},
    },
    'proxmox_ve': {
        'paths': {'boot/linux26':'boot/linux26','boot/initrd.img':'boot/initrd.img','.disk/info':'.disk/info'},
        'header': {'volume':'PVE'},
        'files': {'.disk/info':"RELEASE='9.2'\nISORELEASE='1'\nISONAME='proxmox-ve'\nPRODUCT='pve'\nPRODUCTLONG='Proxmox VE'\n"},
    },
    'cachyos': {
        'paths': {
            'arch/boot/x86_64/vmlinuz-linux-cachyos': 'arch/boot/x86_64/vmlinuz-linux-cachyos',
            'arch/boot/x86_64/initramfs-linux-cachyos.img': 'arch/boot/x86_64/initramfs-linux-cachyos.img',
            'arch/boot/x86_64/vmlinuz-linux-cachyos-lts': 'arch/boot/x86_64/vmlinuz-linux-cachyos-lts',
            'arch/boot/x86_64/initramfs-linux-cachyos-lts.img': 'arch/boot/x86_64/initramfs-linux-cachyos-lts.img',
            'arch/x86_64/airootfs.sfs': 'arch/x86_64/airootfs.sfs',
            'arch/x86_64/airootfs.sha512': 'arch/x86_64/airootfs.sha512',
            'arch/version': 'arch/version',
            'boot/grub/grub.cfg': 'boot/grub/grub.cfg',
        },
        'header': {'volume': 'COS_202608'},
        'files': {
            'arch/version': '2026.08.09\n',
            'boot/grub/grub.cfg': 'menuentry "CachyOS" {\nlinux /arch/boot/x86_64/vmlinuz-linux-cachyos archisobasedir=arch archisosearchuuid=2026-08-09-15-47-03-00 cow_spacesize=10G copytoram=auto module_blacklist=pcspkr i915.modeset=1 amdgpu.modeset=1 nvme_load=yes\ninitrd /arch/boot/x86_64/initramfs-linux-cachyos.img\n}\n',
        },
    },
}


def detect(fixture):
    f = FIXTURES[fixture]
    scripts = {'pbs': {'init': 'image="/proxmox.iso"\nif [ -f $image ]; then\n mount -t iso9660 -o loop,ro $image /mnt\nfi'}, 'casper': {'scripts/casper': 'iso-url=*.iso)\n export URL="${x#iso-url=}" ;;\nwget "${URL}" -O "${target}"\nmount -o ro "${target}" /mnt'}}
    return pxe.detect_meta(f['paths'], f['header'], lambda internal: f['files'].get(internal), scripts.get(fixture))


class DetectTests(unittest.TestCase):
    def test_pbs_native_injection(self):
        m = detect('pbs')
        self.assertEqual(m['adapter'], 'pbs-native')
        self.assertTrue(m['injection'])
        self.assertEqual(m['os'], 'Proxmox Backup Server')
        self.assertEqual(m['version'], '4.2-1')
        self.assertEqual(m['source'], '.disk/info')
        self.assertEqual(m['confidence'], 'high')

    def test_pve_requires_layout_and_contract(self):
        f = FIXTURES['proxmox_ve']
        paths = dict(f['paths'], **{'pve-installer.squashfs': 'pve-installer.squashfs', 'pve-base.squashfs': 'pve-base.squashfs'})
        scripts = {'init': '[ -f /proxmox.iso ]\nmount -o loop /proxmox.iso /mnt'}
        for content, expected in (({}, 'generic-iso'), (scripts, 'pve-native')):
            m = pxe.detect_meta(paths, f['header'], f['files'].get, content)
            self.assertEqual(m['adapter'], expected)
        self.assertEqual(m['adapter_status'], 'supported-static')
        self.assertIn('Not hardware-verified', m['boot_verification'])
        self.assertTrue(m['injection'])
        paths.pop('pve-base.squashfs')
        self.assertEqual(pxe.detect_meta(paths, {}, lambda _: None, scripts)['adapter'], 'generic-iso')

    def test_casper_no_injection(self):
        m = detect('casper')
        self.assertEqual(m['adapter'], 'linux-casper')
        self.assertFalse(m['injection'])
        self.assertEqual(m['os'], 'Ubuntu Server')
        self.assertEqual(m['version'], '24.04.4 LTS')
        self.assertEqual(m['codename'], 'Noble Numbat')
        self.assertEqual(m['arch'], 'amd64')

    def test_windows_no_injection(self):
        m = detect('windows')
        self.assertEqual(m['adapter'], 'windows')
        self.assertFalse(m['injection'])
        self.assertEqual(m['os'], 'Windows')
        self.assertEqual(m['version'], 'unknown')
        self.assertEqual(m['minimum_client_version'], '9458.0')
        self.assertEqual(m['confidence'], 'low')

    def test_bazzite_dracut_cifs_adapter(self):
        m = detect('bazzite')
        self.assertEqual(m['adapter'], 'dracut-cifs')
        self.assertEqual(m['adapter_status'], 'supported-static')
        self.assertFalse(m['injection'])
        self.assertEqual(m['injection_state'], 'not-required')
        self.assertEqual(m['os'], 'Bazzite')
        self.assertEqual(m['version'], 'rolling release')
        self.assertEqual(m['source'], 'volume-label')
        self.assertEqual(m['confidence'], 'medium')

    def test_fedora44_dracut_cifs_adapter(self):
        m = detect('fedora44')
        self.assertEqual(m['adapter'], 'dracut-cifs')
        self.assertEqual(m['adapter_status'], 'supported-static')
        self.assertFalse(m['injection'])
        self.assertEqual(m['injection_state'], 'not-required')
        self.assertEqual(m['os'], 'Fedora')
        self.assertEqual(m['version'], '44')
        self.assertEqual(m['source'], 'volume-label')
        self.assertEqual(m['confidence'], 'medium')

    def test_cachyos_archiso_adapter(self):
        m = detect('cachyos')
        self.assertEqual(m['adapter'], 'archiso-nbd')
        self.assertEqual(m['adapter_status'], 'supported-static')
        self.assertFalse(m['injection'])
        self.assertEqual(m['injection_state'], 'not-required')
        self.assertEqual(m['os'], 'CachyOS')
        self.assertEqual(m['version'], '2026.08.09')
        self.assertEqual(m['archisobasedir'], 'arch')
        self.assertEqual(m['boot_args'], 'cow_spacesize=10G copytoram=auto module_blacklist=pcspkr i915.modeset=1 amdgpu.modeset=1 nvme_load=yes')
        self.assertTrue(any('airootfs' in ev for ev in m['evidence']))

    def test_unknown_volume_label_falls_back_to_generic(self):
        m = detect('unknown')
        self.assertEqual(m['adapter'], 'generic-iso')
        self.assertEqual(m['adapter_status'], 'candidate-needs-validation')
        self.assertIsNone(m['injection'])
        self.assertEqual(m['injection_state'], 'undetermined')
        self.assertEqual(m['os'], 'Bazzite')
        self.assertEqual(m['version'], 'rolling release')
        self.assertEqual(m['source'], 'volume-label')
        self.assertEqual(m['confidence'], 'medium')

    def test_proxmox_ve_not_pbs(self):
        m = detect('proxmox_ve')
        self.assertEqual(m['adapter'], 'generic-iso')
        self.assertIsNone(m['injection'])
        self.assertEqual(m['injection_state'], 'undetermined')
        self.assertEqual(m['os'], 'Proxmox VE')
        self.assertEqual(m['version'], '9.2-1')


class ClonezillaTests(unittest.TestCase):
    def setUp(self):
        self.paths = {n: n for n in ('live/vmlinuz', 'live/initrd.img', 'live/filesystem.squashfs', 'live/clonezilla-live-version', 'syslinux/isolinux.cfg')}
        self.config = 'label Clonezilla live\n MENU DEFAULT\n kernel /live/vmlinuz\n append initrd=/live/initrd.img boot=live union=overlay noswap ocs_live_run="ocs-live-general" ocs_live_extra_param="" ocs_live_batch="no"\n'
        self.scripts = {'scripts/live': '. /usr/bin/live-boot', 'usr/bin/live-boot': 'for _COMPONENT in /lib/live/boot/????-*'}
        self.scripts.update({'usr/lib/live/boot/' + name: text for name, text in {
            '9990-cmdline-old': 'fetch=*)\nFETCH="${_PARAMETER#fetch=}"',
            '9990-main.sh': '"${FETCH}"\ndo_netmount',
            '9990-netboot.sh': '"${FETCH}"\ndo_httpmount',
            '9990-mount-http.sh': 'for webfile in HTTPFS FTPFS FETCH\niso|squashfs|tgz|tar)\ndest="${mountpoint}/${LIVE_MEDIA_PATH}"\nwget "${url}" -O "${dest}/$(basename ${url})"',
        }.items()})

    def detect(self):
        return pxe.detect_meta(self.paths, {}, lambda _: self.config, self.scripts)

    def test_fetch_adapter_and_script(self):
        m = self.detect()
        self.assertEqual(m['adapter'], 'clonezilla-live')
        self.assertFalse(m['injection'])
        script = pxe.boot_script({'kind': m['adapter'], 'slug': 'clonezilla', 'args': m['boot_args']})
        self.assertIn('initrd=initrd.magic', script)
        self.assertNotIn('ip=dhcp', script)
        self.assertIn('fetch=http://', script)
        self.assertIn('/live/clonezilla/filesystem.squashfs', script)
        self.assertIn('ocs_live_batch="no"', script)
        self.assertNotIn('initrd=/live/', script)
        self.assertNotIn('/isos/', script)

    def test_kms_args_from_iso_preferred(self):
        self.config += self.config.replace('label Clonezilla live', 'label Clonezilla live KMS').replace(' MENU DEFAULT\n', '').replace('union=overlay', 'union=overlay vga=791')
        self.assertIn('vga=791', self.detect()['boot_args'])

    def test_missing_contract_falls_back_to_generic(self):
        for name in list(self.scripts):
            value = self.scripts.pop(name)
            self.assertEqual(self.detect()['adapter'], 'generic-iso')
            self.scripts[name] = value
        self.paths.pop('live/filesystem.squashfs')
        self.assertEqual(self.detect()['adapter'], 'generic-iso')

    def test_unsafe_or_unattended_args(self):
        for suffix in (' ocs_prerun="poweroff"', ' fetch=http://other', ' ; reboot', ' ${cmd}'):
            with self.subTest(suffix=suffix):
                self.assertIsNone(pxe.clonezilla_args(self.paths, lambda _, s=suffix: self.config.rstrip() + s))
        self.config = self.config.replace('ocs_live_batch="no"', 'ocs_live_batch="yes"')
        self.assertEqual(self.detect()['adapter'], 'generic-iso')

    def test_import_extracts_only_live_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'clonezilla.iso').touch()
            with mock.patch.multiple(pxe, ISOS=root, BOOT=root/'boot', PROFILES=root/'profiles.json', METADATA=root/'metadata.json'), mock.patch.object(pxe, 'inspect_iso', return_value=(self.detect(), self.paths)), mock.patch.object(pxe, 'extract_one') as extract:
                profile = pxe.deploy_iso('clonezilla.iso')
                self.assertEqual(profile['kind'], 'clonezilla-live')
                self.assertEqual([call.args[1] for call in extract.call_args_list], ['live/vmlinuz', 'live/initrd.img', 'live/filesystem.squashfs'])
                self.assertEqual(profile['args'], self.detect()['boot_args'])


class GenericIsoTests(unittest.TestCase):
    def test_boot_script_sanboots_the_iso(self):
        script = pxe.boot_script({'kind': 'generic-iso', 'slug': 'bazzite', 'filename': 'bazzite-live.iso'})
        self.assertIn(f'sanboot http://{pxe.HOST}:{pxe.PORT}/isos/bazzite-live.iso', script)
        self.assertNotIn('/bootfiles/', script)

    def test_import_registers_without_extraction(self):
        meta = {'adapter': 'generic-iso', 'adapter_status': 'candidate-needs-validation', 'injection_state': 'undetermined', 'injection': None}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'bazzite.iso').touch()
            with mock.patch.multiple(pxe, ISOS=root, BOOT=root/'boot', PROFILES=root/'profiles.json', METADATA=root/'metadata.json'), mock.patch.object(pxe, 'inspect_iso', return_value=(meta, {'images/pxeboot/vmlinuz': 'images/pxeboot/vmlinuz'})), mock.patch.object(pxe, 'extract_one') as extract:
                profile = pxe.deploy_iso('bazzite.iso')
                self.assertEqual(profile['kind'], 'generic-iso')
                extract.assert_not_called()


class BootRecordTests(unittest.TestCase):
    def _iso(self, path, torito=True):
        data = bytearray(18 * pxe.ISO_SECTOR)
        data[16*pxe.ISO_SECTOR] = 1
        data[16*pxe.ISO_SECTOR+1:16*pxe.ISO_SECTOR+6] = b'CD001'
        if torito:
            data[17*pxe.ISO_SECTOR] = 0
            data[17*pxe.ISO_SECTOR+1:17*pxe.ISO_SECTOR+6] = b'CD001'
            data[17*pxe.ISO_SECTOR+7:17*pxe.ISO_SECTOR+30] = b'EL TORITO SPECIFICATION'
        path.write_bytes(bytes(data))

    def test_el_torito_detects_boot_record(self):
        with tempfile.TemporaryDirectory() as directory:
            good = Path(directory)/'good.iso'; self._iso(good, True)
            bad = Path(directory)/'bad.iso'; self._iso(bad, False)
            self.assertTrue(pxe.el_torito(good))
            self.assertFalse(pxe.el_torito(bad))
            self.assertFalse(pxe.el_torito(Path(directory)/'missing.iso'))

    def test_apply_boot_record_promotes_only_generic(self):
        with tempfile.TemporaryDirectory() as directory:
            good = Path(directory)/'good.iso'; self._iso(good, True)
            generic = {'adapter': 'generic-iso', 'adapter_status': 'candidate-needs-validation', 'evidence': []}
            pxe.apply_boot_record(generic, good)
            self.assertEqual(generic['adapter_status'], 'supported-static')
            self.assertTrue(any('El Torito' in e for e in generic['evidence']))
            casper = {'adapter': 'linux-casper', 'adapter_status': 'supported-static', 'evidence': []}
            pxe.apply_boot_record(casper, good)
            self.assertEqual(casper['adapter_status'], 'supported-static')
            self.assertEqual(casper['evidence'], [])


class MetadataLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.isos = base / 'isos'
        self.isos.mkdir()
        (self.isos / 'pbs.iso').write_bytes(b'x')
        pxe.ISOS = self.isos
        pxe.PROFILES = base / 'profiles.json'
        pxe.METADATA = base / 'metadata.json'
        pxe.ROOT = base
        pxe.BOOT = base / 'bootfiles'
        pxe.WINDOWS = base / 'windows'
        fixture = FIXTURES['pbs']
        self.patchers = [
            mock.patch.object(pxe, 'iso_scan', return_value=(fixture['paths'], fixture['header'])),
            mock.patch.object(pxe, 'iso_read', side_effect=lambda iso, internal: fixture['files'].get(internal)),
            mock.patch.object(pxe, 'bounded_run', return_value=b''),
            mock.patch.object(pxe, 'initrd_scripts', return_value={'init': '[ -f /proxmox.iso ]\nmount -o loop /proxmox.iso /mnt'}),
        ]
        for p in self.patchers:
            p.start()

    def tearDown(self):
        for p in self.patchers:
            p.stop()
        self.tmp.cleanup()

    def test_scan_persists_metadata(self):
        pxe.scan_iso('pbs.iso')
        meta = pxe.metadata()
        self.assertEqual(meta['pbs.iso']['os'], 'Proxmox Backup Server')
        self.assertEqual(meta['pbs.iso']['adapter'], 'pbs-native')

    def test_rename_moves_metadata(self):
        pxe.scan_iso('pbs.iso')
        pxe.rename_iso('pbs.iso', 'pbs2.iso')
        meta = pxe.metadata()
        self.assertNotIn('pbs.iso', meta)
        self.assertEqual(meta['pbs2.iso']['version'], '4.2-1')
        self.assertTrue((self.isos / 'pbs2.iso').exists())

    def test_delete_drops_metadata(self):
        pxe.scan_iso('pbs.iso')
        pxe.remove_iso('pbs.iso')
        self.assertNotIn('pbs.iso', pxe.metadata())
        self.assertFalse((self.isos / 'pbs.iso').exists())

    def test_undeploy_keeps_iso_and_metadata(self):
        pxe.scan_iso('pbs.iso')
        pxe.save([{'slug': 'pbs', 'filename': 'pbs.iso', 'kind': 'pbs-native', 'title': 'pbs', 'enabled': True}])
        pxe.undeploy_iso('pbs.iso')
        self.assertEqual(pxe.profiles(), [])
        self.assertTrue((self.isos / 'pbs.iso').exists())
        self.assertIn('pbs.iso', pxe.metadata())


class CapabilitySafetyTests(unittest.TestCase):
    def cpio(self, name, content=b'', mode=0o100755, nlink=1):
        fields = [0, mode, 0, 0, nlink, 0, len(content), 0, 0, 0, 0, len(name.encode())+1, 0]
        data = b'070701' + ''.join(f'{v:08x}' for v in fields).encode() + name.encode() + b'\0'
        data += b'\0' * (-len(data) % 4)
        data += content
        return data + b'\0' * (-len(data) % 4)

    def test_non_pbs_embedded_candidate(self):
        scripts = pxe.initrd_scripts(self.cpio('init', b'[ -f /proxmox.iso ]\nmount -o loop /proxmox.iso /mnt'))
        m = pxe.detect_meta({}, {'volume': 'Renamed Linux'}, lambda _: None, scripts)
        self.assertTrue(m['injection'])
        self.assertEqual(m['adapter'], 'generic-iso')
        self.assertEqual(m['adapter_status'], 'candidate-needs-validation')

    def test_title_and_keywords_not_enough(self):
        for scripts in ({}, {'init': 'echo /proxmox.iso\n# mount /proxmox.iso /mnt'}):
            m = pxe.detect_meta(FIXTURES['pbs']['paths'], {'volume': 'Proxmox'}, lambda _: None, scripts)
            self.assertIsNone(m['injection'])
            self.assertEqual(m['adapter'], 'generic-iso')

    def test_symlink_and_hardlink_not_scripts(self):
        for mode, nlink in ((0o120777, 1), (0o100755, 2)):
            self.assertEqual(pxe.initrd_scripts(self.cpio('init', b'/proxmox.iso', mode, nlink)), {})

    def test_traversal_and_oversized_scripts(self):
        for data in (self.cpio('../init'), self.cpio('/init'), self.cpio('init', b'x'*(256*1024+1)), self.cpio('init')[:-2]):
            with self.assertRaises(ValueError): pxe.initrd_scripts(data)

    @unittest.skipUnless(shutil.which('prlimit'), 'bounded_run relies on Linux prlimit')
    def test_output_and_time_limits(self):
        import sys
        with self.assertRaises(ValueError):
            pxe.bounded_run([sys.executable, '-c', 'print("x"*10000)'], 100)
        with self.assertRaises(ValueError):
            pxe.bounded_run([sys.executable, '-c', 'import time; time.sleep(2)'], 100, 0.05)
        self.assertEqual(len(pxe.bounded_run([sys.executable, '-c', 'print("x"*10000)'], 100, prefix=True)), 100)

    def test_unknown_compression(self):
        with self.assertRaises(ValueError): pxe.initrd_scripts(b'unsupported')

    def test_render_escapes_evidence(self):
        with mock.patch.object(pxe, 'metadata', return_value={'x': {'injection_state': 'undetermined', 'evidence': ['<script>']}}):
            cell = pxe.boot_cell('x', None)
            self.assertIn('&lt;script&gt;', cell)
            self.assertIn('undetermined', cell)

    def test_render_merges_evidence_into_one_disclosure(self):
        meta = {'injection_state': 'undetermined', 'evidence': ['<script>', 'scripts/casper: iso-url parser'], 'inspection_notes': ['limit']}
        with mock.patch.object(pxe, 'metadata', return_value={'x': meta}):
            cell = pxe.boot_cell('x', None)
        self.assertEqual(cell.count('<th scope="row">Evidence</th>'), 1)
        self.assertIn('2 detection cues, 1 inspection note', cell)
        self.assertIn('<details class=evidence>', cell)
        self.assertNotIn('<th scope="row">Inspection limit</th>', cell)


class WindowsIdentityTests(unittest.TestCase):
    WINDOWS_PATHS: ClassVar[dict[str, str]] = {'sources/boot.wim': 'sources/boot.wim', 'setup.exe': 'setup.exe', 'sources/cversion.ini': 'sources/cversion.ini'}
    HEADER: ClassVar[dict[str, dict[str, int]]] = {'sizes': {'sources/boot.wim': 601638083}}
    CVERSION = '[HostBuild]\nMinClient=9458.0\n'

    def detect(self, windows, filename, paths=None, header=None):
        paths = paths or self.WINDOWS_PATHS
        header = header if header is not None else self.HEADER
        return pxe.detect_meta(paths, header, lambda internal: self.CVERSION if internal == 'sources/cversion.ini' else None, {}, [], windows=windows, filename=filename)

    def test_release_from_filename_hint_with_provenance(self):
        win = {'major': 10, 'minor': 0, 'build': 26100, 'spbuild': 6584, 'arch': 'amd64', 'build_source': 'boot.wim XML', 'editions': 11, 'editions_source': 'sources/install.wim header'}
        m = self.detect(win, 'Win11_25H2_EnglishInternational_x64.iso')
        self.assertEqual(m['os'], 'Windows 11')
        self.assertEqual(m['version'], '25H2')
        self.assertEqual(m['version_source'], 'filename-hint')
        self.assertEqual(m['version_confidence'], 'low')
        self.assertEqual(m['build'], 26100)
        self.assertEqual(m['build_source'], 'boot.wim XML')
        self.assertEqual(m['editions'], 11)
        self.assertEqual(m['arch'], 'amd64')
        self.assertEqual(m['minimum_client_version'], '9458.0')
        self.assertEqual(m['confidence'], 'medium')
        self.assertEqual(m['boot_wim_size'], 573)

    def test_build_not_mapped_to_release(self):
        win = {'major': 10, 'minor': 0, 'build': 26100, 'build_source': 'boot.wim XML'}
        m = self.detect(win, 'Win11_25H2_EnglishInternational_x64.iso')
        self.assertEqual(m['build'], 26100)
        self.assertEqual(m['version'], '25H2')
        self.assertEqual(m['version_source'], 'filename-hint')
        self.assertNotIn('24H2', m['version'])

    def test_build_only_without_hint(self):
        win = {'major': 10, 'minor': 0, 'build': 26100, 'build_source': 'boot.wim XML'}
        m = self.detect(win, 'windows.iso')
        self.assertEqual(m['os'], 'Windows 11')
        self.assertEqual(m['version'], 'build 26100')
        self.assertEqual(m['version_source'], 'boot.wim XML')
        self.assertEqual(m['version_confidence'], 'medium')

    def test_windows_10_build(self):
        win = {'major': 10, 'minor': 0, 'build': 19045, 'build_source': 'boot.wim XML'}
        m = self.detect(win, 'Win10_22H2_English_x64.iso')
        self.assertEqual(m['os'], 'Windows 10')
        self.assertEqual(m['version'], '22H2')
        self.assertEqual(m['build'], 19045)

    def test_windows_7_build(self):
        win = {'major': 6, 'minor': 1, 'build': 7601, 'spbuild': 0, 'build_source': 'boot.wim XML'}
        m = self.detect(win, 'Win7_Pro_SP1_x64.iso')
        self.assertEqual(m['os'], 'Windows 7')
        self.assertEqual(m['build'], 7601)

    def test_family_from_filename_when_no_build(self):
        m = self.detect(None, 'Win11_25H2_EnglishInternational_x64.iso')
        self.assertEqual(m['os'], 'Windows 11')
        self.assertEqual(m['version'], '25H2')
        self.assertEqual(m['source'], 'filename-hint')
        self.assertEqual(m['confidence'], 'low')

    def test_min_client_is_not_build(self):
        win = {'major': 10, 'minor': 0, 'build': 26100, 'build_source': 'boot.wim XML'}
        m = self.detect(win, 'windows.iso')
        self.assertEqual(m['minimum_client_version'], '9458.0')
        self.assertNotEqual(m['minimum_client_version'], str(m['build']))

    def test_filename_hint_parsing(self):
        self.assertEqual(pxe.filename_hint('Win11_25H2_EnglishInternational_x64.iso'), {'release': '25H2', 'family': 'Windows 11'})
        self.assertEqual(pxe.filename_hint('windows-10-22h2-x64.iso'), {'release': '22H2', 'family': 'Windows 10'})
        self.assertEqual(pxe.filename_hint('Win7.iso'), {'family': 'Windows 7'})
        self.assertEqual(pxe.filename_hint('ubuntu.iso'), {})

    def test_windows_xml_parsing(self):
        xml = '<WIM><IMAGE><WINDOWS><ARCH>9</ARCH><PRODUCTNAME>Win</PRODUCTNAME><EDITIONID>Core</EDITIONID><INSTALLATIONTYPE>Client</INSTALLATIONTYPE><VERSION><MAJOR>10</MAJOR><MINOR>0</MINOR><BUILD>26100</BUILD><SPBUILD>6584</SPBUILD></VERSION></WINDOWS></IMAGE></WIM>'
        w = pxe._parse_windows_xml(xml)
        self.assertEqual(w['build'], 26100)
        self.assertEqual(w['arch'], 'amd64')
        self.assertEqual(w['install_type'], 'Client')

    def test_windows_image_meta_uses_boot_wim_and_edition_count(self):
        with mock.patch.object(pxe, 'wim_info', side_effect=lambda iso, member, cap=pxe.WIM_XML_CAP: (('<WIM><IMAGE><WINDOWS><ARCH>9</ARCH><VERSION><MAJOR>10</MAJOR><MINOR>0</MINOR><BUILD>26100</BUILD><SPBUILD>6584</SPBUILD></VERSION></WINDOWS></IMAGE></WIM>' if 'boot' in member else None), {'images': 11, 'xml_offset': 6875489100, 'xml_size': 29716})):
            info = pxe.windows_image_meta('win.iso', {'sources/boot.wim': 'sources/boot.wim', 'sources/install.wim': 'sources/install.wim'})
        self.assertEqual(info['build'], 26100)
        self.assertEqual(info['build_source'], 'boot.wim XML')
        self.assertEqual(info['editions'], 11)
        self.assertTrue(any('install.wim' in n for n in info['notes']))


class BazziteIdentityTests(unittest.TestCase):
    def test_rolling_release_when_no_numbered_version(self):
        m = pxe.detect_meta({'images/pxeboot/vmlinuz': 'images/pxeboot/vmlinuz'}, {'volume': 'Bazzite-Live'}, lambda _: None)
        self.assertEqual(m['os'], 'Bazzite')
        self.assertEqual(m['version'], 'rolling release')
        self.assertEqual(m['source'], 'volume-label')

    def test_numbered_release_preserved(self):
        m = pxe.detect_meta({}, {'volume': 'Bazzite'}, lambda _: None)
        self.assertEqual(m['version'], 'rolling release')

    def test_bazzite_release_helper(self):
        self.assertEqual(pxe._bazzite_release('unknown'), 'rolling release')
        self.assertEqual(pxe._bazzite_release('41'), '41')
        self.assertEqual(pxe._bazzite_release('stable'), 'rolling release')

    def test_os_label_renders_rolling(self):
        self.assertIn('Bazzite', pxe.os_label({'os': 'Bazzite', 'version': 'rolling release'}))
        self.assertIn('(rolling release)', pxe.os_label({'os': 'Bazzite', 'version': 'rolling release'}))

    def test_os_release_reader(self):
        self.assertEqual(pxe._os_release('NAME="Bazzite"\nVERSION_ID=41\n'), {'NAME': 'Bazzite', 'VERSION_ID': '41'})


class VersionDetectionTests(unittest.TestCase):
    def test_volume_identity(self):
        self.assertEqual(pxe._volume_identity('alpine-std 3.20.9 x86_64'), ('Alpine Linux', '3.20.9'))
        self.assertEqual(pxe._volume_identity('ARCH_202609'), ('Arch Linux', '202609'))
        self.assertEqual(pxe._volume_identity('Debian 13.7.0 amd64 n'), ('Debian', '13.7.0'))
        self.assertEqual(pxe._volume_identity('CorePure64'), ('Tiny Core Linux', None))
        self.assertIsNone(pxe._volume_identity('PVE'))

    def test_arch_version_marker(self):
        m = pxe.detect_meta({'arch/version': 'arch/version'}, {}, lambda i: '2026.09.01' if i == 'arch/version' else None)
        self.assertEqual(m['os'], 'Arch Linux')
        self.assertEqual(m['version'], '2026.09.01')
        self.assertEqual(m['source'], 'arch/version')
        self.assertEqual(m['confidence'], 'high')

    def test_alpine_release_marker(self):
        m = pxe.detect_meta({'.alpine-release': '.alpine-release'}, {}, lambda i: 'alpine-standard-3.20.9 240618\n')
        self.assertEqual(m['os'], 'Alpine Linux')
        self.assertEqual(m['version'], '3.20.9')
        self.assertEqual(m['source'], '.alpine-release')

    def test_tinycore_version_from_filename(self):
        m = pxe.detect_meta({'boot/vmlinuz64': 'boot/vmlinuz64'}, {'volume': 'CorePure64'}, lambda _: None, filename='CorePure64-16.2.iso')
        self.assertEqual(m['os'], 'Tiny Core Linux')
        self.assertEqual(m['version'], '16.2')

    def test_debian_netinst_detection(self):
        paths = {
            'install.amd/vmlinuz': 'install.amd/vmlinuz',
            'install.amd/initrd.gz': 'install.amd/initrd.gz',
            '.disk/info': '.disk/info',
        }
        info = 'Debian GNU/Linux 13.7.0 "Trixie" - Official amd64 NETINST with firmware 20261105-12:00'
        m = pxe.detect_meta(paths, {}, lambda i: info if i == '.disk/info' else None)
        self.assertEqual(m['adapter'], 'debian-installer')
        self.assertEqual(m['os'], 'Debian')
        self.assertEqual(m['version'], '13.7.0')
        self.assertEqual(m['adapter_status'], 'supported-static')

    def test_volume_label_reads_pvd(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'x.iso'
            data = bytearray(17 * pxe.ISO_SECTOR)
            data[16*pxe.ISO_SECTOR] = 1
            data[16*pxe.ISO_SECTOR+1:16*pxe.ISO_SECTOR+6] = b'CD001'
            data[16*pxe.ISO_SECTOR+40:16*pxe.ISO_SECTOR+72] = b'My-Label'.ljust(32)
            path.write_bytes(bytes(data))
            self.assertEqual(pxe.volume_label(path), 'My-Label')
            self.assertEqual(pxe.volume_label(Path(directory) / 'missing.iso'), '')


class IsoLabelTests(unittest.TestCase):
    def test_arch_from_metadata(self):
        self.assertEqual(pxe.iso_labels({'os': 'Debian', 'arch': 'amd64'}, 'debian.iso')['arch'], 'amd64')

    def test_arch_fallback_from_filename_and_volume(self):
        self.assertEqual(pxe.iso_labels({'volume': 'HBCD_PE_x64'}, 'HBCD_PE_x64.iso')['arch'], 'amd64')
        self.assertEqual(pxe.iso_labels({'volume': 'DBAN'}, 'dban-2.3.0_i586.iso')['arch'], 'x86')
        self.assertEqual(pxe.iso_labels({'volume': 'Bazzite-Live'}, 'bazzite-x86_64-stable.iso')['arch'], 'amd64')

    def test_firmware_archiso_nbd_is_uefi_only(self):
        self.assertEqual(pxe.iso_labels({}, 'x.iso', {'kind': 'archiso-nbd'})['firmware'], 'UEFI only')
        self.assertEqual(pxe.iso_labels({'adapter': 'archiso'}, 'x.iso')['firmware'], 'BIOS + UEFI')

    def test_base_distro(self):
        self.assertEqual(pxe.iso_labels({'os': 'CachyOS'})['distro'], 'Arch')
        self.assertEqual(pxe.iso_labels({'os': 'Bazzite'})['distro'], 'Fedora')
        self.assertEqual(pxe.iso_labels({'os': 'Arch Linux'})['distro'], 'Arch')

    def test_menu_label(self):
        m = {'os': 'CachyOS', 'arch': 'amd64', 'volume': 'COS_202608'}
        p = {'title': 'CachyOS Desktop', 'filename': 'cachyos.iso', 'kind': 'archiso'}
        self.assertEqual(pxe.menu_label(p, m), ' [BIOS + UEFI | amd64 | Arch]')
        self.assertEqual(pxe.menu_label(p, None), '')

    def test_meta_cell_renders_chips(self):
        m = {'os': 'Bazzite', 'volume': 'Bazzite-Live', 'adapter': 'dracut-cifs', 'arch': None}
        with mock.patch.object(pxe, 'metadata', return_value={'bazzite-x86_64.iso': m}):
            cell = pxe.meta_cell('bazzite-x86_64.iso', {'kind': 'dracut-cifs'})
        self.assertIn('BIOS + UEFI', cell)
        self.assertIn('amd64', cell)
        self.assertIn('Fedora', cell)
        self.assertNotIn('None', cell)

class LabelEscapingTests(unittest.TestCase):
    def test_os_label_escapes_hostile_text(self):
        label = pxe.os_label({'os': '<script>bad</script>', 'version': None})
        self.assertNotIn('<script>', label)
        self.assertIn('&lt;script&gt;', label)

    def test_filename_hint_tag_escaped(self):
        m = {'os': 'Windows 11', 'version': '25H2', 'version_source': 'filename-hint'}
        label = pxe.os_label(m)
        self.assertIn('filename hint', label)
        self.assertIn('25H2', label)

    def test_boot_cell_plain_language(self):
        meta = {'adapter': 'windows', 'adapter_status': 'supported-static', 'boot_wim_size': 573, 'injection_state': 'not-required'}
        with mock.patch.object(pxe, 'metadata', return_value={'x.iso': meta}):
            cell = pxe.boot_cell('x.iso', {'kind': 'windows', 'enabled': True})
        self.assertIn('Ready to boot', cell)
        self.assertIn('Technical details', cell)
        self.assertIn('boot-method', cell)
        self.assertIn('Loads installation media into memory', cell)

    def test_boot_cell_needs_testing_and_not_supported(self):
        with mock.patch.object(pxe, 'metadata', return_value={'a.iso': {'adapter': 'unsupported', 'adapter_status': 'undetermined'}}):
            self.assertIn('Not supported yet', pxe.boot_cell('a.iso', {'kind': 'unsupported'}))
        with mock.patch.object(pxe, 'metadata', return_value={'b.iso': {'adapter': 'unsupported', 'adapter_status': 'candidate-needs-validation'}}):
            self.assertIn('Needs testing', pxe.boot_cell('b.iso', {'kind': 'unsupported'}))
        with mock.patch.object(pxe, 'metadata', return_value={'c.iso': {'adapter': 'unsupported', 'adapter_status': 'undetermined'}}):
            self.assertIn('Not deployed', pxe.boot_cell('c.iso', None))


class ActivityLogTests(unittest.TestCase):
    def test_event_logs_message_with_filename(self):
        with mock.patch.object(pxe.LOG, 'info') as info:
            pxe.event('did a thing', 'x.iso')
        info.assert_called_once_with('%s: %s', 'x.iso', 'did a thing')


class FetchUrlTests(unittest.TestCase):
    def test_fetch_downloads_then_scans(self):
        import http.server
        import tempfile
        import threading as th
        from pathlib import Path

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = b'ISO-DATA'
                self.send_response(200); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
            def log_message(self, *args): pass

        with tempfile.TemporaryDirectory() as directory:
            isos = Path(directory)
            server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
            thread = th.Thread(target=server.serve_forever, daemon=True); thread.start()
            try:
                with mock.patch.object(pxe, 'ISOS', isos), mock.patch.object(pxe, 'iso_names', return_value=[]), mock.patch.object(pxe, '_blocked_address', return_value=False), mock.patch.object(pxe, '_address_blocked', return_value=False), mock.patch.object(pxe, 'kick_scan') as scan:
                    name = pxe.fetch_url(f'http://127.0.0.1:{server.server_port}/ubuntu.iso')
                self.assertEqual(name, 'ubuntu.iso')
                self.assertEqual((isos/'ubuntu.iso').read_bytes(), b'ISO-DATA')
                scan.assert_called_once_with('ubuntu.iso')
            finally:
                server.shutdown(); thread.join(); server.server_close()

    def test_kick_scan_transitions_after_download(self):
        with mock.patch.object(pxe.threading, 'Thread') as mock_thread:
            # 1. When task is in "Download complete, queuing scan...", kick_scan starts thread
            pxe.TASKS['test.iso'] = {'state': 'working', 'message': 'Download complete, queuing scan...', 'progress': 100}
            pxe.kick_scan('test.iso')
            mock_thread.assert_called_once_with(target=pxe.scan_worker, args=('test.iso',), daemon=True)
            self.assertEqual(pxe.TASKS['test.iso']['message'], 'Queued scan')

            # 2. When task is already working (e.g. Queued scan or scanning), kick_scan does not re-trigger
            mock_thread.reset_mock()
            pxe.kick_scan('test.iso')
            mock_thread.assert_not_called()

            # 3. When force=True, kick_scan triggers regardless of working state
            pxe.kick_scan('test.iso', force=True)
            mock_thread.assert_called_once_with(target=pxe.scan_worker, args=('test.iso',), daemon=True)

    def test_task_download_logging_level(self):
        with mock.patch.object(pxe.LOG, 'debug') as mock_debug, mock.patch.object(pxe.LOG, 'info') as mock_info:
            pxe.task('test.iso', 'working', 'Downloading: 10 / 100 MiB (10%)', 10)
            mock_debug.assert_called_once()
            mock_info.assert_not_called()

            mock_debug.reset_mock()
            mock_info.reset_mock()
            pxe.task('test.iso', 'working', 'Inspecting ISO layout...', 5)
            mock_info.assert_called_once()
            mock_debug.assert_not_called()

    def test_fetch_rejects_bad_urls(self):
        for url in ('file:///tmp/x.iso', 'ftp://host/x.iso', 'http://host/notiso', ''):
            with self.subTest(url=url), mock.patch.object(pxe, 'iso_names', return_value=[]), self.assertRaises(ValueError):
                pxe.fetch_url(url)

    def test_fetch_blocks_loopback_and_link_local(self):
        for url in ('http://127.0.0.1/x.iso', 'http://169.254.169.254/meta.iso', 'http://[::1]/x.iso'):
            with self.subTest(url=url), mock.patch.object(pxe, 'iso_names', return_value=[]), self.assertRaises(ValueError):
                pxe.fetch_url(url)


class ServiceLogTests(unittest.TestCase):
    def test_docker_logs_reads_own_json_log_newest_first(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            full = 'abc123def456' + '0' * 52
            (base / full).mkdir()
            (base / full / (full + '-json.log')).write_text('\n'.join(
                json.dumps({'log': f'line {i}\n', 'time': f't{i}'}) for i in range(5)))
            with mock.patch.object(pxe, 'DOCKER_LOG_DIR', base):
                out = pxe.docker_logs(host='abc123def456')
        self.assertIn('line 4', out)
        self.assertLess(out.index('line 4'), out.index('line 0'))

    def test_docker_logs_missing_returns_none(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(pxe, 'DOCKER_LOG_DIR', Path(directory)):
            self.assertIsNone(pxe.docker_logs(host='deadbeef'))


class CatalogTests(unittest.TestCase):
    def test_default_catalog_contains_expected_distros(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(pxe, 'ROOT', Path(directory)):
            cat = pxe.load_catalog()
            self.assertGreaterEqual(len(cat), 11)
            names = {item['name'] for item in cat}
            self.assertTrue(any('Debian' in n and 'Netinst' in n for n in names))
            self.assertTrue(any('Alpine' in n for n in names))
            self.assertTrue(any('Ubuntu Desktop' in n for n in names))
            self.assertTrue(any('Clonezilla' in n for n in names))

    def test_catalog_save_and_load(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(pxe, 'ROOT', Path(directory)), mock.patch.object(pxe, 'CATALOG_FILE', Path(directory) / 'catalog.json'):
            sample = [{'name': 'Custom Linux', 'desc': 'Test', 'category': 'os', 'url': 'http://example.com/custom.iso', 'filename': 'custom.iso'}]
            pxe.save_catalog(sample)
            loaded = pxe.load_catalog()
            self.assertEqual(loaded, sample)

    def test_catalog_scrape_updates_entries(self):
        sample = [
            {'name': 'Ubuntu Server 24.04.4 LTS', 'desc': 'Test', 'category': 'os', 'url': 'http://old/ubuntu.iso', 'filename': 'ubuntu-24.04-live-server-amd64.iso'},
            {'name': 'Debian 12.0.0 Netinst', 'desc': 'Test', 'category': 'os', 'url': 'http://old/debian.iso', 'filename': 'debian-12.0.0-amd64-netinst.iso'},
        ]
        def fake_fetch(url, timeout=5):
            if 'releases.ubuntu.com' in url:
                return b'href="ubuntu-24.04.1-live-server-amd64.iso"'
            elif 'cdimage.debian.org' in url:
                return b'href="debian-12.8.0-amd64-netinst.iso"'
            return b''

        with mock.patch('tests.pxe_compat.fetch_catalog_url', side_effect=fake_fetch):
            updated = pxe.scrape_catalog_updates(sample)
            ubuntu = next(i for i in updated if 'ubuntu' in i['filename'])
            self.assertEqual(ubuntu['filename'], 'ubuntu-24.04.1-live-server-amd64.iso')
            debian = next(i for i in updated if 'debian' in i['filename'])
            self.assertEqual(debian['filename'], 'debian-12.8.0-amd64-netinst.iso')
            self.assertEqual(debian['name'], 'Debian 12.8.0 Netinst')


if __name__ == '__main__':
    unittest.main()
