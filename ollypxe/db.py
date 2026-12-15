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
# Callbacks for boot events and kernel messages (used by boot tests); each gets the same arguments as record_*().
BOOT_OBSERVERS = []
KERNEL_OBSERVERS = []
SESSIONS = {}
SESSION_TTL = 8 * 60 * 60
AUTH_FAIL_LOG = {}
AUTH_FAIL_DEBOUNCE_SEC = 60
LOGIN_ATTEMPTS = {}
LOGIN_RATE_LIMIT_WINDOW = 300
LOGIN_RATE_LIMIT_MAX = 5
# Failures from one client IP across all usernames and both auth paths (form login and HTTP Basic).
LOGIN_IP_RATE_LIMIT_MAX = 15
IP_FAILURES = {}

BOOT_EVENT_LIMIT = (120, 60)
KERNEL_LOG_LIMIT = (3000, 60)
KERNEL_LOG_MAX_CHARS = 4096
RATE_BUCKETS = {}

SETUP_CODE_FILE = 'first-run-code'
_DUMMY_SALT = b'\x00' * 16
_SCHEMA_READY = set()


def rate_allow(bucket, key, limit, window):
    """Sliding-window limiter for unauthenticated write paths; returns False when the key is over `limit` per `window` seconds."""
    now = time.monotonic()
    with LOCK:
        hits = RATE_BUCKETS.setdefault(bucket, {})
        recent = [t for t in hits.get(key, ()) if t > now - window]
        if len(recent) >= limit:
            hits[key] = recent
            return False
        recent.append(now)
        hits[key] = recent
        if len(hits) > 2048:
            for stale in [k for k, v in hits.items() if not v or v[-1] <= now - window]:
                hits.pop(stale, None)
        return True


def auth_locked(ip, username=None):
    cutoff = time.time() - LOGIN_RATE_LIMIT_WINDOW
    with LOCK:
        for key in [k for k, v in LOGIN_ATTEMPTS.items() if v['time'] < cutoff]:
            LOGIN_ATTEMPTS.pop(key, None)
        recent = [t for t in IP_FAILURES.get(ip, ()) if t >= cutoff]
        if recent:
            IP_FAILURES[ip] = recent
        else:
            IP_FAILURES.pop(ip, None)
        if len(recent) >= LOGIN_IP_RATE_LIMIT_MAX:
            return True
        attempt = LOGIN_ATTEMPTS.get((ip, username)) if username is not None else None
        return bool(attempt and attempt['count'] >= LOGIN_RATE_LIMIT_MAX)


def record_auth_failure(ip, username=None):
    now = time.time()
    with LOCK:
        IP_FAILURES.setdefault(ip, []).append(now)
        if len(IP_FAILURES) > 4096:
            cutoff = now - LOGIN_RATE_LIMIT_WINDOW
            for key in [k for k, v in IP_FAILURES.items() if not v or v[-1] < cutoff]:
                IP_FAILURES.pop(key, None)
        if username is not None:
            attempt = LOGIN_ATTEMPTS.get((ip, username))
            if attempt and attempt['time'] >= now - LOGIN_RATE_LIMIT_WINDOW:
                attempt['count'] += 1
                attempt['time'] = now
            else:
                LOGIN_ATTEMPTS[(ip, username)] = {'count': 1, 'time': now}


def clear_auth_failures(ip, username):
    with LOCK:
        LOGIN_ATTEMPTS.pop((ip, username), None)


def create_session(user):
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    now = time.time()
    with LOCK:
        for key in [k for k, v in SESSIONS.items() if v['expires'] <= now]:
            SESSIONS.pop(key, None)
        SESSIONS[token] = {'user': user, 'csrf': csrf, 'expires': now + SESSION_TTL}
    return token


def invalidate_sessions(username, keep=None):
    with LOCK:
        for token in [t for t, s in SESSIONS.items() if s['user']['username'] == username and t != keep]:
            SESSIONS.pop(token, None)


def current_user(username):
    """Re-read a signed-in user's role and enabled state so account changes apply to live sessions."""
    with auth_db() as connection:
        row = connection.execute('SELECT role FROM users WHERE username=? AND enabled=1', (username,)).fetchone()
        bootstrap = enabled_admin_count(connection) == 0
    if row:
        return {'username': username, 'role': row[0], 'bootstrap': False}
    if bootstrap and PASSWORD and username == USER:
        return {'username': username, 'role': 'admin', 'bootstrap': True}
    return None


def record_boot(client_ip, label, stage='menu', details=''):
    now = time.time()
    LOG.info('[Boot] %s - %s%s (stage: %s)', client_ip, label, f' ({details})' if details else '', stage)
    for observer in BOOT_OBSERVERS:
        try:
            observer(client_ip, label, stage, details)
        except Exception:
            LOG.exception('Boot observer failed')
    with LOCK:
        RECENT_BOOTS.insert(0, {'ip': client_ip, 'label': label, 'stage': stage, 'details': details, 'time': now})
        del RECENT_BOOTS[20:]
    if not rate_allow('boot-event', client_ip, *BOOT_EVENT_LIMIT):
        return
    try:
        with auth_db() as connection:
            connection.execute('BEGIN IMMEDIATE')
            connection.execute(
                'INSERT INTO boot_events (timestamp, client_ip, stage, label, details) VALUES (?, ?, ?, ?, ?)',
                (int(now), client_ip, stage, label, details)
            )
            connection.execute('DELETE FROM boot_events WHERE id <= (SELECT MAX(id) FROM boot_events) - 500')
            connection.execute('COMMIT')
    except (sqlite3.Error, OSError) as exc:
        LOG.warning('Failed to persist boot event: %s', exc)


def list_boot_events(limit=100):
    limit = max(1, min(int(limit), 1000))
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
    message = message.strip()[:KERNEL_LOG_MAX_CHARS]
    if not message or not rate_allow('kernel-log', client_ip, *KERNEL_LOG_LIMIT):
        return False
    for observer in KERNEL_OBSERVERS:
        try:
            observer(client_ip, message)
        except Exception:
            LOG.exception('Kernel log observer failed')
    try:
        with auth_db() as connection:
            connection.execute('BEGIN IMMEDIATE')
            connection.execute(
                'INSERT INTO kernel_logs (timestamp, client_ip, message) VALUES (?, ?, ?)',
                (int(time.time()), client_ip, message)
            )
            connection.execute('DELETE FROM kernel_logs WHERE id <= (SELECT MAX(id) FROM kernel_logs) - 5000')
            connection.execute('COMMIT')
    except (sqlite3.Error, OSError) as exc:
        LOG.warning('Failed to persist kernel log: %s', exc)
        return False
    return True


def list_kernel_logs(client_ip=None, limit=500):
    limit = max(1, min(int(limit), 5000))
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


def _init_schema(connection):
    connection.execute('PRAGMA journal_mode=WAL')
    connection.execute(
        'CREATE TABLE IF NOT EXISTS users (username TEXT PRIMARY KEY, salt BLOB NOT NULL, password_hash BLOB NOT NULL, '
        'role TEXT NOT NULL DEFAULT \'admin\' CHECK(role IN (\'admin\',\'user\')), '
        'enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)), created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL)'
    )
    connection.execute('CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY)')
    connection.execute(
        'CREATE TABLE IF NOT EXISTS oidc_users (subject TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE)'
    )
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


@contextmanager
def auth_db():
    AUTH_DB.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(AUTH_DB, timeout=5, isolation_level=None)
    try:
        connection.execute('PRAGMA busy_timeout=5000')
        with LOCK:
            ready = str(AUTH_DB) in _SCHEMA_READY and AUTH_DB.exists()
            if not ready:
                _init_schema(connection)
                os.chmod(AUTH_DB, 0o600)
                _SCHEMA_READY.add(str(AUTH_DB))
        if PASSWORD and connection.execute("SELECT 1 FROM users WHERE enabled=1 AND role='admin' LIMIT 1").fetchone() and not connection.execute("SELECT 1 FROM settings WHERE key='bootstrap-promoted'").fetchone():
            if not connection.execute('SELECT 1 FROM users WHERE username=?', (USER,)).fetchone():
                salt = os.urandom(16)
                now = int(time.time())
                connection.execute(
                    'INSERT INTO users(username,salt,password_hash,role,enabled,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
                    (USER, salt, password_hash(PASSWORD, salt), 'admin', 1, now, now)
                )
            connection.execute("INSERT INTO settings(key) VALUES('bootstrap-promoted')")
        yield connection
    finally:
        connection.close()


def valid_username(username):
    return isinstance(username, str) and USERNAME.fullmatch(username) is not None


def valid_password(password):
    return isinstance(password, str) and 12 <= len(password.encode()) <= 256


def setup_needed():
    """True on a fresh install: no bootstrap password in the environment and no admin account yet."""
    if PASSWORD:
        return False
    with auth_db() as connection:
        return enabled_admin_count(connection) == 0


def setup_token():
    """The one-time code that proves a person with access to the host (or its logs) is doing the first setup."""
    path = AUTH_DB.parent / SETUP_CODE_FILE
    with LOCK:
        try:
            return path.read_text(encoding='utf-8').strip()
        except FileNotFoundError:
            pass
        token = secrets.token_urlsafe(9)
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
            handle.write(token + '\n')
        return token


def complete_setup(token, username, password):
    """Create the first administrator. Raises ValueError with a message that is safe to show."""
    if not setup_needed():
        raise ValueError('Setup has already been completed')
    if not hmac.compare_digest(token.strip().encode(), setup_token().encode()):
        raise ValueError('That setup code is not right. Look in the container log for the line starting "Setup code".')
    create_user(username, password, 'admin', bootstrap=True)
    (AUTH_DB.parent / SETUP_CODE_FILE).unlink(missing_ok=True)
    return {'username': username, 'role': 'admin', 'bootstrap': False}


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
    if row:
        salt, expected = row[0], row[1]
    else:
        salt, expected = _DUMMY_SALT, b'\x00' * 32
    # Hash even for unknown users so response time doesn't reveal which usernames exist.
    matches = hmac.compare_digest(password_hash(password, salt), expected)
    if row and matches:
        return {'username': username, 'role': row[2], 'bootstrap': False}
    if bootstrap and PASSWORD and hmac.compare_digest(username.encode(), USER.encode()) and hmac.compare_digest(password.encode(), PASSWORD.encode()):
        return {'username': username, 'role': 'admin', 'bootstrap': True}
    return None

def _oidc_username(connection, base):
    """Pick a valid username for a new OIDC account, disambiguating collisions."""
    cleaned = re.sub(r'[^A-Za-z0-9._-]', '', base or '')[:64]
    if len(cleaned) < 3 or not USERNAME.fullmatch(cleaned):
        cleaned = 'oidc-user'
    candidate = cleaned
    for _ in range(100):
        taken = connection.execute(
            'SELECT 1 FROM users WHERE username=? UNION SELECT 1 FROM oidc_users WHERE username=?',
            (candidate, candidate)
        ).fetchone()
        if not taken:
            return candidate
        candidate = (cleaned[:50].rstrip('._-') or 'oidc-user') + '-' + secrets.token_hex(4)
    raise ValueError('Could not allocate a username')

def provision_oidc_user(subject, username, role):
    """Find or create the local account linked to an OIDC subject, syncing its role from claims."""
    if not subject:
        raise ValueError('Missing subject')
    if role not in ('admin', 'user'):
        role = 'user'
    now = int(time.time())
    with auth_db() as connection:
        connection.execute('BEGIN IMMEDIATE')
        try:
            linked = connection.execute('SELECT username FROM oidc_users WHERE subject=?', (subject,)).fetchone()
            if linked:
                username = linked[0]
                row = connection.execute('SELECT role, enabled FROM users WHERE username=?', (username,)).fetchone()
                if row is None:
                    salt = os.urandom(16)
                    connection.execute(
                        'INSERT INTO users(username,salt,password_hash,role,enabled,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
                        (username, salt, os.urandom(32), role, 1, now, now)
                    )
                else:
                    current_role, enabled = row
                    if not enabled:
                        raise ValueError('This account is disabled')
                    if current_role != role:
                        if role == 'admin' or not (current_role == 'admin' and enabled_admin_count(connection) == 1):
                            connection.execute('UPDATE users SET role=?, updated_at=? WHERE username=?', (role, now, username))
                        else:
                            role = current_role
            else:
                username = _oidc_username(connection, username)
                salt = os.urandom(16)
                connection.execute(
                    'INSERT INTO users(username,salt,password_hash,role,enabled,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
                    (username, salt, os.urandom(32), role, 1, now, now)
                )
                connection.execute('INSERT INTO oidc_users(subject, username) VALUES(?, ?)', (subject, username))
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    return {'username': username, 'role': role, 'bootstrap': False}
