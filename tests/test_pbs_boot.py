import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests import pxe_compat as pxe


class BootTests(unittest.TestCase):
    def setUp(self):
        pxe.RATE_BUCKETS.clear()

    def test_pbs_native_and_legacy_profiles(self):
        for kind in ('pbs-native', 'pbs-iscsi', 'pve-native'):
            script = pxe.boot_script({'kind': kind, 'slug': 'pbs', 'filename': 'pbs.iso'})
            self.assertIn('initrd=initrd.magic', script)
            self.assertIn(f'initrd http://{pxe.HOST}:{pxe.PORT}/isos/pbs.iso /proxmox.iso || goto failed', script)
            self.assertNotIn('iscsi:', script)
            self.assertLess(script.index('/bootfiles/pbs/initrd'), script.index('/isos/pbs.iso'))

    def test_dracut_cifs_boot_script(self):
        profile = {'kind': 'dracut-cifs', 'slug': 'bazzite', 'filename': 'bazzite.iso', 'volume': 'Bazzite-Live'}
        script = pxe.boot_script(profile)
        self.assertIn(f'kernel http://{pxe.HOST}:{pxe.PORT}/bootfiles/bazzite/vmlinuz root=live:CDLABEL=Bazzite-Live rd.live.image rd.neednet=1 ip=dhcp cifsiso=//{pxe.HOST}/raw-isos/bazzite.iso enforcing=0 quiet || goto failed', script)
        self.assertIn(f'initrd http://{pxe.HOST}:{pxe.PORT}/bootfiles/bazzite/initrd || goto failed', script)
        self.assertIn(f'initrd http://{pxe.HOST}:{pxe.PORT}/assets/dracut-cifs-hook.cpio || goto failed', script)
        self.assertIn('boot || goto failed', script)

    def test_casper_cifs_boot_script(self):
        profile = {'kind': 'linux-casper', 'slug': 'ubuntu', 'filename': 'ubuntu.iso'}
        script = pxe.boot_script(profile)
        self.assertIn(f'kernel http://{pxe.HOST}:{pxe.PORT}/bootfiles/ubuntu/vmlinuz boot=casper ip=dhcp cifsiso=//{pxe.HOST}/raw-isos/ubuntu.iso --- || goto failed', script)
        self.assertIn(f'initrd http://{pxe.HOST}:{pxe.PORT}/bootfiles/ubuntu/initrd || goto failed', script)
        self.assertIn(f'initrd http://{pxe.HOST}:{pxe.PORT}/assets/casper-cifs-hook.cpio || goto failed', script)
        self.assertIn('boot || goto failed', script)

    def test_archiso_boot_script(self):
        profile = {'kind': 'archiso', 'slug': 'cachyos', 'filename': 'cachyos.iso', 'title': 'CachyOS'}
        script = pxe.boot_script(profile)
        self.assertIn(f'archiso_http_srv=http://{pxe.HOST}:{pxe.PORT}/bootfiles/cachyos/', script)
        self.assertIn('archisobasedir=arch', script)
        self.assertIn('BOOTIF=01-${netX/mac:hexhyp}', script)
        self.assertIn('copytoram=auto', script)
        self.assertNotIn('console=tty0', script)
        self.assertNotIn('earlycon=efifb', script)
        self.assertIn(f'kernel http://{pxe.HOST}:{pxe.PORT}/bootfiles/cachyos/vmlinuz', script)
        self.assertIn(f'initrd http://{pxe.HOST}:{pxe.PORT}/bootfiles/cachyos/initrd', script)
        self.assertIn('console --reset ||', script)
        self.assertIn('boot || goto failed', script)
        self.assertNotIn('menu', script)
        self.assertNotIn('item default', script)
        self.assertNotIn('item amd_hybrid', script)

        profile_nbd = {'kind': 'archiso-nbd', 'slug': 'cachyos', 'filename': 'cachyos.iso', 'title': 'CachyOS'}
        script_nbd = pxe.boot_script(profile_nbd)
        self.assertIn(f'chain http://{pxe.HOST}:{pxe.PORT}/assets/grub.efi || goto failed', script_nbd)

        grub_cfg = pxe.grub_config(profile_nbd)
        self.assertIn('loopback loop (http,', grub_cfg)
        self.assertIn('linux (loop)', grub_cfg)
        self.assertIn('archiso_nbd_srv=', grub_cfg)
        self.assertIn('initrd (loop)', grub_cfg)

        profile_with_args = {
            'kind': 'archiso', 'slug': 'cachyos', 'filename': 'cachyos.iso',
            'args': 'cow_spacesize=10G copytoram=auto module_blacklist=pcspkr i915.modeset=1 amdgpu.modeset=1 nvme_load=yes'
        }
        script_args = pxe.boot_script(profile_with_args)
        self.assertIn('cow_spacesize=10G', script_args)
        self.assertIn('amdgpu.modeset=1', script_args)
        self.assertIn(f'archiso_http_srv=http://{pxe.HOST}:{pxe.PORT}/bootfiles/cachyos/', script_args)

    def test_debian_installer_boot_script(self):
        profile = {'kind': 'debian-installer', 'slug': 'debian-13', 'filename': 'debian-13.iso'}
        script = pxe.boot_script(profile)
        self.assertIn(f'kernel http://{pxe.HOST}:{pxe.PORT}/bootfiles/debian-13/vmlinuz', script)
        self.assertIn(f'initrd http://{pxe.HOST}:{pxe.PORT}/bootfiles/debian-13/initrd || goto failed', script)
        self.assertIn(f'initrd http://{pxe.HOST}:{pxe.PORT}/bootfiles/debian-13/debian-loop-hook.cpio || goto failed', script)
        self.assertIn(f'initrd http://{pxe.HOST}:{pxe.PORT}/isos/debian-13.iso /debian.iso || goto failed', script)
        self.assertIn('boot || goto failed', script)

    def test_make_cpio(self):
        from ollypxe.adapters import make_cpio
        entries = [
            ('testdir', b'', 0o040755),
            ('testdir/test.txt', b'hello world\n', 0o100644),
        ]
        data = make_cpio(entries)
        self.assertTrue(data.startswith(b'070701'))
        self.assertIn(b'testdir/test.txt', data)
        self.assertIn(b'hello world\n', data)
        self.assertIn(b'TRAILER!!!', data)

    def test_bootfiles_archiso_route(self):
        from urllib.error import HTTPError
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sub = root / 'cachyos' / 'arch' / 'x86_64'
            sub.mkdir(parents=True)
            (sub / 'airootfs.sfs').write_bytes(b'test-sfs-payload')
            (root / 'cachyos' / 'vmlinuz').write_bytes(b'kernel-bytes')
            server = ThreadingHTTPServer(('127.0.0.1', 0), pxe.App)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            with patch.object(pxe, 'BOOT', root):
                thread.start()
                try:
                    base = f'http://127.0.0.1:{server.server_port}/bootfiles/'
                    self.assertEqual(urlopen(base + 'cachyos/vmlinuz').read(), b'kernel-bytes')
                    self.assertEqual(urlopen(base + 'cachyos/arch/x86_64/airootfs.sfs').read(), b'test-sfs-payload')
                    req = urllib.request.Request(base + 'cachyos/arch/x86_64/airootfs.sfs', headers={'Range': 'bytes=0-3'})
                    resp = urlopen(req)
                    self.assertEqual(resp.status, 206)
                    self.assertEqual(resp.read(), b'test')
                    for bad in ('cachyos/../vmlinuz', 'cachyos/../../etc/passwd', 'cachyos/../arch/x86_64/airootfs.sfs'):
                        with self.assertRaises(HTTPError):
                            urlopen(base + bad)
                finally:
                    server.shutdown(); thread.join(); server.server_close()

    def test_dracut_cifs_cpio_hook(self):
        data = pxe.dracut_cifs_hook_cpio()
        self.assertTrue(data.startswith(b'070701'))
        self.assertIn(b'var/lib/dracut/hooks/initqueue/online/01-cifs-iso.sh', data)
        self.assertIn(b'var/lib/dracut/hooks/initqueue/settled/01-cifs-iso.sh', data)
        self.assertIn(b'mount.cifs', data)
        self.assertIn(b'TRAILER!!!', data)
        self.assertEqual(len(data) % 512, 0)

    def test_casper_cifs_cpio_hook(self):
        data = pxe.casper_cifs_hook_cpio()
        self.assertTrue(data.startswith(b'070701'))
        self.assertIn(b'scripts/casper-premount/05cifs_loop', data)
        self.assertIn(b'scripts/casper-premount/ORDER', data)
        self.assertIn(b'mount.cifs', data)
        self.assertIn(b'TRAILER!!!', data)
        self.assertEqual(len(data) % 512, 0)

    def test_live_route_validation(self):
        import tempfile
        from pathlib import Path
        from urllib.error import HTTPError
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'cz').mkdir()
            (root/'cz'/'filesystem.squashfs').write_bytes(b'payload')
            profile = {'slug': 'cz', 'kind': 'clonezilla-live', 'enabled': True}
            server = ThreadingHTTPServer(('127.0.0.1', 0), pxe.App)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            with patch.object(pxe, 'BOOT', root), patch.object(pxe, 'profiles', return_value=[profile]):
                thread.start()
                try:
                    base = f'http://127.0.0.1:{server.server_port}/live/'
                    self.assertEqual(urlopen(base+'cz/filesystem.squashfs').read(), b'payload')
                    for path in ('cz/initrd', '../filesystem.squashfs', 'missing/filesystem.squashfs', 'cz/../filesystem.squashfs'):
                        with self.assertRaises(HTTPError): urlopen(base+path)
                    profile['enabled'] = False
                    with self.assertRaises(HTTPError): urlopen(base+'cz/filesystem.squashfs')
                finally:
                    server.shutdown(); thread.join(); server.server_close()

    def test_library_manages_imports(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            isos = Path(directory)
            (isos/'x.iso').write_bytes(b'x')
            (isos/'y.iso').write_bytes(b'y')
            imported = {'kind': 'generic-iso', 'slug': 'x', 'filename': 'x.iso', 'title': 'x', 'enabled': True}
            server = ThreadingHTTPServer(('127.0.0.1', 0), pxe.App)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            with patch.object(pxe, 'ISOS', isos), patch.object(pxe, 'profiles', return_value=[imported]), patch.object(pxe, 'iso_names', return_value=['x.iso', 'y.iso']), patch.object(pxe, 'metadata', return_value={}), patch.object(pxe, 'kick_scan'), patch.object(pxe.App, 'auth', return_value=True), patch.object(pxe, 'setup_needed', return_value=False):
                thread.start()
                try:
                    page = urlopen(f'http://127.0.0.1:{server.server_port}/').read().decode()
                finally:
                    server.shutdown(); thread.join(); server.server_close()
        self.assertNotIn('Imported ISOs', page)
        self.assertIn('data-click=deployIso data-args="[&quot;x.iso&quot;]" disabled>Deploy', page)
        self.assertIn('data-click=run data-args="[&quot;undeploy&quot;, &quot;x.iso&quot;]" >Undeploy', page)
        self.assertIn('data-click=deployIso data-args="[&quot;y.iso&quot;]" >Deploy', page)
        self.assertIn('data-click=run data-args="[&quot;undeploy&quot;, &quot;y.iso&quot;]" disabled>Undeploy', page)
        self.assertNotRegex(page, r'\son(click|submit|input|change)=')
        self.assertNotIn('Inject Windows drivers (virtio NIC/storage) into boot.wim on deploy', page)

    def test_windows_driver_injection_ui_rendered_for_windows_only(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            isos = Path(directory)
            (isos/'Win11.iso').write_bytes(b'w')
            (isos/'debian.iso').write_bytes(b'd')
            meta = {'Win11.iso': {'adapter': 'windows', 'os': 'Windows 11'}, 'debian.iso': {'adapter': 'debian-casper', 'os': 'Debian'}}
            server = ThreadingHTTPServer(('127.0.0.1', 0), pxe.App)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            with patch.object(pxe, 'ISOS', isos), patch.object(pxe, 'profiles', return_value=[]), patch.object(pxe, 'iso_names', return_value=['Win11.iso', 'debian.iso']), patch.object(pxe, 'metadata', return_value=meta), patch.object(pxe, 'kick_scan'), patch.object(pxe.App, 'auth', return_value=True), patch.object(pxe, 'setup_needed', return_value=False):
                thread.start()
                try:
                    page = urlopen(f'http://127.0.0.1:{server.server_port}/').read().decode()
                finally:
                    server.shutdown(); thread.join(); server.server_close()
        self.assertIn('data-file="Win11.iso"', page)
        self.assertIn('Inject Windows drivers (virtio NIC/storage) into boot.wim on deploy', page)
        self.assertIn('class=inject-drivers data-file="Win11.iso"', page)
        self.assertNotIn('class=inject-drivers data-file="debian.iso"', page)

    def test_windows_driver_injection_startup_bat(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), pxe.App)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), thread.join(), server.server_close()))

        def fetch(inject):
            profile = {'kind': 'windows', 'slug': 'win', 'filename': 'win.iso', 'title': 'Win', 'enabled': True}
            if inject:
                profile['inject_drivers'] = True
            with patch.object(pxe, 'profiles', return_value=[profile]):
                return urlopen(f'http://127.0.0.1:{server.server_port}/windows/win/startup.bat').read().decode()

        injected = fetch(True)
        for expected in ('drvload', 'wpeutil InitializeNetwork', 'ipconfig /renew', 'net stop lanmanworkstation', 'EnableSecuritySignature'):
            self.assertIn(expected, injected)
        self.assertNotIn('drvload', fetch(False))

    def test_driver_upload_and_delete(self):
        import io
        import tempfile
        import zipfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            drivers = Path(directory)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, 'w') as zf:
                zf.writestr('pkg/mydrv.inf', '[Version]\n')
                zf.writestr('pkg/mydrv.sys', 'x')
            server = ThreadingHTTPServer(('127.0.0.1', 0), pxe.App)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            with patch.object(pxe, 'DRIVERS', drivers), patch.object(pxe.App, 'auth', return_value=True), patch.object(pxe, 'setup_needed', return_value=False), patch.object(pxe.App, 'admin', return_value=True), patch.object(pxe.App, 'csrf', return_value=True):
                thread.start()
                try:
                    base = f'http://127.0.0.1:{server.server_port}'
                    req = urllib.request.Request(base + '/api/drivers/mydrv.zip', data=buf.getvalue(), method='PUT')
                    self.assertEqual(urlopen(req).status, 201)
                    self.assertTrue((drivers / 'mydrv' / 'pkg' / 'mydrv.inf').is_file())
                    req = urllib.request.Request(base + '/api/drivers/mydrv/delete', data=b'', method='POST')
                    self.assertEqual(urlopen(req).status, 200)
                    self.assertFalse((drivers / 'mydrv').exists())
                finally:
                    server.shutdown(); thread.join(); server.server_close()

    def test_driver_upload_validation_rejects_unsafe_and_missing_inf(self):
        import io
        import tempfile
        import zipfile
        from pathlib import Path
        from urllib.error import HTTPError
        with tempfile.TemporaryDirectory() as directory:
            drivers = Path(directory)
            buf_no_inf = io.BytesIO()
            with zipfile.ZipFile(buf_no_inf, 'w') as zf:
                zf.writestr('pkg/readme.txt', 'no drivers here')

            buf_traversal = io.BytesIO()
            with zipfile.ZipFile(buf_traversal, 'w') as zf:
                zf.writestr('../evil.inf', '[Version]\n')

            buf_dos = io.BytesIO()
            with zipfile.ZipFile(buf_dos, 'w') as zf:
                zf.writestr('con.inf', '[Version]\n')

            server = ThreadingHTTPServer(('127.0.0.1', 0), pxe.App)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            with patch.object(pxe, 'DRIVERS', drivers), patch.object(pxe.App, 'auth', return_value=True), patch.object(pxe, 'setup_needed', return_value=False), patch.object(pxe.App, 'admin', return_value=True), patch.object(pxe.App, 'csrf', return_value=True):
                thread.start()
                try:
                    base = f'http://127.0.0.1:{server.server_port}'
                    req = urllib.request.Request(base + '/api/drivers/noinf.zip', data=buf_no_inf.getvalue(), method='PUT')
                    with self.assertRaises(HTTPError) as ctx:
                        urlopen(req)
                    self.assertEqual(ctx.exception.code, 400)
                    self.assertFalse((drivers / 'noinf').exists())

                    req = urllib.request.Request(base + '/api/drivers/traversal.zip', data=buf_traversal.getvalue(), method='PUT')
                    with self.assertRaises(HTTPError) as ctx:
                        urlopen(req)
                    self.assertEqual(ctx.exception.code, 400)
                    self.assertFalse((drivers / 'traversal').exists())

                    req = urllib.request.Request(base + '/api/drivers/dos.zip', data=buf_dos.getvalue(), method='PUT')
                    with self.assertRaises(HTTPError) as ctx:
                        urlopen(req)
                    self.assertEqual(ctx.exception.code, 400)
                    self.assertFalse((drivers / 'dos').exists())
                finally:
                    server.shutdown(); thread.join(); server.server_close()

    def test_ensure_winpe_drivers(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as iso_dir, tempfile.TemporaryDirectory() as drv_dir:
            isos = Path(iso_dir)
            drivers = Path(drv_dir)
            cab = isos / 'winpe11-drivers.cab'
            cab.touch()
            extracted = []
            def fake_extract(cab_path, pattern, dest):
                extracted.append((cab_path, pattern, dest.name))
                dest.mkdir(parents=True, exist_ok=True)
                for name, pat, inf in pxe.WINPE_COMPONENTS:
                    if dest.name == name:
                        (dest / inf).touch()
            with patch.object(pxe, 'ISOS', isos), patch.object(pxe, 'DRIVERS', drivers), patch.object(pxe, '_extract_cab_component', side_effect=fake_extract):
                pxe.ensure_winpe_drivers()
                self.assertEqual(len(extracted), len(pxe.WINPE_COMPONENTS))
                names = [e[2] for e in extracted]
                self.assertIn('intel-i219', names)
                self.assertIn('intel-e1r', names)
                self.assertIn('intel-e2f', names)
                self.assertIn('realtek-pcie', names)
                self.assertIn('realtek-2.5g', names)
                self.assertIn('intel-vmd', names)
                extracted.clear()
                pxe.ensure_winpe_drivers()
                self.assertEqual(len(extracted), 0)

    def test_driver_catalog_status_and_fetch_api(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as root_dir, tempfile.TemporaryDirectory() as iso_dir, tempfile.TemporaryDirectory() as drv_dir:
            root = Path(root_dir)
            isos = Path(iso_dir)
            drivers = Path(drv_dir)
            catalog_file = root / 'driver_catalog.json'
            server = ThreadingHTTPServer(('127.0.0.1', 0), pxe.App)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            with patch.object(pxe, 'ROOT', root), patch.object(pxe, 'ISOS', isos), patch.object(pxe, 'DRIVERS', drivers), patch.object(pxe, 'DRIVER_CATALOG_FILE', catalog_file), patch.object(pxe.App, 'auth', return_value=True), patch.object(pxe, 'setup_needed', return_value=False), patch.object(pxe.App, 'admin', return_value=True), patch.object(pxe.App, 'csrf', return_value=True):
                thread.start()
                try:
                    base = f'http://127.0.0.1:{server.server_port}'
                    res = urlopen(base + '/api/drivers/catalog')
                    self.assertEqual(res.status, 200)
                    items = json.loads(res.read().decode())
                    self.assertTrue(len(items) >= 1)
                    virtio_item = next(it for it in items if it['filename'] == 'virtio-win.iso')
                    self.assertFalse(virtio_item['downloaded'])

                    (isos / 'virtio-win.iso').touch()
                    res2 = urlopen(base + '/api/drivers/catalog')
                    items2 = json.loads(res2.read().decode())
                    virtio_item2 = next(it for it in items2 if it['filename'] == 'virtio-win.iso')
                    self.assertTrue(virtio_item2['downloaded'])

                    del_req = urllib.request.Request(base + '/api/drivers/virtio-win.iso/delete', data=b'', method='POST')
                    self.assertEqual(urlopen(del_req).status, 200)
                    self.assertFalse((isos / 'virtio-win.iso').exists())

                    valid_name = pxe.validate_driver_fetch_url('https://downloads.dell.com/test.cab')
                    self.assertEqual(valid_name, 'test.cab')
                    with self.assertRaises(ValueError):
                        pxe.validate_driver_fetch_url('https://downloads.dell.com/bad.exe')

                    worker_calls = []
                    def fake_fetch_worker(url, name):
                        worker_calls.append((url, name))

                    with patch.object(pxe, 'fetch_driver_worker', side_effect=fake_fetch_worker):
                        payload = json.dumps({'url': 'https://downloads.dell.com/test.cab'}).encode()
                        fetch_req = urllib.request.Request(base + '/api/drivers/fetch', data=payload, headers={'Content-Type': 'application/json'}, method='POST')
                        fetch_res = urlopen(fetch_req)
                        self.assertEqual(fetch_res.status, 202)
                        resp_data = json.loads(fetch_res.read().decode())
                        self.assertEqual(resp_data['filename'], 'test.cab')
                finally:
                    server.shutdown(); thread.join(); server.server_close()

    def test_security_headers_sent(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), pxe.App)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            response = urlopen(f'http://127.0.0.1:{server.server_port}/healthz')
            self.assertEqual(response.headers.get('X-Content-Type-Options'), 'nosniff')
            self.assertEqual(response.headers.get('X-Frame-Options'), 'DENY')
            self.assertIn("frame-ancestors 'none'", response.headers.get('Content-Security-Policy', ''))
        finally:
            server.shutdown(); thread.join(); server.server_close()

    def test_menu_timeout_and_rendered_javascript(self):
        profile = {'kind': 'pbs-native', 'slug': 'pbs', 'filename': 'pbs.iso', 'title': 'PBS', 'enabled': True}
        server = ThreadingHTTPServer(('127.0.0.1', 0), pxe.App)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        with patch.object(pxe, 'profiles', return_value=[profile]), patch.object(pxe, 'iso_names', return_value=[]), patch.object(pxe.App, 'auth', return_value=True), patch.object(pxe, 'setup_needed', return_value=False), patch.object(pxe, 'SETTINGS', __import__('pathlib').Path(__import__('tempfile').mkdtemp()) / 'settings.json'):
            thread.start()
            try:
                base = f'http://127.0.0.1:{server.server_port}'
                menu = urlopen(base + '/boot.ipxe').read().decode()
                self.assertIn(':mode-select', menu)
                self.assertIn('choose --timeout 10000 --default mode-1080p display_mode || goto mode-1080p', menu)
                self.assertIn(':mode-1080p', menu)
                self.assertIn(':mode-low', menu)
                self.assertIn(f'console --x 1024 --y 768 --picture http://{pxe.HOST}:{pxe.PORT}/assets/menu-low.png --scale 1 --left 300 --right 24 --top 54 --bottom 44 ||', menu)
                self.assertIn(':mode-text', menu)
                self.assertIn('iseq ${platform} efi && goto console-efi || goto console-bios', menu)
                self.assertIn(f'console --picture http://{pxe.HOST}:{pxe.PORT}/assets/menu.png --scale 2 --left 470 --right 40 --top 76 --bottom 64 ||', menu)
                self.assertIn(':console-bios\nconsole --x 1024 --y 768 || console --x 800 --y 600 || console --reset ||', menu)
                self.assertIn(':menu-all', menu)
                self.assertIn(':menu-os', menu)
                self.assertIn(':menu-util', menu)
                self.assertIn('item --key a menu-all', menu)
                self.assertIn('item --key o menu-os', menu)
                self.assertIn('item --key u menu-util', menu)
                image = urlopen(base + '/assets/menu.png')
                self.assertEqual(image.headers.get('Content-Type'), 'image/png')
                self.assertTrue(image.read(8).startswith(b'\x89PNG'))
                image_low = urlopen(base + '/assets/menu-low.png')
                self.assertEqual(image_low.headers.get('Content-Type'), 'image/png')
                self.assertTrue(image_low.read(8).startswith(b'\x89PNG'))
                casper_cpio = urlopen(base + '/assets/casper-cifs-hook.cpio')
                self.assertEqual(casper_cpio.headers.get('Content-Type'), 'application/x-cpio')
                self.assertTrue(casper_cpio.read().startswith(b'070701'))
                self.assertIn('choose --default local --timeout 30000 selected', menu)
                self.assertIn('choose --default iso-pbs selected || goto local', menu)
                self.assertIn('choose --default local selected || goto local', menu)
                self.assertIn('item iso-pbs PBS', menu)
                self.assertIn(f'chain http://{pxe.HOST}:{pxe.PORT}/boot/pbs.ipxe || goto menu', menu)
                self.assertIn('iseq ${platform} efi && goto local-efi ||', menu)
                self.assertIn('sanboot --no-describe --drive 0x80 || goto local-failed', menu)
                self.assertIn(':local-efi\nsanboot --no-describe --drive 0 || goto local-failed', menu)
                self.assertNotIn('|| exit', menu)
                self.assertIn('network-first boot order may loop', menu)
                for line in menu.splitlines():
                    if line.startswith(('colour ', 'cpair ')):
                        self.assertTrue(line.endswith(' ||'))
                with patch.object(pxe, 'profiles', return_value=[]):
                    empty = urlopen(base + '/boot.ipxe').read().decode()
                self.assertIn('choose --default local --timeout 30000 selected', empty)
                self.assertIn('No enabled ISO installers', empty)
                with patch.object(pxe, 'profiles', return_value=[dict(profile, enabled=False)]):
                    disabled = urlopen(base + '/boot.ipxe').read().decode()
                self.assertNotIn('item iso-pbs', disabled)
                page = urlopen(base + '/').read().decode()
                with patch.object(pxe, 'metadata', return_value={'pbs.iso': {'adapter': 'pbs-native', 'injection_state': 'required', 'evidence': ['<script>bad</script>']}}):
                    cell = pxe.boot_cell('pbs.iso', profile)
                self.assertIn('<table class="boot-method">', cell)
                self.assertIn('<th scope="row">Evidence</th>', cell)
                self.assertNotIn('<script>bad</script>', cell)
                page = page.replace('<section', cell + '<section', 1)
                script = urlopen(base + '/ui/app.js').read().decode()
                subprocess.run(['node', '--check'], input=script, text=True, check=True)
                nav_js = Path(__file__).resolve().parent / 'test_navigation.js'
                subprocess.run(['node', str(nav_js)], input=page, text=True, check=True)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_custom_settings_in_ipxe_menu(self):
        profile = {'kind': 'pbs-native', 'slug': 'pbs', 'filename': 'pbs.iso', 'title': 'PBS', 'enabled': True}
        server = ThreadingHTTPServer(('127.0.0.1', 0), pxe.App)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        custom_settings = {
            'mode_timeout_sec': 5,
            'default_mode': 'mode-low',
            'menu_timeout_sec': 15,
        }
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(pxe, 'profiles', return_value=[profile]), \
             patch.object(pxe, 'iso_names', return_value=[]), \
             patch.object(pxe.App, 'auth', return_value=True), patch.object(pxe, 'setup_needed', return_value=False), \
             patch.object(pxe, 'SETTINGS', Path(directory) / 'settings.json'):
            (Path(directory) / 'settings.json').write_text(json.dumps(custom_settings))
            thread.start()
            try:
                base = f'http://127.0.0.1:{server.server_port}'
                menu = urlopen(base + '/boot.ipxe').read().decode()
                self.assertIn('Display mode (boots 1024x768 default in 5s):', menu)
                self.assertIn('item --key 2 mode-low    [2] OllyPXE Lower Resolution Menu (1024x768) (Default)', menu)
                self.assertIn('choose --timeout 5000 --default mode-low display_mode || goto mode-low', menu)
                self.assertIn('choose --default local --timeout 15000 selected || goto local', menu)
                self.assertIn('item --key l local Boot local HDD / SSD (default)', menu)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_boot_events_logging_and_api(self):
        profile = {'kind': 'pbs-native', 'slug': 'pbs', 'filename': 'pbs.iso', 'title': 'PBS', 'enabled': True}
        def mock_auth(self_handler, browser=False):
            self_handler.user = {'username': 'admin', 'role': 'admin', 'bootstrap': False}
            return True
        server = ThreadingHTTPServer(('127.0.0.1', 0), pxe.App)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(pxe, 'ROOT', Path(directory)), \
             patch.object(pxe, 'AUTH_DB', Path(directory) / 'users.sqlite3'), \
             patch.object(pxe, 'profiles', return_value=[profile]), \
             patch.object(pxe, 'iso_names', return_value=[]), \
             patch.object(pxe.App, 'auth', mock_auth):
            thread.start()
            try:
                base = f'http://127.0.0.1:{server.server_port}'
                # Trigger boot.ipxe
                urlopen(base + '/boot.ipxe').read()
                # Trigger profile chain
                urlopen(base + '/boot/pbs.ipxe').read()

                # Check /api/boots
                res = urlopen(base + '/api/boots')
                self.assertEqual(res.status, 200)
                events = json.loads(res.read().decode())
                self.assertTrue(len(events) >= 2)
                self.assertEqual(events[0]['stage'], 'select')
                self.assertEqual(events[1]['stage'], 'ipxe-menu')

                # Check /api/status includes boot_events
                status_res = urlopen(base + '/api/status')
                status_data = json.loads(status_res.read().decode())
                self.assertIn('boot_events', status_data)
                self.assertTrue(len(status_data['boot_events']) >= 2)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_kernel_logging_and_api(self):
        def mock_auth(self_handler, browser=False):
            self_handler.user = {'username': 'admin', 'role': 'admin', 'bootstrap': False}
            return True
        server = ThreadingHTTPServer(('127.0.0.1', 0), pxe.App)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(pxe, 'ROOT', Path(directory)), \
             patch.object(pxe, 'AUTH_DB', Path(directory) / 'users.sqlite3'), \
             patch.object(pxe.App, 'auth', mock_auth):
            thread.start()
            try:
                base = f'http://127.0.0.1:{server.server_port}'
                # Direct DB insert check
                pxe.record_kernel_log('192.0.2.99', '[    0.000000] Linux version 6.13.0')
                logs = pxe.list_kernel_logs('192.0.2.99')
                self.assertEqual(len(logs), 1)
                self.assertIn('Linux version 6.13.0', logs[0]['message'])

                # HTTP POST check
                post_req = urllib.request.Request(
                    base + '/api/boots/log',
                    data=b'[    1.234567] amdgpu 0000:03:00.0: amdgpu: using IP block: gfx_v10_3',
                    headers={'Content-Type': 'text/plain'},
                    method='POST'
                )
                res = urlopen(post_req)
                self.assertEqual(res.status, 200)

                # HTTP GET check
                get_res = urlopen(base + '/api/boots/logs')
                self.assertEqual(get_res.status, 200)
                items = json.loads(get_res.read().decode())
                self.assertTrue(len(items) >= 2)
                messages = [it['message'] for it in items]
                self.assertTrue(any('amdgpu' in m for m in messages))
            finally:
                server.shutdown()
                thread.join()
                server.server_close()


if __name__ == '__main__':
    unittest.main()
