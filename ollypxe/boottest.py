"""Boot tests: boot a machine, or a disposable virtual machine, through one installer and report what happened.

How it works
------------
A test arms a one-shot rule: the first client that fetches `/boot.ipxe` and matches the test's target skips the
menu and boots straight into the chosen profile. Every request that client then makes (the installer script, the
kernel, the initrd, the ISO, the Windows setup scripts, early kernel messages) is recorded against the test, and a
verdict is reached from that evidence. Nothing else on the network is affected: other clients still see the menu.

Evidence, strongest last:
  * the client found OllyPXE and was handed the installer's boot script,
  * it downloaded the boot files (for Windows, also the setup scripts),
  * the guest is running: its screen showed the installer or live system (screenshots + OCR, when the VM provider
    offers them and `tesseract` is installed) or it sent kernel messages back.
Without a screen the best a test can prove is that every boot file was delivered; the result says so.
"""
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

from ollypxe import config, db, tasks, vmprovider

LOG = logging.getLogger('olly-pxe')

POLL_SECONDS = 2.0
SETTLE_SECONDS = 20.0       # no new requests for this long after the boot files arrived: the delivery is complete
CONFIRM_SECONDS = 180.0     # how long a readable screen gets to confirm the guest started before delivery alone is the verdict
SCREENSHOT_SECONDS = 4.0
OCR_SECONDS = 10.0
DEFAULT_TIMEOUT = 600
MAX_RUNTIME = 2 * 3600      # default time an interactive machine may run before it is stopped automatically (adjustable)
FRAME_MIN_INTERVAL = 0.2    # live console frames are rendered at most this often
MIN_TIMEOUT, MAX_TIMEOUT = 60, 3600
HISTORY_LIMIT = 30
EVENT_LIMIT = 400
FINISHED = ('passed', 'failed', 'cancelled', 'error')

# What an installer or live system prints once it is really running, by boot adapter (lower case).
EXPECTED_TEXT = {
    'linux-casper': ('ubuntu', 'casper', 'mint', 'subiquity', 'systemd', 'welcome'),
    'dracut-cifs': ('fedora', 'bazzite', 'dracut', 'systemd', 'welcome'),
    'debian-installer': ('debian', 'installer', 'language', 'hostname'),
    'archiso': ('arch', 'systemd', 'cachyos', 'archiso', 'calamares'),
    'archiso-nbd': ('arch', 'systemd', 'cachyos', 'archiso', 'calamares'),
    'windows': ('windows', 'setup', 'share mapped', 'drvload'),
    'pve-native': ('proxmox', 'starting proxmox installation', 'virtual environment'),
    'pbs-native': ('proxmox', 'backup server'),
    'clonezilla-live': ('clonezilla', 'nchc', 'drbl'),
}
FATAL_TEXT = ('kernel panic', 'dracut emergency shell', 'emergency shell', 'not syncing')
# Everything iPXE itself prints (its banner, the NIC and DHCP lines, the URLs it fetches). It names the distribution long
# before anything has booted, and OCR garbles it ("nttp", "bootf iles"), so lines are recognised by their shape and all
# discarded: only what is left can be the guest.
IPXE_LINE = re.compile(
    r'tt[pq]s?:|://|:1\d{4}|\.\.\.|\.ipx|bootf\s*iles|\.\s*ok\s*$|ipxe|net\d:|configuring|undi\b|pxe|tftp|next server|filename:|features:|link:up|free base memory|initialising'
)
# What a kernel or initramfs prints that iPXE never does.
GUEST_TEXT = ('linux version', 'run /init', 'initramfs', 'kernel command line', 'starting systemd', 'systemd[1]', 'loading, please wait', 'login:', 'booting the kernel')

_LOCK = threading.RLock()
TESTS = {}      # id -> BootTest, newest last
_ACTIVE = None  # id of the test that is waiting for or running a client
_LOADED = False


def history_file():
    return tasks.ROOT / 'boot-tests.json'


class BootTest:
    def __init__(self, profile, provider, firmware, target, memory, cpus, timeout, user, interactive=False, disk_gb=0, network='isolated', boot_order='network-only', max_runtime=MAX_RUNTIME):
        self.id = uuid.uuid4().hex[:12]
        self.slug = profile['slug']
        self.title = profile.get('title') or profile.get('name') or profile.get('filename') or profile['slug']
        self.kind = profile.get('kind', '')
        self.provider = provider
        self.firmware = firmware
        self.target = target            # {'type': 'ip'|'next'|'local', 'ips': [...]}
        self.memory, self.cpus, self.timeout = memory, cpus, timeout
        self.user = user
        self.interactive = interactive
        self.disk_gb, self.network, self.boot_order, self.max_runtime = disk_gb, network, boot_order, max_runtime
        self.verdict = None             # interactive runs: the boot check's result, while the machine keeps running
        self.machine = None             # the provider object, for console input
        self.frame_at = 0.0
        self.state = 'starting'
        self.message = 'Starting'
        self.created_at = time.time()
        self.started_at = None
        self.ended_at = None
        self.claimed_ip = None
        self.events = []
        self.guest_seen = False
        self.last_event_at = None
        self.screen = None              # latest PNG bytes
        self.screen_at = None
        self.screen_text = ''
        self.level = None               # 'delivered' | 'booted'
        self.cancel = threading.Event()

    def milestones(self):
        stages = [e['stage'] for e in self.events]
        transfers = [e for e in self.events if e['stage'] == 'transfer']
        needs_setup_scripts = self.kind == 'windows'
        return [
            {'key': 'chain', 'text': 'Client found OllyPXE and asked for its boot script', 'done': bool(self.claimed_ip)},
            {'key': 'select', 'text': 'Installer boot script served', 'done': 'select' in stages},
            {'key': 'files', 'text': f'Boot files downloaded ({len(transfers)} requests)', 'done': bool(transfers)},
            *([{'key': 'winpe', 'text': 'Windows setup scripts requested', 'done': 'winpe' in stages}] if needs_setup_scripts else []),
            {'key': 'guest', 'text': 'Guest is running (screen or kernel messages)', 'done': self.guest_seen},
        ]

    def required_done(self):
        return all(m['done'] for m in self.milestones() if m['key'] != 'guest')

    def summary(self, detail=False):
        data = {
            'id': self.id, 'slug': self.slug, 'title': self.title, 'kind': self.kind, 'provider': self.provider,
            'firmware': self.firmware, 'state': self.state, 'message': self.message, 'level': self.level,
            'created_at': self.created_at, 'started_at': self.started_at, 'ended_at': self.ended_at,
            'client_ip': self.claimed_ip, 'user': self.user, 'timeout': self.timeout, 'memory': self.memory,
            'target': self.target['type'] if self.target else None, 'interactive': self.interactive, 'verdict': self.verdict,
            'settings': {'memory': self.memory, 'cpus': self.cpus, 'disk_gb': self.disk_gb, 'network': self.network, 'boot_order': self.boot_order, 'max_minutes': round(self.max_runtime / 60)},
            'milestones': self.milestones(), 'has_screen': self.screen is not None,
        }
        if detail:
            data.update(events=list(self.events), screen_text=self.screen_text[-1500:], screen_at=self.screen_at)
        return data


# --- persistence ---------------------------------------------------------------------------------------------

def _load():
    global _LOADED
    if _LOADED:
        return
    _LOADED = True
    try:
        for item in json.loads(history_file().read_text(encoding='utf-8')):
            test = BootTest({'slug': item['slug'], 'title': item['title'], 'kind': item.get('kind', '')}, item['provider'], item['firmware'], None, item.get('memory', 0), 0, item.get('timeout', 0), item.get('user'))
            test.__dict__.update({k: item.get(k) for k in ('state', 'message', 'level', 'created_at', 'started_at', 'ended_at', 'verdict')}, id=item['id'], claimed_ip=item.get('client_ip'), interactive=bool(item.get('interactive')))
            test.events = item.get('events', [])
            test.guest_seen = bool(item.get('guest_seen'))
            test.screen_text = item.get('screen_text', '')
            TESTS[test.id] = test
    except (OSError, ValueError, KeyError, TypeError):
        pass


def _save():
    finished = [t for t in TESTS.values() if t.state in FINISHED][-HISTORY_LIMIT:]
    payload = [{**t.summary(detail=True), 'guest_seen': t.guest_seen} for t in finished]
    for item in payload:
        item.pop('milestones', None)
    try:
        temporary = history_file().with_suffix('.tmp')
        temporary.write_text(json.dumps(payload), encoding='utf-8')
        os.replace(temporary, history_file())
    except OSError as exc:
        LOG.warning('Could not save boot test history: %s', exc)


def _trim():
    finished = [t.id for t in TESTS.values() if t.state in FINISHED]
    for old in finished[:-HISTORY_LIMIT]:
        TESTS.pop(old, None)


# --- client matching (called from the HTTP handlers) -----------------------------------------------------------

def _active_test():
    test = TESTS.get(_ACTIVE) if _ACTIVE else None
    return test if test and test.state not in FINISHED else None


def script_override(client_ip):
    """The script that replaces /boot.ipxe for a client that belongs to the waiting test, else None. Claims the client."""
    with _LOCK:
        test = _active_test()
        if not test or test.state not in ('waiting', 'running'):
            return None
        if test.claimed_ip is None:
            ips = test.target['ips']
            if test.target['type'] != 'next' and client_ip not in ips:
                return None
            test.claimed_ip = client_ip
            test.state = 'running'
            test.message = 'Client connected; booting ' + test.title
            test.last_event_at = time.time()
            LOG.info('[BootTest %s] claimed client %s for %s', test.id, client_ip, test.slug)
        elif test.claimed_ip != client_ip:
            return None
        host = vmprovider.GUEST_HOST if test.target['type'] == 'local' else config.HOST
        return f'#!ipxe\nchain http://{host}:{config.PORT}/boot/{test.slug}.ipxe || exit\n'


def guest_host(client_ip):
    """The server address a test virtual machine must use (its network cannot route the real one), else None."""
    with _LOCK:
        test = _active_test()
        if test and test.claimed_ip == client_ip and test.target['type'] == 'local':
            return vmprovider.GUEST_HOST
    return None


def allows(client_ip, slug):
    """True for the test's own client asking for its profile, even if the profile is not enabled in the menu."""
    with _LOCK:
        test = _active_test()
        return bool(test and test.claimed_ip == client_ip and test.slug == slug)


def observe(client_ip, label, stage, details):
    with _LOCK:
        test = _active_test()
        if not test or test.claimed_ip != client_ip:
            return
        now = time.time()
        test.last_event_at = now
        if len(test.events) < EVENT_LIMIT:
            test.events.append({'t': round(now - (test.started_at or now), 1), 'stage': stage, 'label': label, 'details': details})


def observe_kernel_log(client_ip, message):
    with _LOCK:
        test = _active_test()
        if test and test.claimed_ip == client_ip and message.strip():
            test.guest_seen = True
            if len(test.events) < EVENT_LIMIT:
                test.events.append({'t': round(time.time() - (test.started_at or time.time()), 1), 'stage': 'kernel-log', 'label': 'Kernel message', 'details': message.strip()[:200]})


db.BOOT_OBSERVERS.append(observe)
db.KERNEL_OBSERVERS.append(observe_kernel_log)


# --- starting, cancelling, listing -----------------------------------------------------------------------------

def _profile(slug):
    profile = next((p for p in tasks.profiles() if p.get('slug') == slug), None)
    if not profile:
        raise ValueError('Unknown installer')
    return profile


def start(slug, provider_name, firmware, client_ip=None, memory=None, cpus=None, timeout=None, user=None, interactive=False,
          disk_gb=None, network=None, boot_order=None, max_minutes=None):
    """Validate a request, create the test and run it in a daemon thread. Raises ValueError with a message safe to show."""
    global _ACTIVE
    _load()
    profile = _profile(slug)
    provider = vmprovider.make_provider(provider_name)
    if provider is None:
        raise ValueError('Unknown test method')
    if interactive and not provider.manages_vm:
        raise ValueError('Only a virtual machine created here can be used interactively')
    if firmware not in ('uefi', 'bios'):
        raise ValueError('Firmware must be uefi or bios')
    ok, reason = provider.available()
    if not ok:
        raise ValueError(reason)
    limits = vmprovider.limits()
    timeout = _clamp(timeout, DEFAULT_TIMEOUT, MIN_TIMEOUT, MAX_TIMEOUT, 'Timeout')
    cpus = _clamp(cpus, vmprovider.DEFAULTS['cpus'], *limits['cpus'], 'CPUs')
    memory = _clamp(memory, vmprovider.default_memory(profile), *limits['memory'], 'Memory')
    disk_gb = _clamp(disk_gb, vmprovider.default_disk_gb(profile), *limits['disk_gb'], 'Disk size')
    max_runtime = _clamp(max_minutes, round(MAX_RUNTIME / 60), *limits['max_minutes'], 'Run time') * 60
    network = network or vmprovider.DEFAULTS['network']
    if network not in ('isolated', 'open'):
        raise ValueError('Network must be isolated or open')
    boot_order = boot_order or ('disk-first' if interactive else 'network-only')
    if boot_order not in ('disk-first', 'network-only'):
        raise ValueError('Boot order must be disk-first or network-only')
    if provider.manages_vm:
        target = {'type': 'local', 'ips': sorted(vmprovider.local_addresses())}
    elif client_ip:
        target = {'type': 'ip', 'ips': [_valid_ip(client_ip)]}
    else:
        target = {'type': 'next', 'ips': []}
    with _LOCK:
        if _active_test():
            raise ValueError('Another boot test is already running; wait for it or cancel it')
        test = BootTest(profile, provider_name, firmware, target, memory, cpus, timeout, user, interactive, disk_gb, network, boot_order, max_runtime)
        TESTS[test.id] = test
        _ACTIVE = test.id
        _trim()
    test.machine = provider
    threading.Thread(target=_run, args=(test, provider), name='boottest-' + test.id, daemon=True).start()
    return test


# --- the console of an interactive machine ----------------------------------------------------------------------

def _live(test_id):
    test = TESTS.get(test_id)
    if not test or not test.interactive or test.state in FINISHED or test.machine is None:
        raise ValueError('That virtual machine is not running')
    return test


def console_frame(test_id):
    """The newest screen of a test as PNG bytes, rendered fresh for a running interactive machine."""
    test = TESTS.get(test_id)
    if not test:
        return None
    if test.interactive and test.state not in FINISHED and test.machine is not None and time.time() - test.frame_at >= FRAME_MIN_INTERVAL:
        png = test.machine.screenshot(fast=True)
        with _LOCK:
            test.frame_at = time.time()
            if png:
                test.screen, test.screen_at = png, test.frame_at
    return test.screen


def console_input(test_id, events):
    _live(test_id).machine.input(events)


def console_power(test_id, action):
    _live(test_id).machine.power(action)


def cancel(test_id):
    with _LOCK:
        test = TESTS.get(test_id)
        if not test:
            raise ValueError('Unknown test')
        test.cancel.set()
    return test


def stop_all():
    with _LOCK:
        test = _active_test()
    if test:
        test.cancel.set()


def get(test_id):
    _load()
    return TESTS.get(test_id)


def listing():
    _load()
    with _LOCK:
        return [t.summary() for t in reversed(list(TESTS.values()))]


def _clamp(value, default, low, high, name):
    if value in (None, ''):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f'{name} must be a number') from None
    if not low <= number <= high:
        raise ValueError(f'{name} must be between {low} and {high}')
    return number


def _valid_ip(text):
    import ipaddress
    try:
        return str(ipaddress.ip_address(str(text).strip()))
    except ValueError:
        raise ValueError('Client address must be an IP address such as 192.0.2.50') from None


# --- the worker --------------------------------------------------------------------------------------------------

def expected_words(test):
    words = set(EXPECTED_TEXT.get(test.kind, ())) | set(GUEST_TEXT)
    words.update(w for w in re.findall(r'[a-z]{4,}', test.title.lower()) if w not in ('live', 'desktop', 'server', 'edition', 'install', 'installer', 'netinst'))
    return words


def guest_text(ocr_text):
    """The screen with iPXE's own lines removed."""
    return '\n'.join(line for line in ocr_text.lower().splitlines() if not IPXE_LINE.search(line))


def ocr(png):
    """Text on a screenshot via tesseract, or '' when it is not installed or fails."""
    binary = shutil.which('tesseract')
    if not binary:
        return ''
    with tempfile.TemporaryDirectory(prefix='olly-pxe-ocr-') as directory:
        path = Path(directory) / 'screen.png'
        path.write_bytes(png)
        try:
            result = subprocess.run([binary, str(path), 'stdout'], capture_output=True, text=True, timeout=30, check=False)  # noqa: S603  # nosec B603
        except (OSError, subprocess.SubprocessError):
            return ''
    return result.stdout


def ocr_available():
    return shutil.which('tesseract') is not None


def _finish(test, state, message, level=None):
    global _ACTIVE
    with _LOCK:
        if test.state in FINISHED:
            return
        test.state, test.message, test.level = state, message, level or test.level
        test.ended_at = time.time()
        _save()
        if _ACTIVE == test.id:
            _ACTIVE = None
    LOG.info('[BootTest %s] %s: %s', test.id, state, message)


def _verdict(test, provider, timed_out):
    """(state, message, level) once the evidence is decisive, else None."""
    if test.guest_seen and test.required_done():
        return 'passed', 'The guest started: ' + ('its screen shows the installer.' if test.screen_text else 'it reported in.'), 'booted'
    if test.screen_text and any(f in guest_text(test.screen_text) for f in FATAL_TEXT):
        return 'failed', 'The guest reported a fatal error (see the screenshot).', None
    if test.required_done():
        can_confirm = provider.screenshots and ocr_available()
        quiet_for = time.time() - (test.last_event_at or time.time())
        if not can_confirm and quiet_for >= SETTLE_SECONDS:
            return 'passed', 'Every boot file was delivered. The guest itself could not be observed (no screen text check available).', 'delivered'
        if can_confirm and (quiet_for >= CONFIRM_SECONDS or timed_out):
            # Server evidence is the verdict; a screen we cannot read (many kernels print nothing to the display) only
            # means the guest could not be confirmed, not that the boot failed.
            return 'passed', 'Every boot file was delivered. The installer screen was not recognised, so the guest start is unconfirmed (see the screenshot).', 'delivered'
        if timed_out:
            return 'passed', 'Every boot file was delivered. The guest itself could not be observed.', 'delivered'
    if timed_out:
        missing = [m['text'] for m in test.milestones() if not m['done'] and m['key'] != 'guest']
        waiting = 'No client contacted OllyPXE.' if not test.claimed_ip else 'Stopped at: ' + (missing[0] if missing else 'unknown step') + '.'
        return 'failed', f'Timed out after {test.timeout}s. {waiting}', None
    return None


def _end_interactive(test, reason):
    """An interactive machine ended: the boot check's verdict, if it reached one, is the result."""
    verdict = test.verdict
    message = f"{verdict['message']} {reason}" if verdict else reason
    _finish(test, verdict['state'] if verdict else 'cancelled', message, verdict['level'] if verdict else None)


def _run(test, provider):
    try:
        with _LOCK:
            test.started_at = time.time()
            test.message = 'Preparing'
        provider.start(test)
        with _LOCK:
            test.state = 'waiting'
            test.message = provider.waiting_message(test)
        last_shot = last_ocr = 0.0
        while True:
            if test.cancel.wait(POLL_SECONDS):
                if test.interactive:
                    _end_interactive(test, 'The virtual machine was stopped.')
                else:
                    _finish(test, 'cancelled', 'Cancelled')
                return
            now = time.time()
            if not provider.alive():
                if test.interactive:
                    _end_interactive(test, 'The virtual machine shut down.')
                    return
                verdict = _verdict(test, provider, timed_out=True) if test.required_done() else None
                _finish(test, *(verdict or ('failed', 'The virtual machine stopped before the boot finished.', None)))
                return
            if provider.screenshots and now - last_shot >= SCREENSHOT_SECONDS:
                last_shot = now
                png = provider.screenshot()
                if png:
                    with _LOCK:
                        test.screen, test.screen_at = png, now
                    if ocr_available() and now - last_ocr >= OCR_SECONDS and test.claimed_ip:
                        last_ocr = now
                        text = ocr(png)
                        with _LOCK:
                            test.screen_text = text
                            if any(w in guest_text(text) for w in expected_words(test)):
                                test.guest_seen = True
            verdict = None if (test.interactive and test.verdict and test.verdict['state'] == 'passed') else _verdict(test, provider, timed_out=now - test.started_at >= test.timeout)
            if test.interactive:
                if verdict and (test.verdict is None or verdict[0] == 'passed'):
                    with _LOCK:
                        test.verdict = {'state': verdict[0], 'message': verdict[1], 'level': verdict[2]}
                        test.level = verdict[2]
                        test.message = verdict[1] + ' The virtual machine is still running.'
                if now - test.started_at >= test.max_runtime:
                    _end_interactive(test, 'Stopped automatically after its time limit.')
                    return
                continue
            if verdict:
                _finish(test, *verdict)
                return
    except ValueError as exc:
        _finish(test, 'error', str(exc))
    except Exception as exc:  # the worker must always release the VM and the single-test slot
        LOG.exception('Boot test %s crashed', test.id)
        _finish(test, 'error', f'Unexpected error: {exc}')
    finally:
        try:
            provider.stop()
        except Exception:
            LOG.exception('Boot test %s: could not stop the virtual machine', test.id)
        _finish(test, 'error', 'Ended unexpectedly')
