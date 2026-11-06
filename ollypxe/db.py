"""Database, authentication, user management, and session handling for OllyPXE."""
import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

LOG = logging.getLogger('olly-pxe')

ROOT = Path(os.getenv('OLLY_PXE_ROOT', '/var/lib/olly-pxe'))
USER = os.getenv('OLLY_PXE_USER', 'admin')
PASSWORD = os.getenv('OLLY_PXE_PASSWORD', '')
AUTH_DB = ROOT / 'users.sqlite3'
USERNAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$')

LOCK = threading.RLock()
RECENT_BOOTS = []
SESSIONS = {}
SESSION_TTL = 8 * 60 * 60
AUTH_FAIL_LOG = {}
AUTH_FAIL_DEBOUNCE_SEC = 60
LOGIN_ATTEMPTS = {}
LOGIN_RATE_LIMIT_WINDOW = 300
LOGIN_RATE_LIMIT_MAX = 5


def record_boot(client_ip, label, stage='menu', details=''):
    now = time.time()
    LOG.info('[Boot] %s - %s%s (stage: %s)', client_ip, label, f' ({details})' if details else '', stage)
    with LOCK:
        RECENT_BOOTS.insert(0, {'ip': client_ip, 'label': label, 'stage': stage, 'details': details, 'time': now})
        del RECENT_BOOTS[20:]
    try:
        with auth_db() as connection:
            connection.execute(
                'INSERT INTO boot_events (timestamp, client_ip, stage, label, details) VALUES (?, ?, ?, ?, ?)',
                (int(now), client_ip, stage, label, details)
            )
            connection.execute('DELETE FROM boot_events WHERE id NOT IN (SELECT id FROM boot_events ORDER BY id DESC LIMIT 500)')
    except (sqlite3.Error, OSError) as exc:
        LOG.warning('Failed to persist boot event: %s', exc)


def list_boot_events(limit=100):
    try:
        with auth_db() as connection:
            rows = connection.execute(
                'SELECT id, timestamp, client_ip, stage, label, details FROM boot_events ORDER BY id DESC LIMIT ?',
                (limit,)
            ).fetchall()
            return [{'id': r[0], 'timestamp': r[1], 'client_ip': r[2], 'stage': r[3], 'label': r[4], 'details': r[5]} for r in rows]
    except (sqlite3.Error, OSError) as exc:
        LOG.warning('Failed to list boot events: %s', exc)
        return []


def record_kernel_log(client_ip, message):
    now = time.time()
    try:
        with auth_db() as connection:
            connection.execute(
                'INSERT INTO kernel_logs (timestamp, client_ip, message) VALUES (?, ?, ?)',
                (int(now), client_ip, message.strip())
            )
            connection.execute('DELETE FROM kernel_logs WHERE id NOT IN (SELECT id FROM kernel_logs ORDER BY id DESC LIMIT 5000)')
    except (sqlite3.Error, OSError) as exc:
        LOG.warning('Failed to persist kernel log: %s', exc)


def list_kernel_logs(client_ip=None, limit=500):
    try:
        with auth_db() as connection:
            if client_ip:
                rows = connection.execute(
                    'SELECT id, timestamp, client_ip, message FROM kernel_logs WHERE client_ip = ? ORDER BY id DESC LIMIT ?',
                    (client_ip, limit)
                ).fetchall()
            else:
                rows = connection.execute(
                    'SELECT id, timestamp, client_ip, message FROM kernel_logs ORDER BY id DESC LIMIT ?',
                    (limit,)
                ).fetchall()
            return [{'id': r[0], 'timestamp': r[1], 'client_ip': r[2], 'message': r[3]} for r in rows]
    except (sqlite3.Error, OSError) as exc:
        LOG.warning('Failed to list kernel logs: %s', exc)
        return []


@contextmanager
def auth_db():
    ROOT.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(AUTH_DB, timeout=5, isolation_level=None)
    try:
        connection.execute('PRAGMA busy_timeout=5000')
        connection.execute('PRAGMA journal_mode=WAL')
        connection.execute(
            'CREATE TABLE IF NOT EXISTS users (username TEXT PRIMARY KEY, salt BLOB NOT NULL, password_hash BLOB NOT NULL, '
            'role TEXT NOT NULL DEFAULT \'admin\' CHECK(role IN (\'admin\',\'user\')), '
            'enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)), created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL)'
        )
        connection.execute('CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY)')
        connection.execute(
            'CREATE TABLE IF NOT EXISTS boot_events (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp INTEGER NOT NULL, '
            'client_ip TEXT NOT NULL, stage TEXT NOT NULL, label TEXT NOT NULL, details TEXT NOT NULL DEFAULT \'\')'
        )
        connection.execute('CREATE INDEX IF NOT EXISTS idx_boot_events_ts ON boot_events(timestamp DESC)')
        connection.execute(
            'CREATE TABLE IF NOT EXISTS kernel_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp INTEGER NOT NULL, '
            'client_ip TEXT NOT NULL, message TEXT NOT NULL)'
        )
        connection.execute('CREATE INDEX IF NOT EXISTS idx_kernel_logs_ip ON kernel_logs(client_ip, timestamp DESC)')
        columns = {row[1] for row in connection.execute('PRAGMA table_info(users)')}
        if 'role' not in columns:
            connection.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'admin' CHECK(role IN ('admin','user'))")
        if PASSWORD and connection.execute("SELECT 1 FROM users WHERE enabled=1 AND role='admin' LIMIT 1").fetchone() and not connection.execute("SELECT 1 FROM settings WHERE key='bootstrap-promoted'").fetchone():
            if not connection.execute('SELECT 1 FROM users WHERE username=?', (USER,)).fetchone():
                salt = os.urandom(16)
                now = int(time.time())
                connection.execute(
                    'INSERT INTO users(username,salt,password_hash,role,enabled,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
                    (USER, salt, password_hash(PASSWORD, salt), 'admin', 1, now, now)
                )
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
        users = [
            {'username': row[0], 'role': row[1], 'enabled': bool(row[2]), 'created_at': row[3], 'updated_at': row[4], 'bootstrap': False}
            for row in connection.execute('SELECT username, role, enabled, created_at, updated_at FROM users ORDER BY username')
        ]
        if enabled_admin_count(connection) == 0 and PASSWORD:
            users.insert(0, {'username': USER, 'role': 'admin', 'enabled': True, 'created_at': None, 'updated_at': None, 'bootstrap': True})
        return users


def create_user(username, password, role='admin', bootstrap=False):
    if not valid_username(username):
        raise ValueError('Username must be 3-64 letters, numbers, dots, hyphens, or underscores')
    if role not in ('admin', 'user'):
        raise ValueError('Role must be admin or user')
    if bootstrap and role != 'admin':
        raise ValueError('First local account must be an admin')
    if not valid_password(password):
        raise ValueError('Password must be 12-256 bytes')
    now = int(time.time())
    salt = os.urandom(16)
    try:
        with auth_db() as connection:
            connection.execute('BEGIN IMMEDIATE')
            if bootstrap and enabled_admin_count(connection):
                raise ValueError('Environment bootstrap account is disabled')
            connection.execute(
                'INSERT INTO users(username,salt,password_hash,role,enabled,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
                (username, salt, password_hash(password, salt), role, 1, now, now)
            )
            if bootstrap and PASSWORD and username != USER and not connection.execute('SELECT 1 FROM users WHERE username=?', (USER,)).fetchone():
                bootstrap_salt = os.urandom(16)
                connection.execute(
                    'INSERT INTO users(username,salt,password_hash,role,enabled,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
                    (USER, bootstrap_salt, password_hash(PASSWORD, bootstrap_salt), 'admin', 1, now, now)
                )
            connection.commit()
    except sqlite3.IntegrityError:
        raise ValueError('Username already exists') from None


def change_password(username, password):
    if not valid_password(password):
        raise ValueError('Password must be 12-256 bytes')
    salt = os.urandom(16)
    now = int(time.time())
    with auth_db() as connection:
        if not connection.execute('UPDATE users SET salt=?, password_hash=?, updated_at=? WHERE username=?', (salt, password_hash(password, salt), now, username)).rowcount:
            raise ValueError('Unknown user')


def change_own_password(username, current_password, password):
    header = 'Basic ' + base64.b64encode((username + ':' + current_password).encode()).decode()
    if not authenticate(header):
        raise ValueError('Invalid current password')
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
        if row is None:
            raise ValueError('Unknown user')
        if not enabled and row[0] == 'admin' and row[1] and enabled_admin_count(connection) == 1:
            raise ValueError('Cannot disable last enabled admin')
        connection.execute('UPDATE users SET enabled=?, updated_at=? WHERE username=?', (int(enabled), int(time.time()), username))
        connection.commit()


def delete_user(username):
    with auth_db() as connection:
        connection.execute('BEGIN IMMEDIATE')
        row = connection.execute('SELECT role, enabled FROM users WHERE username=?', (username,)).fetchone()
        if row is None:
            raise ValueError('Unknown user')
        if row[0] == 'admin' and row[1] and enabled_admin_count(connection) == 1:
            raise ValueError('Cannot delete last enabled admin')
        connection.execute('DELETE FROM users WHERE username=?', (username,))
        connection.commit()


def authenticate(header):
    if not header.startswith('Basic '):
        return None
    try:
        username, password = base64.b64decode(header[6:], validate=True).decode().split(':', 1)
    except (ValueError, UnicodeDecodeError):
        return None
    with auth_db() as connection:
        row = connection.execute('SELECT salt, password_hash, role FROM users WHERE username=? AND enabled=1', (username,)).fetchone()
        bootstrap = enabled_admin_count(connection) == 0
    if row and hmac.compare_digest(password_hash(password, row[0]), row[1]):
        return {'username': username, 'role': row[2], 'bootstrap': False}
    if bootstrap and PASSWORD and hmac.compare_digest(username, USER) and hmac.compare_digest(password, PASSWORD):
        return {'username': username, 'role': 'admin', 'bootstrap': True}
    return None
