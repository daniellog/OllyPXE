"""End-to-end PXE chain tests for legacy BIOS and UEFI clients.

A real OllyPXE server runs against a fixture library with one deployed profile per boot adapter. An
iPXE interpreter (tests/ipxe_sim.py) then walks the same chain a client firmware would: first stage
chains /boot.ipxe, picks a menu entry, follows the per-profile script, and fetches every kernel,
initrd, hook, ISO and installer file it names. A boot only passes when nothing 404s and iPXE would have
reached a hand-off with the arguments the installer needs.

These tests prove the served chain is complete and consistent per firmware. Whether a given installer
then actually reaches its UI is verified on hardware by scripts/pxe_vm_boot.py.
"""
import importlib.util
import io
import re
import tarfile
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ollypxe import services as pxe_services
from tests import pxe_compat as pxe
from tests.ipxe_sim import PLATFORMS, IpxeClient

HOST = '127.0.0.1'
FIXTURE = b'fixture-bytes'

PROFILES = [
    {'slug': 'ubuntu', 'filename': 'ubuntu.iso', 'kind': 'linux-casper', 'title': 'ubuntu', 'enabled': True},
    {'slug': 'fedora', 'filename': 'fedora.iso', 'kind': 'dracut-cifs', 'title': 'fedora', 'enabled': True, 'volume': 'Fedora-WS-Live-44'},
    {'slug': 'cachy-http', 'filename': 'cachy-http.iso', 'kind': 'archiso', 'title': 'cachy-http', 'enabled': True, 'archisobasedir': 'arch', 'args': 'copytoram=auto'},
    {'slug': 'cachy-nbd', 'filename': 'cachy-nbd.iso', 'kind': 'archiso-nbd', 'title': 'cachy-nbd', 'enabled': True},
    {'slug': 'debian', 'filename': 'debian.iso', 'kind': 'debian-installer', 'title': 'debian', 'enabled': True},
    {'slug': 'pve', 'filename': 'pve.iso', 'kind': 'pve-native', 'title': 'pve', 'enabled': True},
    {'slug': 'pbs', 'filename': 'pbs.iso', 'kind': 'pbs-native', 'title': 'pbs', 'enabled': True},
    {'slug': 'win11', 'filename': 'win11.iso', 'kind': 'windows', 'title': 'win11', 'enabled': True, 'inject_drivers': True},
    {'slug': 'clonezilla', 'filename': 'clonezilla.iso', 'kind': 'clonezilla-live', 'title': 'clonezilla', 'enabled': True,
     'args': 'boot=live noswap vga=788 ocs_live_run=ocs-live-general ocs_live_batch=no'},
    {'slug': 'gparted', 'filename': 'gparted.iso', 'kind': 'generic-iso', 'title': 'gparted', 'enabled': True},
    {'slug': 'retired', 'filename': 'retired.iso', 'kind': 'generic-iso', 'title': 'retired', 'enabled': False},
]
BOOT_FILES = {
    'ubuntu': ('vmlinuz', 'initrd'),
    'fedora': ('vmlinuz', 'initrd'),
    'cachy-http': ('vmlinuz', 'initrd', 'arch/x86_64/airootfs.sfs'),
    'debian': ('vmlinuz', 'initrd', 'debian-loop-hook.cpio'),
    'pve': ('vmlinuz', 'initrd'),
    'pbs': ('vmlinuz', 'initrd'),
    'clonezilla': ('vmlinuz', 'initrd', 'filesystem.squashfs'),
}
WINDOWS_FILES = ('boot/bcd', 'boot/boot.sdi', 'sources/boot.wim')
OS_SLUGS = {'ubuntu', 'fedora', 'cachy-http', 'cachy-nbd', 'debian', 'pve', 'pbs', 'win11'}
UTILITY_SLUGS = {'clonezilla', 'gparted'}


def _write(path, data=FIXTURE):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


class BootChainTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._directory = tempfile.TemporaryDirectory()
        root = Path(cls._directory.name)
        isos, boot, windows, assets = root / 'isos', root / 'bootfiles', root / 'windows', root / 'assets'
        for profile in PROFILES:
            _write(isos / profile['filename'])
        for slug, files in BOOT_FILES.items():
            for name in files:
                _write(boot / slug / name)
        for name in WINDOWS_FILES:
            _write(windows / 'win11' / name)
        for name in ('wimboot', 'grub.efi'):
            _write(assets / name)
        cls._patch = mock.patch.multiple(
            pxe, ROOT=root, AUTH_DB=root / 'users.sqlite3', ISOS=isos, BOOT=boot, WINDOWS=windows, ASSETS=assets,
            PROFILES=root / 'profiles.json', SETTINGS=root / 'settings.json', METADATA=root / 'metadata.json', HOST=HOST,
        )
        cls._patch.start()
        pxe.save(PROFILES)
        cls.server = ThreadingHTTPServer((HOST, 0), pxe.App)
        cls._port = mock.patch.object(pxe, 'PORT', cls.server.server_port)
        cls._port.start()
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f'http://{HOST}:{cls.server.server_port}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join()
        cls.server.server_close()
        cls._port.stop()
        cls._patch.stop()
        pxe.RATE_BUCKETS.clear()  # the chain tests boot from one IP far faster than real clients
        cls._directory.cleanup()

    def boot(self, platform, *selections, **client_options):
        """Run the firmware's iPXE through boot.ipxe, answering its menus with `selections`."""
        return IpxeClient(platform, selections, **client_options).run(self.base + '/boot.ipxe')

    def get(self, url, headers=None):
        with urlopen(Request(url, headers=headers or {})) as response:  # noqa: S310
            return response.status, response.read()


class InstallerBootChainTests(BootChainTestCase):
    """Every deployed profile boots through the full chain on both firmware types."""

    def boot_profile(self, platform, slug):
        # '1' picks the 1080p display mode, then the profile's menu entry.
        outcome = self.boot(platform, '1', f'iso-{slug}')
        self.assertEqual(outcome.failed_requests, [], f'{platform}/{slug}: missing files')
        self.assertFalse(outcome.shell, f'{platform}/{slug}: dropped to the iPXE shell')
        return outcome

    def test_every_installer_reaches_a_handoff_on_bios_and_uefi(self):
        for platform in PLATFORMS:
            for profile in PROFILES:
                slug = profile['slug']
                if not profile['enabled'] or slug == 'cachy-nbd':
                    continue
                with self.subTest(platform=platform, profile=slug):
                    outcome = self.boot_profile(platform, slug)
                    self.assertIsNotNone(outcome.handoff, f'{platform}/{slug}: chain ended without booting')
                    self.assertIn(outcome.handoff.kind, ('linux', 'wimboot', 'sanboot-iso'))

    def test_linux_kernels_reset_the_framebuffer_right_before_boot(self):
        for platform in PLATFORMS:
            for slug in ('ubuntu', 'fedora', 'cachy-http', 'debian', 'pve', 'pbs', 'clonezilla'):
                with self.subTest(platform=platform, profile=slug):
                    outcome = self.boot_profile(platform, slug)
                    self.assertEqual(outcome.handoff.kind, 'linux')
                    self.assertEqual(outcome.command_before('boot'), 'console')

    def test_casper_mounts_the_iso_over_the_raw_isos_share(self):
        for platform in PLATFORMS:
            with self.subTest(platform=platform):
                handoff = self.boot_profile(platform, 'ubuntu').handoff
                self.assertIn('boot=casper', handoff.cmdline)
                self.assertIn(f'cifsiso=//{HOST}/raw-isos/ubuntu.iso', handoff.cmdline)
                self.assertEqual([name for _, name in handoff.initrds], ['initrd', 'casper-cifs-hook.cpio'])

    def test_dracut_live_boot_has_label_and_cifs_hook(self):
        for platform in PLATFORMS:
            with self.subTest(platform=platform):
                handoff = self.boot_profile(platform, 'fedora').handoff
                self.assertIn('root=live:CDLABEL=Fedora-WS-Live-44', handoff.cmdline)
                self.assertIn(f'cifsiso=//{HOST}/raw-isos/fedora.iso', handoff.cmdline)
                self.assertIn('rd.neednet=1', handoff.cmdline)
                self.assertEqual([name for _, name in handoff.initrds], ['initrd', 'dracut-cifs-hook.cpio'])

    def test_archiso_downloads_airootfs_from_the_advertised_server(self):
        for platform in PLATFORMS:
            with self.subTest(platform=platform):
                handoff = self.boot_profile(platform, 'cachy-http').handoff
                self.assertIn('BOOTIF=01-52-54-00-12-34-56', handoff.cmdline, 'MAC placeholder must expand for DHCP on the right NIC')
                server = re.search(r'archiso_http_srv=(\S+)', handoff.cmdline).group(1)
                basedir = re.search(r'archisobasedir=(\S+)', handoff.cmdline).group(1)
                status, body = self.get(f'{server}{basedir}/x86_64/airootfs.sfs')
                self.assertEqual((status, body), (200, FIXTURE))

    def test_clonezilla_fetches_its_squashfs_and_drops_vga(self):
        for platform in PLATFORMS:
            with self.subTest(platform=platform):
                handoff = self.boot_profile(platform, 'clonezilla').handoff
                self.assertNotIn('vga=', handoff.cmdline)
                self.assertIn('boot=live', handoff.cmdline)
                url = re.search(r'fetch=(\S+)', handoff.cmdline).group(1)
                self.assertEqual(self.get(url), (200, FIXTURE))

    def test_proxmox_installers_carry_the_iso_as_a_ramdisk_initrd(self):
        for platform in PLATFORMS:
            for slug in ('pve', 'pbs'):
                with self.subTest(platform=platform, profile=slug):
                    handoff = self.boot_profile(platform, slug).handoff
                    self.assertIn('initrd=initrd.magic', handoff.cmdline)
                    self.assertIn('ramdisk_size=', handoff.cmdline)
                    self.assertIn((f'{self.base}/isos/{slug}.iso', '/proxmox.iso'), handoff.initrds)

    def test_debian_installer_gets_loop_hook_and_iso(self):
        for platform in PLATFORMS:
            with self.subTest(platform=platform):
                handoff = self.boot_profile(platform, 'debian').handoff
                self.assertIn('/debian.iso', handoff.cmdline)
                self.assertEqual([name for _, name in handoff.initrds], ['initrd', 'debian-loop-hook.cpio', '/debian.iso'])

    def test_generic_iso_is_sanbooted_over_http(self):
        for platform in PLATFORMS:
            with self.subTest(platform=platform):
                handoff = self.boot_profile(platform, 'gparted').handoff
                self.assertEqual((handoff.kind, handoff.url), ('sanboot-iso', f'{self.base}/isos/gparted.iso'))

    def test_windows_pe_boots_with_wimboot_and_maps_the_install_share(self):
        for platform in PLATFORMS:
            with self.subTest(platform=platform):
                handoff = self.boot_profile(platform, 'win11').handoff
                self.assertEqual(handoff.kind, 'wimboot')
                self.assertTrue(handoff.kernel.endswith('/assets/wimboot'))
                self.assertEqual(sorted(name for _, name in handoff.initrds), ['BCD', 'boot.sdi', 'boot.wim', 'startup.bat', 'winpeshl.ini'])
                files = dict((name, url) for url, name in handoff.initrds)
                _, shell_ini = self.get(files['winpeshl.ini'])
                self.assertIn(b'startup.bat', shell_ini)
                startup = self.get(files['startup.bat'])[1].decode()
                self.assertIn(f'\\\\{HOST}\\isos', startup)
                self.assertIn('Z:\\win11\\setup.exe', startup)
                self.assertIn('drvload', startup, 'injected drivers must be loaded before networking starts')

    def test_nbd_archiso_chains_grub_on_uefi(self):
        outcome = self.boot_profile('efi', 'cachy-nbd')
        self.assertEqual((outcome.handoff.kind, outcome.handoff.url), ('efi-app', f'{self.base}/assets/grub.efi'))
        _, config = self.get(f'{self.base}/grub/cachy-nbd.cfg')
        iso_url = re.search(r'loopback loop \(http,([^)]+)\)(/isos/\S+)', config.decode())
        self.assertEqual(self.get(f'http://{iso_url.group(1)}{iso_url.group(2)}', {'Range': 'bytes=0-3'})[1][:4], FIXTURE[:4])

    def test_nbd_archiso_is_refused_cleanly_on_legacy_bios(self):
        # grub.efi cannot run on a BIOS: the client must be told and returned to the menu, not left in a shell.
        outcome = self.boot('pcbios', '1', 'iso-cachy-nbd')
        self.assertFalse(outcome.shell)
        self.assertTrue(any('legacy BIOS' in m for m in outcome.messages), outcome.messages)
        self.assertNotIn(f'{self.base}/assets/grub.efi', [r[0] for r in outcome.requests])
        self.assertEqual(len(outcome.menus), 3, 'main menu should be shown again after the refusal')

    def test_disabled_profiles_cannot_be_booted(self):
        with self.assertRaises(HTTPError) as caught:
            self.get(f'{self.base}/boot/retired.ipxe')
        self.assertEqual(caught.exception.code, 404)


class MenuAndFirmwareTests(BootChainTestCase):
    def test_main_menu_lists_each_enabled_profile_once(self):
        for platform in PLATFORMS:
            with self.subTest(platform=platform):
                outcome = self.boot(platform, '1', 'l')
                main_menu = [item.name for item in outcome.menus[1]]
                entries = [name for name in main_menu if name.startswith('iso-')]
                self.assertEqual(sorted(entries), sorted(f'iso-{p["slug"]}' for p in PROFILES if p['enabled']))

    def test_local_boot_uses_the_firmwares_own_disk_numbering(self):
        expected = {'pcbios': '0x80', 'efi': '0'}
        for platform in PLATFORMS:
            with self.subTest(platform=platform):
                handoff = self.boot(platform, '1', 'l').handoff
                self.assertEqual((handoff.kind, handoff.drive), ('local-disk', expected[platform]))

    def test_unattended_clients_fall_through_to_local_disk(self):
        for platform in PLATFORMS:
            with self.subTest(platform=platform):
                self.assertEqual(self.boot(platform).handoff.kind, 'local-disk')

    def test_firmware_hotkey_returns_control_to_the_firmware(self):
        for platform in PLATFORMS:
            with self.subTest(platform=platform):
                outcome = self.boot(platform, '1', 'f')
                self.assertTrue(outcome.returned_to_firmware)
                self.assertIsNone(outcome.handoff)

    def test_category_hotkeys_filter_the_menu(self):
        for platform in PLATFORMS:
            with self.subTest(platform=platform):
                os_menu = self.boot(platform, '1', 'o', 'l').menus[2]
                util_menu = self.boot(platform, '1', 'u', 'l').menus[2]
                self.assertEqual({i.name[4:] for i in os_menu if i.name.startswith('iso-')}, OS_SLUGS)
                self.assertEqual({i.name[4:] for i in util_menu if i.name.startswith('iso-')}, UTILITY_SLUGS)

    def test_installers_can_be_chosen_from_category_screens(self):
        for platform in PLATFORMS:
            with self.subTest(platform=platform):
                self.assertEqual(self.boot(platform, '1', 'o', 'iso-ubuntu').handoff.kind, 'linux')
                self.assertEqual(self.boot(platform, '1', 'u', 'iso-gparted').handoff.kind, 'sanboot-iso')

    def test_graphical_menu_background_depends_on_firmware_and_mode(self):
        for platform in PLATFORMS:
            for mode, picture in (('1', 'menu.png'), ('2', 'menu-low.png'), ('3', None)):
                with self.subTest(platform=platform, mode=mode):
                    outcome = self.boot(platform, mode, 'l')
                    fetched = [url.rsplit('/', 1)[-1] for url, status, _ in outcome.requests if url.endswith('.png')]
                    if platform == 'pcbios' and mode == '1':
                        self.assertEqual(fetched, [], 'legacy BIOS 1080p mode uses the plain framebuffer console')
                        self.assertTrue(any('--x 1024 --y 768' in c for c in outcome.console))
                    elif picture:
                        self.assertEqual(fetched, [picture])
                    else:
                        self.assertEqual(outcome.console, [''])
                    self.assertEqual(outcome.failed_requests, [])

    def test_menu_is_still_reached_when_the_framebuffer_console_is_unavailable(self):
        for platform in PLATFORMS:
            for mode in ('1', '2', '3'):
                with self.subTest(platform=platform, mode=mode):
                    outcome = self.boot(platform, mode, 'iso-gparted', console_supported=False)
                    self.assertEqual(outcome.handoff.kind, 'sanboot-iso')

    def test_display_mode_can_be_switched_from_the_main_menu(self):
        for platform in PLATFORMS:
            with self.subTest(platform=platform):
                outcome = self.boot(platform, '1', 'm', '3', 'iso-gparted')
                self.assertEqual(outcome.handoff.kind, 'sanboot-iso')
                self.assertEqual(outcome.console[-1], '')


class InfrastructureContractTests(unittest.TestCase):
    """Static checks that the pieces outside the Python server agree with it."""

    @staticmethod
    def samba_shares():
        shares, section = {}, None
        for raw in (REPO_ROOT / 'config' / 'smb-pxe.conf').read_text().splitlines():
            line = raw.strip()
            if not line or line.startswith(('#', ';')):
                continue
            if line.startswith('['):
                section = line.strip('[]')
                shares[section] = {}
            elif '=' in line and section:
                key, value = line.split('=', 1)
                shares[section][key.strip()] = value.strip()
        return shares

    def test_windows_share_serves_the_extracted_media_and_allows_execute(self):
        isos = self.samba_shares()['isos']
        self.assertEqual(isos['path'], '/var/lib/olly-pxe/windows', 'must be the directory deploy extracts Windows media into')
        self.assertEqual(isos['guest ok'], 'yes')
        self.assertEqual(isos['read only'], 'yes')
        self.assertEqual(isos['acl allow execute always'], 'yes', 'without this WinPE cannot run setup.exe (Access is denied)')

    def test_raw_isos_share_is_the_iso_library_the_installers_mount(self):
        raw = self.samba_shares()['raw-isos']
        self.assertEqual(raw['path'], '/mnt/isos')
        self.assertEqual(raw['guest ok'], 'yes')
        compose = (REPO_ROOT / 'docker-compose.split.yml').read_text()
        self.assertIn(':/mnt/isos:ro', compose)
        for kind in ('linux-casper', 'dracut-cifs'):
            self.assertIn(f'//{pxe.HOST}/raw-isos/x.iso', pxe.boot_script({'kind': kind, 'slug': 's', 'filename': 'x.iso'}))

    def test_container_layout_matches_the_share_and_tftp_paths(self):
        dockerfile = (REPO_ROOT / 'Dockerfile').read_text()
        root = re.search(r'OLLY_PXE_ROOT=(\S+)', dockerfile).group(1)
        self.assertEqual(self.samba_shares()['isos']['path'], f'{root}/windows')
        self.assertIn(f'tftp-root={root}/tftp', (REPO_ROOT / 'config' / 'dnsmasq-pxe.conf').read_text())
        self.assertEqual(self.samba_shares()['raw-isos']['path'], re.search(r'OLLY_PXE_ISO_DIR=(\S+)', dockerfile).group(1))

    def test_every_path_the_image_and_compose_file_rely_on_exists_in_the_repo(self):
        """Dockerfile COPY sources must exist, and every /app/... path compose runs must be one the image provides."""
        provided = []  # (image path, repo path)
        for line in (REPO_ROOT / 'Dockerfile').read_text().splitlines():
            parts = line.split()
            if not parts or parts[0] != 'COPY' or any(part.startswith('--from=') for part in parts):
                continue
            *sources, destination = parts[1:]
            base = destination if destination.startswith('/') else '/app/' + destination.removeprefix('./')
            for source in sources:
                self.assertTrue((REPO_ROOT / source).exists(), f'Dockerfile copies missing {source}')
                is_dir = (REPO_ROOT / source).is_dir()
                target = base.rstrip('/') if is_dir else (base.rstrip('/') + '/' + Path(source).name if base.endswith('/') or base == '/app' else base)
                provided.append((target, REPO_ROOT / source))
        compose = (REPO_ROOT / 'docker-compose.split.yml').read_text()
        container_paths = re.findall(r'=(/app/[\w./-]+)', compose)
        self.assertTrue(container_paths)
        for container_path in container_paths:
            found = any(
                container_path == image or (repo.is_dir() and container_path.startswith(image + '/') and (repo / container_path[len(image) + 1:]).exists())
                for image, repo in provided
            )
            self.assertTrue(found, f'docker-compose.split.yml uses {container_path}, which the Dockerfile does not provide')

    def test_split_layout_leaves_tftp_and_smb_to_their_own_containers(self):
        compose = (REPO_ROOT / 'docker-compose.split.yml').read_text()
        self.assertIn('OLLY_PXE_TFTP: "off"', compose)
        self.assertIn('OLLY_PXE_SMB: "off"', compose)

    def test_default_compose_needs_no_configuration(self):
        compose = (REPO_ROOT / 'docker-compose.yml').read_text()
        self.assertIn('network_mode: host', compose, 'PXE clients must reach TFTP/proxy-DHCP on the real network')
        self.assertNotIn('env_file', compose, 'a .env file must be optional')
        self.assertEqual(len(re.findall(r'^  [\w-]+:$', compose.split('services:')[1].split('volumes:')[0], re.M)), 1, 'one container')
        self.assertFalse(re.findall(r'\$\{[A-Z_]+\}', compose), 'every variable needs a default so `docker compose up` works untouched')
        self.assertIn('read_only: true', compose)
        for path in ('/run', '/var/lib/samba', '/var/log/samba', '/var/cache/samba'):
            self.assertIn('- ' + path + '\n', compose, f'{path} must be writable tmpfs under read_only')

    def test_image_bundles_the_boot_files_the_server_seeds(self):
        dockerfile = (REPO_ROOT / 'Dockerfile').read_text()
        self.assertIn(str(pxe_services.DEFAULTS_DIR) + '/tftp/', dockerfile)
        self.assertIn(str(pxe_services.DEFAULTS_DIR) + '/assets/wimboot', dockerfile)
        self.assertIn(str(pxe_services.DEFAULTS_DIR) + '/assets/grub.efi', dockerfile)
        self.assertRegex(dockerfile, r'https://github\.com/ipxe/wimboot/releases/download/v2\.9\.0/wimboot', 'wimboot must be version-pinned')
        self.assertIn('5f067ccdc4d084d5bf77b6c853bd0f8402dfc2b4cd1b103d358993ae97fae8e3', dockerfile)
        self.assertIn('sha256sum -c', dockerfile, 'wimboot download must be verified')
        self.assertIn('dnsmasq', dockerfile)
        self.assertIn('samba', dockerfile)

    def test_license_and_the_dedication_to_olly_ship_with_the_project(self):
        self.assertIn('Apache License', (REPO_ROOT / 'LICENSE').read_text())
        self.assertIn('Version 2.0', (REPO_ROOT / 'LICENSE').read_text())
        self.assertIn('Olly', (REPO_ROOT / 'NOTICE').read_text(), 'the dedication lives in NOTICE so Apache-2.0 redistributors keep it')
        readme = (REPO_ROOT / 'README.md').read_text()
        self.assertIn('In memory of Olly', readme.split('## License')[-1])
        self.assertTrue((REPO_ROOT / 'assets' / 'in-memory-of-olly.jpg').is_file())
        self.assertIn('LICENSE NOTICE', (REPO_ROOT / 'Dockerfile').read_text(), 'built images carry the license')

    def test_documentation_tables_of_contents_are_current(self):
        spec = importlib.util.spec_from_file_location('update_toc', REPO_ROOT / 'scripts' / 'update_toc.py')
        toc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(toc)
        for name in toc.DOCUMENTS:
            text = (REPO_ROOT / name).read_text(encoding='utf-8')
            self.assertIn(toc.START, text, f'{name} has no table of contents markers')
            self.assertEqual(toc.render(text), text, f'{name}: run python3 scripts/update_toc.py')

    def test_every_split_service_healthchecks_its_own_protocol(self):
        """The image HEALTHCHECK probes the manager's HTTP port, so smb/tftp must override it."""
        compose = (REPO_ROOT / 'docker-compose.split.yml').read_text().split('\nnetworks:')[0]
        self.assertEqual(compose.count('\n    healthcheck:'), 3, 'pxe, tftp and smb each need one')
        self.assertIn("create_connection(('127.0.0.1',445)", compose, 'smb must probe its own 445 listener')
        self.assertIn('"pgrep", "-x", "dnsmasq"', compose, 'tftp must check the dnsmasq process')

    def test_tftp_serves_the_first_stage_binaries_without_competing_dhcp(self):
        conf = (REPO_ROOT / 'config' / 'dnsmasq-pxe.conf').read_text()
        self.assertIn('enable-tftp', conf)
        self.assertIn('tftp-root=/var/lib/olly-pxe/tftp', conf)
        self.assertRegex(conf, r'(?m)^port=0$')
        self.assertNotRegex(conf, r'(?m)^dhcp-')

    def test_first_stage_binaries_are_built_for_bios_and_uefi_with_the_embedded_script(self):
        build = (REPO_ROOT / 'ipxe' / 'build-ipxe.sh').read_text()
        self.assertIn('bin-x86_64-pcbios/undionly.kpxe', build)
        self.assertIn('bin-x86_64-efi/ipxe.efi', build)
        self.assertIn('bin-x86_64-efi/snponly.efi', build)
        self.assertEqual(build.count('EMBED="$EMBED_FILE"'), 3)
        self.assertIn('#define CONSOLE_FRAMEBUFFER', build, 'BIOS needs the framebuffer console for the graphical menu')
        self.assertIn('chain tftp://${next-server}/olly.ipxe', build,
                      'a baked-in boot URL must still fall back to the TFTP stub the isolated test machine serves')

    def test_grub_image_resolves_the_server_from_dhcp(self):
        data = (REPO_ROOT / 'assets' / 'grub.efi').read_bytes()
        self.assertIsNone(re.search(rb'(?<![\d.])(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})(?![\d.])', data),
                          'grub.efi must not bake in a private site address')
        pos = 0
        while True:
            pos = data.find(b'ustar', pos + 1)
            self.assertGreater(pos, 0, 'grub.efi carries its memdisk')
            try:
                members = tarfile.open(fileobj=io.BytesIO(data[pos - 257:]), mode='r:').getmembers()
            except tarfile.TarError:
                continue
            break
        member = next(m for m in members if m.name == 'boot/grub/grub.cfg')
        config = tarfile.open(fileobj=io.BytesIO(data[pos - 257:]), mode='r:').extractfile(member).read().decode()
        self.assertIn('net_bootp', config)
        self.assertIn('(http,${net_default_server}:16001)/grub/', config)

    def test_embedded_first_stage_script_chains_the_menu(self):
        embed = (REPO_ROOT / 'ipxe' / 'embed.ipxe').read_text().splitlines()
        self.assertEqual(embed[0], '#!ipxe')
        self.assertIn('dhcp || shell', embed)
        line = next(line for line in embed if 'boot.ipxe' in line)
        # No proxy-DHCP server: use next-server without ever building the malformed URL http://:16001/... (iPXE would
        # print an error on every ordinary boot). With one: use it, then fall back to next-server.
        self.assertEqual(line.split(' && ')[0], 'iseq "${proxydhcp/next-server}" ""')
        steps = line.split(' && ', 1)[1].split(' || ')
        # The TFTP stub is the last resort: it is how the isolated test virtual machine (which cannot reach next-server over
        # HTTP) finds the server, and it is the same olly.ipxe the proxy-DHCP feature serves.
        self.assertEqual(steps, ['chain http://${next-server}:16001/boot.ipxe', 'chain http://${proxydhcp/next-server}:16001/boot.ipxe', 'chain http://${next-server}:16001/boot.ipxe', 'chain tftp://${next-server}/olly.ipxe', 'shell'])


if __name__ == '__main__':
    unittest.main()
