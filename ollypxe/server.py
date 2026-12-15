"""HTTP request routing and web server logic for OllyPXE."""
import base64
import hmac
import html
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import ollypxe.oidc as oidc
import ollypxe.tasks as tasks
import ollypxe.web as web
from ollypxe import boottest, config, diagnostics, vmprovider
from ollypxe.adapters import boot_script, casper_cifs_hook_cpio, dracut_cifs_hook_cpio, grub_config, winpe_startup_script
from ollypxe.db import (
    AUTH_FAIL_DEBOUNCE_SEC,
    AUTH_FAIL_LOG,
    LOCK,
    RECENT_BOOTS,
    SESSION_TTL,
    SESSIONS,
    auth_locked,
    authenticate,
    change_own_password,
    change_password,
    clear_auth_failures,
    complete_setup,
    create_session,
    create_user,
    current_user,
    delete_user,
    invalidate_sessions,
    list_boot_events,
    list_kernel_logs,
    list_users,
    provision_oidc_user,
    record_auth_failure,
    record_boot,
    record_kernel_log,
    set_user_enabled,
    setup_needed,
    valid_password,
)
from ollypxe.menu import DISPLAY_MODES, boot_menu
from ollypxe.tasks import (
    DEFAULT_SETTINGS,
    NAME,
    TASKS,
    delete_driver_package,
    delete_worker,
    deploy_worker,
    driver_catalog_status,
    driver_package_names,
    event,
    fetch_driver_worker,
    fetch_worker,
    iso_library,
    iso_names,
    kick_scan,
    load_catalog,
    load_settings,
    menu_label,
    metadata,
    profiles,
    refresh_catalog,
    rename_iso,
    save,
    save_settings,
    undeploy_iso,
    upload_driver_zip,
    validate_driver_fetch_url,
    validate_fetch_url,
)
from ollypxe.util import profile_category, safe_member
from ollypxe.web import pages

LOG = logging.getLogger('olly-pxe')

DOCKER_LOG_DIR = Path(os.getenv('OLLY_PXE_DOCKER_LOG_DIR', '/docker-logs'))
TRUSTED_PROXIES = {p.strip() for p in os.environ.get('OLLY_PXE_TRUSTED_PROXIES', '').split(',') if p.strip()}
APP_ASSETS = Path(__file__).resolve().parent.parent / 'assets'
STATIC_IMAGES = {
    '/assets/logo.png': ('logo.png', 'image/png'),
    '/assets/banner.png': ('banner.png', 'image/png'),
    '/assets/menu.png': ('menu.png', 'image/png'),
    '/assets/menu-low.png': ('menu-low.png', 'image/png'),
    '/favicon.ico': ('favicon.ico', 'image/x-icon'),
    '/favicon.png': ('favicon.png', 'image/png'),
    '/apple-touch-icon.png': ('apple-touch-icon.png', 'image/png'),
}
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' data:; "
    "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
SOCKET_TIMEOUT_SEC = 120
MIN_FREE_DISK_MARGIN = 1024**3
UPLOADS_IN_PROGRESS = set()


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
        lines.append(str(entry.get('log', '')).rstrip('\n'))
    return '\n'.join(reversed(lines[-tail:]))[:limit]


_NETCONSOLE_THREAD = None


def netconsole_listener(port=6666):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(('0.0.0.0', port))  # nosec B104  # noqa: S104
        while True:
            try:
                data, addr = sock.recvfrom(65535)
                if data:
                    record_kernel_log(addr[0], data.decode('utf-8', 'replace'))
            except Exception as exc:  # noqa: BLE001
                LOG.debug('Netconsole read error: %s', exc)
    except OSError as exc:
        LOG.warning('Could not bind netconsole UDP port %s: %s', port, exc)
    finally:
        sock.close()


def start_netconsole(port=None):
    global _NETCONSOLE_THREAD
    if _NETCONSOLE_THREAD and _NETCONSOLE_THREAD.is_alive():
        return _NETCONSOLE_THREAD
    p = port or int(os.getenv('OLLY_PXE_NETCONSOLE_PORT', '6666'))
    _NETCONSOLE_THREAD = threading.Thread(target=netconsole_listener, args=(p,), daemon=True)
    _NETCONSOLE_THREAD.start()
    return _NETCONSOLE_THREAD


def _systemctl(*args):
    try:
        return subprocess.run(['systemctl', *args], capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return None


def service_status():
    active = _systemctl('is-active', 'olly-pxe')
    logs = _systemctl('journalctl', '-u', 'olly-pxe', '-n', '100', '-r', '--no-pager', '-o', 'short-iso')
    try:
        with open('/proc/uptime') as f:
            uptime = f.read().split()[0]
    except OSError:
        uptime = '0'
    status = {
        'uptime': uptime,
        'profiles': len(profiles()),
        'isos': len(iso_names()),
        'library_size': sum((tasks.ISOS / name).stat().st_size for name in iso_names()),
    }
    if active is None:
        logs_text = docker_logs()
        status.update(
            service='active',
            logs=logs_text if logs_text is not None else 'Container log unavailable; run "docker compose logs -f pxe" on the host.',
        )
    else:
        status.update(service=active.stdout.strip(), logs=logs.stdout[:16000] if logs else '')
    return status


def _query_int(query, name, default, low, high):
    values = query.get(name)
    if not values:
        return default
    try:
        return max(low, min(int(values[0]), high))
    except ValueError:
        raise ValueError(f'{name} must be an integer') from None


class App(BaseHTTPRequestHandler):
    server_version = 'OllyPXE/1.0'
    timeout = SOCKET_TIMEOUT_SEC

    def version_string(self):
        return 'OllyPXE'

    def log_message(self, format, *args):
        range_header = self.headers.get('Range', '')
        range_str = f" Range: {range_header}" if range_header else ""
        sys.stderr.write("%s - - [%s] %s%s\n" % (self.address_string(), self.log_date_time_string(), format % args, range_str))
        sys.stderr.flush()

    # --- request context ---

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

    @property
    def forwarded_https(self):
        peer = self.client_address[0] if self.client_address else '127.0.0.1'
        return peer in TRUSTED_PROXIES and self.headers.get('X-Forwarded-Proto', '').lower() == 'https'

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

    def json_body(self, cap=4096, allow_empty=False):
        """Parsed JSON object, or None when an error response has already been sent."""
        length = self.body_length(cap, allow_empty)
        if length is None:
            return None
        if length == 0:
            return {}
        body = json.loads(self.rfile.read(length))
        if not isinstance(body, dict):
            raise ValueError('Expected a JSON object')
        return body

    def form_body(self, cap=4096, allow_empty=False):
        length = self.body_length(cap, allow_empty)
        if length is None:
            return None
        return parse_qs(self.rfile.read(length).decode('utf-8', 'replace'), keep_blank_values=True) if length else {}

    # --- responses ---

    def end_headers(self):
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', CONTENT_SECURITY_POLICY)
        super().end_headers()

    def reply(self, status, body, mime='text/plain; charset=utf-8'):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def reply_json(self, status, payload):
        self.reply(status, json.dumps(payload), 'application/json')

    def reply_error_json(self, exc, status=400):
        self.reply_json(status, {'error': str(exc)})

    def redirect(self, location, cookie=None):
        self.send_response(303)
        self.send_header('Location', location)
        if cookie is not None:
            cookies = [cookie] if isinstance(cookie, str) else cookie
            for value in cookies:
                self.send_header('Set-Cookie', value)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def file(self, path, mime='application/octet-stream'):
        if not path.is_file():
            self.send_error(404)
            return
        size = path.stat().st_size
        start = 0
        end = size - 1
        status = 200
        header = self.headers.get('Range')
        if header:
            match = re.fullmatch(r'bytes=(\d*)-(\d*)', header)
            if not match:
                self.send_error(416)
                return
            if not match.group(1) and not match.group(2):
                self.send_error(416)
                return
            start = int(match.group(1)) if match.group(1) else max(0, size - int(match.group(2)))
            # RFC 9110: a last-byte-pos past the end of the file is clamped, not an error.
            end = min(int(match.group(2)), size - 1) if match.group(1) and match.group(2) else end
            if start > end or start >= size:
                self.send_error(416)
                return
            status = 206
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(end - start + 1))
        self.send_header('Accept-Ranges', 'bytes')
        if status == 206:
            self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        self.end_headers()
        if self.command == 'HEAD':
            return
        with path.open('rb') as source:
            source.seek(start)
            remaining = end - start + 1
            try:
                while remaining:
                    chunk = source.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass

    # --- authentication ---

    def session(self):
        cookies = self.headers.get('Cookie', '')
        token = next((part.strip()[5:] for part in cookies.split(';') if part.strip().startswith('olly=')), '')
        with LOCK:
            item = SESSIONS.get(token)
            if item and item['expires'] <= time.time():
                SESSIONS.pop(token, None)
                item = None
        if item:
            user = current_user(item['user']['username'])
            with LOCK:
                if user and SESSIONS.get(token) is item:
                    item['user'] = user
                    return token, item
                SESSIONS.pop(token, None)
        return None, None

    def auth(self, browser=False):
        header = self.headers.get('Authorization', '')
        client_ip = self.client_ip
        self.session_token = None
        self.cookie_auth = False
        if header.startswith('Basic '):
            if auth_locked(client_ip):
                self.send_error(429, 'Too many failed login attempts')
                return False
            self.user = authenticate(header)
            if self.user:
                return True
            record_auth_failure(client_ip)
        self.session_token, session = self.session()
        if session:
            self.user = session['user']
            self.cookie_auth = True
            return True
        target = urlsplit(self.path).path
        if browser and target == '/':
            LOG.debug('Unauthenticated page request from %s for / (showing login)', client_ip)
        else:
            self._log_auth_failure(client_ip, target)
        if browser:
            self.reply(200, self.login_page(), 'text/html; charset=utf-8')
        else:
            self.send_response(401)
            self.send_header('Content-Length', '0')
            self.end_headers()
        return False

    @staticmethod
    def _log_auth_failure(client_ip, target):
        now = time.time()
        with LOCK:
            should_log = (now - AUTH_FAIL_LOG.get((client_ip, target), 0)) >= AUTH_FAIL_DEBOUNCE_SEC
            if should_log:
                AUTH_FAIL_LOG[(client_ip, target)] = now
                if len(AUTH_FAIL_LOG) > 500:
                    cutoff = now - (AUTH_FAIL_DEBOUNCE_SEC * 2)
                    for key in [k for k, v in AUTH_FAIL_LOG.items() if v < cutoff]:
                        AUTH_FAIL_LOG.pop(key, None)
        if should_log:
            LOG.warning('Authentication failed from %s for %s', client_ip, target)

    def csrf(self, token=''):
        if not getattr(self, 'cookie_auth', False):
            return True
        with LOCK:
            session = SESSIONS.get(self.session_token, {})
        if token and hmac.compare_digest(token.encode(), session.get('csrf', '').encode()):
            return True
        origin = self.headers.get('Origin', '')
        expected_scheme = 'https' if self.forwarded_https else 'http'
        if origin and origin == expected_scheme + '://' + self.headers.get('Host', ''):
            return True
        self.reply_json(403, {'error': 'CSRF validation failed'})
        return False

    def login_page(self, error=''):
        message = '<p>' + html.escape(error) + '</p>' if error else ''
        return web.render_login(message, oidc=oidc.configured())

    def admin(self):
        if self.user['role'] == 'admin':
            return True
        self.reply_json(403, {'error': 'Admin role required'})
        return False

    def cookie(self, value, max_age):
        cookie = f'olly={value}; HttpOnly; SameSite=Strict; Path=/; Max-Age={max_age}'
        return cookie + '; Secure' if self.forwarded_https else cookie

    # --- GET ---

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        guest = boottest.guest_host(self.client_ip)
        token = config.HOST_OVERRIDE.set(guest) if guest else None
        try:
            self.dispatch_get()
        finally:
            if token is not None:
                config.HOST_OVERRIDE.reset(token)

    def dispatch_get(self):
        path = unquote(urlsplit(self.path).path)
        handler = self.GET_EXACT.get(path)
        if handler:
            handler(self)
            return
        for prefix, suffix, handler in self.GET_PREFIX:
            if path.startswith(prefix) and path.endswith(suffix):
                handler(self, path[len(prefix):len(path) - len(suffix)] if suffix else path[len(prefix):])
                return
        self.send_error(404)

    def get_healthz(self):
        self.reply(200, 'ok\n')

    def get_boot_menu(self):
        record_boot(self.client_ip, 'iPXE menu', stage='ipxe-menu', details='Loaded main menu')
        direct = boottest.script_override(self.client_ip)
        if direct:
            self.reply(200, direct)
            return
        meta = metadata()
        items = [{**p, 'label': menu_label(p, meta.get(p.get('filename') or ''))} for p in profiles() if p.get('enabled')]
        self.reply(200, boot_menu(items, load_settings(), config.advertised_host(), config.PORT, profile_category))

    def get_boot_script(self, slug):
        p = next((p for p in profiles() if p['slug'] == slug and (p.get('enabled') or boottest.allows(self.client_ip, slug))), None)
        if not p:
            self.send_error(404)
            return
        record_boot(self.client_ip, p.get('name') or p.get('filename') or slug, stage='select', details=f"Profile: {p.get('kind', 'unknown')}")
        self.reply(200, boot_script(p))

    def get_grub_config(self, slug):
        enabled = [pr for pr in profiles() if pr.get('enabled')]
        p = next((pr for pr in profiles() if pr['slug'] == slug and (pr.get('enabled') or boottest.allows(self.client_ip, slug))), None)
        if not p and slug == 'default' and enabled:
            p = enabled[0]
        if not p:
            self.send_error(404)
            return
        record_boot(self.client_ip, p.get('name') or p.get('filename') or slug, stage='select', details='GRUB config')
        self.reply(200, grub_config(p))

    def get_wimboot(self):
        record_boot(self.client_ip, 'wimboot', stage='transfer', details='Windows PE bootloader')
        self.file(tasks.ASSETS / 'wimboot')

    def get_dracut_hook(self):
        self.reply(200, dracut_cifs_hook_cpio(), 'application/x-cpio')

    def get_casper_hook(self):
        self.reply(200, casper_cifs_hook_cpio(), 'application/x-cpio')

    def get_static_image(self):
        name, mime = STATIC_IMAGES[unquote(urlsplit(self.path).path)]
        self.file(APP_ASSETS / name, mime)

    def get_app_js(self):
        self.reply(200, web.get_app_js(), 'application/javascript; charset=utf-8')

    def get_asset(self, leaf):
        if safe_member(leaf):
            assets_dir = tasks.ASSETS.resolve()
            target = (tasks.ASSETS / leaf).resolve()
            if target.is_file() and target.is_relative_to(assets_dir) and not target.is_symlink():
                self.file(target)
                return
        self.send_error(404)

    def get_iso(self, name):
        if NAME.fullmatch(name) and name.lower().endswith('.iso'):
            record_boot(self.client_ip, name, stage='transfer', details='SANBoot ISO image')
            self.file(tasks.ISOS / name)
        else:
            self.send_error(404)

    def get_bootfile(self, rest):
        parts = rest.split('/', 1)
        if len(parts) == 2 and NAME.fullmatch(parts[0]) and safe_member(parts[1]):
            slug, relpath = parts
            base_dir = (tasks.BOOT / slug).resolve()
            target = (tasks.BOOT / slug / relpath).resolve()
            if target.is_relative_to(base_dir) and not target.is_symlink():
                details = f'kernel/{relpath}' if relpath in ('vmlinuz', 'initrd', 'vmlinuz-lts', 'initrd-lts') else f'bootfile/{relpath}'
                record_boot(self.client_ip, slug, stage='transfer', details=details)
                self.file(target)
                return
        self.send_error(404)

    def get_live(self, rest):
        parts = rest.split('/')
        if (
            len(parts) == 2
            and NAME.fullmatch(parts[0])
            and parts[1] == 'filesystem.squashfs'
            and any(p['slug'] == parts[0] and p['kind'] == 'clonezilla-live' and p.get('enabled') for p in profiles())
        ):
            target = tasks.BOOT / parts[0] / parts[1]
            if target.resolve().is_relative_to(tasks.BOOT.resolve()) and not target.is_symlink():
                record_boot(self.client_ip, parts[0], stage='transfer', details='Live filesystem.squashfs')
                self.file(target)
                return
        self.send_error(404)

    def get_windows(self, rest):
        parts = rest.split('/', 1)
        profile = next((p for p in profiles() if len(parts) == 2 and p['slug'] == parts[0] and p['kind'] == 'windows'), None)
        if not profile or not NAME.fullmatch(parts[0]):
            self.send_error(404)
            return
        slug, leaf = parts[0], parts[1].lower()
        if leaf == 'winpeshl.ini':
            record_boot(self.client_ip, slug, stage='winpe', details='winpeshl.ini requested')
            self.reply(200, '[LaunchApps]\r\n"cmd.exe","/k X:\\Windows\\System32\\startup.bat"\r\n')
        elif leaf == 'startup.bat':
            record_boot(self.client_ip, slug, stage='winpe', details='startup.bat requested')
            self.reply(200, winpe_startup_script(slug, config.advertised_host(), bool(profile.get('inject_drivers'))))
        elif leaf in ('boot/bcd', 'boot/boot.sdi', 'sources/boot.wim'):
            record_boot(self.client_ip, slug, stage='transfer', details=leaf)
            self.file(tasks.WINDOWS / slug / leaf)
        else:
            self.send_error(404)

    def get_status(self):
        if not self.auth():
            return
        with LOCK:
            boots = list(RECENT_BOOTS)
            task_snapshot = {name: dict(state) for name, state in TASKS.items()}
        self.reply_json(200, {
            'isos': iso_names(),
            'library': iso_library(),
            'profiles': profiles(),
            'tasks': task_snapshot,
            'boots': boots,
            'boot_events': list_boot_events(100),
            'server': service_status(),
            'drivers': driver_package_names(),
            'auth': {'username': self.user['username'], 'role': self.user['role'], 'bootstrap_active': self.user['bootstrap']},
        })

    def get_boot_events(self):
        if self.auth():
            self.reply_json(200, list_boot_events(200))

    def get_kernel_logs(self):
        if not self.auth():
            return
        query = parse_qs(urlsplit(self.path).query)
        client_ip = query.get('client_ip', [None])[0] or query.get('ip', [None])[0]
        try:
            limit = _query_int(query, 'limit', 500, 1, 5000)
        except ValueError as exc:
            self.reply_error_json(exc)
            return
        self.reply_json(200, list_kernel_logs(client_ip=client_ip, limit=limit))

    def get_settings(self):
        if self.auth():
            self.reply_json(200, load_settings())

    def get_users(self):
        if self.auth() and self.admin():
            self.reply_json(200, {'users': list_users(), 'bootstrap_active': self.user['bootstrap']})

    def get_catalog(self):
        if self.auth():
            self.reply_json(200, load_catalog())

    def get_diagnostics(self):
        if self.auth():
            self.reply_json(200, diagnostics.collect())

    def get_boot_tests(self):
        if not self.auth():
            return
        self.reply_json(200, {
            'capabilities': vmprovider.capabilities(),
            'limits': {key: list(value) for key, value in vmprovider.limits().items()},
            'defaults': vmprovider.DEFAULTS,
            'profiles': [{'slug': p['slug'], 'title': p.get('title') or p.get('name') or p['slug'], 'kind': p.get('kind', ''), 'enabled': bool(p.get('enabled')), 'memory': vmprovider.default_memory(p), 'disk_gb': vmprovider.default_disk_gb(p)} for p in profiles()],
            'tests': boottest.listing(),
        })

    def get_boot_test(self, leaf):
        if not self.auth():
            return
        test_id, _, rest = leaf.partition('/')
        test = boottest.get(test_id) if re.fullmatch(r'[0-9a-f]{12}', test_id) else None
        if not test or rest not in ('', 'screen.png'):
            self.send_error(404)
            return
        if rest == 'screen.png':
            png = boottest.console_frame(test_id)
            if not png:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', 'image/png')
            self.send_header('Content-Length', str(len(png)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(png)
            return
        with LOCK:
            self.reply_json(200, test.summary(detail=True))

    def post_boot_test(self):
        try:
            body = self.json_body(4096)
            if body is None:
                return
            test = boottest.start(
                str(body.get('slug', '')), str(body.get('provider', '')), str(body.get('firmware', '')), client_ip=body.get('client_ip') or None,
                memory=body.get('memory'), cpus=body.get('cpus'), timeout=body.get('timeout'), user=self.user['username'],
                interactive=bool(body.get('interactive')), disk_gb=body.get('disk_gb'), network=body.get('network'),
                boot_order=body.get('boot_order'), max_minutes=body.get('max_minutes'),
            )
            event('Boot test started', f'{test.title} ({test.provider}, {test.firmware})')
            self.reply_json(202, test.summary())
        except (ValueError, KeyError) as exc:
            self.reply_error_json(exc)

    def post_boot_test_console(self, test_id, action):
        try:
            body = self.json_body(8192)
            if body is None:
                return
            if action == 'input':
                boottest.console_input(test_id, body.get('events'))
            else:
                boottest.console_power(test_id, str(body.get('action', '')))
            self.reply_json(200, {'ok': True})
        except ValueError as exc:
            self.reply_error_json(exc)

    def post_boot_test_cancel(self, test_id):
        try:
            boottest.cancel(test_id)
            self.reply_json(202, {'cancelling': test_id})
        except ValueError as exc:
            self.reply_error_json(exc, 404)

    def get_driver_catalog(self):
        if self.auth():
            self.reply_json(200, driver_catalog_status())

    def get_setup(self):
        if not setup_needed():
            self.redirect('/')
            return
        self.reply(200, web.render_setup(), 'text/html; charset=utf-8')

    def oidc_cookie(self, value, max_age):
        cookie = f'olly_oidc={value}; HttpOnly; SameSite=Lax; Path=/oidc; Max-Age={max_age}'
        return cookie + '; Secure' if self.forwarded_https else cookie

    def get_oidc_login(self):
        if setup_needed():
            self.redirect('/setup')
            return
        if not oidc.configured():
            self.send_error(404)
            return
        host = self.headers.get('Host', '')
        if not re.fullmatch(r'(?:[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?', host):
            self.send_error(400, 'Invalid Host header')
            return
        scheme = 'https' if self.forwarded_https else 'http'
        redirect_uri = f'{scheme}://{host}/oidc/callback'
        try:
            url, state = oidc.authorization_url(redirect_uri, self.client_ip)
        except oidc.OIDCError as exc:
            LOG.warning('Single sign-on unavailable: %s', exc)
            self.send_error(502, 'Single sign-on provider unavailable')
            return
        self.redirect(url, self.oidc_cookie(state, oidc.PENDING_TTL))

    def get_oidc_callback(self):
        if setup_needed():
            self.redirect('/setup')
            return
        if not oidc.configured():
            self.send_error(404)
            return
        ip = self.client_ip
        if auth_locked(ip):
            self.send_error(429, 'Too many failed login attempts')
            return
        query = parse_qs(urlsplit(self.path).query)
        state = query.get('state', [''])[0]
        code = query.get('code', [''])[0]
        cookies = self.headers.get('Cookie', '')
        cookie_state = next((part.strip()[10:] for part in cookies.split(';') if part.strip().startswith('olly_oidc=')), '')
        entry = oidc.consume_state(state, ip)

        def fail(reason):
            record_auth_failure(ip)
            LOG.warning('Single sign-on failed from %s: %s', ip, reason)
            self.reply(400, self.login_page('Single sign-on failed'), 'text/html; charset=utf-8')

        if not entry or not cookie_state or not hmac.compare_digest(cookie_state.encode(), state.encode()):
            fail('invalid or expired state')
            return
        if query.get('error') or not code:
            fail('authorization denied')
            return
        try:
            token = oidc.exchange_code(code, entry['redirect_uri'], entry['verifier'])
            claims = oidc.verify_id_token(token, entry['nonce'])
            user = provision_oidc_user(claims['sub'], oidc.claims_to_username(claims), oidc.role_for_claims(claims))
        except (oidc.OIDCError, ValueError) as exc:
            fail(str(exc))
            return
        clear_auth_failures(ip, user['username'])
        self.redirect('/', [self.cookie(create_session(user), SESSION_TTL), self.oidc_cookie('', 0)])

    def get_index(self):
        if setup_needed():
            self.redirect('/setup')
            return
        if not self.auth(browser=True):
            return
        csrf = None
        if getattr(self, 'cookie_auth', False):
            with LOCK:
                csrf = SESSIONS.get(self.session_token, {}).get('csrf', '')
        role = getattr(self, 'user', {}).get('role', 'admin')
        self.reply(200, pages.render_dashboard(role, csrf), 'text/html; charset=utf-8')

    GET_EXACT = {
        '/healthz': get_healthz,
        '/boot.ipxe': get_boot_menu,
        '/assets/wimboot': get_wimboot,
        '/assets/dracut-cifs-hook.cpio': get_dracut_hook,
        '/assets/casper-cifs-hook.cpio': get_casper_hook,
        '/ui/app.js': get_app_js,
        '/api/status': get_status,
        '/api/boots': get_boot_events,
        '/api/boots/logs': get_kernel_logs,
        '/api/settings': get_settings,
        '/api/users': get_users,
        '/api/catalog': get_catalog,
        '/api/diagnostics': get_diagnostics,
        '/api/boot-tests': get_boot_tests,
        '/api/drivers/catalog': get_driver_catalog,
        '/': get_index,
        '/setup': get_setup,
        '/oidc/login': get_oidc_login,
        '/oidc/callback': get_oidc_callback,
        **dict.fromkeys(STATIC_IMAGES, get_static_image),
    }
    GET_PREFIX = (
        ('/boot/', '.ipxe', get_boot_script),
        ('/grub/', '.cfg', get_grub_config),
        ('/api/boot-tests/', '', get_boot_test),
        ('/assets/', '', get_asset),
        ('/isos/', '', get_iso),
        ('/bootfiles/', '', get_bootfile),
        ('/live/', '', get_live),
        ('/windows/', '', get_windows),
    )

    # --- POST ---

    def do_POST(self):
        path = urlsplit(self.path).path
        public = self.POST_PUBLIC.get(path)
        if public:
            public(self)
            return
        if not self.auth() or not self.admin() or not self.csrf():
            return
        handler = self.POST_ADMIN.get(path)
        if handler:
            handler(self)
            return
        match = re.fullmatch(r'/api/users/([A-Za-z0-9._-]{3,64})/(password|enabled|delete)', path)
        if match:
            self.post_user_action(*match.groups())
            return
        match = re.fullmatch(r'/api/boot-tests/([0-9a-f]{12})/cancel', path)
        if match:
            self.post_boot_test_cancel(match.group(1))
            return
        match = re.fullmatch(r'/api/boot-tests/([0-9a-f]{12})/(input|power)', path)
        if match:
            self.post_boot_test_console(*match.groups())
            return
        match = re.fullmatch(r'/api/drivers/([A-Za-z0-9._-]{1,200})/delete', path)
        if match:
            self.post_driver_delete(match.group(1))
            return
        if path.startswith('/api/service/'):
            self.post_service(path.rsplit('/', 1)[1])
            return
        self.send_error(404)

    def post_login(self):
        form = self.form_body(4096)
        if form is None:
            return
        ip = self.client_ip
        username = form.get('username', [''])[0]
        password = form.get('password', [''])[0]
        if auth_locked(ip, username):
            self.send_error(429, 'Too many failed login attempts')
            return
        user = authenticate('Basic ' + base64.b64encode((username + ':' + password).encode()).decode())
        if not user:
            record_auth_failure(ip, username)
            LOG.warning('Authentication failed from %s for /login', ip)
            self.reply(401, self.login_page('Invalid username or password'), 'text/html; charset=utf-8')
            return
        clear_auth_failures(ip, username)
        self.redirect('/', self.cookie(create_session(user), SESSION_TTL))

    def post_setup(self):
        form = self.form_body(4096)
        if form is None:
            return
        if not setup_needed():
            self.redirect('/')
            return
        ip = self.client_ip
        if auth_locked(ip):
            self.send_error(429, 'Too many failed attempts')
            return
        field = lambda name: form.get(name, [''])[0]  # noqa: E731

        def again(message):
            self.reply(400, web.render_setup('<p class=err>' + html.escape(message) + '</p>'), 'text/html; charset=utf-8')

        if field('password') != field('confirm'):
            again('The two passwords do not match')
            return
        try:
            user = complete_setup(field('token'), field('username'), field('password'))
        except ValueError as exc:
            record_auth_failure(ip)
            again(str(exc))
            return
        LOG.info('First-run setup completed: administrator %s created from %s', user['username'], ip)
        self.redirect('/', self.cookie(create_session(user), SESSION_TTL))

    def post_logout(self):
        if not self.auth():
            return
        form = self.form_body(4096, allow_empty=True)
        if form is None or not self.csrf(form.get('csrf', [''])[0]):
            return
        with LOCK:
            SESSIONS.pop(self.session_token, None)
        self.redirect('/', self.cookie('', 0))

    def post_account_password(self):
        if not self.auth() or not self.csrf():
            return
        try:
            body = self.json_body(4096)
            if body is None:
                return
            if body.get('new_password') != body.get('confirm_password'):
                raise ValueError('New passwords do not match')
            if not valid_password(body.get('new_password')):
                raise ValueError('Password must be 12-256 bytes')
            change_own_password(self.user['username'], body.get('current_password'), body['new_password'])
            invalidate_sessions(self.user['username'], keep=self.session_token)
            event('Account password changed', self.user['username'])
            self.reply_json(200, {'username': self.user['username']})
        except (ValueError, KeyError, TypeError) as exc:
            self.reply_error_json(exc)

    def post_client_log(self):
        length = self.body_length(65536)
        if length is None:
            return
        body = self.rfile.read(length).decode('utf-8', 'replace').strip()
        if body:
            record_kernel_log(self.client_ip, body)
        self.reply_json(200, {'status': 'ok'})

    def post_catalog_refresh(self):
        threading.Thread(target=refresh_catalog, daemon=True).start()
        self.reply_json(200, {'ok': True, 'message': 'Catalog refresh started'})

    def post_settings(self):
        try:
            body = self.json_body(4096)
            if body is None:
                return
            settings = load_settings()
            for key in DEFAULT_SETTINGS:
                if key not in body:
                    continue
                if key in ('mode_timeout_sec', 'menu_timeout_sec'):
                    value = int(body[key])
                    if not 0 <= value <= 3600:
                        raise ValueError(f'{key} must be 0-3600 seconds')
                    settings[key] = value
                elif key == 'default_mode':
                    value = str(body[key]).strip()
                    if value not in DISPLAY_MODES:
                        raise ValueError('default mode must be one of: ' + ', '.join(DISPLAY_MODES))
                    settings[key] = value
            save_data = {k: settings[k] for k in DEFAULT_SETTINGS}
            save_settings(save_data)
            event('Settings updated')
            self.reply_json(200, save_data)
        except (ValueError, KeyError, TypeError) as exc:
            self.reply_error_json(exc)

    def post_user_create(self):
        try:
            body = self.json_body(4096)
            if body is None:
                return
            create_user(body.get('username'), body.get('password'), body.get('role', 'user'), self.user['bootstrap'])
            event('User created', body['username'])
            self.reply_json(201, {'username': body['username']})
        except (ValueError, KeyError) as exc:
            self.reply_error_json(exc)

    def post_user_action(self, username, action):
        try:
            body = self.json_body(4096, allow_empty=True)
            if body is None:
                return
            if action == 'password':
                change_password(username, body.get('password'))
            elif action == 'enabled':
                if not isinstance(body.get('enabled'), bool):
                    raise ValueError('enabled must be boolean')
                set_user_enabled(username, body['enabled'])
            else:
                delete_user(username)
            if action != 'enabled' or not body['enabled']:
                invalidate_sessions(username, keep=self.session_token if username == self.user['username'] else None)
            event('Admin user ' + action, username)
            self.reply_json(200, {'username': username, 'action': action})
        except (ValueError, KeyError) as exc:
            self.reply_error_json(exc)

    def post_service(self, action):
        if action not in ('start', 'stop', 'restart'):
            self.send_error(404)
            return
        result = _systemctl('--no-block', action, 'olly-pxe')
        if result is None:
            self.reply_json(501, {'error': 'Service control unavailable (container has no systemd)'})
        elif result.returncode:
            self.reply_json(500, {'error': result.stderr[-300:]})
        else:
            event(f'Service {action} requested')
            self.reply_json(202, {'action': action})

    def _start_download(self, label, validate, worker, busy_message):
        try:
            body = self.json_body(4096)
            if body is None:
                return
            url = str(body.get('url', '')).strip()
            name = validate(url, body.get('filename') or None)
            with LOCK:
                if TASKS.get(name, {}).get('state') == 'working':
                    raise ValueError(busy_message)
                TASKS[name] = {'state': 'working', 'message': 'Starting download...', 'progress': 0}
            threading.Thread(target=worker, args=(url, name), daemon=True).start()
            self.reply_json(202, {'filename': name})
        except (ValueError, KeyError) as exc:
            event(f'{label} failed: ' + str(exc)[:200])
            self.reply_error_json(exc)
        except Exception as exc:  # noqa: BLE001
            event(f'{label} failed: ' + str(exc)[:200])
            self.reply_json(502, {'error': str(exc)[:200]})

    def post_fetch(self):
        self._start_download('URL fetch', validate_fetch_url, fetch_worker, 'Fetch or task already running for this ISO')

    def post_driver_fetch(self):
        self._start_download('Driver fetch', validate_driver_fetch_url, fetch_driver_worker, 'Fetch or task already running for this driver package')

    def post_driver_delete(self, name):
        try:
            delete_driver_package(name)
            event('Driver package deleted', name)
            self.reply_json(200, {'deleted': name})
        except ValueError as exc:
            self.reply_error_json(exc)

    def post_iso_action(self):
        path = urlsplit(self.path).path
        try:
            body = self.json_body(4096)
            if body is None:
                return
            filename = body['filename']
            if filename not in iso_names():
                raise ValueError('Unknown ISO')
            if path == '/api/deploy':
                with LOCK:
                    if TASKS.get(filename, {}).get('state') == 'working':
                        raise ValueError('Deploy already running')
                    TASKS[filename] = {'state': 'working'}
                threading.Thread(target=deploy_worker, args=(filename, bool(body.get('inject_drivers'))), daemon=True).start()
                self.reply_json(202, TASKS[filename])
            elif path == '/api/scan':
                event('Scan requested', filename)
                kick_scan(filename, force=True)
                self.reply_json(202, TASKS[filename])
            elif path == '/api/toggle':
                with LOCK:
                    items = profiles()
                    p = next((p for p in items if p['filename'] == filename), None)
                    if not p:
                        raise ValueError('ISO not deployed')
                    p['enabled'] = not p['enabled']
                    save(items)
                event('Boot entry ' + ('enabled' if p['enabled'] else 'disabled'), filename)
                self.reply_json(200, p)
            elif path == '/api/undeploy':
                undeploy_iso(filename)
                self.reply_json(200, {'undeployed': filename})
            elif path == '/api/delete':
                with LOCK:
                    if TASKS.get(filename, {}).get('state') == 'working':
                        raise ValueError('Task already running for this ISO')
                    TASKS[filename] = {'state': 'working', 'message': 'Deleting...', 'progress': 10}
                threading.Thread(target=delete_worker, args=(filename,), daemon=True).start()
                self.reply_json(202, TASKS[filename])
            else:
                rename_iso(filename, body.get('new_name', ''))
                self.reply_json(200, {'renamed': filename})
        except (ValueError, KeyError) as exc:
            event('Request ' + path + ' failed: ' + str(exc)[:200])
            self.reply_error_json(exc)

    POST_PUBLIC = {
        '/login': post_login,
        '/setup': post_setup,
        '/logout': post_logout,
        '/api/account/password': post_account_password,
        '/api/boots/log': post_client_log,
    }
    POST_ADMIN = {
        '/api/catalog/refresh': post_catalog_refresh,
        '/api/settings': post_settings,
        '/api/users': post_user_create,
        '/api/boot-tests': post_boot_test,
        '/api/fetch': post_fetch,
        '/api/drivers/fetch': post_driver_fetch,
        **dict.fromkeys(('/api/deploy', '/api/undeploy', '/api/toggle', '/api/delete', '/api/rename', '/api/scan'), post_iso_action),
    }

    # --- PUT (uploads) ---

    def do_PUT(self):
        if not self.auth() or not self.admin() or not self.csrf():
            return
        path = unquote(urlsplit(self.path).path)
        if path.startswith('/api/drivers/'):
            self.put_driver(path[len('/api/drivers/'):])
        elif path.startswith('/api/isos/'):
            self.put_iso(path[len('/api/isos/'):])
        else:
            self.send_error(400)

    def put_driver(self, name):
        if not name.lower().endswith('.zip') or not NAME.fullmatch(name):
            self.send_error(400)
            return
        length = self.body_length(256 * 1024 * 1024)
        if length is None:
            return
        try:
            with tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024) as spool:
                if not self._copy_body(spool, length):
                    self.send_error(400, 'Incomplete upload')
                    return
                spool.seek(0)
                stem = upload_driver_zip(name, spool)
            event('Driver package uploaded', stem)
            self.reply_json(201, {'package': stem})
        except (ValueError, zipfile.BadZipFile) as exc:
            self.reply_error_json(exc)

    def put_iso(self, name):
        if not NAME.fullmatch(name) or not name.lower().endswith('.iso'):
            self.send_error(400)
            return
        length = self.body_length(30 * 1024**3)
        if length is None:
            return
        target = tasks.ISOS / name
        if target.exists():
            self.reply(409, 'File already exists: ' + name)
            return
        if shutil.disk_usage(tasks.ISOS).free < length + MIN_FREE_DISK_MARGIN:
            self.send_error(507, 'Not enough free disk space')
            return
        with LOCK:
            if name in UPLOADS_IN_PROGRESS:
                self.reply(409, 'Upload already in progress: ' + name)
                return
            UPLOADS_IN_PROGRESS.add(name)
        temp = tasks.ISOS / (name + '.uploading')
        try:
            with temp.open('wb') as out:
                complete = self._copy_body(out, length)
            if not complete:
                self.send_error(400, 'Incomplete upload')
                return
            temp.replace(target)
            event('Upload complete', name)
            kick_scan(name)
            self.reply_json(201, {'filename': name})
        finally:
            temp.unlink(missing_ok=True)
            with LOCK:
                UPLOADS_IN_PROGRESS.discard(name)

    def _copy_body(self, out, length):
        remaining = length
        while remaining:
            chunk = self.rfile.read(min(1024 * 1024, remaining))
            if not chunk:
                break
            out.write(chunk)
            remaining -= len(chunk)
        return not remaining
