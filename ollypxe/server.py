"""HTTP request routing and web server logic for OllyPXE."""
import base64
import html
import hmac
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import ollypxe.tasks as tasks
import ollypxe.web as web
from ollypxe.adapters import boot_script, casper_cifs_hook_cpio, dracut_cifs_hook_cpio, grub_config
from ollypxe.db import (
    AUTH_FAIL_DEBOUNCE_SEC,
    AUTH_FAIL_LOG,
    LOCK,
    LOGIN_ATTEMPTS,
    LOGIN_RATE_LIMIT_MAX,
    LOGIN_RATE_LIMIT_WINDOW,
    RECENT_BOOTS,
    SESSION_TTL,
    SESSIONS,
    authenticate,
    change_own_password,
    change_password,
    create_user,
    delete_user,
    list_boot_events,
    list_kernel_logs,
    list_users,
    record_boot,
    record_kernel_log,
    set_user_enabled,
    valid_password,
)
from ollypxe.detector import SCAN_VERSION
from ollypxe.tasks import (
    ASSETS,
    BOOT,
    CATALOG_FILE,
    DEFAULT_SETTINGS,
    DRIVER_CATALOG_FILE,
    DRIVERS,
    HOST,
    ISOS,
    METADATA,
    NAME,
    PORT,
    PROFILES,
    ROOT,
    SETTINGS,
    TASKS,
    WINDOWS,
    boot_cell,
    delete_driver_package,
    delete_worker,
    deploy_worker,
    driver_catalog_status,
    driver_package_names,
    event,
    fetch_driver_worker,
    fetch_worker,
    is_windows_iso,
    iso_library,
    iso_names,
    kick_scan,
    load_catalog,
    load_settings,
    meta_cell,
    metadata,
    profiles,
    refresh_catalog,
    rename_iso,
    save,
    save_settings,
    support_label,
    undeploy_iso,
    upload_driver_zip,
    validate_driver_fetch_url,
    validate_fetch_url,
)
from ollypxe.util import profile_category, safe_member

LOG = logging.getLogger('olly-pxe')

DOCKER_LOG_DIR = Path(os.getenv('OLLY_PXE_DOCKER_LOG_DIR', '/docker-logs'))
TRUSTED_PROXIES = {p.strip() for p in os.environ.get('OLLY_PXE_TRUSTED_PROXIES', '').split(',') if p.strip()}


def docker_logs(host=None, tail=100, limit=16000):
    """Read this container's own json-file log (newest first) without the Docker socket."""
    host = host or os.uname().nodename
    docker_log_dir = getattr(tasks, 'DOCKER_LOG_DIR', DOCKER_LOG_DIR)
    try:
        candidates = list(docker_log_dir.glob(host + '*/*-json.log'))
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


_NETCONSOLE_THREAD = None


def netconsole_listener(port=6666):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(('0.0.0.0', port))
        while True:
            try:
                data, addr = sock.recvfrom(65535)
                if not data:
                    continue
                client_ip = addr[0]
                text = data.decode('utf-8', 'replace')
                record_kernel_log(client_ip, text)
            except Exception as e:
                LOG.debug('Netconsole read error: %s', e)
    except OSError as e:
        LOG.warning('Could not bind netconsole UDP port %s: %s', port, e)
    finally:
        try:
            sock.close()
        except Exception:
            pass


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


class App(BaseHTTPRequestHandler):
    server_version = 'OllyPXE/1.0'

    def version_string(self):
        return 'OllyPXE'

    def log_message(self, format, *args):
        range_header = self.headers.get('Range', '')
        range_str = f" Range: {range_header}" if range_header else ""
        sys.stderr.write("%s - - [%s] %s%s\n" %
                         (self.address_string(),
                          self.log_date_time_string(),
                          format%args,
                          range_str))
        sys.stderr.flush()

    @property
    def client_ip(self):
        peer = self.client_address[0] if self.client_address else '127.0.0.1'
        forwarded = self.headers.get('X-Forwarded-For')
        trusted = getattr(tasks, 'TRUSTED_PROXIES', TRUSTED_PROXIES)
        if forwarded and peer in trusted:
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
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header(
            'Content-Security-Policy',
            "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
        )
        super().end_headers()

    def session(self):
        cookies = self.headers.get('Cookie', '')
        token = next((part.strip()[5:] for part in cookies.split(';') if part.strip().startswith('olly=')), '')
        with LOCK:
            item = SESSIONS.get(token)
            if item and item['expires'] > time.time():
                return token, item
            SESSIONS.pop(token, None)
        return None, None

    def auth(self, browser=False):
        self.user = authenticate(self.headers.get('Authorization', ''))
        self.session_token = None
        if self.user:
            return True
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
            self.send_response(401)
            self.send_header('Content-Length', '0')
            self.end_headers()
        return False

    def csrf(self, token=''):
        if not getattr(self, 'cookie_auth', False):
            return True
        with LOCK:
            session = SESSIONS.get(self.session_token, {})
        if token and hmac.compare_digest(token, session.get('csrf', '')):
            return True
        origin = self.headers.get('Origin', '')
        expected_scheme = 'https' if self.headers.get('X-Forwarded-Proto') == 'https' else 'http'
        if origin and origin == expected_scheme + '://' + self.headers.get('Host', ''):
            return True
        self.reply(403, json.dumps({'error': 'CSRF validation failed'}), 'application/json')
        return False

    def login_page(self, error=''):
        message = '<p>' + html.escape(error) + '</p>' if error else ''
        return web.render_login(message)

    def admin(self):
        if self.user['role'] == 'admin':
            return True
        self.reply(403, json.dumps({'error': 'Admin role required'}), 'application/json')
        return False

    def reply(self, status, body, mime='text/plain; charset=utf-8'):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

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
            start = int(match.group(1)) if match.group(1) else max(0, size - int(match.group(2)))
            end = int(match.group(2)) if match.group(1) and match.group(2) else end
            if start > end or start >= size or end >= size:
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

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = unquote(urlsplit(self.path).path)
        host_val = getattr(tasks, 'HOST', HOST)
        port_val = getattr(tasks, 'PORT', PORT)
        isos_dir = getattr(tasks, 'ISOS', ISOS)
        assets_dir = getattr(tasks, 'ASSETS', ASSETS)
        boot_dir = getattr(tasks, 'BOOT', BOOT)
        windows_dir = getattr(tasks, 'WINDOWS', WINDOWS)

        if path == '/healthz':
            self.reply(200, 'ok\n')
            return
        if path == '/boot.ipxe':
            record_boot(self.client_ip, 'iPXE menu', stage='ipxe-menu', details='Loaded main menu')
            items = [p for p in profiles() if p.get('enabled')]
            settings = load_settings()
            mode_timeout_sec = max(0, int(settings.get('mode_timeout_sec', 10)))
            menu_timeout_sec = max(0, int(settings.get('menu_timeout_sec', 30)))
            mode_timeout_ms = mode_timeout_sec * 1000
            menu_timeout_ms = menu_timeout_sec * 1000
            default_mode = settings.get('default_mode', 'mode-1080p').strip()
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
                f'console --picture http://{host_val}:{port_val}/assets/menu.png --scale 2 --left 470 --right 40 --top 76 --bottom 64 || goto console-bios',
                'goto menu',
                ':console-bios',
                bios_console,
                'goto menu',
                '',
                ':mode-low',
                f'console --x 1024 --y 768 --picture http://{host_val}:{port_val}/assets/menu-low.png --scale 1 --left 300 --right 24 --top 54 --bottom 44 || console --x 800 --y 600 --picture http://{host_val}:{port_val}/assets/menu-low.png --scale 1 --left 300 --right 24 --top 54 --bottom 44 || console --x 1024 --y 768 || console --x 800 --y 600 || console --reset ||',
                'goto menu',
                '',
                ':mode-text',
                'console --reset ||',
                'goto menu',
            ]
            os_items = [p for p in items if profile_category(p) == 'os']
            util_items = [p for p in items if profile_category(p) == 'utility']

            # Submenu: All ISOs (Default main menu)
            lines += [
                ':menu',
                ':menu-all',
                'menu',
                'item --gap -- Categories:',
                f'item --key a menu-all     [A] All ISOs ({len(items)})',
                f'item --key o menu-os      [O] Operating Systems ({len(os_items)})',
                f'item --key u menu-util    [U] Utilities & Diagnostics ({len(util_items)})',
                'item --gap -- Local system',
                f'item --key l local Boot local HDD / SSD{" (default)" if effective_default == "local" else ""}',
                f'item --key f firmware Return to firmware{" (default)" if effective_default == "firmware" else ""}',
                'item --key m mode-select Switch display resolution / mode',
            ]
            if os_items:
                lines += ['item --gap -- Operating Systems (ISO installers)']
                lines += [f"item iso-{p['slug']} {p['title']}{' (default)' if effective_default == 'iso-' + p['slug'] else ''}" for p in os_items]
            if util_items:
                lines += ['item --gap -- Utilities & Diagnostics']
                lines += [f"item iso-{p['slug']} {p['title']}{' (default)' if effective_default == 'iso-' + p['slug'] else ''}" for p in util_items]
            if not items:
                lines += ['item --gap -- ISO installers', 'item --gap -- No enabled ISO installers']
            lines += [
                'item --gap --',
                'item --gap -- Up/Down: select   Enter: boot   A/O/U: category   L: local disk   F: firmware   M: display mode',
                f'choose --default {effective_default} --timeout {menu_timeout_ms} selected || goto {effective_default}',
                'iseq ${selected} local && goto local ||',
                'iseq ${selected} firmware && goto firmware ||',
                'iseq ${selected} mode-select && goto mode-select ||',
                'iseq ${selected} menu-all && goto menu ||',
                'iseq ${selected} menu-os && goto menu-os ||',
                'iseq ${selected} menu-util && goto menu-util ||',
            ]
            for p in items:
                lines += [f'iseq ${{selected}} iso-{p["slug"]} && goto iso-{p["slug"]} ||']
            lines += ['goto menu']

            # Submenu: Operating Systems
            lines += [
                ':menu-os',
                'menu',
                'item --gap -- Categories:',
                f'item --key a menu-all     [A] All ISOs ({len(items)})',
                f'item --key o menu-os      [O] Operating Systems ({len(os_items)}) *',
                f'item --key u menu-util    [U] Utilities & Diagnostics ({len(util_items)})',
                'item --gap -- Local system',
                'item --key l local Boot local HDD / SSD',
                'item --key f firmware Return to firmware',
                'item --key m mode-select Switch display resolution / mode',
            ]
            if os_items:
                lines += ['item --gap -- Operating Systems (ISO installers)']
                lines += [f"item iso-{p['slug']} {p['title']}" for p in os_items]
            else:
                lines += ['item --gap -- Operating Systems (ISO installers)', 'item --gap -- No enabled Operating System installers']
            os_default = f"iso-{os_items[0]['slug']}" if os_items else 'local'
            lines += [
                'item --gap --',
                'item --gap -- Up/Down: select   Enter: boot   A/O/U: category   L: local disk   F: firmware   M: display mode',
                f'choose --default {os_default} selected || goto local',
                'iseq ${selected} local && goto local ||',
                'iseq ${selected} firmware && goto firmware ||',
                'iseq ${selected} mode-select && goto mode-select ||',
                'iseq ${selected} menu-all && goto menu ||',
                'iseq ${selected} menu-os && goto menu-os ||',
                'iseq ${selected} menu-util && goto menu-util ||',
            ]
            for p in items:
                lines += [f'iseq ${{selected}} iso-{p["slug"]} && goto iso-{p["slug"]} ||']
            lines += ['goto menu-os']

            # Submenu: Utilities & Diagnostics
            lines += [
                ':menu-util',
                'menu',
                'item --gap -- Categories:',
                f'item --key a menu-all     [A] All ISOs ({len(items)})',
                f'item --key o menu-os      [O] Operating Systems ({len(os_items)})',
                f'item --key u menu-util    [U] Utilities & Diagnostics ({len(util_items)}) *',
                'item --gap -- Local system',
                'item --key l local Boot local HDD / SSD',
                'item --key f firmware Return to firmware',
                'item --key m mode-select Switch display resolution / mode',
            ]
            if util_items:
                lines += ['item --gap -- Utilities & Diagnostics']
                lines += [f"item iso-{p['slug']} {p['title']}" for p in util_items]
            else:
                lines += ['item --gap -- Utilities & Diagnostics', 'item --gap -- No enabled Utility installers']
            util_default = f"iso-{util_items[0]['slug']}" if util_items else 'local'
            lines += [
                'item --gap --',
                'item --gap -- Up/Down: select   Enter: boot   A/O/U: category   L: local disk   F: firmware   M: display mode',
                f'choose --default {util_default} selected || goto local',
                'iseq ${selected} local && goto local ||',
                'iseq ${selected} firmware && goto firmware ||',
                'iseq ${selected} mode-select && goto mode-select ||',
                'iseq ${selected} menu-all && goto menu ||',
                'iseq ${selected} menu-os && goto menu-os ||',
                'iseq ${selected} menu-util && goto menu-util ||',
            ]
            for p in items:
                lines += [f'iseq ${{selected}} iso-{p["slug"]} && goto iso-{p["slug"]} ||']
            lines += ['goto menu-util']

            # Target handlers: local boot, firmware, and ISO chains
            lines += [
                ':local',
                'iseq ${platform} efi && goto local-efi ||',
                'sanboot --no-describe --drive 0x80 || goto local-failed',
                'goto local-failed',
                ':local-efi',
                'sanboot --no-describe --drive 0 || goto local-failed',
                ':local-failed',
                'echo Local boot failed. Select firmware fallback or an ISO.',
                'prompt Press any key to return to menu ||',
                'goto menu',
                ':firmware',
                'echo Returning to firmware; network-first boot order may loop.',
                'exit',
            ]
            for p in items:
                lines += [f':iso-{p["slug"]}', f'chain http://{host_val}:{port_val}/boot/{p["slug"]}.ipxe || goto menu', 'goto menu']
            lines += ['']
            self.reply(200, '\n'.join(lines))
            return

        if path.startswith('/boot/') and path.endswith('.ipxe'):
            slug = path[6:-5]
            p = next((p for p in profiles() if p['slug'] == slug and p.get('enabled')), None)
            if p:
                record_boot(self.client_ip, p.get('name') or p.get('filename') or slug, stage='select', details=f"Profile: {p.get('kind','unknown')}")
            self.reply(200, boot_script(p)) if p else self.send_error(404)
            return

        if path.startswith('/grub/') and path.endswith('.cfg'):
            slug = path[6:-4]
            enabled_profiles = [pr for pr in profiles() if pr.get('enabled')]
            p = next((pr for pr in enabled_profiles if pr['slug'] == slug), None)
            if not p and slug == 'default' and enabled_profiles:
                p = enabled_profiles[0]
            if p:
                record_boot(self.client_ip, p.get('name') or p.get('filename') or slug, stage='select', details="GRUB config")
                self.reply(200, grub_config(p), 'text/plain; charset=utf-8')
            else:
                self.send_error(404)
            return

        if path == '/assets/wimboot':
            record_boot(self.client_ip, 'wimboot', stage='transfer', details='Windows PE bootloader')
            self.file(assets_dir / 'wimboot')
            return

        if path == '/assets/dracut-cifs-hook.cpio':
            self.reply(200, dracut_cifs_hook_cpio(), 'application/x-cpio')
            return

        if path == '/assets/casper-cifs-hook.cpio':
            self.reply(200, casper_cifs_hook_cpio(), 'application/x-cpio')
            return

        app_assets = Path(__file__).resolve().parent.parent / 'assets'
        if path == '/assets/logo.png':
            logo_path = Path('/app/assets/logo.png')
            if not logo_path.is_file():
                logo_path = app_assets / 'logo.png'
            self.file(logo_path, 'image/png')
            return

        if path == '/assets/banner.png':
            banner_path = Path('/app/assets/banner.png')
            if not banner_path.is_file():
                banner_path = app_assets / 'banner.png'
            self.file(banner_path, 'image/png')
            return

        if path == '/assets/menu.png':
            self.file(app_assets / 'menu.png', 'image/png')
            return

        if path == '/assets/menu-low.png':
            self.file(app_assets / 'menu-low.png', 'image/png')
            return

        if path.startswith('/assets/'):
            asset_leaf = path[8:]
            if safe_member(asset_leaf):
                target = (assets_dir / asset_leaf).resolve()
                if target.is_file() and target.is_relative_to(assets_dir.resolve()) and not target.is_symlink():
                    self.file(target)
                    return

        if path == '/favicon.png':
            self.file(app_assets / 'logo.png', 'image/png')
            return

        if path.startswith('/isos/'):
            name = path[6:]
            if NAME.fullmatch(name) and name.lower().endswith('.iso'):
                record_boot(self.client_ip, name, stage='transfer', details='SANBoot ISO image')
                self.file(isos_dir / name)
            else:
                self.send_error(404)
            return

        if path.startswith('/bootfiles/'):
            parts = path.split('/')
            if len(parts) >= 4 and NAME.fullmatch(parts[2]):
                slug = parts[2]
                relpath = '/'.join(parts[3:])
                if safe_member(relpath):
                    target = (boot_dir / slug / relpath).resolve()
                    base_dir = (boot_dir / slug).resolve()
                    if target.is_relative_to(base_dir) and not target.is_symlink():
                        details = f'kernel/{relpath}' if relpath in ('vmlinuz', 'initrd', 'vmlinuz-lts', 'initrd-lts') else f'bootfile/{relpath}'
                        record_boot(self.client_ip, slug, stage='transfer', details=details)
                        self.file(target)
                        return
            self.send_error(404)
            return

        if path.startswith('/live/'):
            parts = path.split('/')
            if (
                len(parts) == 4
                and NAME.fullmatch(parts[2])
                and parts[3] == 'filesystem.squashfs'
                and any(p['slug'] == parts[2] and p['kind'] == 'clonezilla-live' and p.get('enabled') for p in profiles())
            ):
                target = boot_dir / parts[2] / parts[3]
                if target.resolve().is_relative_to(boot_dir.resolve()) and not target.is_symlink():
                    record_boot(self.client_ip, parts[2], stage='transfer', details='Live filesystem.squashfs')
                    self.file(target)
                    return
            self.send_error(404)
            return

        if path.startswith('/windows/'):
            parts = path.split('/')
            if len(parts) >= 4 and NAME.fullmatch(parts[2]) and any(p['slug'] == parts[2] and p['kind'] == 'windows' for p in profiles()):
                leaf = '/'.join(parts[3:]).lower()
                if leaf == 'winpeshl.ini':
                    record_boot(self.client_ip, parts[2], stage='winpe', details='winpeshl.ini requested')
                    self.reply(200, '[LaunchApps]\r\n"cmd.exe","/k X:\\Windows\\System32\\startup.bat"\r\n')
                    return
                if leaf == 'startup.bat':
                    record_boot(self.client_ip, parts[2], stage='winpe', details='startup.bat requested')
                    profile = next(p for p in profiles() if p['slug'] == parts[2] and p['kind'] == 'windows')
                    lines = ['@echo off', 'echo [OllyPXE] Initializing Windows PE...', 'wpeinit']
                    if profile.get('inject_drivers'):
                        lines += [
                            'echo [OllyPXE] Loading injected drivers...',
                            r'for /r X:\drivers %%I in (*.inf) do drvload "%%I"',
                            'wpeutil InitializeNetwork',
                            'ipconfig /renew >nul 2>&1',
                        ]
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
                        'echo [OllyPXE] Connecting to install share on \\\\' + host_val + '\\isos...',
                        'set RETRY=0',
                        ':map_share',
                        f'net use Z: \\\\{host_val}\\isos /user:guest "" >nul 2>&1',
                        'if not errorlevel 1 goto share_mapped',
                        f'net use Z: \\\\{host_val}\\isos >nul 2>&1',
                        'if not errorlevel 1 goto share_mapped',
                        'set /a RETRY+=1',
                        'if %RETRY% gtr 30 goto map_failed',
                        'echo [OllyPXE] Waiting for install share (attempt %RETRY%/30)...',
                        'ping 127.0.0.1 -n 3 >nul 2>&1',
                        'goto map_share',
                        ':map_failed',
                        'echo [OllyPXE] Failed to map install share. Diagnostic net use output:',
                        f'net use Z: \\\\{host_val}\\isos /user:guest ""',
                        'if errorlevel 1 echo [OllyPXE] Error: Failed to map install share & pause & exit /b 1',
                        ':share_mapped',
                        'echo [OllyPXE] Share mapped successfully as Z:. Starting setup...',
                        f'Z:\\{parts[2]}\\setup.exe',
                        'if errorlevel 1 echo [OllyPXE] Windows Setup exited with error & pause',
                    ]
                    self.reply(200, '\r\n'.join(lines) + '\r\n')
                    return
                if leaf in ('boot/bcd', 'boot/boot.sdi', 'sources/boot.wim'):
                    record_boot(self.client_ip, parts[2], stage='transfer', details=leaf)
                    self.file(windows_dir / parts[2] / leaf)
                    return
            self.send_error(404)
            return

        if path == '/api/status':
            if self.auth():
                with LOCK:
                    boots_copy = list(RECENT_BOOTS)
                self.reply(
                    200,
                    json.dumps({
                        'isos': iso_names(),
                        'library': iso_library(),
                        'profiles': profiles(),
                        'tasks': TASKS,
                        'boots': boots_copy,
                        'boot_events': list_boot_events(100),
                        'server': service_status(),
                        'drivers': driver_package_names(),
                        'auth': {'username': self.user['username'], 'role': self.user['role'], 'bootstrap_active': self.user['bootstrap']},
                    }),
                    'application/json',
                )
            return

        if path == '/api/boots':
            if self.auth():
                self.reply(200, json.dumps(list_boot_events(200)), 'application/json')
            return

        if path in ('/api/boots/logs', '/api/logs/kernel'):
            if self.auth():
                query = parse_qs(urlsplit(self.path).query)
                client_ip = query.get('client_ip', [None])[0] or query.get('ip', [None])[0]
                limit = int(query.get('limit', [500])[0]) if query.get('limit') else 500
                self.reply(200, json.dumps(list_kernel_logs(client_ip=client_ip, limit=limit)), 'application/json')
            return

        if path == '/api/settings':
            if self.auth():
                self.reply(200, json.dumps(load_settings()), 'application/json')
            return

        if path == '/api/users':
            if self.auth() and self.admin():
                self.reply(200, json.dumps({'users': list_users(), 'bootstrap_active': self.user['bootstrap']}), 'application/json')
            return

        if path == '/api/catalog':
            if self.auth():
                self.reply(200, json.dumps(load_catalog()), 'application/json')
            return

        if path in ('/api/drivers/catalog', '/api/driver-catalog'):
            if self.auth():
                self.reply(200, json.dumps(driver_catalog_status()), 'application/json')
            return

        if path == '/':
            if not self.auth(browser=True):
                return
            deployed = {p['filename']: p for p in profiles()}
            for name in iso_names():
                if metadata().get(name, {}).get('scan_version') != SCAN_VERSION:
                    kick_scan(name)
            rows = []
            for name in iso_names():
                p = deployed.get(name)
                state = (support_label(p['kind']) + ' · ' + ('Enabled' if p['enabled'] else 'Disabled')) if p else 'Not deployed'
                arg = html.escape(json.dumps(name), quote=True)
                size = (isos_dir / name).stat().st_size / 1024**3
                win_driver_opt = (
                    f'<div class="win-drivers admin"><label><input type=checkbox class=inject-drivers data-file="{html.escape(name,quote=True)}"> '
                    f'Inject Windows drivers (virtio NIC/storage) into boot.wim on deploy</label></div>'
                ) if is_windows_iso(name, p) else ''
                rows.append(
                    f'<tr data-file="{html.escape(name,quote=True)}"><td><strong>{html.escape(name)}</strong><br><small>{size:.2f} GiB</small>{win_driver_opt}</td>'
                    f'{meta_cell(name)}{boot_cell(name,p)}<td><span class=rowstate data-file="{html.escape(name,quote=True)}"></span>{html.escape(state)}</td>'
                    f'<td class="manage admin"><button onclick="run(\'scan\',{arg})">Scan</button> '
                    f'<button onclick="deployIso({arg})" {"disabled" if p else ""}>Deploy</button> '
                    f'<button onclick="run(\'undeploy\',{arg})" {"" if p else "disabled"}>Undeploy</button> '
                    f'<button onclick="run(\'toggle\',{arg})" {"" if p else "disabled"}>{"Disable" if p and p["enabled"] else "Enable"}</button> '
                    f'<button onclick="renameIso({arg})">Rename</button> '
                    f'<button class=delete onclick="run(\'delete\',{arg})">Delete</button></td></tr>'
                )
            catalog_rows = []
            names = set(iso_names())
            for item in load_catalog():
                badge = 'OS' if item['category'] == 'os' else 'Utility'
                c_fname = item['filename']
                act = '<span class=tag>In library</span>' if c_fname in names else f'<button onclick="downloadCatalog({html.escape(json.dumps(item["url"]), quote=True)},{html.escape(json.dumps(c_fname), quote=True)})">Download</button>'
                catalog_rows.append(f'<tr data-file="{html.escape(c_fname, quote=True)}"><td><strong>{html.escape(item["name"])}</strong><br><small>{html.escape(item["desc"])}</small></td><td><span class=tag>{badge}</span></td><td><code>{html.escape(c_fname)}</code></td><td class=admin>{act}<span class=rowstate data-file="{html.escape(c_fname, quote=True)}"></span></td></tr>')
            driver_catalog_rows = []
            for item in driver_catalog_status():
                c_fname = item['filename']
                vendor = item.get('vendor', 'Vendor')
                act = '<span class=tag>Downloaded</span>' if item.get('downloaded') else f'<button onclick="downloadDriverPack({html.escape(json.dumps(item["url"]), quote=True)},{html.escape(json.dumps(c_fname), quote=True)})">Download</button>'
                driver_catalog_rows.append(f'<tr data-file="{html.escape(c_fname, quote=True)}"><td><strong>{html.escape(item["name"])}</strong><br><small>{html.escape(item["desc"])}</small></td><td><span class=tag>{html.escape(vendor)}</span></td><td><code>{html.escape(c_fname)}</code></td><td class=admin>{act}<span class=rowstate data-file="{html.escape(c_fname, quote=True)}"></span></td></tr>')
            with LOCK:
                csrf = html.escape(SESSIONS.get(getattr(self, 'session_token', None), {}).get('csrf', ''), quote=True)
            rows_html = ''.join(rows) or '<tr><td colspan=5>No ISOs yet. <a href="#upload">Upload one</a> or pick one from the <a href="#catalog">Catalog</a>.</td></tr>'
            page = web.render_index(rows_html, ''.join(catalog_rows), ''.join(driver_catalog_rows))
            if getattr(self, 'cookie_auth', False):
                page = page.replace('<form method=post action=/logout>', f'<form method=post action=/logout><input type=hidden name=csrf value="{csrf}">')
            if getattr(self, 'user', {}).get('role', 'admin') != 'admin':
                page = page.replace('</style>', '.admin{display:none!important}</style>', 1)
            self.reply(200, page, 'text/html; charset=utf-8')
            return

        self.send_error(404)

    def do_POST(self):
        path = urlsplit(self.path).path
        if path == '/login':
            length = self.body_length(4096, allow_empty=False)
            if length is None:
                return
            ip = self.client_ip
            now = time.time()
            cutoff = now - LOGIN_RATE_LIMIT_WINDOW
            form = parse_qs(self.rfile.read(length).decode('utf-8', 'replace'), keep_blank_values=True)
            username = form.get('username', [''])[0]
            password = form.get('password', [''])[0]
            key = (ip, username)
            with LOCK:
                stale = [k for k, v in LOGIN_ATTEMPTS.items() if v['time'] < cutoff]
                for k in stale:
                    LOGIN_ATTEMPTS.pop(k, None)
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
            if not self.auth():
                return
            length = self.body_length(4096, allow_empty=True)
            if length is None:
                return
            form = parse_qs(self.rfile.read(length).decode('utf-8', 'replace'), keep_blank_values=True) if length else {}
            if not self.csrf(form.get('csrf', [''])[0]):
                return
            with LOCK:
                SESSIONS.pop(self.session_token, None)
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
            if not self.auth() or not self.csrf():
                return
            length = self.body_length(4096, allow_empty=False)
            if length is None:
                return
            try:
                body = json.loads(self.rfile.read(length))
                if body.get('new_password') != body.get('confirm_password'):
                    raise ValueError('New passwords do not match')
                if not valid_password(body.get('new_password')):
                    raise ValueError('Password must be 12-256 bytes')
                change_own_password(self.user['username'], body.get('current_password'), body['new_password'])
                event('Account password changed', self.user['username'])
                self.reply(200, json.dumps({'username': self.user['username']}), 'application/json')
            except (ValueError, KeyError, TypeError) as exc:
                self.reply(400, json.dumps({'error': str(exc)}), 'application/json')
            return

        if path in ('/api/boots/log', '/api/log'):
            length = self.body_length(65536, allow_empty=False)
            if length is None:
                return
            body = self.rfile.read(length).decode('utf-8', 'replace').strip()
            if body:
                record_kernel_log(self.client_ip, body)
            self.reply(200, json.dumps({'status': 'ok'}), 'application/json')
            return

        if not self.auth() or not self.admin() or not self.csrf():
            return

        if path in ('/api/catalog/refresh', '/api/catalog'):
            threading.Thread(target=refresh_catalog, daemon=True).start()
            self.reply(200, json.dumps({'ok': True, 'message': 'Catalog refresh started'}), 'application/json')
            return

        if path == '/api/settings':
            length = self.body_length(4096, allow_empty=False)
            if length is None:
                return
            try:
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise TypeError('settings must be an object')
                settings = load_settings()
                if 'mode_timeout_ms' in body and 'mode_timeout_sec' not in body:
                    body['mode_timeout_sec'] = int(body['mode_timeout_ms']) // 1000
                if 'menu_timeout_ms' in body and 'menu_timeout_sec' not in body:
                    body['menu_timeout_sec'] = int(body['menu_timeout_ms']) // 1000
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
                        if value not in ('mode-1080p', 'mode-low', 'mode-text'):
                            raise ValueError('default mode must be one of: mode-1080p, mode-low, mode-text')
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
            if length is None:
                return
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
            if length is None:
                return
            try:
                body = json.loads(self.rfile.read(length)) if length else {}
                if action == 'password':
                    change_password(username, body.get('password'))
                elif action == 'enabled':
                    if not isinstance(body.get('enabled'), bool):
                        raise ValueError('enabled must be boolean')
                    set_user_enabled(username, body['enabled'])
                else:
                    delete_user(username)
                event('Admin user ' + action, username)
                self.reply(200, json.dumps({'username': username, 'action': action}), 'application/json')
            except (ValueError, KeyError) as exc:
                self.reply(400, json.dumps({'error': str(exc)}), 'application/json')
            return

        if path.startswith('/api/service/'):
            action = path.rsplit('/', 1)[1]
            if action not in ('start', 'stop', 'restart'):
                self.send_error(404)
                return
            result = _systemctl('--no-block', action, 'olly-pxe')
            if result is None:
                self.reply(501, json.dumps({'error': 'Service control unavailable (container has no systemd)'}), 'application/json')
            elif result.returncode:
                self.reply(500, json.dumps({'error': result.stderr[-300:]}), 'application/json')
            else:
                event(f'Service {action} requested')
                self.reply(202, json.dumps({'action': action}), 'application/json')
            return

        if path == '/api/fetch':
            length = self.body_length(4096, allow_empty=False)
            if length is None:
                return
            try:
                body = json.loads(self.rfile.read(length))
                url = str(body.get('url', '')).strip()
                name = validate_fetch_url(url, body.get('filename') or None)
                with LOCK:
                    if TASKS.get(name, {}).get('state') == 'working':
                        raise ValueError('Fetch or task already running for this ISO')
                    TASKS[name] = {'state': 'working', 'message': 'Starting download...', 'progress': 0}
                threading.Thread(target=fetch_worker, args=(url, name), daemon=True).start()
                self.reply(202, json.dumps({'filename': name}), 'application/json')
            except (ValueError, KeyError) as exc:
                event('URL fetch failed: ' + str(exc)[:200])
                self.reply(400, json.dumps({'error': str(exc)}), 'application/json')
            except Exception as exc:  # noqa: BLE001
                event('URL fetch failed: ' + str(exc)[:200])
                self.reply(502, json.dumps({'error': str(exc)[:200]}), 'application/json')
            return

        if path == '/api/drivers/fetch':
            length = self.body_length(4096, allow_empty=False)
            if length is None:
                return
            try:
                body = json.loads(self.rfile.read(length))
                url = str(body.get('url', '')).strip()
                name = validate_driver_fetch_url(url, body.get('filename') or None)
                with LOCK:
                    if TASKS.get(name, {}).get('state') == 'working':
                        raise ValueError('Fetch or task already running for this driver package')
                    TASKS[name] = {'state': 'working', 'message': 'Starting download...', 'progress': 0}
                threading.Thread(target=fetch_driver_worker, args=(url, name), daemon=True).start()
                self.reply(202, json.dumps({'filename': name}), 'application/json')
            except (ValueError, KeyError) as exc:
                event('Driver fetch failed: ' + str(exc)[:200])
                self.reply(400, json.dumps({'error': str(exc)}), 'application/json')
            except Exception as exc:  # noqa: BLE001
                event('Driver fetch failed: ' + str(exc)[:200])
                self.reply(502, json.dumps({'error': str(exc)[:200]}), 'application/json')
            return

        match = re.fullmatch(r'/api/drivers/([A-Za-z0-9._-]{1,200})/delete', path)
        if match:
            try:
                delete_driver_package(match.group(1))
                event('Driver package deleted', match.group(1))
                self.reply(200, json.dumps({'deleted': match.group(1)}), 'application/json')
            except ValueError as exc:
                self.reply(400, json.dumps({'error': str(exc)}), 'application/json')
            return

        if path not in ('/api/deploy', '/api/undeploy', '/api/import', '/api/unimport', '/api/toggle', '/api/delete', '/api/rename', '/api/scan'):
            self.send_error(404)
            return

        length = self.body_length(4096, allow_empty=False)
        if length is None:
            return
        try:
            body = json.loads(self.rfile.read(length))
            filename = body['filename']
            if filename not in iso_names():
                raise ValueError('Unknown ISO')
            if path in ('/api/deploy', '/api/import'):
                with LOCK:
                    if TASKS.get(filename, {}).get('state') == 'working':
                        raise ValueError('Deploy already running')
                    TASKS[filename] = {'state': 'working'}
                threading.Thread(target=deploy_worker, args=(filename, bool(body.get('inject_drivers'))), daemon=True).start()
                self.reply(202, json.dumps(TASKS[filename]), 'application/json')
            elif path == '/api/scan':
                event('Scan requested', filename)
                kick_scan(filename, force=True)
                self.reply(202, json.dumps(TASKS[filename]), 'application/json')
            elif path == '/api/toggle':
                with LOCK:
                    items = profiles()
                    p = next((p for p in items if p['filename'] == filename), None)
                    if not p:
                        raise ValueError('ISO not deployed')
                    p['enabled'] = not p['enabled']
                    save(items)
                event('Boot entry ' + ('enabled' if p['enabled'] else 'disabled'), filename)
                self.reply(200, json.dumps(p), 'application/json')
            elif path in ('/api/undeploy', '/api/unimport'):
                undeploy_iso(filename)
                self.reply(200, json.dumps({'undeployed': filename, 'unimported': filename}), 'application/json')
            elif path == '/api/delete':
                with LOCK:
                    if TASKS.get(filename, {}).get('state') == 'working':
                        raise ValueError('Task already running for this ISO')
                    TASKS[filename] = {'state': 'working', 'message': 'Deleting...', 'progress': 10}
                threading.Thread(target=delete_worker, args=(filename,), daemon=True).start()
                self.reply(202, json.dumps(TASKS[filename]), 'application/json')
            else:
                rename_iso(filename, body.get('new_name', ''))
                self.reply(200, json.dumps({'renamed': filename}), 'application/json')
        except (ValueError, KeyError) as exc:
            event('Request ' + path + ' failed: ' + str(exc)[:200])
            self.reply(400, json.dumps({'error': str(exc)}), 'application/json')

    def do_PUT(self):
        if not self.auth() or not self.admin() or not self.csrf():
            return
        path = unquote(urlsplit(self.path).path)
        if path.startswith('/api/drivers/'):
            name = path[len('/api/drivers/'):]
            if not name.lower().endswith('.zip') or not NAME.fullmatch(name):
                self.send_error(400)
                return
            length = self.body_length(256 * 1024 * 1024, allow_empty=False)
            if length is None:
                return
            try:
                stem = upload_driver_zip(name, self.rfile.read(length))
                event('Driver package uploaded', stem)
                self.reply(201, json.dumps({'package': stem}), 'application/json')
            except (ValueError, zipfile.BadZipFile) as exc:
                self.reply(400, json.dumps({'error': str(exc)}), 'application/json')
            return

        name = path[10:] if path.startswith('/api/isos/') else ''
        if not NAME.fullmatch(name) or not name.lower().endswith('.iso'):
            self.send_error(400)
            return
        length = self.body_length(30 * 1024**3, allow_empty=False)
        if length is None:
            return
        target = tasks.ISOS / name
        if target.exists():
            self.reply(409, 'File already exists: ' + name)
            return
        temp = tasks.ISOS / (name + '.uploading')
        try:
            with temp.open('wb') as out:
                remaining = length
                while remaining:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    out.write(chunk)
                    remaining -= len(chunk)
            if remaining:
                self.send_error(400, 'Incomplete upload')
                return
            temp.replace(target)
            event('Upload complete', name)
            kick_scan(name)
            self.reply(201, json.dumps({'filename': name}), 'application/json')
        finally:
            temp.unlink(missing_ok=True)
