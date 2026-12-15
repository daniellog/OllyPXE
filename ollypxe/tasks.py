"""Background tasks, deployment workers, driver management, and catalog fetching for OllyPXE."""
import html
import http.client
import io
import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

from ollypxe.util import safe_member
from ollypxe.adapters import build_debian_loop_hook
from ollypxe.db import LOCK
from ollypxe.detector import detect_iso, inspect_iso

LOG = logging.getLogger('olly-pxe')

ROOT = Path(os.getenv('OLLY_PXE_ROOT', '/var/lib/olly-pxe'))
ISOS = Path(os.getenv('OLLY_PXE_ISO_DIR', '/mnt/isos'))
PROFILES = ROOT / 'profiles.json'
METADATA = ROOT / 'metadata.json'
BOOT = ROOT / 'bootfiles'
WINDOWS = ROOT / 'windows'
ASSETS = ROOT / 'assets'
DRIVERS = ROOT / 'drivers'
SETTINGS = ROOT / 'settings.json'
CATALOG_FILE = ROOT / 'catalog.json'
DRIVER_CATALOG_FILE = ROOT / 'driver_catalog.json'
CATALOG_LOCK = threading.Lock()
NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$')
TASKS = {}

DEFAULT_SETTINGS = {
    'mode_timeout_sec': 10,
    'default_mode': 'mode-1080p',
    'menu_timeout_sec': 30,
}

DEFAULT_CATALOG = [
    {'name': 'Ubuntu Desktop 24.04.4 LTS', 'category': 'os', 'desc': 'Canonical Ubuntu Desktop 64-bit installer with GNOME desktop.', 'filename': 'ubuntu-24.04-desktop-amd64.iso', 'url': 'https://releases.ubuntu.com/24.04/ubuntu-24.04.4-desktop-amd64.iso'},
    {'name': 'Ubuntu Server 24.04.4 LTS', 'category': 'os', 'desc': 'Canonical Ubuntu Server 64-bit minimal live installer.', 'filename': 'ubuntu-24.04-live-server-amd64.iso', 'url': 'https://releases.ubuntu.com/24.04/ubuntu-24.04.4-live-server-amd64.iso'},
    {'name': 'Debian 13.7.0 Netinst', 'category': 'os', 'desc': 'Debian minimal network installer for amd64 architecture.', 'filename': 'debian-13.7.0-amd64-netinst.iso', 'url': 'https://cdimage.debian.org/debian-cd/current/amd64/iso-cd/debian-13.7.0-amd64-netinst.iso'},
    {'name': 'Alpine Linux Standard 3.24.3', 'category': 'os', 'desc': 'Minimal security-oriented Alpine Linux standard x86_64 image.', 'filename': 'alpine-standard-3.24.3-x86_64.iso', 'url': 'https://dl-cdn.alpinelinux.org/alpine/latest-stable/releases/x86_64/alpine-standard-3.24.3-x86_64.iso'},
    {'name': 'Linux Mint 22.1 Cinnamon', 'category': 'os', 'desc': 'Linux Mint 22.1 "Xia" 64-bit Cinnamon desktop edition.', 'filename': 'linuxmint-22.1-cinnamon-64bit.iso', 'url': 'https://mirrors.kernel.org/linuxmint/stable/22.1/linuxmint-22.1-cinnamon-64bit.iso'},
    {'name': 'Fedora Workstation 44', 'category': 'os', 'desc': 'Fedora Workstation Live x86_64 installation media.', 'filename': 'Fedora-Workstation-Live-44-1.7.x86_64.iso', 'url': 'https://dl.fedoraproject.org/pub/fedora/linux/releases/44/Workstation/x86_64/iso/Fedora-Workstation-Live-44-1.7.x86_64.iso'},
    {'name': 'Bazzite (AMD/Intel)', 'category': 'os', 'desc': 'Gaming-focused OCI container-based Linux OS for PCs and handhelds.', 'filename': 'bazzite-stable-amd64.iso', 'url': 'https://download.bazzite.gg/bazzite-stable-amd64.iso'},
    {'name': 'CachyOS Desktop', 'category': 'os', 'desc': 'Performance-optimized Arch-based distribution with customized kernels.', 'filename': 'cachyos-desktop-linux-260809.iso', 'url': 'https://mirror.cachyos.org/ISO/desktop/260809/cachyos-desktop-linux-260809.iso'},
    {'name': 'Clonezilla Live', 'category': 'utility', 'desc': 'Disk imaging and bare-metal backup / restoration environment.', 'filename': 'clonezilla-live-3.3.3-37-amd64.iso', 'url': 'https://downloads.sourceforge.net/project/clonezilla/clonezilla_live_stable/3.3.3-37/clonezilla-live-3.3.3-37-amd64.iso'},
    {'name': 'GParted Live', 'category': 'utility', 'desc': 'Partition editor and disk management rescue toolkit.', 'filename': 'gparted-live-1.8.1-6-amd64.iso', 'url': 'https://downloads.sourceforge.net/project/gparted/gparted-live-stable/1.8.1-6/gparted-live-1.8.1-6-amd64.iso'},
    {'name': 'DBAN (Darik\'s Boot and Nuke)', 'category': 'utility', 'desc': 'Hard drive disk wiping and sanitisation utility.', 'filename': 'dban-2.3.0_i586.iso', 'url': 'https://downloads.sourceforge.net/project/dban/dban/dban-2.3.0/dban-2.3.0_i586.iso'},
]

DEFAULT_DRIVER_CATALOG = [
    {
        'name': 'VirtIO Windows Drivers (Fedora / Red Hat)',
        'vendor': 'Fedora / Red Hat',
        'desc': 'VirtIO network (NetKVM) & storage (viostor, vioscsi) drivers for KVM & Proxmox VE.',
        'filename': 'virtio-win.iso',
        'url': 'https://fedorapeople.org/groups/virt/virtio-win/direct-downloads/stable-virtio/virtio-win.iso',
        'category': 'virtio',
    },
]

DOS_DEVICE_NAMES = frozenset({
    'CON', 'PRN', 'AUX', 'NUL',
    'COM1', 'COM2', 'COM3', 'COM4', 'COM5', 'COM6', 'COM7', 'COM8', 'COM9',
    'LPT1', 'LPT2', 'LPT3', 'LPT4', 'LPT5', 'LPT6', 'LPT7', 'LPT8', 'LPT9',
})

DRIVER_ALLOWED_EXTS = frozenset({
    '.inf', '.sys', '.cat', '.dll', '.cer', '.txt', '.ini', '.json', '.mui', '.man'
})

VIRTIO_COMPONENTS = ('NetKVM', 'vioscsi', 'viostor')

WINPE_COMPONENTS = (
    ('intel-i219', '*i219*', 'e1d.inf'),
    ('intel-e1r', '*e1r*', 'e1r68x64.din'),
    ('intel-e2f', '*e2f*', 'e2f.inf'),
    ('realtek-pcie', '*rt640x64*', 'rt640x64.inf'),
    ('realtek-2.5g', '*rt25cx21x64*', 'rt25cx21x64.inf'),
    ('intel-vmd', ('*iaStorVD*', '*RstMw*'), 'RstMwService.exe'),
)

BOOT_METHOD = {
    'windows': 'Loads installation media into memory',
    'pbs-native': 'Loads installation media into memory',
    'pbs-iscsi': 'Loads installation media into memory',
    'pve-native': 'Loads installation media into memory',
    'linux-casper': 'Downloads installation media over the network',
    'clonezilla-live': 'Downloads installation media over the network',
    'dracut-cifs': 'Mounts ISO via CIFS share and attaches loopback',
    'archiso-nbd': 'Mounts raw ISO over HTTP loopback and NBD block export',
    'generic-iso': 'Boots the ISO directly over the network (HTTP, block device)',
}


def event(message, filename=None):
    LOG.info('%s: %s', filename or '-', message)


def safe_driver_path(rel):
    if not isinstance(rel, str) or not rel:
        return False
    if rel.startswith(('/', '-')):
        return False
    if '\\' in rel or '\x00' in rel:
        return False
    if any(ord(c) < 32 or ord(c) == 127 for c in rel):
        return False
    parts = rel.split('/')
    for part in parts:
        if not part or part in ('.', '..'):
            return False
        if part.endswith(('.', ' ')):
            return False
        stem = part.split('.')[0].upper()
        if stem in DOS_DEVICE_NAMES:
            return False
    leaf_ext = Path(parts[-1]).suffix.lower()
    return leaf_ext in DRIVER_ALLOWED_EXTS


def profiles():
    try:
        return json.loads(PROFILES.read_text())
    except FileNotFoundError:
        return []


def _write_json(target, items, sort_keys=False):
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix('.tmp')
    temp.write_text(json.dumps(items, indent=2, sort_keys=sort_keys) + '\n', encoding='utf-8')
    temp.replace(target)


def save(items):
    _write_json(PROFILES, items)


def metadata():
    try:
        return json.loads(METADATA.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def save_metadata(items):
    _write_json(METADATA, items, sort_keys=True)


def load_settings():
    try:
        stored = json.loads(SETTINGS.read_text())
    except (FileNotFoundError, ValueError):
        stored = {}
    merged = dict(DEFAULT_SETTINGS)
    for key, value in stored.items():
        if key == 'mode_timeout_ms' and 'mode_timeout_sec' not in stored:
            merged['mode_timeout_sec'] = max(0, int(value) // 1000)
        elif key == 'menu_timeout_ms' and 'menu_timeout_sec' not in stored:
            merged['menu_timeout_sec'] = max(0, int(value) // 1000)
        elif key in merged and (key in ('menu_timeout_sec', 'mode_timeout_sec') or value != ''):
            merged[key] = value
    return merged


def save_settings(items):
    _write_json(SETTINGS, items, sort_keys=True)


def _load_catalog_file(target, default):
    try:
        stored = json.loads(target.read_text(encoding='utf-8'))
        if isinstance(stored, list) and stored:
            return stored
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        if target.exists():
            LOG.warning('Failed to load catalog from %s: %s', target, exc)
    return [dict(it) for it in default]


def load_catalog():
    return _load_catalog_file(CATALOG_FILE, DEFAULT_CATALOG)


def save_catalog(items):
    _write_json(CATALOG_FILE, items, sort_keys=True)


def load_driver_catalog():
    return _load_catalog_file(DRIVER_CATALOG_FILE, DEFAULT_DRIVER_CATALOG)


def save_driver_catalog(items):
    _write_json(DRIVER_CATALOG_FILE, items, sort_keys=True)


def driver_catalog_status():
    items = load_driver_catalog()
    result = []
    for it in items:
        entry = dict(it)
        fn = entry.get('filename', '')
        ext = Path(fn).suffix.lower()
        if ext == '.iso':
            entry['downloaded'] = (ISOS / fn).is_file() or (DRIVERS / fn).is_file()
        else:
            entry['downloaded'] = (DRIVERS / fn).is_file() or (ISOS / fn).is_file()
        result.append(entry)
    return result


def fetch_catalog_url(url, timeout=5):
    opener = urllib.request.build_opener()
    opener.addheaders = [('User-Agent', 'OllyPXE-Catalog/1.0')]
    with opener.open(url, timeout=timeout) as resp:  # noqa: S310  (fixed https catalog URLs)
        return resp.read()


def scrape_catalog_updates(catalog):
    items = [dict(it) for it in catalog]

    # Ubuntu
    try:
        body = fetch_catalog_url('https://releases.ubuntu.com/24.04/').decode('utf-8', 'ignore')
        m_desk = re.findall(r'href=[\x22\x27](ubuntu-24\.04(?:\.\d+)?-desktop-amd64\.iso)[\x22\x27]', body)
        m_srv = re.findall(r'href=[\x22\x27](ubuntu-24\.04(?:\.\d+)?-live-server-amd64\.iso)[\x22\x27]', body)
        if m_desk:
            latest_desk = max(set(m_desk))
            for it in items:
                if it.get('filename', '').startswith('ubuntu-') and 'desktop' in it.get('filename', ''):
                    it['filename'] = latest_desk
                    it['url'] = f'https://releases.ubuntu.com/24.04/{latest_desk}'
        if m_srv:
            latest_srv = max(set(m_srv))
            for it in items:
                if it.get('filename', '').startswith('ubuntu-') and 'live-server' in it.get('filename', ''):
                    it['filename'] = latest_srv
                    it['url'] = f'https://releases.ubuntu.com/24.04/{latest_srv}'
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, IndexError, KeyError) as exc:
        LOG.debug('Catalog update failed for Ubuntu: %s', exc)

    # Debian
    try:
        body = fetch_catalog_url('https://cdimage.debian.org/debian-cd/current/amd64/iso-cd/').decode('utf-8', 'ignore')
        m_deb = re.findall(r'href=[\x22\x27](debian-(\d+\.\d+\.\d+)-amd64-netinst\.iso)[\x22\x27]', body)
        if m_deb:
            latest_deb, ver = max(set(m_deb), key=lambda x: [int(n) for n in x[1].split('.')])
            for it in items:
                if 'debian' in it.get('filename', '').lower():
                    it['filename'] = latest_deb
                    it['name'] = f'Debian {ver} Netinst'
                    it['url'] = f'https://cdimage.debian.org/debian-cd/current/amd64/iso-cd/{latest_deb}'
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, IndexError, KeyError) as exc:
        LOG.debug('Catalog update failed for Debian: %s', exc)

    # Alpine
    try:
        body = fetch_catalog_url('https://alpinelinux.org/downloads/').decode('utf-8', 'ignore')
        m_alp = re.findall(r'href=[\x22\x27](https?://[^\x22\x27]+/alpine-standard-(\d+\.\d+\.\d+)-x86_64\.iso)[\x22\x27]', body)
        if m_alp:
            latest_url, ver = max(set(m_alp), key=lambda x: [int(n) for n in x[1].split('.')])
            fn = latest_url.rsplit('/', 1)[-1]
            for it in items:
                if 'alpine-standard' in it.get('filename', '').lower():
                    it['filename'] = fn
                    it['name'] = f'Alpine Linux Standard {ver}'
                    it['url'] = latest_url
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, IndexError, KeyError) as exc:
        LOG.debug('Catalog update failed for Alpine: %s', exc)

    # Linux Mint
    try:
        body = fetch_catalog_url('https://linuxmint.com/download.php').decode('utf-8', 'ignore')
        m_mint = re.findall(r'href=[\x22\x27]edition\.php\?id=cinnamon[\x22\x27]', body)
        if m_mint:
            m_ver = re.search(r'Linux Mint (\d+(?:\.\d+)?)', body)
            if m_ver:
                ver = m_ver.group(1)
                for it in items:
                    if 'linuxmint' in it.get('filename', '').lower() and 'cinnamon' in it.get('filename', '').lower():
                        it['filename'] = f'linuxmint-{ver}-cinnamon-64bit.iso'
                        it['name'] = f'Linux Mint {ver} Cinnamon'
                        it['url'] = f'https://mirrors.kernel.org/linuxmint/stable/{ver}/linuxmint-{ver}-cinnamon-64bit.iso'
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, IndexError, KeyError) as exc:
        LOG.debug('Catalog update failed for Linux Mint: %s', exc)

    # Fedora
    try:
        body = fetch_catalog_url('https://fedoraproject.org/workstation/download').decode('utf-8', 'ignore')
        m_fed = re.findall(r'href=[\x22\x27](https?://[^\x22\x27]+/Fedora-Workstation-Live-(\d+)-[^\x22\x27]+\.x86_64\.iso)[\x22\x27]', body)
        if m_fed:
            latest_url, ver = max(set(m_fed), key=lambda x: int(x[1]))
            fn = latest_url.rsplit('/', 1)[-1]
            for it in items:
                if 'fedora-workstation' in it.get('filename', '').lower():
                    it['filename'] = fn
                    it['name'] = f'Fedora Workstation {ver}'
                    it['url'] = latest_url
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, IndexError, KeyError) as exc:
        LOG.debug('Catalog update failed for Fedora: %s', exc)

    # Clonezilla
    try:
        body = fetch_catalog_url('https://clonezilla.org/downloads.php').decode('utf-8', 'ignore')
        m_cz = re.findall(r'href=[\x22\x27][^\x22\x27]*download\.php\?file=clonezilla-live-(\d+\.\d+\.\d+-\d+)-amd64\.iso[\x22\x27]', body)
        if m_cz:
            latest_ver = max(set(m_cz))
            fn = f'clonezilla-live-{latest_ver}-amd64.iso'
            for it in items:
                if 'clonezilla' in it.get('filename', '').lower():
                    it['filename'] = fn
                    it['name'] = f'Clonezilla Live {latest_ver}'
                    it['url'] = f'https://downloads.sourceforge.net/project/clonezilla/clonezilla_live_stable/{latest_ver}/{fn}'
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, IndexError, KeyError) as exc:
        LOG.debug('Catalog update failed for Clonezilla: %s', exc)

    # GParted
    try:
        body = fetch_catalog_url('https://gparted.org/download.php').decode('utf-8', 'ignore')
        m_gp = re.findall(r'href=[\x22\x27][^\x22\x27]*gparted-live-(\d+\.\d+\.\d+-\d+)-amd64\.iso[\x22\x27]', body)
        if m_gp:
            latest_ver = max(set(m_gp))
            fn = f'gparted-live-{latest_ver}-amd64.iso'
            for it in items:
                if 'gparted' in it.get('filename', '').lower():
                    it['filename'] = fn
                    it['name'] = f'GParted Live {latest_ver}'
                    it['url'] = f'https://downloads.sourceforge.net/project/gparted/gparted-live-stable/{latest_ver}/{fn}'
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, IndexError, KeyError) as exc:
        LOG.debug('Catalog update failed for GParted: %s', exc)

    return items


def refresh_catalog():
    with CATALOG_LOCK:
        updated = scrape_catalog_updates(load_catalog())
        save_catalog(updated)
        return updated


def refresh_catalog_loop():
    while True:
        try:
            refresh_catalog()
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, json.JSONDecodeError, RuntimeError) as exc:
            LOG.warning('Catalog refresh background task failed: %s', exc)
        time.sleep(24 * 3600)


def iso_names():
    try:
        return sorted(p.name for p in ISOS.iterdir() if p.is_file() and p.suffix.lower() == '.iso')
    except FileNotFoundError:
        return []


def iso_library():
    imported = {p['filename']: p for p in profiles()}
    meta = metadata()
    return [{'filename': name, 'size': (ISOS / name).stat().st_size, 'profile': imported.get(name), 'meta': meta.get(name)} for name in iso_names()]


def scan_iso(filename):
    if filename not in iso_names() or not NAME.fullmatch(filename):
        raise ValueError('Unknown ISO')
    meta = detect_iso(ISOS / filename)
    with LOCK:
        items = metadata()
        items[filename] = meta
        save_metadata(items)
    return meta


def task(filename, state, message, progress=0, debug=False):
    if debug or message.startswith('Downloading:'):
        LOG.debug('%s: [%s%%] %s', filename, progress, message)
    else:
        LOG.info('%s: [%s%%] %s', filename, progress, message)
    with LOCK:
        TASKS[filename] = {'state': state, 'message': message, 'progress': progress}


def scan_worker(filename):
    try:
        task(filename, 'working', 'Inspecting ISO metadata...', 10)
        meta = scan_iso(filename)
        task(filename, 'ready', f"Detected: {meta['os']} {meta['version']}", 100)
        event(f"Scan complete: {meta['os']} {meta['version']}", filename)
    except Exception as exc:  # noqa: BLE001
        task(filename, 'error', str(exc)[:300])
        event('Scan failed: ' + str(exc)[:200], filename)


def extract_one(iso, internal, target):
    if not safe_member(internal):
        raise ValueError('Unsafe ISO member path')
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix('.tmp')
    with temp.open('wb') as out:
        subprocess.run(['7z', 'x', '-so', '-spd', str(iso), internal], stdout=out, stderr=subprocess.PIPE, check=True)
    if not temp.stat().st_size:
        raise RuntimeError('Empty extracted file: ' + internal)
    temp.replace(target)


def _extract_virtio_component(iso, component, dest):
    dest.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp())
    try:
        subprocess.run(['7z', 'e', '-y', f'-o{tmp}', str(iso), f'{component}/w11/amd64/'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        for f in tmp.rglob('*'):
            if f.is_file() and f.suffix.lower() in ('.inf', '.sys', '.cat'):
                shutil.copy2(f, dest / f.name)
    except (subprocess.CalledProcessError, FileNotFoundError):
        pass
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _extract_cab_component(cab, pattern, dest):
    dest.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp())
    args = list(pattern) if isinstance(pattern, (list, tuple)) else [pattern]
    try:
        subprocess.run(['7z', 'e', '-y', '-r', f'-o{tmp}', str(cab)] + args,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        for f in tmp.rglob('*'):
            if f.is_file() and f.suffix.lower() in ('.inf', '.sys', '.cat', '.dll', '.exe', '.din', '.bin'):
                shutil.copy2(f, dest / f.name)
    except (subprocess.CalledProcessError, FileNotFoundError):
        pass
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def ensure_virtio_drivers():
    """Populate DRIVERS/virtio-<name> from a virtio-win ISO in the library or DRIVERS."""
    candidates = []
    for d in (ISOS, DRIVERS):
        if d.is_dir():
            for p in d.iterdir():
                if p.is_file() and p.suffix.lower() == '.iso' and 'virtio-win' in p.name.lower():
                    candidates.append(p)
    if not candidates:
        return
    iso_path = min(candidates)
    for component in VIRTIO_COMPONENTS:
        leaf = component.lower()
        dest = DRIVERS / ('virtio-' + leaf)
        if not (dest / (leaf + '.inf')).is_file():
            _extract_virtio_component(iso_path, component, dest)


def ensure_winpe_drivers():
    """Populate DRIVERS/<name> from a WinPE driver pack CAB in ISOs or DRIVERS."""
    candidates = []
    for d in (ISOS, DRIVERS):
        if d.is_dir():
            for p in d.iterdir():
                if p.is_file() and p.suffix.lower() == '.cab' and ('winpe' in p.name.lower() or d == DRIVERS):
                    candidates.append(p)
    if not candidates:
        return
    for cab in sorted(candidates):
        for name, pattern, check_inf in WINPE_COMPONENTS:
            dest = DRIVERS / name
            if not (dest / check_inf).is_file():
                _extract_cab_component(cab, pattern, dest)


def auto_extract_driver_pack(target_path):
    p = Path(target_path)
    ext = p.suffix.lower()
    if ext == '.iso' or 'virtio' in p.name.lower():
        ensure_virtio_drivers()
    if ext == '.cab':
        ensure_winpe_drivers()
    if ext == '.zip':
        stem = p.stem
        dest = DRIVERS / stem
        if not dest.is_dir():
            with p.open('rb') as f:
                upload_driver_zip(p.name, f)


def driver_packages():
    ensure_virtio_drivers()
    ensure_winpe_drivers()
    packages = []
    if DRIVERS.is_dir():
        for d in sorted(DRIVERS.iterdir()):
            if d.is_dir() and any(f.is_file() and f.name.lower().endswith('.inf') for f in d.rglob('*')):
                packages.append((d.name, d))
    return packages


def wim_image_count(boot_wim):
    info = subprocess.run(['wimlib-imagex', 'info', str(boot_wim)],
                          capture_output=True, text=True, check=True).stdout
    match = re.search(r'Image Count:\s*(\d+)', info)
    return int(match.group(1)) if match else 1


def inject_windows_drivers(boot_wim):
    packages = driver_packages()
    if not packages:
        return False
    count = wim_image_count(boot_wim)
    for index in range(1, count + 1):
        for name, path in packages:
            subprocess.run(['wimlib-imagex', 'update', str(boot_wim), str(index),
                            '--command', f'add {path} /drivers/{name}'],
                           capture_output=True, check=True)
    return True


def driver_package_names():
    return [d.name for d in sorted(DRIVERS.iterdir()) if d.is_dir() and any(f.is_file() and f.name.lower().endswith('.inf') for f in d.rglob('*'))] if DRIVERS.is_dir() else []


def upload_driver_zip(name, data):
    """Unpack a driver archive given as bytes or a seekable binary file."""
    if not name.lower().endswith('.zip') or not NAME.fullmatch(name):
        raise ValueError('Driver package must be a .zip archive')
    stem = name[:-4]
    target = DRIVERS / stem
    source = io.BytesIO(data) if isinstance(data, (bytes, bytearray)) else data
    extracting = False
    try:
        source.seek(0)
        with zipfile.ZipFile(source) as archive:
            infos = [m for m in archive.infolist() if not m.is_dir()]
            if not any(m.filename.lower().endswith('.inf') for m in infos):
                raise ValueError('Archive must contain at least one .inf driver file')
            if len(infos) > 5000:
                raise ValueError('Driver archive exceeds maximum file count (5000)')
            total_uncompressed = 0
            for member in infos:
                if (member.external_attr >> 16) & 0o170000 == 0o120000:
                    raise ValueError('Symlinks not allowed in driver archive')
                if member.file_size > 128 * 1024 * 1024:
                    raise ValueError(f'File {member.filename} exceeds maximum size limit (128 MiB)')
                total_uncompressed += member.file_size
                if total_uncompressed > 512 * 1024 * 1024:
                    raise ValueError('Driver archive exceeds total uncompressed size limit (512 MiB)')
                rel = member.filename.replace('\\', '/')
                if not safe_driver_path(rel):
                    raise ValueError('Unsafe path in driver archive')

            if target.exists():
                shutil.rmtree(target, ignore_errors=True)
            target.mkdir(parents=True, exist_ok=True)
            extracting = True

            total_extracted = 0
            for member in infos:
                rel = member.filename.replace('\\', '/')
                dest = (target / rel).resolve()
                if not dest.is_relative_to(target.resolve()):
                    raise ValueError('Unsafe path in driver archive')
                dest.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as src, open(dest, 'wb') as out:
                    while True:
                        chunk = src.read(65536)
                        if not chunk:
                            break
                        total_extracted += len(chunk)
                        if total_extracted > 512 * 1024 * 1024:
                            raise ValueError('Driver archive exceeds total uncompressed size limit (512 MiB)')
                        out.write(chunk)
    except Exception:
        # Validation failures must not delete a previously installed package of the same name.
        if extracting and target.exists():
            shutil.rmtree(target, ignore_errors=True)
        raise
    return stem


def delete_driver_package(name):
    if not NAME.fullmatch(name):
        raise ValueError('Invalid driver package name')
    target = DRIVERS / name
    if target.is_dir():
        shutil.rmtree(target)
        return
    if target.is_file():
        target.unlink()
        return
    iso_target = ISOS / name
    if iso_target.is_file():
        iso_target.unlink()
        return
    raise ValueError('Unknown driver package')


def deploy_iso(filename, inject_drivers=False):
    if filename not in iso_names() or not NAME.fullmatch(filename):
        raise ValueError('Unknown ISO')
    task(filename, 'working', 'Reading ISO contents...', 15)
    iso = ISOS / filename
    slug = re.sub('[^a-z0-9-]', '-', iso.stem.lower().replace('_', '-').replace('.', '-'))[:100].strip('-')
    meta, paths = inspect_iso(iso)
    kind = meta['adapter']
    injected = False
    if kind == 'windows':
        target = WINDOWS / slug
        target.mkdir(parents=True, exist_ok=True)
        task(filename, 'working', 'Extracting Windows Setup files...', 35)
        subprocess.run(['7z', 'x', str(iso), f'-o{target}', '-y'], capture_output=True, check=True)
        if not (target / 'sources/boot.wim').is_file() or not (target / 'setup.exe').is_file():
            raise RuntimeError('Windows ISO is missing setup.exe or sources/boot.wim')
        if inject_drivers:
            task(filename, 'working', 'Injecting drivers into boot.wim...', 65)
            injected = inject_windows_drivers(target / 'sources/boot.wim')
            if not injected:
                event('No injectable drivers found; boot.wim left unchanged', filename)
    elif kind in ('pbs-native', 'pve-native'):
        target = BOOT / slug
        task(filename, 'working', 'Extracting Proxmox kernel...', 45)
        extract_one(iso, paths['boot/linux26'], target / 'vmlinuz')
        task(filename, 'working', 'Extracting Proxmox initrd...', 75)
        extract_one(iso, paths['boot/initrd.img'], target / 'initrd')
    elif kind == 'clonezilla-live':
        target = BOOT / slug
        for member, leaf in (('live/vmlinuz', 'vmlinuz'), ('live/initrd.img', 'initrd'), ('live/filesystem.squashfs', 'filesystem.squashfs')):
            task(filename, 'working', 'Extracting ' + member, 60)
            extract_one(iso, paths[member], target / leaf)
    elif kind == 'linux-casper':
        target = BOOT / slug
        task(filename, 'working', 'Extracting Linux kernel...', 40)
        extract_one(iso, paths['casper/vmlinuz'], target / 'vmlinuz')
        task(filename, 'working', 'Extracting Linux initrd...', 75)
        key = 'casper/initrd' if 'casper/initrd' in paths else 'casper/initrd.lz'
        extract_one(iso, paths[key], target / 'initrd')
    elif kind == 'dracut-cifs':
        target = BOOT / slug
        task(filename, 'working', 'Extracting Dracut kernel...', 40)
        vmlinuz_path = paths.get('images/pxeboot/vmlinuz') or paths.get('boot/x86_64/loader/linux')
        extract_one(iso, vmlinuz_path, target / 'vmlinuz')
        task(filename, 'working', 'Extracting Dracut initrd...', 75)
        initrd_path = paths.get('images/pxeboot/initrd.img') or paths.get('boot/x86_64/loader/initrd')
        extract_one(iso, initrd_path, target / 'initrd')
    elif kind == 'archiso':
        target = BOOT / slug
        task(filename, 'working', 'Extracting Archiso kernel...', 30)
        k_list = [p for p in paths if p.startswith('arch/boot/') and 'vmlinuz' in p]
        i_list = [p for p in paths if p.startswith('arch/boot/') and ('initramfs' in p or 'initrd' in p)]
        default_k = next((p for p in k_list if 'lts' not in p.lower()), k_list[0] if k_list else None)
        default_i = next((p for p in i_list if 'lts' not in p.lower() and 'fallback' not in p.lower()), i_list[0] if i_list else None)
        if not default_k or not default_i:
            raise ValueError('Archiso kernel or initramfs not found in ISO')
        extract_one(iso, paths[default_k], target / 'vmlinuz')
        task(filename, 'working', 'Extracting Archiso initramfs...', 50)
        extract_one(iso, paths[default_i], target / 'initrd')
        lts_k = next((p for p in k_list if 'lts' in p.lower()), None)
        lts_i = next((p for p in i_list if 'lts' in p.lower() and 'fallback' not in p.lower()), None)
        has_lts = False
        if lts_k and lts_i:
            task(filename, 'working', 'Extracting Archiso LTS kernel...', 65)
            extract_one(iso, paths[lts_k], target / 'vmlinuz-lts')
            extract_one(iso, paths[lts_i], target / 'initrd-lts')
            has_lts = True
        task(filename, 'working', 'Extracting airootfs filesystem...', 80)
        airootfs = next((p for p in paths if p.endswith(('/airootfs.sfs', '/airootfs.erofs'))), None)
        if not airootfs:
            raise ValueError('Archiso airootfs image not found in ISO')
        extract_one(iso, paths[airootfs], target / airootfs)
        for extra in ('airootfs.sha512', 'airootfs.sfs.sha512', 'airootfs.sig', 'airootfs.sfs.sig'):
            extra_path = next((p for p in paths if p.endswith('/' + extra)), None)
            if extra_path:
                extract_one(iso, paths[extra_path], target / extra_path)
        if 'arch/version' in paths:
            extract_one(iso, paths['arch/version'], target / 'arch/version')
    elif kind == 'archiso-nbd':
        task(filename, 'working', 'Configuring Archiso zero-extraction boot...', 75)
        # archiso-nbd boots the raw ISO directly without file extraction
    elif kind == 'debian-installer':
        target = BOOT / slug
        task(filename, 'working', 'Extracting Debian kernel...', 30)
        vmlinuz_path = paths.get('install.amd/vmlinuz') or paths.get('install.386/vmlinuz') or paths.get('install/vmlinuz')
        if not vmlinuz_path:
            raise ValueError('Debian kernel not found in ISO')
        extract_one(iso, paths[vmlinuz_path] if vmlinuz_path in paths else vmlinuz_path, target / 'vmlinuz')
        task(filename, 'working', 'Extracting Debian initrd...', 60)
        initrd_path = paths.get('install.amd/initrd.gz') or paths.get('install.386/initrd.gz') or paths.get('install/initrd.gz')
        if not initrd_path:
            raise ValueError('Debian initrd not found in ISO')
        extract_one(iso, paths[initrd_path] if initrd_path in paths else initrd_path, target / 'initrd')
        task(filename, 'working', 'Generating Debian loop hook...', 85)
        build_debian_loop_hook(iso, paths, target / 'debian-loop-hook.cpio')
    elif kind == 'generic-iso':
        task(filename, 'working', 'Registering direct ISO boot...', 75)
    else:
        raise ValueError('Unsupported ISO layout')
    profile = {'slug': slug, 'filename': filename, 'kind': kind, 'title': iso.stem, 'enabled': True}
    if injected:
        profile['inject_drivers'] = True
    if meta.get('kernel_path'):
        profile['kernel_path'] = meta['kernel_path']
    if meta.get('initrd_path'):
        profile['initrd_path'] = meta['initrd_path']
    if kind == 'clonezilla-live':
        profile['args'] = meta['boot_args']
    if kind == 'dracut-cifs':
        profile['volume'] = meta.get('volume') or 'Bazzite-Live'
    if kind in ('archiso', 'archiso-nbd'):
        if has_lts:
            profile['has_lts'] = True
        if meta.get('archisobasedir'):
            profile['archisobasedir'] = meta['archisobasedir']
        if meta.get('boot_args'):
            profile['args'] = meta['boot_args']
    with LOCK:
        save([p for p in profiles() if p['slug'] != slug] + [profile])
        items = metadata()
        items[filename] = meta
        save_metadata(items)
    return profile


def deploy_worker(filename, inject_drivers=False):
    try:
        event('Deploy started', filename)
        task(filename, 'working', 'Inspecting ISO layout...', 5)
        profile = deploy_iso(filename, inject_drivers)
        task(filename, 'ready', f"Ready: {profile['kind']}", 100)
        event(f"Deployed as {profile['kind']}", filename)
    except Exception as exc:  # noqa: BLE001
        task(filename, 'error', str(exc)[:300])
        event('Deploy failed: ' + str(exc)[:200], filename)


def remove_iso(filename):
    if filename not in iso_names() or not NAME.fullmatch(filename):
        raise ValueError('Unknown ISO')
    with LOCK:
        items = profiles()
        profile = next((p for p in items if p['filename'] == filename), None)
        if profile:
            shutil.rmtree((WINDOWS if profile['kind'] == 'windows' else BOOT) / profile['slug'], ignore_errors=True)
            save([p for p in items if p['filename'] != filename])
        meta = metadata()
        meta.pop(filename, None)
        save_metadata(meta)
        (ISOS / filename).unlink()
    event('Deleted ISO and extracted boot files', filename)


def delete_worker(filename):
    try:
        task(filename, 'working', 'Deleting ISO and boot files...', 50)
        remove_iso(filename)
        task(filename, 'ready', 'Deleted', 100)
    except Exception as exc:  # noqa: BLE001
        task(filename, 'error', str(exc)[:300])
        event('Delete failed: ' + str(exc)[:200], filename)


def undeploy_iso(filename):
    if filename not in iso_names() or not NAME.fullmatch(filename):
        raise ValueError('Unknown ISO')
    with LOCK:
        items = profiles()
        profile = next((p for p in items if p['filename'] == filename), None)
        if not profile:
            raise ValueError('ISO not deployed')
        shutil.rmtree((WINDOWS if profile['kind'] == 'windows' else BOOT) / profile['slug'], ignore_errors=True)
        save([p for p in items if p['filename'] != filename])
    event('Undeployed (ISO kept in library)', filename)
    return profile


def rename_iso(filename, new_name):
    if filename not in iso_names() or not NAME.fullmatch(filename):
        raise ValueError('Unknown ISO')
    if not NAME.fullmatch(new_name) or not new_name.lower().endswith('.iso'):
        raise ValueError('Invalid ISO name')
    if new_name in iso_names():
        raise ValueError('ISO already exists')
    with LOCK:
        (ISOS / filename).replace(ISOS / new_name)
        items = profiles()
        for profile in items:
            if profile['filename'] == filename:
                profile['filename'] = new_name
        save(items)
        meta = metadata()
        if filename in meta:
            meta[new_name] = meta.pop(filename)
            save_metadata(meta)
    event(f'Renamed to {new_name}', filename)


ALLOW_PRIVATE_FETCH = os.getenv('OLLY_PXE_FETCH_ALLOW_PRIVATE', '').lower() in ('1', 'true', 'yes')
ISO_FETCH_LIMIT = 30 * 1024**3
DRIVER_FETCH_LIMIT = 10 * 1024**3


def _address_blocked(address):
    """Loopback/link-local/reserved targets are always refused; private LAN ranges unless OLLY_PXE_FETCH_ALLOW_PRIVATE is set."""
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    if address.is_loopback or address.is_link_local or address.is_unspecified or address.is_multicast or address.is_reserved:
        return True
    return not address.is_global and not ALLOW_PRIVATE_FETCH


def _blocked_address(host):
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return True
    for info in infos:
        try:
            address = ipaddress.ip_address(info[4][0].split('%')[0])
        except ValueError:
            continue
        if _address_blocked(address):
            return True
    return False


def _guarded_create_connection(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
    """Resolve and connect in one step so the checked address is the one actually used (no DNS rebinding window)."""
    host, port = address
    last_error = None
    for family, socktype, proto, _, sockaddr in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        if _address_blocked(ipaddress.ip_address(sockaddr[0].split('%')[0])):
            raise OSError('Connection to a blocked address refused')
        sock = socket.socket(family, socktype, proto)
        try:
            if timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
            return sock
        except OSError as exc:
            last_error = exc
            sock.close()
    raise last_error or OSError('No addresses to connect to')


class _GuardedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _guarded_create_connection


class _GuardedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _guarded_create_connection


class _GuardedHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_GuardedHTTPConnection, req)


class _GuardedHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_GuardedHTTPSConnection, req, context=self._context)


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        host = urlsplit(newurl).hostname
        if not host or _blocked_address(host):
            raise urllib.error.URLError('Redirect to a blocked address')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _validated_fetch_name(url, filename, allowed_exts, name_error, extension_error):
    parsed = urlsplit(url)
    if parsed.scheme not in ('http', 'https'):
        raise ValueError('Only http and https URLs are supported')
    if not parsed.hostname:
        raise ValueError('Invalid URL')
    if _blocked_address(parsed.hostname):
        raise ValueError('URL resolves to a blocked address')
    name = filename or unquote(parsed.path.rsplit('/', 1)[-1])
    if not NAME.fullmatch(name):
        raise ValueError(name_error)
    if Path(name).suffix.lower() not in allowed_exts:
        raise ValueError(extension_error)
    return name


def validate_fetch_url(url, filename=None):
    name = _validated_fetch_name(url, filename, ('.iso',), 'URL path must end in .iso', 'URL path must end in .iso')
    if name in iso_names():
        raise ValueError('ISO already exists')
    return name


def validate_driver_fetch_url(url, filename=None):
    name = _validated_fetch_name(url, filename, ('.cab', '.zip', '.iso'), 'Invalid filename characters', 'Driver package URL path must end in .cab, .zip, or .iso')
    if (DRIVERS / name).is_file() or (ISOS / name).is_file():
        raise ValueError('Driver package already exists')
    return name


def _download(url, name, dest_dir, limit, too_large):
    """Stream `url` into dest_dir/name via a .uploading temp file, reporting progress; returns bytes written."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    temp = dest_dir / (name + '.uploading')
    task(name, 'working', 'Starting download...', 0)
    total = 0
    try:
        request = urllib.request.Request(url, headers={'User-Agent': 'olly-pxe'})  # noqa: S310  (scheme validated by validate_*_url)
        opener = urllib.request.build_opener(_GuardedHTTPHandler, _GuardedHTTPSHandler, _SafeRedirect)
        with opener.open(request, timeout=30) as response, temp.open('wb') as out:
            declared = int(response.headers.get('Content-Length') or 0)
            if declared > limit:
                raise ValueError(too_large)
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise ValueError(too_large)
                out.write(chunk)
                if declared > 0:
                    pct = min(99, int((total / declared) * 100))
                    msg = f"Downloading: {total // (1024 * 1024)} / {declared // (1024 * 1024)} MiB ({pct}%)"
                else:
                    pct = 0
                    msg = f"Downloading: {total // (1024 * 1024)} MiB"
                task(name, 'working', msg, pct)
        if total == 0:
            raise RuntimeError('Empty download')
        temp.replace(dest_dir / name)
    finally:
        temp.unlink(missing_ok=True)
    return total


def fetch_url(url, filename=None):
    name = validate_fetch_url(url, filename)
    event('Downloading ISO from URL', name)
    total = _download(url, name, ISOS, ISO_FETCH_LIMIT, 'ISO too large')
    event(f'Download complete ({total // (1024 * 1024)} MiB)', name)
    if name.lower().startswith('virtio-win'):
        try:
            auto_extract_driver_pack(ISOS / name)
        except Exception as exc:  # noqa: BLE001
            LOG.warning('Failed auto-extracting driver pack from %s: %s', name, exc)
    task(name, 'working', 'Download complete, queuing scan...', 100)
    kick_scan(name)
    return name


def fetch_driver_url(url, filename=None):
    name = validate_driver_fetch_url(url, filename)
    ext = Path(name).suffix.lower()
    dest_dir = ISOS if ext == '.iso' else DRIVERS
    event('Downloading driver package from URL', name)
    total = _download(url, name, dest_dir, DRIVER_FETCH_LIMIT, 'Driver package too large')
    event(f'Driver package download complete ({total // (1024 * 1024)} MiB)', name)
    task(name, 'working', 'Extracting drivers...', 100)
    try:
        auto_extract_driver_pack(dest_dir / name)
        task(name, 'idle', 'Downloaded and extracted')
        event('Driver package downloaded and extracted', name)
    except Exception as exc:  # noqa: BLE001
        task(name, 'error', f'Downloaded but extraction failed: {str(exc)[:200]}')
        event(f'Driver extraction failed: {str(exc)[:200]}', name)
    if ext == '.iso':
        kick_scan(name)
    return name


def _fetch_worker(fetch, label, url, name):
    try:
        fetch(url, name)
    except Exception as exc:  # noqa: BLE001
        task(name, 'error', str(exc)[:300])
        event(f'{label} failed: ' + str(exc)[:200], name)


def fetch_worker(url, name):
    _fetch_worker(fetch_url, 'URL fetch', url, name)


def fetch_driver_worker(url, name):
    _fetch_worker(fetch_driver_url, 'Driver download', url, name)


def kick_scan(filename, force=False):
    with LOCK:
        cur = TASKS.get(filename, {})
        if not force and cur.get('state') == 'working' and cur.get('message') != 'Download complete, queuing scan...':
            return
        TASKS[filename] = {'state': 'working', 'message': 'Queued scan'}
    threading.Thread(target=scan_worker, args=(filename,), daemon=True).start()


def support_label(kind):
    return {
        'windows': 'Windows Setup (wimboot)',
        'linux-casper': 'Linux casper',
        'clonezilla-live': 'Clonezilla Live (HTTP squashfs)',
        'pve-native': 'Proxmox VE (native)',
        'pbs-native': 'Proxmox Backup Server (native)',
        'pbs-iscsi': 'Proxmox Backup Server (native)',
        'dracut-cifs': 'Dracut Live (CIFS loopback)',
        'archiso-nbd': 'Archiso Live (HTTP loopback + NBD)',
        'generic-iso': 'Direct ISO boot (sanboot)',
    }.get(kind, 'unsupported' if kind == 'unsupported' else 'not detected')


def boot_primary(m, p):
    if not p:
        return 'Not deployed', 'neutral'
    status = m.get('adapter_status', 'undetermined')
    if status == 'supported-static':
        return 'Ready to boot', 'ok'
    if status == 'candidate-needs-validation':
        return 'Needs testing', 'warn'
    return 'Not supported yet', 'bad'


def boot_method_line(kind, m):
    text = BOOT_METHOD.get(kind)
    if not text:
        return ''
    ram = None
    if kind == 'windows' and m.get('boot_wim_size'):
        ram = f"boot.wim ~{m['boot_wim_size']} MiB is loaded into RAM"
    elif kind in ('pbs-native', 'pbs-iscsi', 'pve-native'):
        ram = 'ISO is loaded into RAM by initrd injection'
    elif kind == 'dracut-cifs':
        ram = 'Kernel and initrd loaded into RAM; ISO streamed over SMB'
    return text + ((' · ' + ram) if ram else '')


_ARCH_PATTERNS = (
    (r'aarch64|arm64', 'arm64'),
    (r'x86[-_]?64|amd64|x64|64[-_]?bit', 'amd64'),
    (r'i[3-6]86|x86(?![-_]?64)|ia32', 'x86'),
)

def iso_labels(m, filename='', profile=None):
    """Derived boot labels: firmware support, architecture and base distro.

    Only `archiso-nbd` is UEFI-only (it chains `bios-unsupported` on legacy firmware);
    every other adapter boots from both BIOS and UEFI.
    """
    m = m or {}
    kind = (profile or {}).get('kind') or m.get('adapter')
    firmware = 'UEFI only' if kind == 'archiso-nbd' else 'BIOS + UEFI'
    arch = str(m['arch']) if m.get('arch') else None
    if not arch:
        text = f"{filename or ''} {m.get('volume') or ''}".lower()
        arch = next((name for pattern, name in _ARCH_PATTERNS if re.search(pattern, text)), None)
    osn = str(m.get('os') or '').strip()
    low = osn.lower()
    if not low:
        distro = None
    elif 'cachy' in low:
        distro = 'Arch'
    elif 'bazzite' in low:
        distro = 'Fedora'
    elif 'mint' in low:
        distro = 'Ubuntu'
    elif 'windows' in low:
        distro = 'Windows'
    else:
        distro = {'arch linux': 'Arch', 'unknown': ''}.get(low, osn)
    return {'firmware': firmware, 'arch': arch, 'distro': distro or None}

def menu_label(p, m):
    """Concise suffix for an iPXE menu item, or '' when the ISO has not been scanned."""
    if not m:
        return ''
    labels = iso_labels(m, p.get('filename') or '', p)
    parts = [labels['firmware']]
    if labels['arch']:
        parts.append(labels['arch'])
    if labels['distro'] and labels['distro'].lower() not in (p.get('title') or '').lower():
        parts.append(labels['distro'])
    return ' [' + ' | '.join(parts) + ']'

def os_label(m):
    osn = html.escape(str(m.get('os') or 'unknown'))
    ver = m.get('version')
    if m.get('os') == 'Bazzite' and ver == 'rolling release':
        return '<strong>Bazzite</strong> <span class=sub>(rolling release)</span>'
    parts = [f'<strong>{osn}</strong>']
    if ver and ver not in ('unknown', None):
        v = html.escape(str(ver))
        if m.get('version_source') == 'filename-hint':
            v += ' <span class=tag title="Release read from the ISO filename, not from image metadata">filename hint</span>'
        parts.append(f'<span class=sub>{v}</span>')
    return ' '.join(parts)


def is_windows_iso(name, profile=None):
    if profile and profile.get('kind') == 'windows':
        return True
    m = metadata().get(name) or {}
    if m.get('adapter') == 'windows':
        return True
    os_name = (m.get('os') or '').lower()
    return 'windows' in os_name or name.lower().startswith('win')


def meta_cell(name, profile=None):
    m = metadata().get(name)
    if not m:
        return '<td class=unknown>not scanned</td>'
    bits = []
    if m.get('build'):
        bits.append('build ' + html.escape(str(m['build'])))
    if m.get('editions'):
        bits.append(str(m['editions']) + ' editions')
    if m.get('codename'):
        bits.append(html.escape(str(m['codename'])))
    if m.get('minimum_client_version'):
        bits.append('MinClient ' + html.escape(str(m['minimum_client_version'])))
    detail = ' &middot; '.join(bits)
    labels = iso_labels(m, name, profile)
    chips = ''.join(f'<span class=tag>{html.escape(labels[k])}</span> ' for k in ('firmware', 'arch', 'distro') if labels.get(k))
    return (f"<td>{os_label(m)}"
            f"{('<div class=sub>' + detail + '</div>') if detail else ''}"
            f"{('<div>' + chips.strip() + '</div>') if chips else ''}"
            f"<small>via {html.escape(str(m.get('source','none')))} &middot; {html.escape(str(m.get('confidence','none')))} confidence</small></td>")


def evidence_summary(evidence, notes):
    parts = []
    if evidence:
        n = len(evidence)
        parts.append(f"{n} detection cue{'s' if n != 1 else ''}")
    if notes:
        n = len(notes)
        parts.append(f"{n} inspection note{'s' if n != 1 else ''}")
    return ', '.join(parts) if parts else 'None recorded'


def boot_cell(name, p):
    m = metadata().get(name) or {}
    kind = p['kind'] if p else m.get('adapter', 'unknown')
    primary, cls = boot_primary(m, p)
    method = boot_method_line(kind, m)
    fields = [
        ('ISO injection', m.get('injection_state', 'undetermined')),
        ('Boot validation', m.get('boot_verification', 'Not hardware-verified by static inspection')),
        ('Confidence', m.get('capability_confidence', 'none')),
        ('Rationale', m.get('rationale', 'Awaiting scan'))
    ]
    rows = ''.join(f'<tr><th scope="row">{html.escape(label)}</th><td>{html.escape(value)}</td></tr>' for label, value in fields)
    evidence = m.get('evidence', [])
    notes = m.get('inspection_notes', [])
    if evidence or notes:
        raw = html.escape('\n'.join(evidence + notes))
        rows += (f'<tr><th scope="row">Evidence</th><td>{html.escape(evidence_summary(evidence, notes))}'
                 f'<details class=evidence><summary>Raw evidence</summary><pre>{raw}</pre></details></td></tr>')
    return (f'<td><span class="badge {cls}">{html.escape(primary)}</span>'
            f"{('<br><small>' + html.escape(method) + '</small>') if method else ''}"
            f'<details class=tech><summary>Technical details</summary>'
            f'<table class="boot-method"><caption>Boot method and detection evidence</caption><tbody>{rows}</tbody></table></details></td>')
