#!/usr/bin/env python3
"""HTTP boot server and ISO catalogue for OllyPXE."""
import base64
import hashlib
import hmac
import html
import io
import ipaddress
import json
import logging
import os
import re
import secrets
import selectors
import shlex
import shutil
import socket
import sqlite3
import stat
import struct
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

SCAN_VERSION = 6
SCAN_LOCK = threading.Lock()
INSPECT_BYTES = 512 * 1024 * 1024
WIM_MAGIC = b'MSWIM\0\0\0'
WIM_XML_CAP = 768 * 1024 * 1024
WIM_XML_MAX = 4 * 1024 * 1024
ARCH_NAMES = {'9': 'amd64', '0': 'x86', '5': 'arm', '12': 'arm64', '6': 'ia64'}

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
    {'name': 'Hiren\'s BootCD PE', 'category': 'utility', 'desc': 'Windows 11 PE rescue and diagnosis disc loaded with diagnostic tools.', 'filename': 'HBCD_PE_x64.iso', 'url': 'https://www.hirensbootcd.org/files/HBCD_PE_x64.iso'}
]
CATALOG = [dict(it) for it in DEFAULT_CATALOG]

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

def profile_category(profile):
    if profile.get('category') in ('utility', 'os'):
        return profile['category']
    kind = profile.get('kind', '')
    if kind == 'clonezilla-live':
        return 'utility'
    slug = (profile.get('slug') or '').lower()
    fn = (profile.get('filename') or '').lower()
    title = (profile.get('title') or '').lower()
    combined = f'{slug} {fn} {title}'
    for word in ('clonezilla', 'gparted', 'dban', 'hiren', 'rescue', 'memtest', 'bootcd', 'utility', 'wipe'):
        if word in combined:
            return 'utility'
    return 'os'


def bounded_run(args, limit, timeout=30, prefix=False):
    with subprocess.Popen(['prlimit', '--as=805306368', '--cpu=30', '--', *args],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        output = bytearray()
        deadline = time.monotonic() + timeout
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            try:
                while True:
                    if time.monotonic() >= deadline:
                        raise ValueError('Inspection time limit')
                    if not selector.select(min(0.2, max(0, deadline - time.monotonic()))):
                        continue
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    if len(output) + len(chunk) > limit:
                        if prefix:
                            output.extend(chunk[:limit-len(output)])
                            proc.kill(); proc.wait()
                            return bytes(output)
                        raise ValueError('Inspection output size limit')
                    output.extend(chunk)
                if proc.wait(timeout=max(0.01, deadline - time.monotonic())):
                    raise ValueError('Inspection tool failed or resource limit')
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
        return bytes(output)


def safe_member(name):
    return bool(name) and not name.startswith(('/', '-')) and '\\' not in name and all(p not in ('', '..') for p in name.split('/')) and '\x00' not in name


DOS_DEVICE_NAMES = frozenset({
    'CON', 'PRN', 'AUX', 'NUL',
    'COM1', 'COM2', 'COM3', 'COM4', 'COM5', 'COM6', 'COM7', 'COM8', 'COM9',
    'LPT1', 'LPT2', 'LPT3', 'LPT4', 'LPT5', 'LPT6', 'LPT7', 'LPT8', 'LPT9',
})

DRIVER_ALLOWED_EXTS = frozenset({
    '.inf', '.sys', '.cat', '.dll', '.cer', '.txt', '.ini', '.json', '.mui', '.man'
})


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


def initrd_scripts(data):
    scripts, count, total, layers = {}, 0, 0, 0
    deadline = time.monotonic() + 45
    while data:
        if time.monotonic() > deadline:
            raise ValueError('Initrd time limit')
        data = data.lstrip(b'\0')
        if not data:
            break
        if not data.startswith((b'070701', b'070702')):
            formats = ((b'\x1f\x8b', 'gzip'), (b'\xfd7zXZ\x00', 'xz'), (b'BZh', 'bzip2'), (b'\x28\xb5\x2f\xfd', 'zstd'))
            fmt = next((f for magic, f in formats if data.startswith(magic)), None)
            layers += 1
            if not fmt or layers > 4:
                raise ValueError('Unsupported initrd compression or nesting')
            with tempfile.NamedTemporaryFile() as tmp:
                tmp.write(data); tmp.flush()
                data = bounded_run(['7z', 'x', '-so', '-t'+fmt, tmp.name], INSPECT_BYTES - total, min(30, max(0.01, deadline-time.monotonic())), prefix=True)
            total += len(data)
            continue
        pos = 0
        while data[pos:pos+6] in (b'070701', b'070702'):
            count += 1
            if count > 20000 or time.monotonic() > deadline:
                raise ValueError('Initrd member/time limit')
            header = data[pos:pos+110]
            if len(header) != 110:
                raise ValueError('Truncated cpio header')
            fields = [int(header[i:i+8], 16) for i in range(6, 110, 8)]
            mode, nlink, size, namesize = fields[1], fields[4], fields[6], fields[11]
            if not 1 <= namesize <= 4096:
                raise ValueError('Invalid cpio name size')
            start = pos + 110
            rawname = data[start:start+namesize]
            if len(rawname) != namesize or not rawname.endswith(b'\0'):
                raise ValueError('Invalid cpio name')
            name = rawname[:-1].decode('utf-8', 'strict')
            start = (start + namesize + 3) & ~3
            end = start + size
            if end > len(data):
                if total >= INSPECT_BYTES:
                    return scripts
                raise ValueError('Truncated cpio member')
            pos = (end + 3) & ~3
            if name == 'TRAILER!!!':
                break
            if not safe_member(name):
                raise ValueError('Unsafe initrd member path')
            name = name.removeprefix('./')
            if stat.S_ISREG(mode) and nlink == 1 and (name in ('init', 'usr/bin/live-boot') or name.startswith(('scripts/', 'etc/init.d/', 'lib/live/boot/', 'usr/lib/live/boot/'))):
                if size > 256 * 1024 or len(scripts) >= 128:
                    raise ValueError('Initrd script size/count limit')
                text = data[start:end]
                if b'\0' not in text:
                    if name in scripts:
                        raise ValueError('Duplicate initrd script')
                    scripts[name] = text.decode('utf-8', 'replace')
        data = data[pos:]
    return scripts


def media_capability(paths, read, scripts, notes):
    evidence = []
    embedded = http = False
    for name, text in scripts.items():
        code = '\n'.join(line for line in text.splitlines() if not line.lstrip().startswith('#'))
        for variable in re.findall(r'^\s*(\w+)=[\"\']/proxmox\.iso[\"\']\s*$', code, re.MULTILINE):
            if len(re.findall(r'\b' + re.escape(variable) + r'=', code)) == 1:
                code = re.sub(r'\$\{' + re.escape(variable) + r'\}|\$' + re.escape(variable) + r'\b', '/proxmox.iso', code)
        if re.search(r'\[\s+-[efs]\s+[\"\']?/proxmox\.iso[\"\']?\s*\]', code) and re.search(r'\bmount\b[^\n]*\s[\"\']?/proxmox\.iso(?:[\"\']?\s|$)', code):
            embedded = True
            evidence.append(name + ': file test and mount of /proxmox.iso')
        if name == 'scripts/casper' and re.search(r'iso-url=\*(?:\.iso)?\)', code) and 'URL="${x#iso-url=}"' in code and re.search(r'\bwget\s+"\$\{URL\}"\s+-O\s+"\$\{target\}"', code) and re.search(r'\bmount\s+-o\s+ro\s+"\$\{target\}"', code):
            http = True
            evidence.append(name + ': iso-url argument parser, URL downloader and ISO mount')
    live = {name.rsplit('/', 1)[-1]: '\n'.join(line for line in text.splitlines() if not line.lstrip().startswith('#')) for name, text in scripts.items() if name.startswith(('lib/live/boot/', 'usr/lib/live/boot/'))}
    if ('. /usr/bin/live-boot' in scripts.get('scripts/live', '')
            and '/lib/live/boot/????-*' in scripts.get('usr/bin/live-boot', '')
            and 'fetch=*)' in live.get('9990-cmdline-old', '')
            and 'FETCH="${_PARAMETER#fetch=}"' in live.get('9990-cmdline-old', '')
            and all(token in live.get('9990-mount-http.sh', '') for token in ('for webfile in HTTPFS FTPFS FETCH', 'iso|squashfs|tgz|tar)', 'dest="${mountpoint}/${LIVE_MEDIA_PATH}"', 'wget "${url}" -O "${dest}/$(basename ${url})"'))
            and all(token in live.get('9990-netboot.sh', '') for token in ('"${FETCH}"', 'do_httpmount'))
            and all(token in live.get('9990-main.sh', '') for token in ('"${FETCH}"', 'do_netmount'))):
        http = True
        evidence.append('Debian live-boot: fetch= parser, main/netboot HTTP handoff, wget squashfs into live media directory')
    configs = [p for p in paths if p.endswith(('.cfg', '.conf')) and p.startswith(('boot/', 'isolinux/', 'syslinux/', 'efi/'))][:8]
    for name in configs:
        text = read(paths[name]) or ''
        lines = [line.strip()[:240] for line in text.splitlines() if re.match(r'\s*(linux|linuxefi|append|initrd|initrdefi)\s', line, re.IGNORECASE)]
        evidence.extend(name + ': ' + line for line in lines[:3])
    state = 'undetermined'
    if embedded and not http: state = 'required'
    if http and not embedded: state = 'not-required'
    return {'injection_state': state, 'injection': {'required': True, 'not-required': False}.get(state),
                'capability_confidence': 'medium' if state != 'undetermined' else 'low',
                'evidence': evidence[:32], 'inspection_notes': notes,
                'rationale': 'Static handoff pattern; not proof of bootability. Required means required by detected embedded-media route.' if state != 'undetermined' else 'No unambiguous supported handoff established; missing evidence is not evidence that injection is unnecessary.'}


ROOT = Path(os.getenv('OLLY_PXE_ROOT', '/var/lib/olly-pxe'))
ISOS = Path(os.getenv('OLLY_PXE_ISO_DIR', '/mnt/isos'))
HOST = os.getenv('OLLY_PXE_HOST', '192.0.2.53')
PORT = int(os.getenv('OLLY_PXE_PORT', '16001'))
USER = os.getenv('OLLY_PXE_USER', 'admin')
PASSWORD = os.getenv('OLLY_PXE_PASSWORD', '')
PROFILES = ROOT / 'profiles.json'
METADATA = ROOT / 'metadata.json'
BOOT = ROOT / 'bootfiles'
WINDOWS = ROOT / 'windows'
ASSETS = ROOT / 'assets'
DRIVERS = ROOT / 'drivers'
SETTINGS = ROOT / 'settings.json'
AUTH_DB = ROOT / 'users.sqlite3'
CATALOG_FILE = ROOT / 'catalog.json'
DRIVER_CATALOG_FILE = ROOT / 'driver_catalog.json'
CATALOG_LOCK = threading.Lock()
DOCKER_LOG_DIR = Path(os.getenv('OLLY_PXE_DOCKER_LOG_DIR', '/docker-logs'))
NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$')
USERNAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$')
LOCK = threading.RLock()
TASKS = {}
RECENT_BOOTS = []
SESSIONS = {}
SESSION_TTL = 8 * 60 * 60
AUTH_FAIL_LOG = {}
AUTH_FAIL_DEBOUNCE_SEC = 60
LOGIN_ATTEMPTS = {}
LOGIN_RATE_LIMIT_WINDOW = 300
LOGIN_RATE_LIMIT_MAX = 5
# X-Forwarded-For is honoured only from these peers (e.g. NPMplus 192.0.2.3); otherwise it is spoofable.
TRUSTED_PROXIES = {p.strip() for p in os.environ.get('OLLY_PXE_TRUSTED_PROXIES', '').split(',') if p.strip()}
DEFAULT_SETTINGS = {
    'mode_timeout_ms': 10000,
    'default_mode': 'mode-1080p',
    'menu_timeout_ms': 30000,
    'default_entry': 'local',
    'menu_resolution': '1920x1080',
    'colour_depth': '',
    'menu_colour': '0x0b1220',
    'highlight_colour': '0x4cc2e0',
    'text_colour': '0xe8eef6',
}
logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
LOG = logging.getLogger('olly-pxe')
def event(message, filename=None):
    LOG.info('%s: %s', filename or '-', message)

def record_boot(client_ip, label, stage='menu', details=''):
    now = time.time()
    LOG.info('[Boot] %s - %s%s (stage: %s)', client_ip, label, f' ({details})' if details else '', stage)
    with LOCK:
        RECENT_BOOTS.insert(0, {'ip': client_ip, 'label': label, 'stage': stage, 'details': details, 'time': now})
        del RECENT_BOOTS[20:]
    try:
        with auth_db() as connection:
            connection.execute('INSERT INTO boot_events (timestamp, client_ip, stage, label, details) VALUES (?, ?, ?, ?, ?)',
                               (int(now), client_ip, stage, label, details))
            connection.execute('DELETE FROM boot_events WHERE id NOT IN (SELECT id FROM boot_events ORDER BY id DESC LIMIT 500)')
    except (sqlite3.Error, OSError) as exc:
        LOG.warning('Failed to persist boot event: %s', exc)


def list_boot_events(limit=100):
    try:
        with auth_db() as connection:
            rows = connection.execute('SELECT id, timestamp, client_ip, stage, label, details FROM boot_events ORDER BY id DESC LIMIT ?', (limit,)).fetchall()
            return [{'id': r[0], 'timestamp': r[1], 'client_ip': r[2], 'stage': r[3], 'label': r[4], 'details': r[5]} for r in rows]
    except (sqlite3.Error, OSError) as exc:
        LOG.warning('Failed to list boot events: %s', exc)
        return []


@contextmanager
def auth_db():
    ROOT.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(AUTH_DB, timeout=5, isolation_level=None)
    try:
        connection.execute('PRAGMA busy_timeout=5000')
        connection.execute('PRAGMA journal_mode=WAL')
        connection.execute('CREATE TABLE IF NOT EXISTS users (username TEXT PRIMARY KEY, salt BLOB NOT NULL, password_hash BLOB NOT NULL, role TEXT NOT NULL DEFAULT \'admin\' CHECK(role IN (\'admin\',\'user\')), enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)), created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL)')
        connection.execute('CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY)')
        connection.execute('CREATE TABLE IF NOT EXISTS boot_events (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp INTEGER NOT NULL, client_ip TEXT NOT NULL, stage TEXT NOT NULL, label TEXT NOT NULL, details TEXT NOT NULL DEFAULT \'\')')
        connection.execute('CREATE INDEX IF NOT EXISTS idx_boot_events_ts ON boot_events(timestamp DESC)')
        columns = {row[1] for row in connection.execute('PRAGMA table_info(users)')}
        if 'role' not in columns: connection.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'admin' CHECK(role IN ('admin','user'))")
        if PASSWORD and connection.execute("SELECT 1 FROM users WHERE enabled=1 AND role='admin' LIMIT 1").fetchone() and not connection.execute("SELECT 1 FROM settings WHERE key='bootstrap-promoted'").fetchone():
            if not connection.execute('SELECT 1 FROM users WHERE username=?', (USER,)).fetchone():
                salt = os.urandom(16); now = int(time.time())
                connection.execute('INSERT INTO users(username,salt,password_hash,role,enabled,created_at,updated_at) VALUES(?,?,?,?,?,?,?)', (USER, salt, password_hash(PASSWORD, salt), 'admin', 1, now, now))
            connection.execute("INSERT INTO settings(key) VALUES('bootstrap-promoted')")
        os.chmod(AUTH_DB, 0o600)
        yield connection
    finally:
        connection.close()


def valid_username(username):
    return isinstance(username, str) and USERNAME.fullmatch(username) is not None


def valid_password(password):
    return isinstance(password, str) and 12 <= len(password.encode()) <= 256


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)


def enabled_admin_count(connection):
    return connection.execute("SELECT COUNT(*) FROM users WHERE enabled=1 AND role='admin'").fetchone()[0]


def list_users():
    with auth_db() as connection:
        users = [{'username': row[0], 'role': row[1], 'enabled': bool(row[2]), 'created_at': row[3], 'updated_at': row[4], 'bootstrap': False} for row in connection.execute('SELECT username, role, enabled, created_at, updated_at FROM users ORDER BY username')]
        if enabled_admin_count(connection) == 0 and PASSWORD: users.insert(0, {'username': USER, 'role': 'admin', 'enabled': True, 'created_at': None, 'updated_at': None, 'bootstrap': True})
        return users


def create_user(username, password, role='admin', bootstrap=False):
    if not valid_username(username): raise ValueError('Username must be 3-64 letters, numbers, dots, hyphens, or underscores')
    if role not in ('admin', 'user'): raise ValueError('Role must be admin or user')
    if bootstrap and role != 'admin': raise ValueError('First local account must be an admin')
    if not valid_password(password): raise ValueError('Password must be 12-256 bytes')
    now = int(time.time()); salt = os.urandom(16)
    try:
        with auth_db() as connection:
            connection.execute('BEGIN IMMEDIATE')
            if bootstrap and enabled_admin_count(connection): raise ValueError('Environment bootstrap account is disabled')
            connection.execute('INSERT INTO users(username,salt,password_hash,role,enabled,created_at,updated_at) VALUES(?,?,?,?,?,?,?)', (username, salt, password_hash(password, salt), role, 1, now, now))
            if bootstrap and PASSWORD and username != USER and not connection.execute('SELECT 1 FROM users WHERE username=?', (USER,)).fetchone():
                bootstrap_salt = os.urandom(16)
                connection.execute('INSERT INTO users(username,salt,password_hash,role,enabled,created_at,updated_at) VALUES(?,?,?,?,?,?,?)', (USER, bootstrap_salt, password_hash(PASSWORD, bootstrap_salt), 'admin', 1, now, now))
            connection.commit()
    except sqlite3.IntegrityError:
        raise ValueError('Username already exists') from None


def change_password(username, password):
    if not valid_password(password): raise ValueError('Password must be 12-256 bytes')
    salt = os.urandom(16); now = int(time.time())
    with auth_db() as connection:
        if not connection.execute('UPDATE users SET salt=?, password_hash=?, updated_at=? WHERE username=?', (salt, password_hash(password, salt), now, username)).rowcount:
            raise ValueError('Unknown user')


def change_own_password(username, current_password, password):
    header = 'Basic ' + base64.b64encode((username + ':' + current_password).encode()).decode()
    if not authenticate(header): raise ValueError('Invalid current password')
    try:
        change_password(username, password)
    except ValueError as exc:
        if str(exc) == 'Unknown user' and username == USER and PASSWORD:
            create_user(username, password, bootstrap=True)
        else:
            raise


def set_user_enabled(username, enabled):
    with auth_db() as connection:
        connection.execute('BEGIN IMMEDIATE')
        row = connection.execute('SELECT role, enabled FROM users WHERE username=?', (username,)).fetchone()
        if row is None: raise ValueError('Unknown user')
        if not enabled and row[0] == 'admin' and row[1] and enabled_admin_count(connection) == 1: raise ValueError('Cannot disable last enabled admin')
        connection.execute('UPDATE users SET enabled=?, updated_at=? WHERE username=?', (int(enabled), int(time.time()), username))
        connection.commit()


def delete_user(username):
    with auth_db() as connection:
        connection.execute('BEGIN IMMEDIATE')
        row = connection.execute('SELECT role, enabled FROM users WHERE username=?', (username,)).fetchone()
        if row is None: raise ValueError('Unknown user')
        if row[0] == 'admin' and row[1] and enabled_admin_count(connection) == 1: raise ValueError('Cannot delete last enabled admin')
        connection.execute('DELETE FROM users WHERE username=?', (username,))
        connection.commit()


def authenticate(header):
    if not header.startswith('Basic '): return None
    try:
        username, password = base64.b64decode(header[6:], validate=True).decode().split(':', 1)
    except (ValueError, UnicodeDecodeError):
        return None
    with auth_db() as connection:
        row = connection.execute('SELECT salt, password_hash, role FROM users WHERE username=? AND enabled=1', (username,)).fetchone()
        bootstrap = enabled_admin_count(connection) == 0
    if row and hmac.compare_digest(password_hash(password, row[0]), row[1]): return {'username': username, 'role': row[2], 'bootstrap': False}
    if bootstrap and PASSWORD and hmac.compare_digest(username, USER) and hmac.compare_digest(password, PASSWORD): return {'username': username, 'role': 'admin', 'bootstrap': True}
    return None


def profiles():
    try: return json.loads(PROFILES.read_text())
    except FileNotFoundError: return []

def save(items):
    ROOT.mkdir(parents=True, exist_ok=True)
    temp = PROFILES.with_suffix('.tmp')
    temp.write_text(json.dumps(items, indent=2) + '\n')
    temp.replace(PROFILES)

def metadata():
    try: return json.loads(METADATA.read_text())
    except (FileNotFoundError, ValueError): return {}

def save_metadata(items):
    ROOT.mkdir(parents=True, exist_ok=True)
    temp = METADATA.with_suffix('.tmp')
    temp.write_text(json.dumps(items, indent=2, sort_keys=True) + '\n')
    temp.replace(METADATA)

def load_settings():
    try:
        stored = json.loads(SETTINGS.read_text())
    except (FileNotFoundError, ValueError):
        stored = {}
    merged = dict(DEFAULT_SETTINGS)
    for key, value in stored.items():
        if key in merged and (key in ('menu_timeout_ms', 'mode_timeout_ms') or value != ''):
            merged[key] = value
    return merged

def save_settings(items):
    ROOT.mkdir(parents=True, exist_ok=True)
    temp = SETTINGS.with_suffix('.tmp')
    temp.write_text(json.dumps(items, indent=2, sort_keys=True) + '\n')
    temp.replace(SETTINGS)

def load_catalog():
    target = ROOT / 'catalog.json'
    try:
        stored = json.loads(target.read_text(encoding='utf-8'))
        if isinstance(stored, list) and stored:
            return stored
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        if target.exists():
            LOG.warning('Failed to load catalog from %s: %s', target, exc)
    return [dict(it) for it in DEFAULT_CATALOG]

def save_catalog(items):
    ROOT.mkdir(parents=True, exist_ok=True)
    target = ROOT / 'catalog.json'
    temp = target.with_suffix('.tmp')
    temp.write_text(json.dumps(items, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    temp.replace(target)

def load_driver_catalog():
    target = DRIVER_CATALOG_FILE
    try:
        stored = json.loads(target.read_text(encoding='utf-8'))
        if isinstance(stored, list) and stored:
            return stored
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        if target.exists():
            LOG.warning('Failed to load driver catalog from %s: %s', target, exc)
    return [dict(it) for it in DEFAULT_DRIVER_CATALOG]

def save_driver_catalog(items):
    ROOT.mkdir(parents=True, exist_ok=True)
    target = DRIVER_CATALOG_FILE
    temp = target.with_suffix('.tmp')
    temp.write_text(json.dumps(items, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    temp.replace(target)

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
    with opener.open(url, timeout=timeout) as resp:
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
        body = fetch_catalog_url('https://dl-cdn.alpinelinux.org/alpine/latest-stable/releases/x86_64/').decode('utf-8', 'ignore')
        m_alp = re.findall(r'href=[\x22\x27](alpine-standard-([\d.]+)-x86_64\.iso)[\x22\x27]', body)
        if m_alp:
            latest_alp, ver = max(set(m_alp), key=lambda x: [int(n) for n in x[1].split('.')])
            for it in items:
                if 'alpine' in it.get('filename', '').lower():
                    it['filename'] = latest_alp
                    it['name'] = f'Alpine Linux Standard {ver}'
                    it['url'] = f'https://dl-cdn.alpinelinux.org/alpine/latest-stable/releases/x86_64/{latest_alp}'
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, IndexError, KeyError) as exc:
        LOG.debug('Catalog update failed for Alpine: %s', exc)

    # Linux Mint
    try:
        body = fetch_catalog_url('https://mirrors.kernel.org/linuxmint/stable/').decode('utf-8', 'ignore')
        vers = re.findall(r'href=[\x22\x27](\d+(?:\.\d+)?)/?[\x22\x27]', body)
        if vers:
            latest_mint = max(set(vers), key=lambda v: [int(x) for x in v.split('.')])
            fname = f'linuxmint-{latest_mint}-cinnamon-64bit.iso'
            for it in items:
                if 'linuxmint' in it.get('filename', '').lower():
                    it['filename'] = fname
                    it['name'] = f'Linux Mint {latest_mint} Cinnamon'
                    it['url'] = f'https://mirrors.kernel.org/linuxmint/stable/{latest_mint}/{fname}'
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, IndexError, KeyError) as exc:
        LOG.debug('Catalog update failed for Mint: %s', exc)

    # Fedora
    try:
        body = fetch_catalog_url('https://dl.fedoraproject.org/pub/fedora/linux/releases/').decode('utf-8', 'ignore')
        f_vers = [v for v in re.findall(r'href=[\x22\x27](\d+)/?[\x22\x27]', body) if int(v) >= 38]
        if f_vers:
            latest_fed = max(set(f_vers), key=int)
            fed_iso_body = fetch_catalog_url(f'https://dl.fedoraproject.org/pub/fedora/linux/releases/{latest_fed}/Workstation/x86_64/iso/').decode('utf-8', 'ignore')
            m_fed = re.findall(r'href=[\x22\x27](Fedora-Workstation-Live-[\w.-]+\.iso)[\x22\x27]', fed_iso_body)
            if m_fed:
                latest_fed_iso = max(set(m_fed))
                for it in items:
                    if 'fedora' in it.get('filename', '').lower():
                        it['filename'] = latest_fed_iso
                        it['name'] = f'Fedora Workstation {latest_fed}'
                        it['url'] = f'https://dl.fedoraproject.org/pub/fedora/linux/releases/{latest_fed}/Workstation/x86_64/iso/{latest_fed_iso}'
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, IndexError, KeyError) as exc:
        LOG.debug('Catalog update failed for Fedora: %s', exc)

    # CachyOS
    try:
        body = fetch_catalog_url('https://mirror.cachyos.org/ISO/desktop/').decode('utf-8', 'ignore')
        dirs = re.findall(r'href=[\x22\x27](\d{4,8})/?[\x22\x27]', body)
        if dirs:
            latest_cachy = max(set(dirs))
            cachy_fname = f'cachyos-desktop-linux-{latest_cachy}.iso'
            for it in items:
                if 'cachyos' in it.get('filename', '').lower():
                    it['filename'] = cachy_fname
                    it['url'] = f'https://mirror.cachyos.org/ISO/desktop/{latest_cachy}/{cachy_fname}'
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, IndexError, KeyError) as exc:
        LOG.debug('Catalog update failed for CachyOS: %s', exc)

    # Clonezilla
    try:
        xml_data = fetch_catalog_url('https://sourceforge.net/projects/clonezilla/rss?path=/clonezilla_live_stable').decode('utf-8', 'ignore')
        # Parse links without full XML parser to avoid entity/XML vulnerabilities
        links = re.findall(r'<link>(.*?)</link>', xml_data)
        for link in links:
            m = re.search(r'clonezilla_live_stable/([^/]+)/(clonezilla-live-[\d.-]+-amd64\.iso)', link)
            if m:
                ver, iso_name = m.group(1), m.group(2)
                for it in items:
                    if 'clonezilla' in it.get('filename', '').lower():
                        it['filename'] = iso_name
                        it['url'] = f'https://downloads.sourceforge.net/project/clonezilla/clonezilla_live_stable/{ver}/{iso_name}'
                break
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, IndexError, KeyError) as exc:
        LOG.debug('Catalog update failed for Clonezilla: %s', exc)

    # GParted
    try:
        xml_data = fetch_catalog_url('https://sourceforge.net/projects/gparted/rss?path=/gparted-live-stable').decode('utf-8', 'ignore')
        # Parse links without full XML parser to avoid entity/XML vulnerabilities
        links = re.findall(r'<link>(.*?)</link>', xml_data)
        for link in links:
            m = re.search(r'gparted-live-stable/([^/]+)/(gparted-live-[\d.-]+-amd64\.iso)', link)
            if m:
                ver, iso_name = m.group(1), m.group(2)
                for it in items:
                    if 'gparted' in it.get('filename', '').lower():
                        it['filename'] = iso_name
                        it['url'] = f'https://downloads.sourceforge.net/project/gparted/gparted-live-stable/{ver}/{iso_name}'
                break
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, IndexError, KeyError) as exc:
        LOG.debug('Catalog update failed for GParted: %s', exc)

    return items

def refresh_catalog():
    with CATALOG_LOCK:
        global CATALOG
        current = load_catalog()
        updated = scrape_catalog_updates(current)
        save_catalog(updated)
        CATALOG = updated
        return updated

def refresh_catalog_loop():
    while True:
        try:
            refresh_catalog()
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, json.JSONDecodeError, RuntimeError) as exc:
            LOG.warning('Catalog refresh background task failed: %s', exc)
        time.sleep(24 * 3600)

def iso_names():
    try: return sorted(p.name for p in ISOS.iterdir() if p.is_file() and p.suffix.lower() == '.iso')
    except FileNotFoundError: return []

def iso_library():
    imported={p['filename']:p for p in profiles()}
    meta=metadata()
    return [{'filename': name,'size': (ISOS/name).stat().st_size,'profile': imported.get(name),'meta': meta.get(name)} for name in iso_names()]

def iso_scan(iso):
    listing = bounded_run(['7z','l','-slt',str(iso)], 8 * 1024 * 1024).decode('utf-8', 'replace')
    paths, header, sizes, seen, current = {}, {}, {}, False, None
    for line in listing.splitlines():
        if line.startswith('Path = '):
            p = line[7:].strip().replace('\\','/')
            current = None
            if not seen:
                seen = True; header['path'] = p
            else:
                current = p.lower().lstrip('/')
                paths[current] = p
        elif line.startswith('Size = ') and current:
            try: sizes[current] = int(line[7:].strip())
            except ValueError: pass
        elif line.startswith('Volume: '): header['volume'] = line[8:].strip()
        elif line.startswith('VolumeId: '): header.setdefault('volume', line[10:].strip())
        elif line.startswith('Comment = '): header['comment'] = line[10:].strip()
        elif line.startswith('Type = '): header['type'] = line[7:].strip()
        elif line.startswith('ImplementationId: '): header['implementation_id'] = line[18:].strip()
        elif line.startswith('ApplicationId: '): header['application_id'] = line[15:].strip()
    header['sizes'] = sizes
    if not header.get('volume'):
        header['volume'] = volume_label(iso)
    return paths, header

def iso_read(iso, internal):
    if not safe_member(internal): return None
    try:
        return bounded_run(['7z','x','-so','-spd',str(iso),internal], 256 * 1024).decode('utf-8', 'replace')
    except (ValueError, OSError):
        return None

def _shell_vals(text):
    return {k: v for k, v in re.findall(r"^(\w+)=['\"]?([^'\"\r\n]*)['\"]?$", text, re.MULTILINE)}


def _wim_reshdr(data, off):
    size = int.from_bytes(data[off:off + 7], 'little')
    flags = data[off + 7]
    offset = struct.unpack('<Q', data[off + 8:off + 16])[0]
    usize = struct.unpack('<Q', data[off + 16:off + 24])[0]
    return size, flags, offset, usize


def _readn(stream, n, deadline):
    out = bytearray()
    while len(out) < n:
        if time.monotonic() > deadline:
            raise ValueError('WIM stream time limit')
        chunk = stream.read(min(65536, n - len(out)))
        if not chunk:
            break
        out.extend(chunk)
    return bytes(out)


def _skip(stream, n, deadline):
    while n > 0:
        if time.monotonic() > deadline:
            raise ValueError('WIM stream time limit')
        chunk = stream.read(min(1024 * 1024, n))
        if not chunk:
            break
        n -= len(chunk)


def _wim_xml_text(raw):
    if raw.startswith(b'\xff\xfe'):
        return raw[2:].decode('utf-16-le', 'replace')
    if raw.startswith(b'\xef\xbb\xbf'):
        return raw[3:].decode('utf-8', 'replace')
    if raw.startswith(b'<\x00'):
        return raw.decode('utf-16-le', 'replace')
    return raw.decode('utf-8', 'replace')


def wim_info(iso, member, cap=WIM_XML_CAP, timeout=90):
    """Bounded read of a WIM member's header and XML data, without extracting it."""
    proc = subprocess.Popen(['7z', 'x', '-so', '-spd', str(iso), member],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + timeout
    try:
        header = _readn(proc.stdout, 208, deadline)
        if len(header) < 208 or header[:8] != WIM_MAGIC:
            return None, None
        info = {'images': int.from_bytes(header[0x2c:0x30], 'little'),
                    'wim_version': int.from_bytes(header[0x0c:0x10], 'little')}
        _size, _flags, offset, usize = _wim_reshdr(header, 0x48)
        info['xml_offset'], info['xml_size'] = offset, usize
        if not (0 < usize <= WIM_XML_MAX) or offset + usize > cap:
            return None, info
        _skip(proc.stdout, max(0, offset - 208), deadline)
        return _wim_xml_text(_readn(proc.stdout, usize, deadline)), info
    except (ValueError, OSError, subprocess.SubprocessError):
        return None, None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def _int_or_none(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _xml_tag(xml, tag):
    m = re.search(r'<' + tag + r'\b[^>]*>\s*([^<]*?)\s*</' + tag + r'>', xml)
    return m.group(1).strip() if m else None


def _parse_windows_xml(xml):
    arch = _xml_tag(xml, 'ARCH')
    return {
        'major': _int_or_none(_xml_tag(xml, 'MAJOR')),
        'minor': _int_or_none(_xml_tag(xml, 'MINOR')),
        'build': _int_or_none(_xml_tag(xml, 'BUILD')),
        'spbuild': _int_or_none(_xml_tag(xml, 'SPBUILD')),
        'arch': ARCH_NAMES.get(arch, arch),
        'edition_id': _xml_tag(xml, 'EDITIONID'),
        'install_type': _xml_tag(xml, 'INSTALLATIONTYPE'),
    }


def windows_image_meta(iso, paths):
    info = {}
    notes = []
    boot = 'sources/boot.wim' if 'sources/boot.wim' in paths else None
    inst = next((p for p in ('sources/install.wim', 'sources/install.esd') if p in paths), None)
    if boot:
        xml, hi = wim_info(iso, paths[boot])
        if xml:
            w = _parse_windows_xml(xml)
            info.update(major=w['major'], minor=w['minor'], build=w['build'],
                        spbuild=w['spbuild'], arch=w['arch'], build_source='boot.wim XML')
        elif hi:
            notes.append(f"boot.wim XML not read (offset {hi['xml_offset']}, size {hi['xml_size']})")
    if inst:
        _, hi = wim_info(iso, paths[inst], cap=208)
        if hi and hi.get('images'):
            info['editions'] = hi['images']
            info['editions_source'] = inst + ' header'
        notes.append(inst + ' XML beyond scan budget; edition names and client/server type not read')
    if notes:
        info['notes'] = notes
    return info


def filename_hint(name):
    hint = {}
    if not name:
        return hint
    base = name.lower()
    m = re.search(r'(?:^|[^0-9])(\d{2})h(\d)(?:[^0-9]|$)', base)
    if m:
        hint['release'] = f"{m.group(1)}H{m.group(2)}"
    fam = re.search(r'\bwin(?:dows)?[ _.-]*(11|10|7|8\.1|8)(?![0-9])', base)
    if fam:
        hint['family'] = {'11': 'Windows 11', '10': 'Windows 10', '7': 'Windows 7', '8.1': 'Windows 8.1', '8': 'Windows 8'}[fam.group(1)]
    return hint


def _os_release(text):
    vals = {}
    for line in (text or '').splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        k, v = line.split('=', 1)
        vals[k] = v.strip().strip('"').strip("'")
    return vals


def _is_bazzite(*texts):
    return any('bazzite' in (t or '').lower() for t in texts)


def _bazzite_release(version):
    if version and version not in ('unknown',):
        if re.fullmatch(r'\d+(\.\d+)*', version):
            return version
        if not any(w in version.lower() for w in ('rolling', 'rawhide', 'latest', 'stable', 'devel', 'unknown')):
            return version
    return 'rolling release'

def clonezilla_args(paths, read):
    name = paths.get('syslinux/isolinux.cfg')
    if not name:
        return None
    text = read(name) or ''
    blocks = re.split(r'(?im)^label\s+', text)[1:]
    kms = [block for block in blocks if block.splitlines()[0].strip() == 'Clonezilla live KMS']
    for block in kms or blocks:
        if not kms and not re.search(r'(?im)^\s*MENU DEFAULT\s*$', block):
            continue
        if not re.search(r'(?im)^\s*kernel /live/vmlinuz\s*$', block):
            return None
        match = re.search(r'(?im)^\s*append ([^\r\n]+)', block)
        args = match.group(1).strip() if match else ''
        if len(args) > 4096 or re.search(r'[$`;&|<>\\\\\x00-\x1f]', args):
            return None
        try:
            tokens = shlex.split(args)
        except ValueError:
            return None
        required = ('initrd=/live/initrd.img', 'boot=live', 'noswap', 'ocs_live_run=ocs-live-general', 'ocs_live_batch=no', 'ocs_live_extra_param=')
        if not all(tokens.count(token) == 1 for token in required):
            return None
        if any(token.startswith(('fetch=', 'httpfs=', 'netboot=', 'ocs_prerun', 'ocs_postrun')) for token in tokens):
            return None
        return re.sub(r'(^|\s)initrd=/live/initrd.img(?=\s|$)', '', args).strip()
    return None


def _volume_identity(label):
    match = re.match(r'^alpine-\w+\s+(\d+(?:\.\d+)+)', label, re.IGNORECASE)
    if match: return 'Alpine Linux', match.group(1)
    match = re.match(r'^ARCH[_-]?(\d{6})$', label, re.IGNORECASE)
    if match: return 'Arch Linux', match.group(1)
    match = re.match(r'^Debian\s+(\d+(?:\.\d+)+)', label, re.IGNORECASE)
    if match: return 'Debian', match.group(1)
    match = re.match(r'^Fedora-(?:WS|Workstation|Server|Silverblue|Kinoite)-Live-(\d+)', label, re.IGNORECASE)
    if match: return 'Fedora', match.group(1)
    if re.match(r'^(?:CorePure64|CorePlus|TinyCore|Core)\b', label, re.IGNORECASE): return 'Tiny Core Linux', None
    return None


def detect_meta(paths, header, read, scripts=None, notes=None, windows=None, filename=None):
    meta = {'os': 'unknown', 'version': 'unknown', 'codename': None, 'source': 'none',
                'confidence': 'none', 'adapter': 'unsupported', 'injection': None, 'arch': None, 'scan_version': SCAN_VERSION}
    has_dracut_boot = (
        ('images/pxeboot/vmlinuz' in paths and 'images/pxeboot/initrd.img' in paths) or
        ('boot/x86_64/loader/linux' in paths and 'boot/x86_64/loader/initrd' in paths)
    )
    if 'sources/boot.wim' in paths and 'setup.exe' in paths:
        meta['adapter'] = 'windows'
    elif all(k in paths for k in ('boot/linux26', 'boot/initrd.img', 'pbs-installer.squashfs')):
        meta['adapter'] = 'pbs-native'
    elif all(k in paths for k in ('boot/linux26', 'boot/initrd.img', 'pve-installer.squashfs', 'pve-base.squashfs')):
        meta['adapter'] = 'pve-native'
    elif all(k in paths for k in ('live/vmlinuz', 'live/initrd.img', 'live/filesystem.squashfs', 'live/clonezilla-live-version')):
        args = clonezilla_args(paths, read)
        if args:
            meta.update(adapter='clonezilla-live', boot_args=args)
    elif 'casper/vmlinuz' in paths and ('casper/initrd' in paths or 'casper/initrd.lz' in paths):
        meta['adapter'] = 'linux-casper'
    elif has_dracut_boot and ('liveos/squashfs.img' in paths or 'LiveOS/squashfs.img' in paths or _is_bazzite(header.get('volume') or '')):
        meta['adapter'] = 'dracut-cifs'
    layout_adapter = meta['adapter']
    meta.update(media_capability(paths, read, scripts or {}, notes or []))
    meta['adapter_status'] = 'candidate-needs-validation'
    if layout_adapter == 'windows':
        meta.update(injection=False, injection_state='not-required', adapter_status='supported-static', capability_confidence='high', rationale='Existing Windows wimboot/SMB adapter uses extracted setup media, not ISO injection.')
        meta['evidence'].append('sources/boot.wim + setup.exe: existing Windows adapter layout')
    elif layout_adapter in ('pbs-native', 'pve-native') and meta['injection_state'] == 'required' or layout_adapter in ('linux-casper', 'clonezilla-live') and meta['injection_state'] == 'not-required':
        meta['adapter_status'] = 'supported-static'
    elif layout_adapter == 'dracut-cifs':
        meta.update(injection=False, injection_state='not-required', adapter_status='supported-static', capability_confidence='high', rationale='Dracut live ISO loopback via guest CIFS share.')
        meta['evidence'].append('dracut live boot files + LiveOS/squashfs.img: dracut live CIFS loopback layout')
    else:
        meta['adapter'] = 'generic-iso'
        if layout_adapter == 'unsupported':
            meta['evidence'].append('No proven adapter layout; falling back to direct ISO boot (sanboot) over HTTP for any bootable ISO')
    meta['boot_verification'] = 'Not hardware-verified by static inspection'
    if layout_adapter == 'clonezilla-live' and meta['adapter'] == 'clonezilla-live':
        meta['evidence'].append('syslinux/isolinux.cfg: KMS live/vmlinuz entry (default fallback); interactive Clonezilla args preserved, initrd path replaced for PXE')
    meta['candidate_adapter'] = layout_adapter if layout_adapter in ('windows', 'pbs-native', 'pve-native', 'clonezilla-live', 'linux-casper', 'dracut-cifs') else 'generic-iso'

    info = read('.disk/info') if '.disk/info' in paths else None
    treeinfo = read('.treeinfo') if '.treeinfo' in paths else None
    discinfo = read('.discinfo') if '.discinfo' in paths else None
    os_rel_path = next((p for p in paths if p.rsplit('/', 1)[-1] == 'os-release'), None)
    os_rel = read(paths[os_rel_path]) if os_rel_path else None

    if info:
        vals = _shell_vals(info)
        if 'PRODUCTLONG' in vals:
            meta['os'] = vals['PRODUCTLONG'] or 'Proxmox'
            v = vals.get('RELEASE')
            if v and vals.get('ISORELEASE'): v = f"{v}-{vals['ISORELEASE']}"
            meta['version'] = v or 'unknown'
            meta['product'] = vals.get('PRODUCT')
            meta['source'] = '.disk/info'; meta['confidence'] = 'high'
        else:
            first = info.strip().splitlines()[0] if info.strip() else ''
            u = re.match(r'^Ubuntu(?:-(\w+))?\s+([0-9]+\.[0-9]+(?:\.[0-9]+)?)\s*(LTS)?\s*(?:"([^"]+)")?', first)
            m = re.match(r'^Linux Mint\s+([0-9]+(?:\.[0-9]+)*)\s*(?:"([^"]+)")?', first)
            d = re.match(r'^Debian GNU/Linux\s+(none|[0-9]+(?:\.[0-9]+)*)\s*"([^"]+)"', first)
            if u:
                meta['os'] = 'Ubuntu' + (f" {u.group(1).title()}" if u.group(1) else '')
                ver = u.group(2)
                if u.group(3): ver += ' LTS'
                meta['version'] = ver; meta['codename'] = u.group(4)
                meta['source'] = '.disk/info'; meta['confidence'] = 'high'
            elif m:
                meta['os'] = 'Linux Mint'; meta['version'] = m.group(1); meta['codename'] = m.group(2)
                meta['source'] = '.disk/info'; meta['confidence'] = 'high'
            elif d:
                meta['os'] = 'Debian'; meta['version'] = 'unknown' if d.group(1) == 'none' else d.group(1); meta['codename'] = d.group(2)
                meta['source'] = '.disk/info'; meta['confidence'] = 'medium' if d.group(1) == 'none' else 'high'
            else:
                meta['os'] = first[:80] or 'unknown'
                meta['source'] = '.disk/info'; meta['confidence'] = 'low'
            arch = re.search(r'\b(amd64|x86_64|i386|arm64)\b', first)
            if arch: meta['arch'] = arch.group(1)
    elif treeinfo:
        name = re.search(r'^\s*name\s*=\s*(.+)$', treeinfo, re.MULTILINE)
        ver = re.search(r'^\s*version\s*=\s*(.+)$', treeinfo, re.MULTILINE)
        arch = re.search(r'^\s*arch\s*=\s*(.+)$', treeinfo, re.MULTILINE)
        if name: meta['os'] = name.group(1).strip()
        if ver: meta['version'] = ver.group(1).strip()
        if arch: meta['arch'] = arch.group(1).strip()
        meta['source'] = '.treeinfo'; meta['confidence'] = 'high' if ver else 'medium'
    elif os_rel:
        vals = _os_release(os_rel)
        if vals.get('NAME') or vals.get('ID'):
            meta['os'] = vals.get('NAME') or vals.get('ID')
            v = vals.get('VERSION') or vals.get('VERSION_ID')
            if v: meta['version'] = v
            meta['source'] = os_rel_path; meta['confidence'] = 'high' if v else 'medium'
    elif discinfo:
        lines = [l for l in discinfo.splitlines() if l.strip()]
        if len(lines) >= 2:
            meta['os'] = lines[1].strip()[:80]; meta['source'] = '.discinfo'; meta['confidence'] = 'low'

    if meta['os'] == 'unknown' and 'arch/version' in paths:
        version = (read(paths['arch/version']) or '').strip()
        if version: meta.update(os='Arch Linux', version=version, source='arch/version', confidence='high')
    elif meta['os'] == 'unknown' and '.alpine-release' in paths:
        release = (read(paths['.alpine-release']) or '').split()
        match = re.search(r'(\d+(?:\.\d+)+)', release[0]) if release else None
        if match: meta.update(os='Alpine Linux', version=match.group(1), source='.alpine-release', confidence='high')

    vol = (header.get('volume') or '').strip()
    if vol: meta['volume'] = vol
    if meta['os'] == 'unknown' and vol:
        identity = _volume_identity(vol)
        if identity:
            meta.update(os=identity[0], version=identity[1] or 'unknown', source='volume-label', confidence='medium')
        elif vol.lower() not in ('udf volume', 'cdrom', 'cd_rom'):
            meta['os'] = vol; meta['source'] = 'volume-label'; meta['confidence'] = 'low'

    if meta['os'] == 'Tiny Core Linux' and meta.get('version') in ('unknown', None):
        match = re.search(r'core(?:pure64|plus)?[-_ ]?(\d+(?:\.\d+)+)', (filename or '').lower())
        if match:
            meta['version'] = match.group(1); meta['version_source'] = 'filename-hint'; meta['version_confidence'] = 'low'

    if _is_bazzite(meta.get('os') or '', vol):
        meta['os'] = 'Bazzite'
        meta['version'] = _bazzite_release(meta.get('version'))
        if meta['source'] in ('none', None): meta['source'] = 'volume-label'
        if meta['confidence'] in ('none', 'low'): meta['confidence'] = 'medium'

    if meta['adapter'] == 'windows':
        win = windows or {}
        hint = filename_hint(filename or '')
        build = win.get('build')
        major, minor = win.get('major'), win.get('minor')
        if build is not None:
            meta['build'] = build
            meta['build_source'] = win.get('build_source', 'wim-xml')
            if major == 6 and minor == 1: family = 'Windows 7'
            elif major == 6 and minor == 2: family = 'Windows 8'
            elif major == 6 and minor == 3: family = 'Windows 8.1'
            elif major == 10: family = 'Windows 11' if build >= 22000 else 'Windows 10'
            else: family = None
            meta['os'] = family or 'Windows'
            meta['source'] = win.get('build_source', 'wim-xml')
            meta['confidence'] = 'medium'
        else:
            meta['os'] = hint.get('family') or 'Windows'
            meta['confidence'] = 'low'
            if hint.get('family'):
                meta['source'] = 'filename-hint'
        if hint.get('release'):
            meta['version'] = hint['release']
            meta['version_source'] = 'filename-hint'
            meta['version_confidence'] = 'low'
        elif build is not None:
            meta['version'] = f"build {build}"
            meta['version_source'] = win.get('build_source', 'wim-xml')
            meta['version_confidence'] = 'medium'
        if win.get('arch'): meta['arch'] = win['arch']
        if win.get('spbuild') is not None: meta['service_build'] = win['spbuild']
        if win.get('editions'):
            meta['editions'] = win['editions']
            meta['editions_source'] = win.get('editions_source')
        sizes = header.get('sizes') or {}
        if sizes.get('sources/boot.wim'):
            meta['boot_wim_size'] = sizes['sources/boot.wim'] // (1024 * 1024)
        if win.get('notes'):
            meta.setdefault('inspection_notes', [])
            meta['inspection_notes'].extend(win['notes'])
        cv = read('sources/cversion.ini') if 'sources/cversion.ini' in paths else None
        mb = re.search(r'MinClient\s*=\s*([0-9.]+)', cv or '')
        if mb:
            meta['minimum_client_version'] = mb.group(1)

    if meta['os'] == 'unknown':
        layout_os = {'pbs-native': 'Proxmox Backup Server', 'linux-casper': 'Debian/Ubuntu (casper)', 'windows': 'Windows'}.get(meta['adapter'])
        if layout_os:
            meta['os'] = layout_os
            if meta['source'] == 'none': meta['source'] = 'layout'
            if meta['confidence'] == 'none': meta['confidence'] = 'low'
    return meta

def detect_iso(iso):
    return inspect_iso(iso)[0]

ISO_SECTOR = 2048

def volume_label(iso):
    """Read the ISO9660 primary volume descriptor's volume identifier."""
    try:
        with Path(iso).open('rb') as handle:
            handle.seek(16 * ISO_SECTOR); pvd = handle.read(72)
    except OSError:
        return ''
    if len(pvd) < 72 or pvd[0] != 1 or pvd[1:6] != b'CD001':
        return ''
    return pvd[40:72].decode('ascii', 'replace').strip()

def el_torito(iso):
    """True when the image has an ISO9660 El Torito boot record (what iPXE sanboot chains)."""
    try:
        with Path(iso).open('rb') as handle:
            handle.seek(16 * ISO_SECTOR); pvd = handle.read(ISO_SECTOR)
            handle.seek(17 * ISO_SECTOR); brvd = handle.read(ISO_SECTOR)
    except OSError:
        return False
    return (len(pvd) == ISO_SECTOR and pvd[0] == 1 and pvd[1:6] == b'CD001'
            and len(brvd) == ISO_SECTOR and brvd[0] == 0 and brvd[1:6] == b'CD001'
            and brvd[7:39].startswith(b'EL TORITO SPECIFICATION'))

def apply_boot_record(meta, iso):
    """Promote a generic-iso adapter when the image is independently bootable."""
    if meta.get('adapter') == 'generic-iso' and el_torito(iso):
        meta['adapter_status'] = 'supported-static'
        meta.setdefault('evidence', []).append('ISO9660 El Torito boot record present; iPXE sanboot can chain the boot image')
        meta['rationale'] = 'Valid El Torito boot catalog detected; the ISO is booted directly as a network block device.'
    return meta

def inspect_iso(iso):
    with SCAN_LOCK:
        paths, header = iso_scan(iso)
        scripts, notes = {}, []
        candidates = [p for p in paths if re.search(r'(^|/)(initrd[^/]*|initramfs[^/]*)$', p)]
        preferred = next((p for p in ('boot/initrd.img', 'casper/initrd', 'casper/initrd.lz') if p in paths), None)
        chosen = preferred or (candidates[0] if len(candidates) == 1 else None)
        if chosen:
            try:
                if not safe_member(paths[chosen]): raise ValueError('Unsafe ISO member path')
                data = bounded_run(['7z','x','-so','-spd',str(iso),paths[chosen]], 128 * 1024 * 1024)
                scripts = initrd_scripts(data)
                notes.append(chosen + ': static prefix inspection; compressed input <=128 MiB, decoded budget <=512 MiB; absence is inconclusive')
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                notes.append(chosen + ': inspection incomplete: ' + str(exc)[:160])
        else:
            notes.append('No unique initrd selected; ambiguous or missing layout')
        win = windows_image_meta(iso, paths) if any(k in paths for k in ('sources/boot.wim', 'sources/install.wim', 'sources/install.esd')) else None
        meta = detect_meta(paths, header, lambda internal: iso_read(iso, internal), scripts, notes, windows=win, filename=iso.name)
        return apply_boot_record(meta, iso), paths

def scan_iso(filename):
    if filename not in iso_names() or not NAME.fullmatch(filename): raise ValueError('Unknown ISO')
    meta = detect_iso(ISOS / filename)
    with LOCK:
        items = metadata(); items[filename] = meta; save_metadata(items)
    return meta

def scan_worker(filename):
    try:
        task(filename, 'working', 'Inspecting ISO metadata...', 10)
        meta = scan_iso(filename)
        task(filename, 'ready', f"Detected: {meta['os']} {meta['version']}", 100)
        event(f"Scan complete: {meta['os']} {meta['version']}", filename)
    except Exception as exc:  # noqa: BLE001
        task(filename, 'error', str(exc)[:300]); event('Scan failed: ' + str(exc)[:200], filename)

def extract_one(iso, internal, target):
    if not safe_member(internal): raise ValueError('Unsafe ISO member path')
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix('.tmp')
    with temp.open('wb') as out:
        subprocess.run(['7z','x','-so','-spd',str(iso),internal], stdout=out, stderr=subprocess.PIPE, check=True)
    if not temp.stat().st_size: raise RuntimeError('Empty extracted file: '+internal)
    temp.replace(target)

VIRTIO_COMPONENTS = ('NetKVM', 'vioscsi', 'viostor')

WINPE_COMPONENTS = (
    ('intel-i219', '*i219*', 'e1d.inf'),
    ('intel-e1r', '*e1r*', 'e1r68x64.din'),
    ('intel-e2f', '*e2f*', 'e2f.inf'),
    ('realtek-pcie', '*rt640x64*', 'rt640x64.inf'),
    ('realtek-2.5g', '*rt25cx21x64*', 'rt25cx21x64.inf'),
    ('intel-vmd', ('*iaStorVD*', '*RstMw*'), 'RstMwService.exe'),
)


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
                upload_driver_zip(p.name, f.read())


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
    if not name.lower().endswith('.zip') or not NAME.fullmatch(name):
        raise ValueError('Driver package must be a .zip archive')
    stem = name[:-4]
    target = DRIVERS / stem
    try:
        with tempfile.SpooledTemporaryFile(max_size=256 * 1024 * 1024) as tmp:
            tmp.write(data); tmp.seek(0)
            with zipfile.ZipFile(tmp) as archive:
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
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        raise
    return stem


def delete_driver_package(name):
    if not NAME.fullmatch(name): raise ValueError('Invalid driver package name')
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


def import_iso(filename, inject_drivers=False):
    if filename not in iso_names() or not NAME.fullmatch(filename): raise ValueError('Unknown ISO')
    task(filename,'working','Reading ISO contents...',15)
    iso = ISOS / filename
    slug = re.sub('[^a-z0-9-]', '-', iso.stem.lower().replace('_','-').replace('.','-'))[:100].strip('-')
    meta, paths = inspect_iso(iso)
    kind = meta['adapter']
    injected = False
    if kind == 'windows':
        target = WINDOWS / slug
        target.mkdir(parents=True, exist_ok=True)
        task(filename,'working','Extracting Windows Setup files...',35)
        subprocess.run(['7z','x',str(iso),f'-o{target}','-y'], capture_output=True, check=True)
        if not (target/'sources/boot.wim').is_file() or not (target/'setup.exe').is_file():
            raise RuntimeError('Windows ISO is missing setup.exe or sources/boot.wim')
        if inject_drivers:
            task(filename,'working','Injecting drivers into boot.wim...',65)
            injected = inject_windows_drivers(target/'sources/boot.wim')
            if not injected:
                event('No injectable drivers found; boot.wim left unchanged', filename)
    elif kind in ('pbs-native', 'pve-native'):
        target = BOOT / slug
        task(filename,'working','Extracting Proxmox kernel...',45)
        extract_one(iso, paths['boot/linux26'], target/'vmlinuz')
        task(filename,'working','Extracting Proxmox initrd...',75)
        extract_one(iso, paths['boot/initrd.img'], target/'initrd')
    elif kind == 'clonezilla-live':
        target = BOOT / slug
        for member, leaf in (('live/vmlinuz', 'vmlinuz'), ('live/initrd.img', 'initrd'), ('live/filesystem.squashfs', 'filesystem.squashfs')):
            task(filename, 'working', 'Extracting ' + member, 60)
            extract_one(iso, paths[member], target/leaf)
    elif kind == 'linux-casper':
        target = BOOT / slug
        task(filename,'working','Extracting Linux kernel...',40)
        extract_one(iso, paths['casper/vmlinuz'], target/'vmlinuz')
        task(filename,'working','Extracting Linux initrd...',75)
        key = 'casper/initrd' if 'casper/initrd' in paths else 'casper/initrd.lz'
        extract_one(iso, paths[key], target/'initrd')
    elif kind == 'dracut-cifs':
        target = BOOT / slug
        task(filename,'working','Extracting Dracut kernel...',40)
        vmlinuz_path = paths.get('images/pxeboot/vmlinuz') or paths.get('boot/x86_64/loader/linux')
        extract_one(iso, vmlinuz_path, target/'vmlinuz')
        task(filename,'working','Extracting Dracut initrd...',75)
        initrd_path = paths.get('images/pxeboot/initrd.img') or paths.get('boot/x86_64/loader/initrd')
        extract_one(iso, initrd_path, target/'initrd')
    elif kind == 'generic-iso':
        task(filename,'working','Registering direct ISO boot...',75)
    else:
        raise ValueError('Unsupported ISO layout')
    profile = {'slug': slug, 'filename': filename, 'kind': kind, 'title': iso.stem, 'enabled': True}
    if injected: profile['inject_drivers'] = True
    if kind == 'clonezilla-live': profile['args'] = meta['boot_args']
    if kind == 'dracut-cifs': profile['volume'] = meta.get('volume') or 'Bazzite-Live'
    with LOCK:
        save([p for p in profiles() if p['slug'] != slug] + [profile])
        items = metadata(); items[filename] = meta; save_metadata(items)
    return profile

def task(filename, state, message, progress=0, debug=False):
    if debug or message.startswith('Downloading:'):
        LOG.debug('%s: [%s%%] %s', filename, progress, message)
    else:
        LOG.info('%s: [%s%%] %s', filename, progress, message)
    with LOCK:
        TASKS[filename] = {'state': state, 'message': message, 'progress': progress}

def import_worker(filename, inject_drivers=False):
    try:
        event('Import started', filename)
        task(filename,'working','Inspecting ISO layout...',5)
        profile=import_iso(filename, inject_drivers)
        task(filename,'ready',f"Ready: {profile['kind']}",100)
        event(f"Imported as {profile['kind']}", filename)
    except Exception as exc:  # noqa: BLE001
        task(filename,'error',str(exc)[:300]); event('Import failed: ' + str(exc)[:200], filename)

def delete_worker(filename):
    try:
        task(filename, 'working', 'Deleting ISO and boot files...', 50)
        remove_iso(filename)
        task(filename, 'ready', 'Deleted', 100)
    except Exception as exc:  # noqa: BLE001
        task(filename, 'error', str(exc)[:300])
        event('Delete failed: ' + str(exc)[:200], filename)

def remove_iso(filename):
    if filename not in iso_names() or not NAME.fullmatch(filename): raise ValueError('Unknown ISO')
    with LOCK:
        items=profiles(); profile=next((p for p in items if p['filename']==filename),None)
        if profile:
            shutil.rmtree((WINDOWS if profile['kind']=='windows' else BOOT)/profile['slug'],ignore_errors=True)
            save([p for p in items if p['filename']!=filename])
        meta=metadata(); meta.pop(filename,None); save_metadata(meta)
        (ISOS/filename).unlink()
    event('Deleted ISO and extracted boot files', filename)

def unimport_iso(filename):
    if filename not in iso_names() or not NAME.fullmatch(filename): raise ValueError('Unknown ISO')
    with LOCK:
        items=profiles(); profile=next((p for p in items if p['filename']==filename),None)
        if not profile: raise ValueError('ISO not imported')
        shutil.rmtree((WINDOWS if profile['kind']=='windows' else BOOT)/profile['slug'],ignore_errors=True)
        save([p for p in items if p['filename']!=filename])
    event('Un-imported (ISO kept in library)', filename)
    return profile

def rename_iso(filename, new_name):
    if filename not in iso_names() or not NAME.fullmatch(filename): raise ValueError('Unknown ISO')
    if not NAME.fullmatch(new_name) or not new_name.lower().endswith('.iso'): raise ValueError('Invalid ISO name')
    if new_name in iso_names(): raise ValueError('ISO already exists')
    with LOCK:
        (ISOS/filename).replace(ISOS/new_name)
        items=profiles()
        for profile in items:
            if profile['filename']==filename: profile['filename']=new_name
        save(items)
        meta=metadata()
        if filename in meta:
            meta[new_name]=meta.pop(filename); save_metadata(meta)
    event(f'Renamed to {new_name}', filename)

def _blocked_address(host):
    """Reject loopback/link-local/unspecified targets to limit SSRF blast radius."""
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return True
    for info in infos:
        try:
            address = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if address.is_loopback or address.is_link_local or address.is_unspecified or address.is_multicast or address.is_reserved:
            return True
    return False

class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        host = urlsplit(newurl).hostname
        if not host or _blocked_address(host): raise urllib.error.URLError('Redirect to a blocked address')
        return super().redirect_request(req, fp, code, msg, headers, newurl)

def validate_fetch_url(url, filename=None):
    parsed = urlsplit(url)
    if parsed.scheme not in ('http', 'https'): raise ValueError('Only http and https URLs are supported')
    if not parsed.hostname: raise ValueError('Invalid URL')
    if _blocked_address(parsed.hostname): raise ValueError('URL resolves to a blocked address')
    name = filename or unquote(parsed.path.rsplit('/', 1)[-1])
    if not NAME.fullmatch(name) or not name.lower().endswith('.iso'): raise ValueError('URL path must end in .iso')
    if name in iso_names(): raise ValueError('ISO already exists')
    return name

def fetch_worker(url, name):
    try:
        fetch_url(url, name)
    except Exception as exc:  # noqa: BLE001
        task(name, 'error', str(exc)[:300])
        event('URL fetch failed: ' + str(exc)[:200], name)

def fetch_url(url, filename=None):
    name = validate_fetch_url(url, filename)
    temp = ISOS / (name + '.uploading')
    event('Downloading ISO from URL', name)
    task(name, 'working', 'Starting download...', 0)
    total = 0
    try:
        request = urllib.request.Request(url, headers={'User-Agent': 'olly-pxe'})
        opener = urllib.request.build_opener(_SafeRedirect)
        with opener.open(request, timeout=30) as response, temp.open('wb') as out:
            declared = int(response.headers.get('Content-Length') or 0)
            if declared > 30 * 1024**3: raise ValueError('ISO too large')
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk: break
                total += len(chunk)
                if total > 30 * 1024**3: raise ValueError('ISO too large')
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
        temp.replace(ISOS / name)
    finally:
        temp.unlink(missing_ok=True)
    event(f'Download complete ({total // (1024 * 1024)} MiB)', name)
    if name.lower().startswith('virtio-win'):
        try:
            auto_extract_driver_pack(ISOS / name)
        except Exception as exc:  # noqa: BLE001
            LOG.warning('Failed auto-extracting driver pack from %s: %s', name, exc)
    task(name, 'working', 'Download complete, queuing scan...', 100)
    kick_scan(name)
    return name

def validate_driver_fetch_url(url, filename=None):
    parsed = urlsplit(url)
    if parsed.scheme not in ('http', 'https'): raise ValueError('Only http and https URLs are supported')
    if not parsed.hostname: raise ValueError('Invalid URL')
    if _blocked_address(parsed.hostname): raise ValueError('URL resolves to a blocked address')
    name = filename or unquote(parsed.path.rsplit('/', 1)[-1])
    if not NAME.fullmatch(name): raise ValueError('Invalid filename characters')
    ext = Path(name).suffix.lower()
    if ext not in ('.cab', '.zip', '.iso'): raise ValueError('Driver package URL path must end in .cab, .zip, or .iso')
    if (DRIVERS / name).is_file() or (ISOS / name).is_file(): raise ValueError('Driver package already exists')
    return name

def fetch_driver_worker(url, name):
    try:
        fetch_driver_url(url, name)
    except Exception as exc:  # noqa: BLE001
        task(name, 'error', str(exc)[:300])
        event('Driver download failed: ' + str(exc)[:200], name)

def fetch_driver_url(url, filename=None):
    name = validate_driver_fetch_url(url, filename)
    ext = Path(name).suffix.lower()
    dest_dir = ISOS if ext == '.iso' else DRIVERS
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / name
    temp = dest_dir / (name + '.uploading')
    event('Downloading driver package from URL', name)
    task(name, 'working', 'Starting download...', 0)
    total = 0
    try:
        request = urllib.request.Request(url, headers={'User-Agent': 'olly-pxe'})
        opener = urllib.request.build_opener(_SafeRedirect)
        with opener.open(request, timeout=30) as response, temp.open('wb') as out:
            declared = int(response.headers.get('Content-Length') or 0)
            if declared > 10 * 1024**3: raise ValueError('Driver package too large')
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk: break
                total += len(chunk)
                if total > 10 * 1024**3: raise ValueError('Driver package too large')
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
        temp.replace(dest)
    finally:
        temp.unlink(missing_ok=True)
    event(f'Driver package download complete ({total // (1024 * 1024)} MiB)', name)
    task(name, 'working', 'Extracting drivers...', 100)
    try:
        auto_extract_driver_pack(dest)
        task(name, 'idle', 'Downloaded and extracted')
        event('Driver package downloaded and extracted', name)
    except Exception as exc:  # noqa: BLE001
        task(name, 'error', f'Downloaded but extraction failed: {str(exc)[:200]}')
        event(f'Driver extraction failed: {str(exc)[:200]}', name)
    if ext == '.iso':
        kick_scan(name)
    return name

def support_label(kind):
    return {'windows':'Windows Setup (wimboot)','linux-casper':'Linux casper','clonezilla-live':'Clonezilla Live (HTTP squashfs)','pve-native':'Proxmox VE (native)','pbs-native':'Proxmox Backup Server (native)','pbs-iscsi':'Proxmox Backup Server (native)','dracut-cifs':'Dracut Live (CIFS loopback)','generic-iso':'Direct ISO boot (sanboot)'}.get(kind,'unsupported' if kind=='unsupported' else 'not detected')


BOOT_METHOD = {
    'windows': 'Loads installation media into memory',
    'pbs-native': 'Loads installation media into memory',
    'pbs-iscsi': 'Loads installation media into memory',
    'pve-native': 'Loads installation media into memory',
    'linux-casper': 'Downloads installation media over the network',
    'clonezilla-live': 'Downloads installation media over the network',
    'dracut-cifs': 'Mounts ISO via CIFS share and attaches loopback',
    'generic-iso': 'Boots the ISO directly over the network (HTTP, block device)',
}


def boot_primary(m, p):
    if not p:
        return 'Not imported', 'neutral'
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


def meta_cell(name):
    m = metadata().get(name)
    if not m: return '<td class=unknown>not scanned</td>'
    bits = []
    if m.get('build'): bits.append('build ' + html.escape(str(m['build'])))
    if m.get('editions'): bits.append(str(m['editions']) + ' editions')
    if m.get('arch'): bits.append(html.escape(str(m['arch'])))
    if m.get('codename'): bits.append(html.escape(str(m['codename'])))
    if m.get('minimum_client_version'): bits.append('MinClient ' + html.escape(str(m['minimum_client_version'])))
    detail = ' &middot; '.join(bits)
    return (f"<td>{os_label(m)}"
            f"{('<div class=sub>' + detail + '</div>') if detail else ''}"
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
    fields = [('ISO injection', m.get('injection_state', 'undetermined')), ('Boot validation', m.get('boot_verification', 'Not hardware-verified by static inspection')), ('Confidence', m.get('capability_confidence', 'none')), ('Rationale', m.get('rationale', 'Awaiting scan'))]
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

def kick_scan(filename, force=False):
    with LOCK:
        cur = TASKS.get(filename, {})
        if not force and cur.get('state') == 'working' and cur.get('message') != 'Download complete, queuing scan...':
            return
        TASKS[filename] = {'state': 'working', 'message': 'Queued scan'}
    threading.Thread(target=scan_worker, args=(filename,), daemon=True).start()

def docker_logs(host=None, tail=100, limit=16000):
    """Read this container's own json-file log (newest first) without the Docker socket."""
    host = host or os.uname().nodename
    try:
        candidates = list(DOCKER_LOG_DIR.glob(host + '*/*-json.log'))
    except OSError:
        return None
    if not candidates:
        return None
    try:
        path = max(candidates, key=lambda item: item.stat().st_mtime)
        with path.open('rb') as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 262144))
            if size > 262144:
                handle.readline()
            raw = handle.read().decode('utf-8', 'replace')
    except OSError:
        return None
    lines = []
    for line in raw.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        text = str(entry.get('log', '')).rstrip('\n')
        lines.append(text)
    return '\n'.join(reversed(lines[-tail:]))[:limit]


def _systemctl(*args):
    try:
        return subprocess.run(['systemctl', *args], capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return None

def service_status():
    active=_systemctl('is-active','olly-pxe')
    logs=_systemctl('journalctl','-u','olly-pxe','-n','100','-r','--no-pager','-o','short-iso')
    try:
        with open('/proc/uptime') as f:
            uptime = f.read().split()[0]
    except OSError:
        uptime = '0'
    status = {
        'uptime': uptime,
        'profiles': len(profiles()),
        'isos': len(iso_names()),
        'library_size': sum((ISOS/name).stat().st_size for name in iso_names())
    }
    if active is None:
        logs_text = docker_logs()
        status.update(service='active', logs=logs_text if logs_text is not None else 'Container log unavailable; run "docker compose logs -f pxe" on the host.')
    else:
        status.update(service=active.stdout.strip(),logs=logs.stdout[:16000] if logs else '')
    return status

def boot_script(profile):
    base = f'http://{HOST}:{PORT}'
    slug = profile['slug']
    if profile['kind'] == 'generic-iso':
        return '\n'.join(['#!ipxe', f'sanboot {base}/isos/{quote(profile["filename"])} || goto failed', ':failed', 'shell', ''])
    if profile['kind'] == 'linux-casper':
        args = profile.get('args', f"boot=casper ip=dhcp iso-url={base}/isos/{quote(profile['filename'])} ---")
        return '\n'.join(['#!ipxe',f'kernel {base}/bootfiles/{slug}/vmlinuz {args} || goto failed',f'initrd {base}/bootfiles/{slug}/initrd || goto failed','boot || goto failed',':failed','shell',''])
    if profile['kind'] == 'clonezilla-live':
        args = profile['args']
        return '\n'.join(['#!ipxe', f'kernel {base}/bootfiles/{slug}/vmlinuz initrd=initrd.magic {args} fetch={base}/live/{slug}/filesystem.squashfs || goto failed', f'initrd {base}/bootfiles/{slug}/initrd || goto failed', 'boot || goto failed', ':failed', 'shell', ''])
    if profile['kind'] == 'dracut-cifs':
        vol = profile.get('volume') or 'Bazzite-Live'
        args = profile.get('args', f"root=live:CDLABEL={vol} rd.live.image rd.neednet=1 ip=dhcp cifsiso=//{HOST}/raw-isos/{profile['filename']} enforcing=0 quiet")
        return '\n'.join(['#!ipxe', f'kernel {base}/bootfiles/{slug}/vmlinuz {args} || goto failed', f'initrd {base}/bootfiles/{slug}/initrd || goto failed', f'initrd {base}/assets/dracut-cifs-hook.cpio || goto failed', 'boot || goto failed', ':failed', 'shell', ''])
    if profile['kind'] in ('pbs-native', 'pbs-iscsi', 'pve-native'):
        return '\n'.join(['#!ipxe',f'kernel {base}/bootfiles/{slug}/vmlinuz initrd=initrd.magic ramdisk_size=16777216 rw quiet splash=silent || goto failed',f'initrd {base}/bootfiles/{slug}/initrd || goto failed',f'initrd {base}/isos/{quote(profile["filename"])} /proxmox.iso || goto failed','boot || goto failed',':failed','shell',''])
    return '\n'.join(['#!ipxe',f'kernel {base}/assets/wimboot || goto failed',f'initrd {base}/windows/{slug}/winpeshl.ini winpeshl.ini || goto failed',f'initrd {base}/windows/{slug}/startup.bat startup.bat || goto failed',f'initrd {base}/windows/{slug}/boot/bcd BCD || goto failed',f'initrd {base}/windows/{slug}/boot/boot.sdi boot.sdi || goto failed',f'initrd {base}/windows/{slug}/sources/boot.wim boot.wim || goto failed','boot || goto failed',':failed','shell',''])


_DRACUT_HOOK_CPIO = None


def dracut_cifs_hook_cpio():
    global _DRACUT_HOOK_CPIO
    if _DRACUT_HOOK_CPIO is not None:
        return _DRACUT_HOOK_CPIO

    script = b'''#!/bin/sh
type getarg >/dev/null 2>&1 || . /lib/dracut-lib.sh
type info >/dev/null 2>&1 || info() { echo "$@"; }
type warn >/dev/null 2>&1 || warn() { echo "$@" >&2; }

[ -e /run/cifs-iso-attached ] && exit 0

cifsiso=$(getarg cifsiso=)
[ -z "$cifsiso" ] && exit 0

share="${cifsiso%/*}"
isofile="${cifsiso##*/}"

if ! grep -q " /run/cifs-iso " /proc/mounts 2>/dev/null; then
    mkdir -p /run/cifs-iso
    if ! mount.cifs "$share" /run/cifs-iso -o ro,guest,vers=3.0,sec=none 2>/dev/null; then
        if ! mount.cifs "$share" /run/cifs-iso -o ro,guest 2>/dev/null; then
            exit 1
        fi
    fi
fi

isopath="/run/cifs-iso/$isofile"
if [ ! -f "$isopath" ]; then
    warn "OllyPXE: ISO $isofile not found in $share"
    exit 1
fi

modprobe loop 2>/dev/null || true
loopdev=$(losetup -j "$isopath" 2>/dev/null | while IFS=: read -r dev _; do echo "$dev"; break; done)
if [ -z "$loopdev" ]; then
    loopdev=$(losetup -f --show -r "$isopath")
fi

if [ -z "$loopdev" ]; then
    warn "OllyPXE: losetup failed for $isopath"
    exit 1
fi

info "OllyPXE: Attached $isopath as $loopdev"
: > /run/cifs-iso-attached

vol=$(blkid -s LABEL -o value "$loopdev" 2>/dev/null)
if [ -z "$vol" ]; then
    vol=$(getarg CDLABEL=)
fi
if [ -z "$vol" ]; then
    vol=$(getarg root=)
    case "$vol" in
        *CDLABEL=*) vol=${vol#*CDLABEL=} ;;
        *LABEL=*) vol=${vol#*LABEL=} ;;
        *) vol="" ;;
    esac
fi
if [ -n "$vol" ]; then
    mkdir -p /dev/disk/by-label
    ln -sf "$loopdev" "/dev/disk/by-label/$vol"
fi

udevadm trigger --action=change "$loopdev" 2>/dev/null || true
udevadm settle 2>/dev/null || true

if [ ! -b /dev/mapper/live-rw ]; then
    if [ -x /sbin/dmsquash-live-root ]; then
        /sbin/dmsquash-live-root "$loopdev" || true
    elif [ -x /usr/bin/dmsquash-live-root ]; then
        /usr/bin/dmsquash-live-root "$loopdev" || true
    fi
fi

[ -n "$job" ] && rm -f -- "$job"
: > "$hookdir"/initqueue/work
'''

    out = io.BytesIO()
    ino = 1

    def write_entry(path, data, mode):
        nonlocal ino
        path_b = path.encode('utf-8') + b'\0'
        namesize = len(path_b)
        filesize = len(data)
        hdr = (
            f"070701{ino:08x}{mode:08x}00000000000000000000000100000000"
            f"{filesize:08x}00000000000000000000000000000000{namesize:08x}00000000"
        ).encode('ascii')
        out.write(hdr)
        out.write(path_b)
        if (110 + namesize) % 4:
            out.write(b'\0' * (4 - ((110 + namesize) % 4)))
        if filesize > 0:
            out.write(data)
            if filesize % 4:
                out.write(b'\0' * (4 - (filesize % 4)))
        ino += 1

    dirs = [
        'var',
        'var/lib',
        'var/lib/dracut',
        'var/lib/dracut/hooks',
        'var/lib/dracut/hooks/initqueue',
        'var/lib/dracut/hooks/initqueue/online',
        'var/lib/dracut/hooks/initqueue/settled',
    ]
    for d in dirs:
        write_entry(d, b'', 0o040755)

    write_entry('var/lib/dracut/hooks/initqueue/online/01-cifs-iso.sh', script, 0o100755)
    write_entry('var/lib/dracut/hooks/initqueue/settled/01-cifs-iso.sh', script, 0o100755)

    trailer = b'TRAILER!!!\0'
    hdr = f"0707010000000000000000000000000000000000000001000000000000000000000000000000000000000000000000{len(trailer):08x}00000000".encode('ascii')
    out.write(hdr)
    out.write(trailer)
    if (110 + len(trailer)) % 4:
        out.write(b'\0' * (4 - ((110 + len(trailer)) % 4)))

    pad = (512 - (out.tell() % 512)) % 512
    if pad:
        out.write(b'\0' * pad)

    _DRACUT_HOOK_CPIO = out.getvalue()
    return _DRACUT_HOOK_CPIO


class App(BaseHTTPRequestHandler):
    server_version = 'OllyPXE/1.0'
    def version_string(self): return 'OllyPXE'
    def log_message(self, format, *args): pass
    @property
    def client_ip(self):
        peer = self.client_address[0] if self.client_address else '127.0.0.1'
        forwarded = self.headers.get('X-Forwarded-For')
        if forwarded and peer in TRUSTED_PROXIES:
            # Rightmost hop was appended by our trusted proxy; earlier hops are client-controlled.
            last = forwarded.split(',')[-1].strip()
            if last:
                return last
        return peer

    def body_length(self, cap=4096, allow_empty=False):
        raw = self.headers.get('Content-Length')
        if raw is None:
            if allow_empty:
                return 0
            self.send_error(413, 'Missing Content-Length')
            return None
        try:
            length = int(raw)
        except (ValueError, TypeError):
            self.send_error(400, 'Invalid Content-Length')
            return None
        if length < 0:
            self.send_error(400, 'Negative Content-Length')
            return None
        if length == 0 and not allow_empty:
            self.send_error(413, 'Empty body not permitted')
            return None
        if length > cap:
            self.send_error(413, 'Request body too large')
            return None
        return length

    def end_headers(self):
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Content-Security-Policy',"default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        super().end_headers()
    def session(self):
        cookies = self.headers.get('Cookie', '')
        token = next((part.strip()[5:] for part in cookies.split(';') if part.strip().startswith('olly=')), '')
        with LOCK:
            item = SESSIONS.get(token)
            if item and item['expires'] > time.time(): return token, item
            SESSIONS.pop(token, None)
        return None, None
    def auth(self, browser=False):
        self.user = authenticate(self.headers.get('Authorization', ''))
        self.session_token = None
        if self.user: return True
        self.session_token, session = self.session()
        if session:
            self.user = session['user']
            self.cookie_auth = True
            return True
        self.cookie_auth = False
        target = urlsplit(self.path).path
        client_ip = self.client_ip
        if browser and target == '/':
            LOG.debug('Unauthenticated page request from %s for / (showing login)', client_ip)
        else:
            now = time.time()
            with LOCK:
                last_logged = AUTH_FAIL_LOG.get((client_ip, target), 0)
                should_log = (now - last_logged) >= AUTH_FAIL_DEBOUNCE_SEC
                if should_log:
                    AUTH_FAIL_LOG[(client_ip, target)] = now
                    if len(AUTH_FAIL_LOG) > 500:
                        cutoff = now - (AUTH_FAIL_DEBOUNCE_SEC * 2)
                        for k in [k for k, v in AUTH_FAIL_LOG.items() if v < cutoff]:
                            AUTH_FAIL_LOG.pop(k, None)
            if should_log:
                LOG.warning('Authentication failed from %s for %s', client_ip, target)
        if browser:
            self.reply(200, self.login_page(), 'text/html; charset=utf-8')
        else:
            self.send_response(401); self.send_header('Content-Length','0'); self.end_headers()
        return False
    def csrf(self, token=''):
        if not getattr(self, 'cookie_auth', False): return True
        with LOCK:
            session = SESSIONS.get(self.session_token, {})
        if token and hmac.compare_digest(token, session.get('csrf', '')): return True
        origin = self.headers.get('Origin', '')
        if origin and origin == ('https' if self.headers.get('X-Forwarded-Proto') == 'https' else 'http') + '://' + self.headers.get('Host', ''): return True
        self.reply(403, json.dumps({'error':'CSRF validation failed'}), 'application/json')
        return False
    def login_page(self, error=''):
        message = '<p>' + html.escape(error) + '</p>' if error else ''
        return '<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>Sign in · OllyPXE</title><link rel=icon href=/favicon.png type=image/png><style>:root{--bg:#0b1220;--panel:#131c2e;--line:#24324a;--text:#e8eef6;--muted:#8fa0b3;--accent:#4cc2e0;--ink:#04131a}*{box-sizing:border-box}body{min-height:100vh;margin:0;display:grid;place-items:center;padding:1.5rem;font:15px/1.5 system-ui;background:var(--bg);color:var(--text)}main{width:min(100%,25rem);background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:2rem;box-shadow:0 1.5rem 4rem #0005}img{display:block;width:min(100%,28rem);max-width:100%;margin:0 auto 2rem}h1{margin:0;font-size:1.5rem;text-align:center}p{color:var(--muted)}label{display:block;margin-top:1rem}input,button{width:100%;padding:.7rem .8rem;border-radius:7px;font:inherit}input{margin-top:.35rem;background:var(--bg);border:1px solid var(--line);color:var(--text)}button{margin-top:1.5rem;border:0;background:var(--accent);color:var(--ink);font-weight:700;cursor:pointer}:focus-visible{outline:3px solid #7fd8f2;outline-offset:2px}</style><main><img src=/assets/banner.png alt=OllyPXE><h1>Sign in</h1>' + message + '<form method=post action=/login><label>Username<input name=username autocomplete=username required autofocus></label><label>Password<input type=password name=password autocomplete=current-password required></label><button>Log in</button></form></main>'
    def admin(self):
        if self.user['role'] == 'admin': return True
        self.reply(403, json.dumps({'error':'Admin role required'}), 'application/json'); return False
    def reply(self, status, body, mime='text/plain; charset=utf-8'):
        data = body.encode() if isinstance(body,str) else body
        self.send_response(status); self.send_header('Content-Type',mime); self.send_header('Content-Length',str(len(data))); self.send_header('Cache-Control','no-store'); self.end_headers()
        if self.command != 'HEAD': self.wfile.write(data)
    def file(self, path, mime='application/octet-stream'):
        if not path.is_file(): self.send_error(404); return
        size=path.stat().st_size; start=0; end=size-1; status=200
        header=self.headers.get('Range')
        if header:
            match=re.fullmatch(r'bytes=(\d*)-(\d*)',header)
            if not match: self.send_error(416); return
            start=int(match.group(1)) if match.group(1) else max(0,size-int(match.group(2)))
            end=int(match.group(2)) if match.group(1) and match.group(2) else end
            if start>end or start>=size or end>=size: self.send_error(416); return
            status=206
        self.send_response(status); self.send_header('Content-Type',mime); self.send_header('Content-Length',str(end-start+1)); self.send_header('Accept-Ranges','bytes')
        if status==206: self.send_header('Content-Range',f'bytes {start}-{end}/{size}')
        self.end_headers()
        if self.command=='HEAD': return
        with path.open('rb') as source:
            source.seek(start); remaining=end-start+1
            try:
                while remaining:
                    chunk=source.read(min(1024*1024,remaining))
                    if not chunk: break
                    self.wfile.write(chunk); remaining-=len(chunk)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass
    def do_HEAD(self): self.do_GET()
    def do_GET(self):
        path=unquote(urlsplit(self.path).path)
        if path=='/healthz': self.reply(200,'ok\n'); return
        if path=='/boot.ipxe':
            record_boot(self.client_ip, 'iPXE menu', stage='ipxe-menu', details='Loaded main menu')
            items=[p for p in profiles() if p.get('enabled')]
            settings=load_settings()
            timeout=max(0, int(settings.get('menu_timeout_ms', 30000)))
            mode_timeout=max(0, int(settings.get('mode_timeout_ms', 10000)))
            mode_timeout_sec=max(1, mode_timeout // 1000) if mode_timeout >= 1000 else 0
            default_mode=settings.get('default_mode', 'mode-1080p').strip()
            if default_mode not in ('mode-1080p', 'mode-low', 'mode-text'):
                default_mode = 'mode-1080p'
            default_entry=settings.get('default_entry', 'local').strip() or 'local'
            valid_slugs={p['slug'] for p in items}
            slug_check = default_entry.removeprefix('iso-')
            if default_entry in ('local', 'firmware'):
                effective_default = default_entry
            elif slug_check in valid_slugs:
                effective_default = f'iso-{slug_check}'
            else:
                effective_default = 'local'
            mode_desc = {'mode-1080p': '1080p default', 'mode-low': '1024x768 default', 'mode-text': 'text mode default'}.get(default_mode, '1080p default')
            timing_desc = f'in {mode_timeout_sec}s' if mode_timeout > 0 else 'immediately'
            res=settings.get('menu_resolution', '').strip()
            depth=settings.get('colour_depth', '').strip()
            fallback=''
            if res:
                x, _, y = res.partition('x')
                fallback = f'console --x {x.strip()} --y {y.strip()}'
                if depth: fallback += f' --depth {depth}'
            bios_console = f'{fallback} || console --x 1024 --y 768 || console --x 800 --y 600 || console --reset ||' if (fallback and res != '1920x1080') else 'console --x 1024 --y 768 || console --x 800 --y 600 || console --reset ||'
            lines = [
                '#!ipxe',
                ':mode-select',
                'menu OllyPXE - Select Display Mode',
                f'item --gap -- Display mode (boots {mode_desc} {timing_desc}):',
                f'item --key 1 mode-1080p  [1] OllyPXE 1080p Graphical Menu{" (Default)" if default_mode == "mode-1080p" else ""}',
                f'item --key 2 mode-low    [2] OllyPXE Lower Resolution Menu (1024x768){" (Default)" if default_mode == "mode-low" else ""}',
                f'item --key 3 mode-text   [3] OllyPXE Legacy All-Text Menu{" (Default)" if default_mode == "mode-text" else ""}',
                f'choose --timeout {mode_timeout} --default {default_mode} display_mode || goto {default_mode}',
                'iseq ${display_mode} mode-low && goto mode-low ||',
                'iseq ${display_mode} mode-text && goto mode-text ||',
                'goto mode-1080p',
                '',
                ':mode-1080p',
                'iseq ${platform} efi && goto console-efi || goto console-bios',
                ':console-efi',
                f'console --picture http://{HOST}:{PORT}/assets/menu.png --scale 2 --left 470 --right 40 --top 76 --bottom 64 || goto console-bios',
                'goto menu',
                ':console-bios',
                bios_console,
                'goto menu',
                '',
            ':mode-low',
            f'console --x 1024 --y 768 --picture http://{HOST}:{PORT}/assets/menu-low.png --scale 1 --left 300 --right 24 --top 54 --bottom 44 || console --x 800 --y 600 --picture http://{HOST}:{PORT}/assets/menu-low.png --scale 1 --left 300 --right 24 --top 54 --bottom 44 || console --x 1024 --y 768 || console --x 800 --y 600 || console --reset ||',
            'goto menu',
                '',
                ':mode-text',
                'console --reset ||',
                'goto menu',
            ]
            os_items = [p for p in items if profile_category(p) == 'os']
            util_items = [p for p in items if profile_category(p) == 'utility']

            # Submenu: All ISOs (Default main menu)
            lines += [':menu', ':menu-all', 'menu',
                      'item --gap -- Categories:',
                      f'item --key a menu-all     [A] All ISOs ({len(items)})',
                      f'item --key o menu-os      [O] Operating Systems ({len(os_items)})',
                      f'item --key u menu-util    [U] Utilities & Diagnostics ({len(util_items)})',
                      'item --gap -- Local system',
                      f'item --key l local Boot local HDD / SSD{" (default)" if effective_default == "local" else ""}',
                      f'item --key f firmware Return to firmware{" (default)" if effective_default == "firmware" else ""}',
                      'item --key m mode-select Switch display resolution / mode']
            if os_items:
                lines += ['item --gap -- Operating Systems (ISO installers)']
                lines += [f"item iso-{p['slug']} {p['title']}{' (default)' if effective_default == 'iso-' + p['slug'] else ''}" for p in os_items]
            if util_items:
                lines += ['item --gap -- Utilities & Diagnostics']
                lines += [f"item iso-{p['slug']} {p['title']}{' (default)' if effective_default == 'iso-' + p['slug'] else ''}" for p in util_items]
            if not items:
                lines += ['item --gap -- ISO installers', 'item --gap -- No enabled ISO installers']
            lines += ['item --gap --',
                      'item --gap -- Up/Down: select   Enter: boot   A/O/U: category   L: local disk   F: firmware   M: display mode',
                      f'choose --default {effective_default} --timeout {timeout} selected || goto {effective_default}',
                      'iseq ${selected} local && goto local ||',
                      'iseq ${selected} firmware && goto firmware ||',
                      'iseq ${selected} mode-select && goto mode-select ||',
                      'iseq ${selected} menu-all && goto menu ||',
                      'iseq ${selected} menu-os && goto menu-os ||',
                      'iseq ${selected} menu-util && goto menu-util ||']
            for p in items:
                lines += [f'iseq ${{selected}} iso-{p["slug"]} && goto iso-{p["slug"]} ||']
            lines += ['goto menu']

            # Submenu: Operating Systems
            lines += [':menu-os', 'menu',
                      'item --gap -- Categories:',
                      f'item --key a menu-all     [A] All ISOs ({len(items)})',
                      f'item --key o menu-os      [O] Operating Systems ({len(os_items)}) *',
                      f'item --key u menu-util    [U] Utilities & Diagnostics ({len(util_items)})',
                      'item --gap -- Local system',
                      'item --key l local Boot local HDD / SSD',
                      'item --key f firmware Return to firmware',
                      'item --key m mode-select Switch display resolution / mode']
            if os_items:
                lines += ['item --gap -- Operating Systems (ISO installers)']
                lines += [f"item iso-{p['slug']} {p['title']}" for p in os_items]
            else:
                lines += ['item --gap -- Operating Systems (ISO installers)', 'item --gap -- No enabled Operating System installers']
            os_default = f"iso-{os_items[0]['slug']}" if os_items else 'local'
            lines += ['item --gap --',
                      'item --gap -- Up/Down: select   Enter: boot   A/O/U: category   L: local disk   F: firmware   M: display mode',
                      f'choose --default {os_default} selected || goto local',
                      'iseq ${selected} local && goto local ||',
                      'iseq ${selected} firmware && goto firmware ||',
                      'iseq ${selected} mode-select && goto mode-select ||',
                      'iseq ${selected} menu-all && goto menu ||',
                      'iseq ${selected} menu-os && goto menu-os ||',
                      'iseq ${selected} menu-util && goto menu-util ||']
            for p in items:
                lines += [f'iseq ${{selected}} iso-{p["slug"]} && goto iso-{p["slug"]} ||']
            lines += ['goto menu-os']

            # Submenu: Utilities & Diagnostics
            lines += [':menu-util', 'menu',
                      'item --gap -- Categories:',
                      f'item --key a menu-all     [A] All ISOs ({len(items)})',
                      f'item --key o menu-os      [O] Operating Systems ({len(os_items)})',
                      f'item --key u menu-util    [U] Utilities & Diagnostics ({len(util_items)}) *',
                      'item --gap -- Local system',
                      'item --key l local Boot local HDD / SSD',
                      'item --key f firmware Return to firmware',
                      'item --key m mode-select Switch display resolution / mode']
            if util_items:
                lines += ['item --gap -- Utilities & Diagnostics']
                lines += [f"item iso-{p['slug']} {p['title']}" for p in util_items]
            else:
                lines += ['item --gap -- Utilities & Diagnostics', 'item --gap -- No enabled Utility installers']
            util_default = f"iso-{util_items[0]['slug']}" if util_items else 'local'
            lines += ['item --gap --',
                      'item --gap -- Up/Down: select   Enter: boot   A/O/U: category   L: local disk   F: firmware   M: display mode',
                      f'choose --default {util_default} selected || goto local',
                      'iseq ${selected} local && goto local ||',
                      'iseq ${selected} firmware && goto firmware ||',
                      'iseq ${selected} mode-select && goto mode-select ||',
                      'iseq ${selected} menu-all && goto menu ||',
                      'iseq ${selected} menu-os && goto menu-os ||',
                      'iseq ${selected} menu-util && goto menu-util ||']
            for p in items:
                lines += [f'iseq ${{selected}} iso-{p["slug"]} && goto iso-{p["slug"]} ||']
            lines += ['goto menu-util']

            # Target handlers: local boot, firmware, and ISO chains
            lines += [':local', 'iseq ${platform} efi && goto local-efi ||',
                      'sanboot --no-describe --drive 0x80 || goto local-failed',
                      'goto local-failed', ':local-efi',
                      'sanboot --no-describe --drive 0 || goto local-failed',
                      ':local-failed', 'echo Local boot failed. Select firmware fallback or an ISO.',
                      'prompt Press any key to return to menu ||', 'goto menu',
                      ':firmware', 'echo Returning to firmware; network-first boot order may loop.', 'exit']
            for p in items:
                lines += [f':iso-{p["slug"]}', f'chain http://{HOST}:{PORT}/boot/{p["slug"]}.ipxe || goto menu', 'goto menu']
            lines += ['']
            self.reply(200,'\n'.join(lines)); return
        if path.startswith('/boot/') and path.endswith('.ipxe'):
            slug=path[6:-5]; p=next((p for p in profiles() if p['slug']==slug and p.get('enabled')),None)
            if p: record_boot(self.client_ip, p.get('name') or p.get('filename') or slug, stage='select', details=f"Profile: {p.get('kind','unknown')}")
            self.reply(200,boot_script(p)) if p else self.send_error(404); return
        if path=='/assets/wimboot':
            record_boot(self.client_ip, 'wimboot', stage='transfer', details='Windows PE bootloader')
            self.file(ASSETS/'wimboot'); return
        if path=='/assets/dracut-cifs-hook.cpio': self.reply(200, dracut_cifs_hook_cpio(), 'application/x-cpio'); return
        if path=='/assets/logo.png': self.file(Path('/app/assets/logo.png'),'image/png'); return
        if path=='/assets/banner.png': self.file(Path('/app/assets/banner.png'),'image/png'); return
        if path=='/assets/menu.png': self.file(Path(__file__).with_name('assets')/'menu.png','image/png'); return
        if path=='/assets/menu-low.png': self.file(Path(__file__).with_name('assets')/'menu-low.png','image/png'); return
        if path=='/favicon.png': self.file(Path(__file__).with_name('assets')/'logo.png','image/png'); return
        if path.startswith('/isos/'):
            name=path[6:];
            if NAME.fullmatch(name) and name.lower().endswith('.iso'):
                record_boot(self.client_ip, name, stage='transfer', details='SANBoot ISO image')
                self.file(ISOS/name)
            else:
                self.send_error(404)
            return
        if path.startswith('/bootfiles/'):
            parts=path.split('/')
            if len(parts)==4 and NAME.fullmatch(parts[2]) and parts[3] in ('vmlinuz','initrd'):
                record_boot(self.client_ip, parts[2], stage='transfer', details=f'kernel/{parts[3]}')
                self.file(BOOT/parts[2]/parts[3])
            else:
                self.send_error(404)
            return
        if path.startswith('/live/'):
            parts = path.split('/')
            if (len(parts) == 4 and NAME.fullmatch(parts[2]) and parts[3] == 'filesystem.squashfs'
                    and any(p['slug'] == parts[2] and p['kind'] == 'clonezilla-live' and p.get('enabled') for p in profiles())):
                target = BOOT/parts[2]/parts[3]
                if target.resolve().is_relative_to(BOOT.resolve()) and not target.is_symlink():
                    record_boot(self.client_ip, parts[2], stage='transfer', details='Live filesystem.squashfs')
                    self.file(target); return
            self.send_error(404); return
        if path.startswith('/windows/'):
            parts=path.split('/')
            if len(parts)>=4 and NAME.fullmatch(parts[2]) and any(p['slug']==parts[2] and p['kind']=='windows' for p in profiles()):
                leaf='/'.join(parts[3:]).lower()
                if leaf=='winpeshl.ini':
                    record_boot(self.client_ip, parts[2], stage='winpe', details='winpeshl.ini requested')
                    self.reply(200,'[LaunchApps]\r\n"cmd.exe","/k X:\\Windows\\System32\\startup.bat"\r\n'); return
                if leaf=='startup.bat':
                    record_boot(self.client_ip, parts[2], stage='winpe', details='startup.bat requested')
                    profile=next(p for p in profiles() if p['slug']==parts[2] and p['kind']=='windows')
                    lines=['@echo off','echo [OllyPXE] Initializing Windows PE...','wpeinit']
                    if profile.get('inject_drivers'):
                        lines += ['echo [OllyPXE] Loading injected drivers...',
                                  r'for /r X:\drivers %%I in (*.inf) do drvload "%%I"',
                                  'wpeutil InitializeNetwork',
                                  'ipconfig /renew >nul 2>&1']
                    lines += [
                        'echo [OllyPXE] Configuring LanmanWorkstation parameters...',
                        'reg add HKLM\\SYSTEM\\CurrentControlSet\\Services\\LanmanWorkstation\\Parameters /v AllowInsecureGuestAuth /t REG_DWORD /d 1 /f >nul 2>&1',
                        'reg add HKLM\\SYSTEM\\CurrentControlSet\\Services\\LanmanWorkstation\\Parameters /v EnableSecuritySignature /t REG_DWORD /d 0 /f >nul 2>&1',
                        'reg add HKLM\\SYSTEM\\CurrentControlSet\\Services\\LanmanWorkstation\\Parameters /v RequireSecuritySignature /t REG_DWORD /d 0 /f >nul 2>&1',
                        'net stop lanmanworkstation /y >nul 2>&1',
                        'net start lanmanworkstation >nul 2>&1',
                        'wpeutil WaitForNetwork',
                        'echo [OllyPXE] Waiting for network carrier and IP configuration...',
                        'set IP_WAIT=0',
                        ':wait_ip',
                        'ipconfig | find "IPv4" >nul 2>&1',
                        'if not errorlevel 1 goto ip_ready',
                        'set /a IP_WAIT+=1',
                        'if %IP_WAIT% gtr 30 (echo [OllyPXE] Warning: No IPv4 address detected yet, attempting share map anyway... & goto ip_ready)',
                        'ping 127.0.0.1 -n 2 >nul 2>&1',
                        'goto wait_ip',
                        ':ip_ready',
                        'ipconfig',
                        'echo [OllyPXE] Connecting to install share on \\\\' + HOST + '\\isos...',
                        'set RETRY=0',
                        ':map_share',
                        f'net use Z: \\\\{HOST}\\isos /user:guest "" >nul 2>&1',
                        'if not errorlevel 1 goto share_mapped',
                        f'net use Z: \\\\{HOST}\\isos >nul 2>&1',
                        'if not errorlevel 1 goto share_mapped',
                        'set /a RETRY+=1',
                        'if %RETRY% gtr 30 goto map_failed',
                        'echo [OllyPXE] Waiting for install share (attempt %RETRY%/30)...',
                        'ping 127.0.0.1 -n 3 >nul 2>&1',
                        'goto map_share',
                        ':map_failed',
                        'echo [OllyPXE] Failed to map install share. Diagnostic net use output:',
                        f'net use Z: \\\\{HOST}\\isos /user:guest ""',
                        'if errorlevel 1 echo [OllyPXE] Error: Failed to map install share & pause & exit /b 1',
                        ':share_mapped',
                        'echo [OllyPXE] Share mapped successfully as Z:. Starting setup...',
                        f'Z:\\{parts[2]}\\setup.exe',
                        'if errorlevel 1 echo [OllyPXE] Windows Setup exited with error & pause']
                    self.reply(200,'\r\n'.join(lines)+'\r\n'); return
                if leaf in ('boot/bcd','boot/boot.sdi','sources/boot.wim'):
                    record_boot(self.client_ip, parts[2], stage='transfer', details=leaf)
                    self.file(WINDOWS/parts[2]/leaf); return
            self.send_error(404); return
        if path=='/api/status':
            if self.auth():
                with LOCK:
                    boots_copy = list(RECENT_BOOTS)
                self.reply(200,json.dumps({'isos': iso_names(),'library': iso_library(),'profiles': profiles(),'tasks': TASKS,'boots': boots_copy,'boot_events': list_boot_events(100),'server': service_status(),'drivers': driver_package_names(),'auth': {'username': self.user['username'],'role': self.user['role'],'bootstrap_active': self.user['bootstrap']}}),'application/json')
            return
        if path=='/api/boots':
            if self.auth():
                self.reply(200,json.dumps(list_boot_events(200)),'application/json')
            return
        if path=='/api/settings':
            if self.auth(): self.reply(200,json.dumps(load_settings()),'application/json')
            return
        if path=='/api/users':
            if self.auth() and self.admin(): self.reply(200,json.dumps({'users': list_users(),'bootstrap_active': self.user['bootstrap']}),'application/json')
            return
        if path=='/api/catalog':
            if self.auth(): self.reply(200,json.dumps(load_catalog()),'application/json')
            return
        if path in ('/api/drivers/catalog', '/api/driver-catalog'):
            if self.auth(): self.reply(200,json.dumps(driver_catalog_status()),'application/json')
            return
        if path=='/':
            if not self.auth(browser=True): return
            imported={p['filename']:p for p in profiles()}
            for name in iso_names():
                if metadata().get(name, {}).get('scan_version') != SCAN_VERSION: kick_scan(name)
            rows=[]
            for name in iso_names():
                p=imported.get(name); state=(support_label(p['kind'])+' · '+('Enabled' if p['enabled'] else 'Disabled')) if p else 'Not imported'
                arg=html.escape(json.dumps(name),quote=True); size=(ISOS/name).stat().st_size/1024**3
                win_driver_opt = (
                    f'<div class="win-drivers admin"><label><input type=checkbox class=inject-drivers data-file="{html.escape(name,quote=True)}"> '
                    f'Inject Windows drivers (virtio NIC/storage) into boot.wim on import</label></div>'
                ) if is_windows_iso(name, p) else ''
                rows.append(f'<tr data-file="{html.escape(name,quote=True)}"><td><strong>{html.escape(name)}</strong><br><small>{size:.2f} GiB</small>{win_driver_opt}</td>{meta_cell(name)}{boot_cell(name,p)}<td><span class=rowstate data-file="{html.escape(name,quote=True)}"></span>{html.escape(state)}</td><td class="manage admin"><button onclick="run(\'scan\',{arg})">Scan</button> <button onclick="importIso({arg})" {"disabled" if p else ""}>Import</button> <button onclick="run(\'unimport\',{arg})" {"" if p else "disabled"}>Un-import</button> <button onclick="run(\'toggle\',{arg})" {"" if p else "disabled"}>{"Disable" if p and p["enabled"] else "Enable"}</button> <button onclick="renameIso({arg})">Rename</button> <button class=delete onclick="run(\'delete\',{arg})">Delete</button></td></tr>')
            catalog_rows = []; names=set(iso_names())
            for item in load_catalog():
                badge = 'OS' if item['category'] == 'os' else 'Utility'
                c_fname = item["filename"]
                act = '<span class=tag>In library</span>' if c_fname in names else f'<button onclick="downloadCatalog({html.escape(json.dumps(item["url"]), quote=True)},{html.escape(json.dumps(c_fname), quote=True)})">Download</button>'
                catalog_rows.append(f'<tr data-file="{html.escape(c_fname, quote=True)}"><td><strong>{html.escape(item["name"])}</strong><br><small>{html.escape(item["desc"])}</small></td><td><span class=tag>{badge}</span></td><td><code>{html.escape(c_fname)}</code></td><td class=admin>{act}<span class=rowstate data-file="{html.escape(c_fname, quote=True)}"></span></td></tr>')
            driver_catalog_rows = []
            for item in driver_catalog_status():
                c_fname = item["filename"]
                vendor = item.get('vendor', 'Vendor')
                act = '<span class=tag>Downloaded</span>' if item.get('downloaded') else f'<button onclick="downloadDriverPack({html.escape(json.dumps(item["url"]), quote=True)},{html.escape(json.dumps(c_fname), quote=True)})">Download</button>'
                driver_catalog_rows.append(f'<tr data-file="{html.escape(c_fname, quote=True)}"><td><strong>{html.escape(item["name"])}</strong><br><small>{html.escape(item["desc"])}</small></td><td><span class=tag>{html.escape(vendor)}</span></td><td><code>{html.escape(c_fname)}</code></td><td class=admin>{act}<span class=rowstate data-file="{html.escape(c_fname, quote=True)}"></span></td></tr>')
            with LOCK: csrf = html.escape(SESSIONS.get(getattr(self, 'session_token', None), {}).get('csrf', ''), quote=True)
            page='''<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>OllyPXE</title><link rel=icon href=/favicon.png type=image/png><style>:root{--bg:#0b1220;--panel:#131c2e;--panel2:#0f1726;--line:#24324a;--text:#e8eef6;--muted:#8fa0b3;--accent:#4cc2e0;--accent-ink:#04131a;--ok:#3fbf7f;--warn:#e0b24c;--bad:#e06a5a;--focus:#7fd8f2}*{box-sizing:border-box}html,body{margin:0}body{font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--text)}a{color:var(--accent)}:focus-visible{outline:3px solid var(--focus);outline-offset:2px}.layout{display:grid;grid-template-columns:15rem 1fr;height:100vh;overflow:hidden}nav{display:flex;flex-direction:column;background:var(--panel);border-right:1px solid var(--line);padding:1.25rem 1rem;position:sticky;top:0;height:100vh;overflow:auto}nav h1{font-size:1.15rem;margin:0 0 1.5rem}nav h1 img{max-width:100%;height:auto;display:block}nav button{display:block;width:100%;text-align:left;background:transparent;color:var(--text);border:0;border-radius:6px;padding:.6rem .8rem;margin:.15rem 0;cursor:pointer;font-size:.95rem}nav button:hover{background:#1b2740}nav button.active{background:var(--accent);color:var(--accent-ink);font-weight:600}nav .task-status{margin-top:auto;padding:.8rem 0;border-top:1px solid var(--line);display:flex;flex-direction:column;gap:.5rem}.task-header{display:flex;align-items:center;justify-content:space-between;padding:0 .2rem;font-size:.72rem;font-weight:700;text-transform:uppercase;letter-spacing:.06em;color:var(--muted)}.tag.idle{background:transparent;border-color:var(--line);color:var(--muted);font-weight:500}.tag.active{background:#0e3346;border-color:var(--accent);color:var(--accent);font-weight:600}.tag.error{background:#331312;border-color:var(--bad);color:var(--bad);font-weight:600}nav .task-status progress{width:100%;height:5px;border-radius:3px;overflow:hidden;border:0;background:var(--panel2);accent-color:var(--accent)}nav .task-status progress::-webkit-progress-bar{background:var(--panel2)}nav .task-status progress::-webkit-progress-value{background:var(--accent);border-radius:3px}nav .task-status strong{display:block;font-size:.78rem;color:var(--accent);word-break:break-word;padding:0 .2rem}nav .task-activity{display:flex;flex-direction:column;gap:.35rem;max-height:13rem;overflow-y:auto}.task-card{background:var(--panel2);border:1px solid var(--line);border-radius:6px;padding:.45rem .55rem;display:flex;flex-direction:column;gap:.2rem;font-size:.78rem;line-height:1.3}.task-card.working{border-left:3px solid var(--accent);background:#0e1828}.task-card.error{border-left:3px solid var(--bad);background:#1a0f12}.task-card.boot{border-left:3px solid var(--ok);background:#0d1a16}.task-head{display:flex;align-items:center;justify-content:space-between;gap:.3rem}.task-name{font-weight:600;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;flex:1}.task-pct{font-size:.72rem;font-weight:700;color:var(--accent);white-space:nowrap}.task-desc{color:var(--muted);font-size:.73rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.task-time{color:var(--muted);font-size:.7rem;white-space:nowrap}.task-bar{height:4px;background:#162438;border-radius:2px;overflow:hidden;margin-top:.2rem}.task-bar-inner{height:100%;background:var(--accent);border-radius:2px;transition:width .2s ease}.task-empty{font-size:.75rem;color:var(--muted);padding:.35rem .2rem;display:flex;align-items:center;gap:.45rem}.idle-dot{width:6px;height:6px;border-radius:50%;background:var(--ok);display:inline-block;opacity:.8;flex-shrink:0}.pulse-dot{width:6px;height:6px;border-radius:50%;background:var(--accent);display:inline-block;animation:taskPulse 1.4s infinite;flex-shrink:0}@keyframes taskPulse{0%,100%{opacity:1;transform:scale(1)}50%{opacity:.3;transform:scale(.75)}}#libFilter,#catalogFilter{width:100%;max-width:24rem;padding:.55rem .85rem;margin:0 0 1rem;background:var(--panel2);border:1px solid var(--line);border-radius:6px;color:var(--text);font:inherit}#libFilter:focus,#catalogFilter:focus{border-color:var(--accent);outline:none}td.empty-state{text-align:center;padding:2rem 1rem;color:var(--muted)}td.empty-state a{font-weight:600}nav .account{padding-top:1rem;border-top:1px solid var(--line)}nav .account span,nav .account small{display:block;padding:.1rem .8rem}nav .account small{color:var(--muted);text-transform:capitalize}nav .account form{margin:0}main{padding:1.5rem 2rem;min-width:0;overflow:auto}.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:1.25rem 1.5rem;margin:0 0 1rem}h1,h2,h3{margin-top:0}h2{font-size:1.2rem}#message{padding:.7rem .9rem;border-radius:8px;background:var(--panel2);border:1px solid var(--line);margin-bottom:1rem;white-space:pre-wrap}#message:empty{display:none}#message.success{border-color:var(--ok);color:var(--ok)}#message.error{border-color:var(--bad);color:var(--bad)}.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(11rem,1fr));gap:.8rem}.metric{background:var(--panel2);border:1px solid var(--line);border-radius:8px;padding:.9rem 1rem}.metric span{display:block;color:var(--muted);font-size:.85rem}.metric b{display:block;font-size:1.6rem;color:var(--accent);font-weight:600}.tablewrap{overflow-x:auto}.rowstate{display:block;color:var(--warn);font-size:.85rem}.rowstate:empty{display:none}.rowstate.working{color:var(--accent)}table{width:100%;border-collapse:collapse}td,th{padding:.5rem .6rem;border-bottom:1px solid var(--line);text-align:left;vertical-align:top;overflow-wrap:anywhere}th{font-size:.78rem;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);font-weight:600}td strong{word-break:break-word}td small{color:var(--muted)}.sub{color:var(--muted);font-weight:400}.tag{font-size:.72rem;background:var(--panel2);border:1px solid var(--line);color:var(--warn);padding:.1rem .4rem;border-radius:999px;white-space:nowrap}.win-drivers{margin-top:.4rem;font-size:.82rem;color:var(--muted)}.win-drivers label{cursor:pointer}.win-drivers input{margin-right:.3rem;vertical-align:middle}.badge{display:inline-block;padding:.25rem .6rem;border-radius:999px;font-size:.85rem;font-weight:600;white-space:nowrap}.badge.ok{background:#123522;color:#6fe3a5;border:1px solid #2a6a45}.badge.warn{background:#33290f;color:#f0c96a;border:1px solid #6a5a2a}.badge.bad{background:#331312;color:#f09285;border:1px solid #6a2a24}.badge.neutral{background:#1b2740;color:var(--muted);border:1px solid var(--line)}button{background:var(--accent);color:var(--accent-ink);border:0;border-radius:6px;padding:.5rem .85rem;cursor:pointer;font-weight:600;font-size:.88rem;transition:background-color .15s,filter .15s,transform .05s}button:active{transform:translateY(1px)}.service-actions{display:flex;gap:.5rem;align-items:center;margin:1rem 0}.service-actions button{padding:.5rem 1rem;font-size:.85rem;font-weight:600}.service-actions [hidden]{display:none}button:hover{filter:brightness(1.08)}button.delete{background:var(--bad);color:#1a0503}button:disabled{opacity:.4;cursor:not-allowed}td.manage{display:flex;flex-wrap:wrap;gap:.3rem;min-width:11rem;max-width:14rem}td.manage button{padding:.3rem .6rem;font-size:.82rem}input:not([type=checkbox]):not([type=file]):not([type=hidden]),select{background:var(--bg);color:var(--text);border:1px solid var(--line);border-radius:6px;padding:.5rem .75rem;font:inherit;font-size:.9rem;outline:none;transition:border-color .15s,box-shadow .15s}input:not([type=checkbox]):not([type=file]):not([type=hidden]):focus,select:focus{border-color:var(--focus);box-shadow:0 0 0 2px rgba(127,216,242,.2)}input[type=file]{color:var(--muted);font-size:.88rem;max-width:100%}input[type=file]::file-selector-button{background:var(--panel2);color:var(--text);border:1px solid var(--line);border-radius:6px;padding:.5rem .85rem;margin-right:.75rem;cursor:pointer;font:inherit;font-weight:600;font-size:.85rem;transition:background .15s,border-color .15s}input[type=file]::file-selector-button:hover{background:#1b2740;border-color:var(--accent)}form,.form-row{max-width:32rem}.form-row{display:flex;flex-wrap:wrap;gap:.6rem;align-items:center;margin:.8rem 0}.form-row input:not([type=checkbox]):not([type=file]):not([type=hidden]){flex:1;min-width:14rem}.form-group{margin-bottom:1rem}.form-group label{display:block;font-weight:500;margin-bottom:.35rem;font-size:.9rem}.form-group input,.form-group select{width:100%}.form-group small{display:block;color:var(--muted);margin-top:.25rem;font-size:.8rem}input[type=checkbox]{accent-color:var(--accent);cursor:pointer}button.btn-ok{background:var(--ok);color:#021c10}progress{vertical-align:middle;width:14rem;accent-color:var(--accent)}pre{white-space:pre-wrap;margin:0}#serverLog{height:60vh;max-height:60vh;overflow:auto;background:var(--panel2);padding:1rem;border-radius:8px;font-size:.85rem;color:#c8d6e5}details.tech{margin-top:.4rem}details.tech summary{cursor:pointer;color:var(--muted);font-size:.85rem}details.tech table{margin-top:.5rem;font-size:.85rem;background:var(--panel2)}.unknown{color:var(--muted)}.warn{color:var(--warn)}.page{display:none}.page.active{display:block}@media(max-width:760px){.layout{display:block;height:auto;overflow:visible}nav{height:auto;position:static;border-right:0;border-bottom:1px solid var(--line)}nav button{display:inline-block;width:auto;margin:.15rem .25rem .15rem 0}main{padding:1rem;height:auto;overflow:visible}}</style><div class=layout><nav aria-label=Main><h1><img src=/assets/logo.png alt="OllyPXE"></h1><button data-page=status class=active onclick="showPage('status')">Status</button><button data-page=library onclick="showPage('library')">ISO library</button><button data-page=catalog onclick="showPage('catalog')">Catalog</button><button data-page=upload class=admin onclick="showPage(\'upload\')">Upload ISO</button><button data-page=drivers class=admin onclick="showPage(\'drivers\')">Drivers</button><button data-page=users class=admin onclick="showPage(\'users\')">Users</button><button data-page=settings class=admin onclick="showPage(\'settings\')">Settings</button><div class="task-status" aria-live=polite><div class=task-header><span>Jobs &amp; Activity</span><span id=taskBadge class="tag idle">Idle</span></div><progress id=progress max=100 value=0 hidden></progress><strong id=uploadState hidden></strong><div id=activityList class=task-activity></div></div><div class=account><span id=accountName>Signed in</span><small id=accountRole></small><button data-page=account onclick="showPage('account')">My account</button><form method=post action=/logout><button>Log out</button></form></div></nav><main><pre id=message role=alert aria-live=polite></pre><section id=status class="page active card"><div class=metrics><div class=metric><span>Service</span><b id=serviceState>Loading...</b></div><div class=metric><span>ISO library</span><b id=isoCount>–</b></div><div class=metric><span>Library size</span><b id=librarySize>–</b></div><div class=metric><span>Boot entries</span><b id=profileCount>–</b></div><div class=metric><span>Host uptime</span><b id=uptime>–</b></div></div><div class=service-actions><button id=playButton class="btn btn-ok admin" onclick="service('start')" aria-label="Start service" title="Start service" hidden>Start</button><button class="btn admin" onclick="service('restart')" aria-label="Restart service" title="Restart service">Restart</button><button class="btn delete admin" onclick="service('stop')" aria-label="Stop service" title="Stop service">Stop</button></div><h2>Recent client boots <small>Persistent audit history</small></h2><div class=tablewrap><table><thead><tr><th>Time</th><th>Client IP</th><th>Stage</th><th>Target / Item</th><th>Details</th></tr></thead><tbody id=bootHistoryRows><tr><td colspan=5>Loading boot history...</td></tr></tbody></table></div><h2>Service log <small>Newest first</small></h2><pre id=serverLog>Loading...</pre></section><section id=library class="page card"><h2>ISO library</h2><p>OS and version are detected from ISO contents (e.g. .disk/info, .treeinfo, os-release, arch/version, .alpine-release, the ISO9660 volume label, Windows image XML). A release read only from the ISO filename is shown with a <span class=tag>filename hint</span> tag and never affects booting.</p><input id=libFilter type=search placeholder="Filter by name or OS" aria-label="Filter ISOs" oninput="filterLib(this.value)"><div class=tablewrap><table><tr><th>ISO</th><th>Detected OS</th><th>Boot method</th><th>Status</th><th class=admin>Manage</th></tr>'''+(''.join(rows) or '<tr><td colspan=5>No ISOs yet. <a href="#upload">Upload one</a> or pick one from the <a href="#catalog">Catalog</a>.</td></tr>')+'''</table></div></section><section id=catalog class="page card"><h2>Download Catalog</h2><p>Curated Linux distributions and diagnostics/recovery utilities. Click Download to fetch an image directly to the ISO library.</p><input id=catalogFilter type=search placeholder="Filter catalog" aria-label="Filter catalog" oninput="filterCatalog(this.value)"><div class=tablewrap><table><tr><th>Item</th><th>Type</th><th>Filename</th><th class=admin>Action</th></tr>''' + ''.join(catalog_rows) + '''</table></div></section><section id=upload class="page card"><h2>Upload ISO</h2><p>Upload an ISO or paste a direct http(s) link, then Import it from the ISO library once scanned. Known layouts get a tailored boot route; anything else boots directly over the network.</p><div class=form-row><input id=file type=file accept=".iso"><button id=uploadButton onclick="uploadIso()">Upload ISO</button></div><div class=form-row><input id=url type=url placeholder="https://host/path/image.iso"><button id=fetchButton onclick="fetchUrl()">Fetch from URL</button></div></section><section id=drivers class="page card"><h2>Drivers</h2><p>Download verified vendor driver packs on demand or upload custom driver packages (.zip) to inject into Windows boot.wim on import. VirtIO and WinPE drivers automatically extract upon download.</p><div class=admin><h3>Driver Catalog (On-Demand Downloads)</h3><p>Verified driver packages for virtualized and bare-metal Windows installations. Drivers automatically extract directly into the injection library.</p><div class=tablewrap><table><tr><th>Package</th><th>Vendor</th><th>Filename</th><th class=admin>Action</th></tr>''' + ''.join(driver_catalog_rows) + '''</table></div></div><div class=admin style="margin-top:1.5rem"><h3>Fetch Driver Package from URL</h3><div class=form-row><input id=fetchDriverUrl placeholder="https://.../driver-pack.cab or .zip or .iso"><button onclick="fetchDriverUrl()">Fetch from URL</button></div></div><div class=admin style="margin-top:1.5rem"><h3>Upload Custom Driver Package (.zip)</h3><p>Upload a .zip of .inf/.sys/.cat driver files to inject into Windows boot.wim.</p><div class=form-row><input id=driverFile type=file accept=".zip"><button id=driverUploadButton onclick="uploadDriver()">Upload driver</button></div><p><strong id=driverState>Choose a driver .zip to upload.</strong></p></div><h3 style="margin-top:1.5rem">Extracted Driver Packages (Ready for Windows Injection)</h3><div class=tablewrap><table><tr><th>Package</th><th>Manage</th></tr><tbody id=driverList></tbody></table></div></section><section id=users class="page card"><h2>Users</h2><p id=bootstrapNotice></p><form onsubmit="createUser(event)"><div class=form-group><label for=newUsername>Username</label><input id=newUsername required pattern="[A-Za-z0-9._-]{3,64}" autocomplete=username></div><div class=form-group><label for=newPassword>Password</label><input id=newPassword type=password required minlength=12 maxlength=256 autocomplete=new-password></div><div class=form-group><label for=newRole>Role</label><select id=newRole><option value=admin>Admin</option><option value=user>Read-only user</option></select></div><button>Create user</button></form><div class=tablewrap><table><tr><th>User</th><th>Role</th><th>Status</th><th>Created</th><th>Manage</th></tr><tbody id=userRows></tbody></table></div></section><section id=settings class="page card"><h2>Settings</h2><p>iPXE boot menu and console options. Changes apply to the next client boot; no service restart needed.</p><form onsubmit="saveSettings(event)"><div class=form-group><label for=setModeTimeout>Display mode timeout (ms)</label><input id=setModeTimeout type=number min=0 max=3600000 step=1000 required><small>Countdown for initial display mode selection (default 10000 ms).</small></div><div class=form-group><label for=setDefaultMode>Default display mode</label><select id=setDefaultMode><option value="mode-1080p">1080p Graphical (Default)</option><option value="mode-low">1024x768 Lower Resolution</option><option value="mode-text">Legacy All-Text</option></select></div><div class=form-group><label for=setMenuTimeout>Boot menu timeout (ms)</label><input id=setMenuTimeout type=number min=0 max=3600000 step=1000 required></div><div class=form-group><label for=setDefaultEntry>Default boot entry</label><input id=setDefaultEntry placeholder="local"><small>Target identifier (e.g. local, firmware, or ISO slug).</small></div><div class=form-group><label for=setMenuResolution>Menu resolution</label><input id=setMenuResolution placeholder="1024x768" pattern="[0-9]{3,4}x[0-9]{3,4}"><small>Legacy BIOS / non-UEFI console fallback. UEFI uses the native GOP framebuffer.</small></div><div class=form-group><label for=setColourDepth>Colour depth</label><input id=setColourDepth type=number min=0 max=32 step=1 placeholder="32"></div><div class=form-group><label for=setMenuColour>Menu background colour</label><input id=setMenuColour placeholder="0x0b1220" pattern="0[xX][0-9a-fA-F]{6}"></div><div class=form-group><label for=setHighlightColour>Highlight colour</label><input id=setHighlightColour placeholder="0x4cc2e0" pattern="0[xX][0-9a-fA-F]{6}"></div><div class=form-group><label for=setTextColour>Text colour</label><input id=setTextColour placeholder="0xe8eef6" pattern="0[xX][0-9a-fA-F]{6}"></div><button>Save settings</button></form></section><section id=account class="page card"><h2>My account</h2><p>Signed in as <strong id=accountUsername></strong> <span id=accountRolePage></span></p><form onsubmit="changeOwnPassword(event)"><div class=form-group><label for=currentPassword>Current password</label><input id=currentPassword type=password required autocomplete=current-password></div><div class=form-group><label for=ownNewPassword>New password</label><input id=ownNewPassword type=password required minlength=12 maxlength=256 autocomplete=new-password></div><div class=form-group><label for=confirmPassword>Confirm new password</label><input id=confirmPassword type=password required minlength=12 maxlength=256 autocomplete=new-password></div><button>Change password</button></form></section></main></div><script>const uploadState=document.getElementById('uploadState'),serviceState=document.getElementById('serviceState'),isoCount=document.getElementById('isoCount'),profileCount=document.getElementById('profileCount'),uptime=document.getElementById('uptime'),log=document.getElementById('serverLog');const message=document.getElementById('message'),fileInput=document.getElementById('file'),progress=document.getElementById('progress'),uploadButton=document.getElementById('uploadButton'),playButton=document.getElementById('playButton');let wasWorking=false,uploading=false,fetchingIso=null,polling=false,pollTimer;function notify(msg,isErr=false,persist=false){message.textContent=msg;message.className=isErr?'error':'success';if(persist&&window.sessionStorage){try{sessionStorage.setItem('olly_msg',JSON.stringify({msg,isErr}))}catch(_){}}}function checkFlash(){if(window.sessionStorage){try{const f=sessionStorage.getItem('olly_msg');if(f){sessionStorage.removeItem('olly_msg');const j=JSON.parse(f);message.textContent=j.msg;message.className=j.isErr?'error':'success'}}catch(_){}}}checkFlash();function route(){const pages=['status','library','catalog','upload','drivers','users','settings','account'];let page=location.hash.slice(1);if(!pages.includes(page)){page='status';history.replaceState(null,'','#status')}document.querySelectorAll('.page').forEach(x=>x.classList.toggle('active',x.id===page));document.querySelectorAll('nav button').forEach(x=>{x.classList.toggle('active',x.dataset.page===page);if(x.dataset.page===page)x.setAttribute('aria-current','page');else x.removeAttribute('aria-current')});if(page==='users')users();if(page==='settings')loadSettings()}function showPage(page){location.hash=page;route()}window.addEventListener('hashchange',route);route();async function service(action){if(action!=='start'&&!confirm(action[0].toUpperCase()+action.slice(1)+' the PXE service? Clients booting now will fail.'))return;try{const r=await fetch('/api/service/'+action,{method:'POST',signal:AbortSignal.timeout(10000)});const t=r.ok?'Service '+action+' requested.':await r.text();notify(t,!r.ok)}catch(e){notify('Service request failed: '+e.message,true)}await pollStatus()}async function run(action,filename,extra={}){if(action==='delete'&&!confirm('Delete '+filename+' and extracted boot files?'))return;setRowBusy(filename,true);if(action!=='delete')notify(action+' '+filename+'...');try{const r=await fetch('/api/'+action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({filename,...extra}),signal:AbortSignal.timeout(10000)});const t=await r.text(),ok=r.ok,msg=ok?action+' '+filename+' requested.':t;if(ok&&!['import','scan','delete'].includes(action)&&!uploading){notify(msg,false,true);location.reload()}else if(action!=='delete'||!ok){notify(msg,!ok)}if(ok&&['import','scan','delete'].includes(action))wasWorking=true;else if(!ok)setRowBusy(filename,false)}catch(e){notify('Request failed: '+e.message,true);setRowBusy(filename,false)}await pollStatus()}function filterLib(q){q=q.toLowerCase();document.querySelectorAll('#library tr[data-file]').forEach(r=>{r.hidden=!r.textContent.toLowerCase().includes(q)})}function filterCatalog(q){q=q.toLowerCase();document.querySelectorAll('#catalog tr[data-file]').forEach(r=>{r.hidden=!r.textContent.toLowerCase().includes(q)})}function setRowBusy(filename,busy){document.querySelectorAll('[data-file="'+filename+'"] button').forEach(b=>{b.disabled=busy})}function importIso(filename){const cb=document.querySelector('input.inject-drivers[data-file="'+filename+'"]');const extra=cb?{inject_drivers:cb.checked}:{};run('import',filename,extra)}function renameIso(filename){const newName=prompt('New ISO filename:',filename);if(newName&&newName!==filename)run('rename',filename,{new_name:newName})}function downloadDriverPack(url,filename){setRowBusy(filename,true);notify('Requesting download of '+filename+'...');fetch('/api/drivers/fetch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url,filename})}).then(async r=>{const t=await r.text();if(r.ok){const data=JSON.parse(t);uploadState.textContent='Fetching driver '+data.filename+'...';wasWorking=true;notify('Downloading driver package '+data.filename+'...')}else{notify(t,true);setRowBusy(filename,false)}}).catch(e=>{notify('Driver download request failed: '+e.message,true);setRowBusy(filename,false);});}function fetchDriverUrl(){const inp=document.getElementById('fetchDriverUrl');const u=inp?inp.value.trim():'';if(!u){notify('Enter a driver package URL',true);return}const fn=u.split('/').pop().split('?')[0];downloadDriverPack(u,fn);}function uploadDriver(){const f=document.getElementById('driverFile').files[0];if(!f||!f.name.toLowerCase().endsWith('.zip')){notify('Choose a .zip driver package',true);return}const b=document.getElementById('driverUploadButton'),st=document.getElementById('driverState');b.disabled=true;st.textContent='Uploading '+f.name+'...';const x=new XMLHttpRequest();x.open('PUT','/api/drivers/'+encodeURIComponent(f.name));x.onerror=x.onabort=()=>{b.disabled=false;st.textContent='Upload failed.';notify('Driver upload failed.',true)};x.onload=()=>{b.disabled=false;st.textContent=x.status===201?'Upload complete.':x.responseText;if(x.status===201){notify('Driver package uploaded: '+f.name,false,true);location.reload()}else{notify(x.responseText||'Upload failed',true)}};x.send(f)}function deleteDriver(name){if(!confirm('Delete driver package '+name+'?'))return;fetch('/api/drivers/'+encodeURIComponent(name)+'/delete',{method:'POST'}).then(async r=>{const t=await r.text();if(r.ok){notify('Driver package deleted: '+name,false,true);location.reload()}else{notify(t||'Delete driver failed',true)}}).catch(e=>notify('Delete driver failed: '+e.message,true))}function uploadIso(){if(uploading)return;const f=fileInput.files[0];if(!f||!f.name.toLowerCase().endsWith('.iso')){notify('Choose an ISO',true);return}uploading=true;uploadButton.disabled=true;progress.hidden=false;uploadState.hidden=false;uploadState.textContent=`Uploading ${f.name}...`;progress.value=0;const x=new XMLHttpRequest();x.open('PUT','/api/isos/'+encodeURIComponent(f.name));x.upload.onprogress=e=>{if(e.lengthComputable){const n=Math.round(e.loaded/e.total*100);progress.value=n;uploadState.textContent=`Uploading ${f.name}: ${n}%`}};x.onerror=x.onabort=()=>{uploading=false;uploadButton.disabled=false;progress.hidden=true;uploadState.hidden=false;uploadState.textContent='Upload failed. Retry when connected.';notify(uploadState.textContent,true)};x.onload=()=>{uploading=false;uploadButton.disabled=false;progress.hidden=true;if(x.status!==201){uploadState.hidden=false;uploadState.textContent=x.status===409?x.responseText:`Upload failed (${x.status})`}else{uploadState.hidden=true;uploadState.textContent='Upload complete. Inspecting...'};if(x.status===201){notify(x.responseText||'Upload complete.',false,true);location.reload()}else{notify(x.responseText||`Upload failed (${x.status})`,true)}};x.send(f)}function downloadCatalog(url,filename){setRowBusy(filename,true);notify('Requesting download of '+filename+'...');fetch('/api/fetch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url,filename})}).then(async r=>{const t=await r.text();if(r.ok){const data=JSON.parse(t);fetchingIso=data.filename;uploadState.textContent='Fetching '+fetchingIso+'...';wasWorking=true;notify('Downloading '+fetchingIso+'...')}else{notify(t,true);setRowBusy(filename,false)}}).catch(e=>{notify('Download request failed: '+e.message,true);setRowBusy(filename,false)}).finally(()=>pollStatus())}function fetchUrl(){const url=(document.getElementById('url').value||'').trim();if(!url){notify('Paste an ISO URL',true);return}const b=document.getElementById('fetchButton');b.disabled=true;notify('Fetching '+url+'...');uploadState.textContent='Requesting fetch...';progress.value=0;fetch('/api/fetch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url})}).then(async r=>{const t=await r.text();if(r.ok){const data=JSON.parse(t);fetchingIso=data.filename;uploadState.textContent=`Fetching ${fetchingIso}...`;wasWorking=true;notify('Fetching '+fetchingIso+'...')}else{notify(t,true);uploadState.textContent='Fetch request failed.';b.disabled=false}}).catch(e=>{notify('Fetch failed: '+e.message,true);uploadState.textContent='Fetch failed.';b.disabled=false}).finally(()=>pollStatus())}function esc(s){return String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}async function users(){try{const r=await fetch('/api/users',{signal:AbortSignal.timeout(10000)}),j=await r.json();if(!r.ok)throw new Error(j.error||'HTTP '+r.status);document.getElementById('bootstrapNotice').textContent=j.bootstrap_active?'Create first local admin. Environment bootstrap account is disabled after this. Sign in again with new account.':'Environment bootstrap account disabled.';document.getElementById('userRows').innerHTML=(j.users||[]).map(u=>`<tr><td>${esc(u.username)}</td><td>${u.role}${u.bootstrap?' (environment)':''}</td><td>${u.enabled?'Enabled':'Disabled'}</td><td>${u.created_at?new Date(u.created_at*1000).toLocaleString():'Environment'}</td><td>${u.bootstrap?'Disable by creating first local admin.':`<button onclick="resetPassword('${esc(u.username)}')">Password</button> <button onclick="setUser('${esc(u.username)}',${!u.enabled})">${u.enabled?'Disable':'Enable'}</button> <button class=delete onclick="deleteUser('${esc(u.username)}')">Delete</button>`}</td></tr>`).join('')}catch(e){notify('User refresh failed: '+e.message,true)}}async function userRequest(path,body){const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal:AbortSignal.timeout(10000)}),t=await r.text();if(!r.ok)throw new Error(t);return t}async function changeOwnPassword(e){e.preventDefault();const current_password=document.getElementById('currentPassword').value,new_password=document.getElementById('ownNewPassword').value,confirm_password=document.getElementById('confirmPassword').value;if(new_password!==confirm_password){notify('New passwords do not match',true);return}try{await userRequest('/api/account/password',{current_password,new_password,confirm_password});e.target.reset();notify('Password changed.')}catch(e){notify('Password change failed: '+e.message,true)}}async function createUser(e){e.preventDefault();try{await userRequest('/api/users',{username:document.getElementById('newUsername').value,password:document.getElementById('newPassword').value,role:document.getElementById('newRole').value});notify('User created. Sign in again with new account if bootstrap was disabled.',false,true);location.reload()}catch(e){notify('Create user failed: '+e.message,true)}}async function resetPassword(username){const password=prompt('New password for '+username);if(!password)return;try{await userRequest('/api/users/'+encodeURIComponent(username)+'/password',{password});notify('Password updated.')}catch(e){notify('Password update failed: '+e.message,true)}}async function setUser(username,enabled){try{await userRequest('/api/users/'+encodeURIComponent(username)+'/enabled',{enabled});await users();notify('User '+username+(enabled?' enabled.':' disabled.'))}catch(e){notify('User update failed: '+e.message,true)}}async function deleteUser(username){if(!confirm('Delete '+username+'?'))return;try{await userRequest('/api/users/'+encodeURIComponent(username)+'/delete',{});await users();notify('User '+username+' deleted.')}catch(e){notify('Delete user failed: '+e.message,true)}}async function loadSettings(){try{const r=await fetch('/api/settings',{signal:AbortSignal.timeout(10000)}),j=await r.json();if(!r.ok)throw new Error(j.error||'HTTP '+r.status);const elModeTimeout=document.getElementById('setModeTimeout');if(elModeTimeout)elModeTimeout.value=j.mode_timeout_ms!==undefined?j.mode_timeout_ms:10000;const elDefMode=document.getElementById('setDefaultMode');if(elDefMode)elDefMode.value=j.default_mode||'mode-1080p';const elMenuTimeout=document.getElementById('setMenuTimeout');if(elMenuTimeout)elMenuTimeout.value=j.menu_timeout_ms;const elDefEntry=document.getElementById('setDefaultEntry');if(elDefEntry)elDefEntry.value=j.default_entry||'local';document.getElementById('setMenuResolution').value=j.menu_resolution||'';document.getElementById('setColourDepth').value=j.colour_depth||'';document.getElementById('setMenuColour').value=j.menu_colour||'';document.getElementById('setHighlightColour').value=j.highlight_colour||'';document.getElementById('setTextColour').value=j.text_colour||''}catch(e){notify('Settings refresh failed: '+e.message,true)}}async function saveSettings(e){e.preventDefault();try{const body={mode_timeout_ms:Number((document.getElementById('setModeTimeout')||{}).value||10000),default_mode:(document.getElementById('setDefaultMode')||{}).value||'mode-1080p',menu_timeout_ms:Number(document.getElementById('setMenuTimeout').value),default_entry:((document.getElementById('setDefaultEntry')||{}).value||'local').trim(),menu_resolution:document.getElementById('setMenuResolution').value.trim(),colour_depth:document.getElementById('setColourDepth').value.trim(),menu_colour:document.getElementById('setMenuColour').value.trim(),highlight_colour:document.getElementById('setHighlightColour').value.trim(),text_colour:document.getElementById('setTextColour').value.trim()};const r=await fetch('/api/settings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal:AbortSignal.timeout(10000)}),j=await r.json();if(!r.ok)throw new Error(j.error||'HTTP '+r.status);notify('Settings saved.')}catch(e){notify('Save settings failed: '+e.message,true)}}async function pollStatus(){if(polling)return;clearTimeout(pollTimer);polling=true;let working=false;try{const r=await fetch('/api/status',{signal:AbortSignal.timeout(10000)});if(r.status===401){location.reload();return}if(!r.ok)throw new Error('HTTP '+r.status);const j=await r.json(),tasks=Object.entries(j.tasks),s=j.server,a=j.auth||{};document.getElementById('accountName').textContent=a.username||'Signed in';document.getElementById('accountRole').textContent=a.role||'';document.getElementById('accountUsername').textContent=a.username||'';document.getElementById('accountRolePage').textContent=a.role?'('+a.role+')':'';document.querySelectorAll('.rowstate').forEach(el=>{const t=j.tasks[el.dataset.file];el.textContent=t&&t.state==='working'?`${t.progress||0}%: ${t.message}`:'';el.classList.toggle('working',!!t&&t.state==='working');const row=el.closest('tr');if(row){const b=row.querySelector('button');if(b)b.disabled=!!(t&&t.state==='working')}});const actItems=[],activeTasks=[],errorTasks=[];for(const[fn,t]of tasks){if(!t)continue;if(t.state==='working'){activeTasks.push([fn,t]);const pct=t.progress||0;actItems.push(`<div class="task-card task-item working"><div class=task-head><span class=pulse-dot></span><span class=task-name title="${esc(fn)}">${esc(fn)}</span><span class=task-pct>${pct}%</span></div><div class=task-desc title="${esc(t.message||'working')}">${esc(t.message||'working')}</div><div class=task-bar><div class=task-bar-inner style="width:${Math.min(100,Math.max(0,pct))}%"></div></div></div>`);}else if(t.state==='error'){errorTasks.push([fn,t]);actItems.push(`<div class="task-card task-item error"><div class=task-head><span class=task-name title="${esc(fn)}">${esc(fn)}</span><span class="tag bad">Failed</span></div><div class=task-desc title="${esc(t.message||'Failed')}">${esc(t.message||'Failed')}</div></div>`);}}const now=Date.now()/1000;for(const b of(j.boots||[])){const sec=Math.max(0,Math.round(now-(b.time||now)));if(sec<300){const timeStr=sec<60?`${sec}s ago`:`${Math.round(sec/60)}m ago`;actItems.push(`<div class="task-card task-item boot"><div class=task-head><span class=task-name title="${esc(b.label||'Boot')}">Boot: ${esc(b.label||'Client')}</span><span class=task-time>${timeStr}</span></div><div class=task-desc>${esc(b.ip||'')}</div></div>`);}}const badge=document.getElementById('taskBadge');if(badge){if(activeTasks.length){badge.textContent=`${activeTasks.length} active`;badge.className='tag active'}else if(errorTasks.length){badge.textContent=`${errorTasks.length} failed`;badge.className='tag bad'}else{badge.textContent='Idle';badge.className='tag idle'}}const actEl=document.getElementById('activityList');if(actEl){actEl.innerHTML=actItems.length?actItems.slice(0,5).join(''):'<div class=task-empty><span class=idle-dot></span><span>System idle · Ready</span></div>';}if(fetchingIso&&j.tasks[fetchingIso]){const ft=j.tasks[fetchingIso];if(ft.state==='working'){uploadState.hidden=false;uploadState.textContent=`Fetching ${fetchingIso}: ${ft.message}`}else{uploadState.hidden=ft.state==='ready';uploadState.textContent=ft.state==='ready'?`Fetch complete: ${fetchingIso}`:`Fetch failed: ${ft.message}`;document.getElementById('fetchButton').disabled=false;fetchingIso=null}}serviceState.textContent=s.service;playButton.hidden=s.service==='active';isoCount.textContent=s.isos;const size=Number(s.library_size);librarySize.textContent=!Number.isFinite(size)||size<0?'–':size<1024?`${size} B`:size<1024**2?`${(size/1024).toFixed(2)} KiB`:size<1024**3?`${(size/1024**2).toFixed(2)} MiB`:`${(size/1024**3).toFixed(2)} GiB`;profileCount.textContent=s.profiles;document.getElementById('driverList').innerHTML=(j.drivers||[]).map(n=>`<tr><td><strong>${esc(n)}</strong></td><td><button class=delete onclick="deleteDriver('${n}')">Delete</button></td></tr>`).join('')||'<tr><td colspan=2>No driver packages.</td></tr>';uptime.textContent=`${Math.floor(s.uptime/3600)}h`;const bh=document.getElementById('bootHistoryRows');if(bh&&j.boot_events){bh.innerHTML=(j.boot_events.slice(0,25).map(e=>{const dt=new Date(e.timestamp*1000).toLocaleString();return `<tr><td>${esc(dt)}</td><td><code>${esc(e.client_ip)}</code></td><td><span class="tag ${e.stage==='winpe'?'active':e.stage==='transfer'?'idle':'ok'}">${esc(e.stage)}</span></td><td><strong>${esc(e.label)}</strong></td><td><small>${esc(e.details||'')}</small></td></tr>`}).join(''))||'<tr><td colspan=5>No boot history recorded yet.</td></tr>';}log.textContent=s.logs||'No service log entries.';log.scrollTop=0;working=tasks.some(([,t])=>t.state==='working');if(wasWorking&&!working&&!uploading)location.reload();wasWorking=working||(wasWorking&&uploading)}catch(e){serviceState.textContent='Unavailable';log.textContent='Status refresh failed: '+e.message}finally{polling=false;pollTimer=setTimeout(pollStatus,working?1500:5000)}}pollStatus()</script>'''
            if getattr(self, 'cookie_auth', False): page=page.replace('<form method=post action=/logout>', f'<form method=post action=/logout><input type=hidden name=csrf value="{csrf}">')
            if getattr(self,'user',{}).get('role','admin')!='admin': page=page.replace('</style>','.admin{display:none!important}</style>',1)
            self.reply(200,page,'text/html; charset=utf-8'); return
        self.send_error(404)
    def do_POST(self):
        path = urlsplit(self.path).path
        if path == '/login':
            length = self.body_length(4096, allow_empty=False)
            if length is None: return
            ip = self.client_ip
            now = time.time()
            cutoff = now - LOGIN_RATE_LIMIT_WINDOW
            form = parse_qs(self.rfile.read(length).decode('utf-8', 'replace'), keep_blank_values=True)
            username = form.get('username', [''])[0]
            password = form.get('password', [''])[0]
            key = (ip, username)
            with LOCK:
                stale = [k for k, v in LOGIN_ATTEMPTS.items() if v['time'] < cutoff]
                for k in stale: LOGIN_ATTEMPTS.pop(k, None)
                attempt = LOGIN_ATTEMPTS.get(key)
                if attempt and attempt['count'] >= LOGIN_RATE_LIMIT_MAX and attempt['time'] >= cutoff:
                    self.send_error(429, 'Too many failed login attempts')
                    return
            user = authenticate('Basic ' + base64.b64encode((username + ':' + password).encode()).decode())
            if not user:
                with LOCK:
                    attempt = LOGIN_ATTEMPTS.get(key)
                    if attempt and attempt['time'] >= cutoff:
                        attempt['count'] += 1
                        attempt['time'] = now
                    else:
                        LOGIN_ATTEMPTS[key] = {'count': 1, 'time': now}
                LOG.warning('Authentication failed from %s for /login', ip)
                self.reply(401, self.login_page('Invalid username or password'), 'text/html; charset=utf-8')
                return
            with LOCK:
                LOGIN_ATTEMPTS.pop(key, None)
            token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            with LOCK:
                SESSIONS[token] = {'user': user, 'csrf': csrf, 'expires': time.time() + SESSION_TTL}
            cookie = f'olly={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_TTL}'
            if self.headers.get('X-Forwarded-Proto', '').lower() == 'https':
                cookie += '; Secure'
            self.send_response(303)
            self.send_header('Location', '/')
            self.send_header('Set-Cookie', cookie)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        if path == '/logout':
            if not self.auth(): return
            length = self.body_length(4096, allow_empty=True)
            if length is None: return
            form = parse_qs(self.rfile.read(length).decode('utf-8', 'replace'), keep_blank_values=True) if length else {}
            if not self.csrf(form.get('csrf', [''])[0]): return
            with LOCK: SESSIONS.pop(self.session_token, None)
            cookie = 'olly=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0'
            if self.headers.get('X-Forwarded-Proto', '').lower() == 'https':
                cookie += '; Secure'
            self.send_response(303)
            self.send_header('Location', '/')
            self.send_header('Set-Cookie', cookie)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        if path == '/api/account/password':
            if not self.auth() or not self.csrf(): return
            length = self.body_length(4096, allow_empty=False)
            if length is None: return
            try:
                body = json.loads(self.rfile.read(length))
                if body.get('new_password') != body.get('confirm_password'): raise ValueError('New passwords do not match')
                if not valid_password(body.get('new_password')): raise ValueError('Password must be 12-256 bytes')
                change_own_password(self.user['username'], body.get('current_password'), body['new_password'])
                event('Account password changed', self.user['username'])
                self.reply(200, json.dumps({'username': self.user['username']}), 'application/json')
            except (ValueError, KeyError, TypeError) as exc:
                self.reply(400, json.dumps({'error': str(exc)}), 'application/json')
            return
        if not self.auth() or not self.admin() or not self.csrf(): return
        if path in ('/api/catalog/refresh', '/api/catalog'):
            threading.Thread(target=refresh_catalog, daemon=True).start()
            self.reply(200, json.dumps({'ok': True, 'message': 'Catalog refresh started'}), 'application/json')
            return
        if path == '/api/settings':
            length = self.body_length(4096, allow_empty=False)
            if length is None: return
            try:
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict): raise TypeError('settings must be an object')
                settings = load_settings()
                for key in DEFAULT_SETTINGS:
                    if key not in body: continue
                    if key == 'mode_timeout_ms':
                        value = int(body[key])
                        if not 0 <= value <= 3600000: raise ValueError('mode timeout must be 0-3600000 ms')
                        settings[key] = value
                    elif key == 'default_mode':
                        value = str(body[key]).strip()
                        if value not in ('mode-1080p', 'mode-low', 'mode-text'): raise ValueError('default mode must be one of: mode-1080p, mode-low, mode-text')
                        settings[key] = value
                    elif key == 'menu_timeout_ms':
                        value = int(body[key])
                        if not 0 <= value <= 3600000: raise ValueError('menu timeout must be 0-3600000 ms')
                        settings[key] = value
                    elif key == 'default_entry':
                        value = str(body[key]).strip()
                        if value and not re.fullmatch(r'[A-Za-z0-9._-]+', value): raise ValueError('default entry must be a valid identifier (e.g. local, firmware, or ISO slug)')
                        settings[key] = value or 'local'
                    elif key == 'menu_resolution':
                        value = str(body[key]).strip()
                        if value and not re.fullmatch(r'\d{3,4}\s*x\s*\d{3,4}', value): raise ValueError('resolution must be WIDTHxHEIGHT, e.g. 1280x1024')
                        settings[key] = re.sub(r'\s*', '', value)
                    elif key == 'colour_depth':
                        value = str(body[key]).strip()
                        if value and (not value.isdigit() or not 0 <= int(value) <= 32): raise ValueError('colour depth must be 0-32 bits')
                        settings[key] = value
                    else:
                        value = str(body[key]).strip()
                        if value and not re.fullmatch(r'0[xX][0-9a-fA-F]{6}', value): raise ValueError(f'{key} must be a 0xRRGGBB colour')
                        settings[key] = value
                save_settings(settings)
                event('Settings updated')
                self.reply(200, json.dumps(settings), 'application/json')
            except (ValueError, KeyError, TypeError) as exc:
                self.reply(400, json.dumps({'error': str(exc)}), 'application/json')
            return
        if path == '/api/users':
            length = self.body_length(4096, allow_empty=False)
            if length is None: return
            try:
                body = json.loads(self.rfile.read(length))
                create_user(body.get('username'), body.get('password'), body.get('role', 'user'), self.user['bootstrap'])
                event('User created', body['username'])
                self.reply(201, json.dumps({'username': body['username']}), 'application/json')
            except (ValueError, KeyError) as exc:
                self.reply(400, json.dumps({'error': str(exc)}), 'application/json')
            return
        match = re.fullmatch(r'/api/users/([A-Za-z0-9._-]{3,64})/(password|enabled|delete)', path)
        if match:
            username, action = match.groups()
            length = self.body_length(4096, allow_empty=True)
            if length is None: return
            try:
                body = json.loads(self.rfile.read(length)) if length else {}
                if action == 'password': change_password(username, body.get('password'))
                elif action == 'enabled':
                    if not isinstance(body.get('enabled'), bool): raise ValueError('enabled must be boolean')
                    set_user_enabled(username, body['enabled'])
                else: delete_user(username)
                event('Admin user ' + action, username)
                self.reply(200, json.dumps({'username': username, 'action': action}), 'application/json')
            except (ValueError, KeyError) as exc:
                self.reply(400, json.dumps({'error': str(exc)}), 'application/json')
            return
        if path.startswith('/api/service/'):
            action = path.rsplit('/', 1)[1]
            if action not in ('start', 'stop', 'restart'): self.send_error(404); return
            result = _systemctl('--no-block', action, 'olly-pxe')
            if result is None: self.reply(501, json.dumps({'error': 'Service control unavailable (container has no systemd)'}), 'application/json')
            elif result.returncode: self.reply(500, json.dumps({'error': result.stderr[-300:]}), 'application/json')
            else:
                event(f'Service {action} requested')
                self.reply(202, json.dumps({'action': action}), 'application/json')
            return
        if path == '/api/fetch':
            length = self.body_length(4096, allow_empty=False)
            if length is None: return
            try:
                body = json.loads(self.rfile.read(length))
                url = str(body.get('url', '')).strip()
                name = validate_fetch_url(url, body.get('filename') or None)
                with LOCK:
                    if TASKS.get(name, {}).get('state') == 'working': raise ValueError('Fetch or task already running for this ISO')
                    TASKS[name] = {'state': 'working', 'message': 'Starting download...', 'progress': 0}
                threading.Thread(target=fetch_worker, args=(url, name), daemon=True).start()
                self.reply(202, json.dumps({'filename': name}), 'application/json')
            except (ValueError, KeyError) as exc:
                event('URL fetch failed: ' + str(exc)[:200]); self.reply(400, json.dumps({'error': str(exc)}), 'application/json')
            except Exception as exc:  # noqa: BLE001
                event('URL fetch failed: ' + str(exc)[:200]); self.reply(502, json.dumps({'error': str(exc)[:200]}), 'application/json')
            return
        if path == '/api/drivers/fetch':
            length = self.body_length(4096, allow_empty=False)
            if length is None: return
            try:
                body = json.loads(self.rfile.read(length))
                url = str(body.get('url', '')).strip()
                name = validate_driver_fetch_url(url, body.get('filename') or None)
                with LOCK:
                    if TASKS.get(name, {}).get('state') == 'working': raise ValueError('Fetch or task already running for this driver package')
                    TASKS[name] = {'state': 'working', 'message': 'Starting download...', 'progress': 0}
                threading.Thread(target=fetch_driver_worker, args=(url, name), daemon=True).start()
                self.reply(202, json.dumps({'filename': name}), 'application/json')
            except (ValueError, KeyError) as exc:
                event('Driver fetch failed: ' + str(exc)[:200]); self.reply(400, json.dumps({'error': str(exc)}), 'application/json')
            except Exception as exc:  # noqa: BLE001
                event('Driver fetch failed: ' + str(exc)[:200]); self.reply(502, json.dumps({'error': str(exc)[:200]}), 'application/json')
            return
        match = re.fullmatch(r'/api/drivers/([A-Za-z0-9._-]{1,200})/delete', path)
        if match:
            try:
                delete_driver_package(match.group(1)); event('Driver package deleted', match.group(1))
                self.reply(200, json.dumps({'deleted': match.group(1)}), 'application/json')
            except ValueError as exc:
                self.reply(400, json.dumps({'error': str(exc)}), 'application/json')
            return
        if path not in ('/api/import', '/api/unimport', '/api/toggle', '/api/delete', '/api/rename', '/api/scan'): self.send_error(404); return
        length = self.body_length(4096, allow_empty=False)
        if length is None: return
        try:
            body = json.loads(self.rfile.read(length)); filename = body['filename']
            if filename not in iso_names(): raise ValueError('Unknown ISO')
            if path=='/api/import':
                with LOCK:
                    if TASKS.get(filename,{}).get('state')=='working': raise ValueError('Import already running')
                    TASKS[filename]={'state':'working'}
                threading.Thread(target=import_worker,args=(filename, bool(body.get('inject_drivers'))),daemon=True).start()
                self.reply(202,json.dumps(TASKS[filename]),'application/json')
            elif path=='/api/scan':
                event('Scan requested', filename); kick_scan(filename, force=True); self.reply(202,json.dumps(TASKS[filename]),'application/json')
            elif path=='/api/toggle':
                with LOCK:
                    items=profiles(); p=next((p for p in items if p['filename']==filename),None)
                    if not p: raise ValueError('ISO not imported')
                    p['enabled']=not p['enabled']; save(items)
                event('Boot entry ' + ('enabled' if p['enabled'] else 'disabled'), filename)
                self.reply(200,json.dumps(p),'application/json')
            elif path=='/api/unimport':
                unimport_iso(filename); self.reply(200,json.dumps({'unimported':filename}),'application/json')
            elif path=='/api/delete':
                with LOCK:
                    if TASKS.get(filename,{}).get('state')=='working': raise ValueError('Task already running for this ISO')
                    TASKS[filename]={'state':'working','message':'Deleting...','progress':10}
                threading.Thread(target=delete_worker,args=(filename,),daemon=True).start()
                self.reply(202,json.dumps(TASKS[filename]),'application/json')
            else:
                rename_iso(filename,body.get('new_name','')); self.reply(200,json.dumps({'renamed':filename}),'application/json')
        except (ValueError,KeyError) as exc:
            event('Request ' + path + ' failed: ' + str(exc)[:200])
            self.reply(400,json.dumps({'error':str(exc)}),'application/json')
    def do_PUT(self):
        if not self.auth() or not self.admin() or not self.csrf(): return
        path = unquote(urlsplit(self.path).path)
        if path.startswith('/api/drivers/'):
            name = path[len('/api/drivers/'):]
            if not name.lower().endswith('.zip') or not NAME.fullmatch(name): self.send_error(400); return
            length = self.body_length(256 * 1024 * 1024, allow_empty=False)
            if length is None: return
            try:
                stem = upload_driver_zip(name, self.rfile.read(length))
                event('Driver package uploaded', stem)
                self.reply(201, json.dumps({'package': stem}), 'application/json')
            except (ValueError, zipfile.BadZipFile) as exc:
                self.reply(400, json.dumps({'error': str(exc)}), 'application/json')
            return
        name = path[10:] if path.startswith('/api/isos/') else ''
        if not NAME.fullmatch(name) or not name.lower().endswith('.iso'): self.send_error(400); return
        length = self.body_length(30 * 1024**3, allow_empty=False)
        if length is None: return
        target = ISOS / name
        if target.exists(): self.reply(409, 'File already exists: ' + name); return
        temp = ISOS / (name + '.uploading')
        try:
            with temp.open('wb') as out:
                remaining = length
                while remaining:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk: break
                    out.write(chunk); remaining -= len(chunk)
            if remaining: self.send_error(400, 'Incomplete upload'); return
            temp.replace(target); event('Upload complete', name); kick_scan(name); self.reply(201, json.dumps({'filename': name}), 'application/json')
        finally:
            temp.unlink(missing_ok=True)

if __name__=='__main__':
    ROOT.mkdir(parents=True,exist_ok=True); ISOS.mkdir(parents=True,exist_ok=True)
    for name in iso_names():
        if metadata().get(name, {}).get('scan_version') != SCAN_VERSION: kick_scan(name)
    threading.Thread(target=refresh_catalog_loop, daemon=True).start()
    ThreadingHTTPServer(('0.0.0.0',PORT),App).serve_forever()  # nosec B104