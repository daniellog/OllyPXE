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

import ollypxe.web as web
from ollypxe.util import bounded_run, profile_category, safe_member
from ollypxe.adapters import boot_script, dracut_cifs_hook_cpio, casper_cifs_hook_cpio, build_debian_loop_hook
from ollypxe.detector import (
    ARCH_NAMES,
    INSPECT_BYTES,
    ISO_SECTOR,
    SCAN_LOCK,
    SCAN_VERSION,
    WIM_MAGIC,
    WIM_XML_CAP,
    WIM_XML_MAX,
    _bazzite_release,
    _int_or_none,
    _is_bazzite,
    _os_release,
    _parse_windows_xml,
    _readn,
    _shell_vals,
    _skip,
    _volume_identity,
    _wim_reshdr,
    _wim_xml_text,
    _xml_tag,
    apply_boot_record,
    clonezilla_args,
    detect_iso,
    detect_meta,
    el_torito,
    filename_hint,
    initrd_scripts,
    inspect_iso,
    iso_read,
    iso_scan,
    media_capability,
    volume_label,
    wim_info,
    windows_image_meta,
)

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
    'mode_timeout_sec': 10,
    'default_mode': 'mode-1080p',
    'menu_timeout_sec': 30,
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
        if key == 'mode_timeout_ms' and 'mode_timeout_sec' not in stored:
            merged['mode_timeout_sec'] = max(0, int(value) // 1000)
        elif key == 'menu_timeout_ms' and 'menu_timeout_sec' not in stored:
            merged['menu_timeout_sec'] = max(0, int(value) // 1000)
        elif key in merged and (key in ('menu_timeout_sec', 'mode_timeout_sec') or value != ''):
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


def deploy_iso(filename, inject_drivers=False):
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
        task(filename,'working','Registering direct ISO boot...',75)
    else:
        raise ValueError('Unsupported ISO layout')
    profile = {'slug': slug, 'filename': filename, 'kind': kind, 'title': iso.stem, 'enabled': True}
    if injected: profile['inject_drivers'] = True
    if kind == 'clonezilla-live': profile['args'] = meta['boot_args']
    if kind == 'dracut-cifs': profile['volume'] = meta.get('volume') or 'Bazzite-Live'
    if kind == 'archiso':
        if has_lts: profile['has_lts'] = True
        if meta.get('archisobasedir'): profile['archisobasedir'] = meta['archisobasedir']
    with LOCK:
        save([p for p in profiles() if p['slug'] != slug] + [profile])
        items = metadata(); items[filename] = meta; save_metadata(items)
    return profile

import_iso = deploy_iso

def task(filename, state, message, progress=0, debug=False):
    if debug or message.startswith('Downloading:'):
        LOG.debug('%s: [%s%%] %s', filename, progress, message)
    else:
        LOG.info('%s: [%s%%] %s', filename, progress, message)
    with LOCK:
        TASKS[filename] = {'state': state, 'message': message, 'progress': progress}

def deploy_worker(filename, inject_drivers=False):
    try:
        event('Deploy started', filename)
        task(filename,'working','Inspecting ISO layout...',5)
        profile=deploy_iso(filename, inject_drivers)
        task(filename,'ready',f"Ready: {profile['kind']}",100)
        event(f"Deployed as {profile['kind']}", filename)
    except Exception as exc:  # noqa: BLE001
        task(filename,'error',str(exc)[:300]); event('Deploy failed: ' + str(exc)[:200], filename)

import_worker = deploy_worker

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

def undeploy_iso(filename):
    if filename not in iso_names() or not NAME.fullmatch(filename): raise ValueError('Unknown ISO')
    with LOCK:
        items=profiles(); profile=next((p for p in items if p['filename']==filename),None)
        if not profile: raise ValueError('ISO not deployed')
        shutil.rmtree((WINDOWS if profile['kind']=='windows' else BOOT)/profile['slug'],ignore_errors=True)
        save([p for p in items if p['filename']!=filename])
    event('Undeployed (ISO kept in library)', filename)
    return profile

unimport_iso = undeploy_iso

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
        return web.render_login(message)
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
            mode_timeout_sec=max(0, int(settings.get('mode_timeout_sec', 10)))
            menu_timeout_sec=max(0, int(settings.get('menu_timeout_sec', 30)))
            mode_timeout_ms=mode_timeout_sec * 1000
            menu_timeout_ms=menu_timeout_sec * 1000
            default_mode=settings.get('default_mode', 'mode-1080p').strip()
            if default_mode not in ('mode-1080p', 'mode-low', 'mode-text'):
                default_mode = 'mode-1080p'
            effective_default = 'local'
            mode_desc = {'mode-1080p': '1080p default', 'mode-low': '1024x768 default', 'mode-text': 'text mode default'}.get(default_mode, '1080p default')
            timing_desc = f'in {mode_timeout_sec}s' if mode_timeout_sec > 0 else 'immediately'
            bios_console = 'console --x 1024 --y 768 || console --x 800 --y 600 || console --reset ||'
            lines = [
                '#!ipxe',
                ':mode-select',
                'menu OllyPXE - Select Display Mode',
                f'item --gap -- Display mode (boots {mode_desc} {timing_desc}):',
                f'item --key 1 mode-1080p  [1] OllyPXE 1080p Graphical Menu{" (Default)" if default_mode == "mode-1080p" else ""}',
                f'item --key 2 mode-low    [2] OllyPXE Lower Resolution Menu (1024x768){" (Default)" if default_mode == "mode-low" else ""}',
                f'item --key 3 mode-text   [3] OllyPXE Legacy All-Text Menu{" (Default)" if default_mode == "mode-text" else ""}',
                f'choose --timeout {mode_timeout_ms} --default {default_mode} display_mode || goto {default_mode}',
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
                      f'choose --default {effective_default} --timeout {menu_timeout_ms} selected || goto {effective_default}',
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
        if path=='/assets/casper-cifs-hook.cpio': self.reply(200, casper_cifs_hook_cpio(), 'application/x-cpio'); return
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
            parts = path.split('/')
            if len(parts) >= 4 and NAME.fullmatch(parts[2]):
                slug = parts[2]
                relpath = '/'.join(parts[3:])
                if safe_member(relpath):
                    target = (BOOT / slug / relpath).resolve()
                    base_dir = (BOOT / slug).resolve()
                    if target.is_relative_to(base_dir) and not target.is_symlink():
                        details = f'kernel/{relpath}' if relpath in ('vmlinuz', 'initrd', 'vmlinuz-lts', 'initrd-lts') else f'bootfile/{relpath}'
                        record_boot(self.client_ip, slug, stage='transfer', details=details)
                        self.file(target)
                        return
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
            deployed={p['filename']:p for p in profiles()}
            for name in iso_names():
                if metadata().get(name, {}).get('scan_version') != SCAN_VERSION: kick_scan(name)
            rows=[]
            for name in iso_names():
                p=deployed.get(name); state=(support_label(p['kind'])+' · '+('Enabled' if p['enabled'] else 'Disabled')) if p else 'Not deployed'
                arg=html.escape(json.dumps(name),quote=True); size=(ISOS/name).stat().st_size/1024**3
                win_driver_opt = (
                    f'<div class="win-drivers admin"><label><input type=checkbox class=inject-drivers data-file="{html.escape(name,quote=True)}"> '
                    f'Inject Windows drivers (virtio NIC/storage) into boot.wim on deploy</label></div>'
                ) if is_windows_iso(name, p) else ''
                rows.append(f'<tr data-file="{html.escape(name,quote=True)}"><td><strong>{html.escape(name)}</strong><br><small>{size:.2f} GiB</small>{win_driver_opt}</td>{meta_cell(name)}{boot_cell(name,p)}<td><span class=rowstate data-file="{html.escape(name,quote=True)}"></span>{html.escape(state)}</td><td class="manage admin"><button onclick="run(\'scan\',{arg})">Scan</button> <button onclick="deployIso({arg})" {"disabled" if p else ""}>Deploy</button> <button onclick="run(\'undeploy\',{arg})" {"" if p else "disabled"}>Undeploy</button> <button onclick="run(\'toggle\',{arg})" {"" if p else "disabled"}>{"Disable" if p and p["enabled"] else "Enable"}</button> <button onclick="renameIso({arg})">Rename</button> <button class=delete onclick="run(\'delete\',{arg})">Delete</button></td></tr>')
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
            rows_html = ''.join(rows) or '<tr><td colspan=5>No ISOs yet. <a href="#upload">Upload one</a> or pick one from the <a href="#catalog">Catalog</a>.</td></tr>'
            page = web.render_index(rows_html, ''.join(catalog_rows), ''.join(driver_catalog_rows))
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
                if 'mode_timeout_ms' in body and 'mode_timeout_sec' not in body:
                    body['mode_timeout_sec'] = int(body['mode_timeout_ms']) // 1000
                if 'menu_timeout_ms' in body and 'menu_timeout_sec' not in body:
                    body['menu_timeout_sec'] = int(body['menu_timeout_ms']) // 1000
                for key in DEFAULT_SETTINGS:
                    if key not in body: continue
                    if key in ('mode_timeout_sec', 'menu_timeout_sec'):
                        value = int(body[key])
                        if not 0 <= value <= 3600: raise ValueError(f'{key} must be 0-3600 seconds')
                        settings[key] = value
                    elif key == 'default_mode':
                        value = str(body[key]).strip()
                        if value not in ('mode-1080p', 'mode-low', 'mode-text'): raise ValueError('default mode must be one of: mode-1080p, mode-low, mode-text')
                        settings[key] = value
                save_data = {k: settings[k] for k in DEFAULT_SETTINGS}
                save_settings(save_data)
                event('Settings updated')
                self.reply(200, json.dumps(save_data), 'application/json')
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
        if path not in ('/api/deploy', '/api/undeploy', '/api/import', '/api/unimport', '/api/toggle', '/api/delete', '/api/rename', '/api/scan'): self.send_error(404); return
        length = self.body_length(4096, allow_empty=False)
        if length is None: return
        try:
            body = json.loads(self.rfile.read(length)); filename = body['filename']
            if filename not in iso_names(): raise ValueError('Unknown ISO')
            if path in ('/api/deploy', '/api/import'):
                with LOCK:
                    if TASKS.get(filename,{}).get('state')=='working': raise ValueError('Deploy already running')
                    TASKS[filename]={'state':'working'}
                threading.Thread(target=deploy_worker,args=(filename, bool(body.get('inject_drivers'))),daemon=True).start()
                self.reply(202,json.dumps(TASKS[filename]),'application/json')
            elif path=='/api/scan':
                event('Scan requested', filename); kick_scan(filename, force=True); self.reply(202,json.dumps(TASKS[filename]),'application/json')
            elif path=='/api/toggle':
                with LOCK:
                    items=profiles(); p=next((p for p in items if p['filename']==filename),None)
                    if not p: raise ValueError('ISO not deployed')
                    p['enabled']=not p['enabled']; save(items)
                event('Boot entry ' + ('enabled' if p['enabled'] else 'disabled'), filename)
                self.reply(200,json.dumps(p),'application/json')
            elif path in ('/api/undeploy', '/api/unimport'):
                undeploy_iso(filename); self.reply(200,json.dumps({'undeployed':filename,'unimported':filename}),'application/json')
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