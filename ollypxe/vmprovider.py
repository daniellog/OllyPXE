"""Where a boot test's machine comes from.

`manual`  nothing is created: OllyPXE waits for a machine you power on (a real computer or any VM).
`qemu`    OllyPXE creates a disposable virtual machine with QEMU on the machine it runs on and boots it over a
          private virtual network that reaches this server. It works anywhere QEMU is installed, whatever the
          host is (a Proxmox container, Unraid, a Linux box, a Docker container); KVM makes it fast.

A provider is small on purpose so others (Proxmox API, libvirt, Hyper-V, VirtualBox) can be added later:
available(), start(test), alive(), screenshot(), stop(), plus the `manages_vm` and `screenshots` flags.
"""
import json
import logging
import os
import pwd
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from pathlib import Path

from ollypxe import config, services, tasks, vmforward

LOG = logging.getLogger('olly-pxe')

MEMORY_MB = {'windows': 4096, 'pve-native': 8192, 'pbs-native': 4096}
DEFAULT_MEMORY_MB = 2048
FIRST_STAGE = {'uefi': 'ipxe.efi', 'bios': 'undionly.kpxe'}
GUEST_HOST = '10.0.2.100'   # where the test machine finds this server: a forwarded address on its private network
GIB = 1024**3
DEFAULTS = {'cpus': 2, 'network': 'isolated', 'boot_order': 'disk-first', 'max_minutes': 120}
OVMF_CANDIDATES = [  # (code, vars)
    ('/usr/share/OVMF/OVMF_CODE_4M.fd', '/usr/share/OVMF/OVMF_VARS_4M.fd'),
    ('/usr/share/OVMF/OVMF_CODE.fd', '/usr/share/OVMF/OVMF_VARS.fd'),
    ('/usr/share/edk2/ovmf/OVMF_CODE.fd', '/usr/share/edk2/ovmf/OVMF_VARS.fd'),
    ('/usr/share/edk2-ovmf/x64/OVMF_CODE.fd', '/usr/share/edk2-ovmf/x64/OVMF_VARS.fd'),
    ('/usr/share/qemu/edk2-x86_64-code.fd', '/usr/share/qemu/edk2-i386-vars.fd'),
]
SCRATCH_PROCESS_LIMIT = 512  # threads and processes the sandbox user may have (QEMU is multi-threaded)


def limits():
    """The bounds the advanced options are held to: (low, high) for each."""
    return {'memory': (512, 16384), 'cpus': (1, max(1, min(8, os.cpu_count() or 2))), 'disk_gb': (8, 256), 'max_minutes': (5, 480)}


def default_disk_gb(profile):
    return 64 if profile.get('kind') == 'windows' else 32


# Browser KeyboardEvent.code -> QEMU qcode. Only these are ever sent to QEMU.
KEYS = {
    **{f'Key{c.upper()}': c for c in 'abcdefghijklmnopqrstuvwxyz'},
    **{f'Digit{n}': str(n) for n in range(10)},
    **{f'F{n}': f'f{n}' for n in range(1, 13)},
    **{f'Numpad{n}': f'kp_{n}' for n in range(10)},
    'Enter': 'ret', 'NumpadEnter': 'kp_enter', 'Escape': 'esc', 'Backspace': 'backspace', 'Tab': 'tab', 'Space': 'spc',
    'ShiftLeft': 'shift', 'ShiftRight': 'shift_r', 'ControlLeft': 'ctrl', 'ControlRight': 'ctrl_r', 'AltLeft': 'alt', 'AltRight': 'alt_r',
    'MetaLeft': 'meta_l', 'MetaRight': 'meta_r', 'CapsLock': 'caps_lock', 'NumLock': 'num_lock', 'ScrollLock': 'scroll_lock',
    'ArrowUp': 'up', 'ArrowDown': 'down', 'ArrowLeft': 'left', 'ArrowRight': 'right',
    'Delete': 'delete', 'Insert': 'insert', 'Home': 'home', 'End': 'end', 'PageUp': 'pgup', 'PageDown': 'pgdn',
    'Minus': 'minus', 'Equal': 'equal', 'BracketLeft': 'bracket_left', 'BracketRight': 'bracket_right', 'Backslash': 'backslash',
    'Semicolon': 'semicolon', 'Quote': 'apostrophe', 'Backquote': 'grave_accent', 'Comma': 'comma', 'Period': 'dot', 'Slash': 'slash',
    'NumpadAdd': 'kp_add', 'NumpadSubtract': 'kp_subtract', 'NumpadMultiply': 'kp_multiply', 'NumpadDivide': 'kp_divide', 'NumpadDecimal': 'kp_decimal',
    'ContextMenu': 'menu', 'PrintScreen': 'print', 'Pause': 'pause',
}
BUTTONS = {'left': 'left', 'middle': 'middle', 'right': 'right'}
INPUT_EVENT_LIMIT = 64
POINTER_RANGE = 0x7FFF


def qmp_input_events(events):
    """Translate console events from the browser into QMP input-send-event entries; raises ValueError on anything unknown."""
    if not isinstance(events, list) or len(events) > INPUT_EVENT_LIMIT:
        raise ValueError(f'Send at most {INPUT_EVENT_LIMIT} input events at a time')
    out = []
    for event in events:
        if not isinstance(event, dict):
            raise ValueError('Bad input event')
        kind = event.get('t')
        if kind == 'key':
            qcode = KEYS.get(event.get('code'))
            if qcode is None:
                continue  # a key we do not map (media keys, IME): ignore rather than fail the batch
            out.append({'type': 'key', 'data': {'down': bool(event.get('down')), 'key': {'type': 'qcode', 'data': qcode}}})
        elif kind == 'move':
            for axis in ('x', 'y'):
                value = event.get(axis)
                if not isinstance(value, (int, float)) or isinstance(value, bool):
                    raise ValueError('Pointer position must be numbers between 0 and 1')
                out.append({'type': 'abs', 'data': {'axis': axis, 'value': int(max(0.0, min(1.0, float(value))) * POINTER_RANGE)}})
        elif kind == 'button':
            button = BUTTONS.get(event.get('button'))
            if button is None:
                raise ValueError('Unknown mouse button')
            out.append({'type': 'btn', 'data': {'down': bool(event.get('down')), 'button': button}})
        elif kind == 'wheel':
            direction = event.get('dir')
            if direction not in ('up', 'down'):
                raise ValueError('Wheel direction must be up or down')
            for down in (True, False):
                out.append({'type': 'btn', 'data': {'down': down, 'button': 'wheel-' + direction}})
        else:
            raise ValueError('Unknown input event')
    return out


def default_memory(profile):
    return MEMORY_MB.get(profile.get('kind', ''), DEFAULT_MEMORY_MB)


def local_addresses():
    """Where a test machine's connections to this server come from. They are made by a forwarder running on this host,
    so they always arrive from the loopback address and never from a LAN address."""
    return {'127.0.0.1', '::1'}


def ppm_to_png(data, level=6):
    """Convert QEMU's binary PPM (P6) screendump to a PNG (standard library only)."""
    fields, index = [], 0
    while len(fields) < 4 and index < len(data):
        while data[index:index + 1].isspace():
            index += 1
        if data[index:index + 1] == b'#':
            index = data.index(b'\n', index) + 1
            continue
        end = index
        while end < len(data) and not data[end:end + 1].isspace():
            end += 1
        fields.append(data[index:end])
        index = end
    index += 1  # the single whitespace byte after maxval
    magic, width, height, maxval = fields[0], int(fields[1]), int(fields[2]), int(fields[3])
    if magic != b'P6' or maxval != 255:
        raise ValueError('Unsupported screendump format')
    stride = width * 3
    pixels = data[index:index + stride * height]
    if len(pixels) < stride * height:
        raise ValueError('Truncated screendump')
    raw = b''.join(b'\x00' + pixels[row * stride:(row + 1) * stride] for row in range(height))

    def chunk(kind, body):
        return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body) & 0xFFFFFFFF)

    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(raw, level)) + chunk(b'IEND', b'')


class Manual:
    name = 'manual'
    manages_vm = False
    screenshots = False

    def available(self):
        return True, ''

    def start(self, test):
        pass

    def waiting_message(self, test):
        where = f'from {test.target["ips"][0]}' if test.target['type'] == 'ip' else '(the next client to ask for the boot menu)'
        return f'Waiting for a machine to network boot {where}. Power it on now.'

    def alive(self):
        return True

    def screenshot(self, fast=False):
        return None

    def stop(self):
        pass

    def input(self, events):
        raise ValueError('A machine you power on yourself has no console here')

    def power(self, action):
        raise ValueError('A machine you power on yourself has no console here')

    def describe(self):
        return {'name': self.name, 'label': 'A machine I will power on', 'available': True, 'reason': '', 'screenshots': False}


def meminfo_available_mb():
    try:
        for line in Path('/proc/meminfo').read_text().splitlines():
            if line.startswith('MemAvailable:'):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


class LocalQemu:
    """A disposable virtual machine created with QEMU on this host, sandboxed in layers:

    * runs as an unprivileged user (when OllyPXE is root) with an empty environment, in a private 0700 folder,
    * a seccomp syscall filter (QEMU's own -sandbox) and process, file-size and core limits (prlimit),
    * a minimal device list (no serial, parallel, audio, floppy, CD-ROM or monitor),
    * an isolated network by default: the machine reaches only this server's HTTP and SMB ports, through a forwarder,
      its own private TFTP folder and DHCP; nothing else on this host, your network or the internet,
    * a blank sparse disk, deleted with the machine; memory and disk space are checked before it starts.
    """
    name = 'qemu'
    manages_vm = True
    screenshots = True

    def __init__(self):
        self.process = None
        self.work = None
        self.qmp = None
        self.log_path = None
        self.lock = threading.Lock()  # one QMP conversation at a time (engine, screenshots and console input share it)

    @staticmethod
    def binary():
        return shutil.which('qemu-system-x86_64')

    @staticmethod
    def ovmf():
        for code, variables in OVMF_CANDIDATES:
            if Path(code).is_file() and Path(variables).is_file():
                return Path(code), Path(variables)
        return None

    @staticmethod
    def accel():
        return 'kvm' if os.path.exists('/dev/kvm') and os.access('/dev/kvm', os.R_OK | os.W_OK) else 'tcg'

    @staticmethod
    def sandbox_enabled():
        return os.getenv('OLLY_PXE_VM_SANDBOX', 'on').strip().lower() not in ('off', '0', 'false', 'no')

    @staticmethod
    def drop_target():
        """(uid, gid) the machine runs as, or None when OllyPXE is not root (it then runs as OllyPXE's own user)."""
        if os.geteuid() != 0:
            return None
        try:
            entry = pwd.getpwnam('nobody')
        except KeyError:
            return None
        return entry.pw_uid, entry.pw_gid

    @staticmethod
    def first_stage_dir():
        """The boot files the test machine uses: the ones bundled with this install when there are any (they are known
        to carry the TFTP fallback the isolated network needs), else the ones in the TFTP folder."""
        bundled = services.DEFAULTS_DIR / 'tftp'
        return bundled if (bundled / 'ipxe.efi').is_file() else tasks.ROOT / 'tftp'

    def available(self):
        if not self.binary():
            return False, 'QEMU is not installed on this machine (install qemu-system-x86 and ovmf, or use the vmtest image; see the Test ISO guide).'
        if self.drop_target() is None and os.geteuid() == 0:
            return False, 'The unprivileged user "nobody" does not exist, so the virtual machine cannot be sandboxed.'
        return True, ''

    def describe(self):
        ok, reason = self.available()
        notes = []
        if ok:
            if self.accel() == 'tcg':
                notes.append('No hardware acceleration (/dev/kvm): boots are slow and Windows is very slow.')
            if not self.ovmf():
                notes.append('UEFI firmware (ovmf) is not installed: only legacy BIOS runs are possible.')
            if not self.sandbox_enabled():
                notes.append('The QEMU syscall sandbox is turned off (OLLY_PXE_VM_SANDBOX=off).')
            if self.drop_target() is None:
                notes.append('OllyPXE is not running as root, so the virtual machine runs as the same user (it is still sandboxed by seccomp).')
        return {'name': self.name, 'label': 'A virtual machine OllyPXE creates here (QEMU)', 'available': ok, 'reason': reason, 'screenshots': True,
                'accel': self.accel() if ok else None, 'uefi': bool(self.ovmf()) if ok else False, 'notes': notes,
                'sandbox': {'seccomp': self.sandbox_enabled(), 'unprivileged_user': self.drop_target() is not None}}

    def waiting_message(self, test):
        return f'Virtual machine started ({test.firmware.upper()}); waiting for it to network boot.'

    # -- building the machine ---------------------------------------------------------------------------------------

    def forwards(self):
        """(guest port, host, host port) the isolated machine may reach: this server's HTTP and SMB."""
        smb_here = services.STATUS.get('smb', {}).get('state') == 'running'
        return [(config.PORT, '127.0.0.1', config.PORT), (445, '127.0.0.1' if smb_here else config.HOST, 445)]

    def netdev(self, test, tftp_dir):
        first_stage = FIRST_STAGE[test.firmware]
        parts = [f'user,id=n0,net=10.0.2.0/24,tftp={tftp_dir},bootfile={first_stage}']
        if test.network == 'isolated':
            parts.append('restrict=on')
        forwarder = Path(vmforward.__file__)
        for guest_port, host, host_port in self.forwards():
            command = ' '.join(shlex.quote(part) for part in (sys.executable, str(forwarder), host, str(host_port)))
            parts.append(f'guestfwd=tcp:{GUEST_HOST}:{guest_port}-cmd:{command}'.replace(',', ',,'))
        return ','.join(parts)

    def command(self, test, tftp_dir):
        """The QEMU argument list (never a shell string)."""
        first_stage = FIRST_STAGE[test.firmware]
        if not (tftp_dir / first_stage).is_file():
            raise ValueError(f'{first_stage} is missing from the TFTP folder, so nothing can boot. See Network setup.')
        nic = 'e1000e' if test.kind == 'windows' else 'virtio-net-pci'
        disk_first = getattr(test, 'boot_order', 'network-only') == 'disk-first'
        command = [
            self.binary(), '-name', 'olly-pxe-test', '-nodefaults', '-no-user-config', '-display', 'none', '-vga', 'std',
            '-accel', self.accel(), '-cpu', 'max', '-m', str(test.memory), '-smp', str(test.cpus),
            '-qmp', f'unix:{self.work / "qmp.sock"},server,nowait',
            '-netdev', self.netdev(test, tftp_dir), '-device', f'{nic},netdev=n0,mac=52:54:00:12:34:56',
            '-drive', f'if=none,id=d0,file={self.work / "disk.raw"},format=raw', '-device', 'ahci,id=ahci', '-device', 'ide-hd,drive=d0,bus=ahci.0',
            '-device', 'qemu-xhci', '-device', 'usb-tablet',  # an absolute pointer keeps the console mouse aligned with the guest's
            # A machine that tries its disk first boots what it installed after the installer reboots; a blank disk falls through to the network.
            '-boot', 'order=cn' if disk_first else 'order=n',
        ]
        if not disk_first:
            command.append('-no-reboot')
        if self.sandbox_enabled():
            # QEMU starts one forwarder helper per guest connection, so spawn stays allowed. elevateprivileges must not be set:
            # the helper's setup calls set*id, and any value other than allow kills it (verified on a real guest). Privilege
            # elevation is already closed off by running as nobody with no capabilities and no_new_privs.
            command += ['-sandbox', 'on,obsolete=deny,resourcecontrol=deny']
        if test.firmware == 'uefi':
            firmware = self.ovmf()
            if not firmware:
                raise ValueError('UEFI firmware (ovmf) is not installed here; choose legacy BIOS or install ovmf.')
            code, variables = firmware
            writable = self.work / 'OVMF_VARS.fd'
            shutil.copy(variables, writable)
            self.own(writable)
            command += ['-machine', 'q35', '-drive', f'if=pflash,format=raw,unit=0,readonly=on,file={code}', '-drive', f'if=pflash,format=raw,unit=1,file={writable}']
        else:
            command += ['-machine', 'pc']
        return command

    def own(self, path):
        """Hand a file to the unprivileged user the machine runs as."""
        target = self.drop_target()
        if target:
            os.chown(path, *target)

    def limited(self, command, test):
        """Wrap the command in prlimit: no core files, a cap on processes and on the size of any file it writes."""
        tool = shutil.which('prlimit')
        if not tool:
            return command
        return [tool, f'--fsize={test.disk_gb * GIB + GIB}', f'--nproc={SCRATCH_PROCESS_LIMIT}', '--core=0', '--', *command]

    @staticmethod
    def scratch_root():
        """Where machine disks live: OLLY_PXE_VM_DIR, else the data folder (never /tmp, a small tmpfs in the hardened container)."""
        root = Path(os.environ.get('OLLY_PXE_VM_DIR') or tasks.ROOT / 'vmtest')
        root.mkdir(parents=True, exist_ok=True)
        os.chmod(root, 0o711)  # noqa: S103  # nosec B103  # the sandbox user may enter its own folder below but cannot list this one
        cutoff = time.time() - 24 * 3600
        for old in root.glob('olly-pxe-vmtest-*'):  # leftovers from a crash or a kill
            try:
                if old.is_dir() and old.stat().st_mtime < cutoff:
                    shutil.rmtree(old, ignore_errors=True)
            except OSError:
                pass
        return root

    def preflight(self, test, root):
        available = meminfo_available_mb()
        if available is not None and test.memory * 1.15 + 256 > available:
            raise ValueError(f'Not enough free memory: the machine needs about {round(test.memory * 1.15 + 256)} MB and the server has {available} MB available. Lower the memory in Advanced options.')
        free = shutil.disk_usage(root).free
        if free < (test.disk_gb + 2) * GIB:
            raise ValueError(f'Not enough free disk space for a {test.disk_gb} GB machine ({free // GIB} GB free). Lower the disk size in Advanced options.')

    def start(self, test):
        root = self.scratch_root()
        self.preflight(test, root)
        self.work = Path(tempfile.mkdtemp(prefix='olly-pxe-vmtest-', dir=root))
        os.chmod(self.work, 0o700)
        try:
            self.own(self.work)
        except PermissionError as exc:
            raise ValueError(f'This server may not hand files to the unprivileged user the machine runs as ({exc.strerror}). '
                             'The data folder is probably on a network or shared mount: set OLLY_PXE_VM_DIR to a folder on local storage (a Docker volume).') from exc
        with open(self.work / 'disk.raw', 'wb') as disk:
            disk.truncate(test.disk_gb * GIB)
        self.own(self.work / 'disk.raw')
        tftp = self.work / 'tftp'
        tftp.mkdir()
        source = self.first_stage_dir()
        for name in FIRST_STAGE.values():  # a private copy: the machine can read these files and nothing else on this host
            if (source / name).is_file():
                shutil.copy(source / name, tftp / name)
        (tftp / services.STUB_NAME).write_text(f'#!ipxe\nchain http://{GUEST_HOST}:{config.PORT}/boot.ipxe\n', encoding='utf-8')
        for path in [tftp, *tftp.iterdir()]:
            os.chmod(path, 0o755 if path.is_dir() else 0o644)
            self.own(path)
        command = self.limited(self.command(test, tftp), test)
        self.log_path = self.work / 'qemu.log'
        isolation = {}
        target = self.drop_target()
        if target:
            groups = []
            if self.accel() == 'kvm':
                groups.append(os.stat('/dev/kvm').st_gid)
            isolation = {'user': target[0], 'group': target[1], 'extra_groups': groups}
        environment = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'LANG': 'C.UTF-8', 'HOME': str(self.work)}  # nothing of OllyPXE's own environment (it holds secrets)
        with open(self.log_path, 'wb') as log:
            self.process = subprocess.Popen(  # noqa: S603  # nosec B603
                command, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=environment, cwd=self.work,
                close_fds=True, start_new_session=True, **isolation,
            )
        self.own(self.log_path)
        deadline = time.time() + 20
        while time.time() < deadline and not (self.work / 'qmp.sock').exists():
            if self.process.poll() is not None:
                tail = self.log_path.read_text(errors='replace')[-500:].strip()
                hint = ' Set OLLY_PXE_VM_SANDBOX=off only if this host cannot run QEMU\'s syscall sandbox.' if 'sandbox' in tail.lower() or 'seccomp' in tail.lower() else ''
                raise ValueError('QEMU exited immediately: ' + tail + hint)
            time.sleep(0.2)

    def alive(self):
        return self.process is not None and self.process.poll() is None

    def _qmp(self, command, **arguments):
        with self.lock:
            return self._qmp_locked(command, **arguments)

    def _qmp_locked(self, command, **arguments):
        if self.qmp is None:
            sock = socket.socket(socket.AF_UNIX)
            sock.settimeout(5)
            sock.connect(str(self.work / 'qmp.sock'))
            self.qmp = sock.makefile('rw', encoding='utf-8', newline='\n')
            self.qmp.readline()  # greeting
            self._send({'execute': 'qmp_capabilities'})
        return self._send({'execute': command, 'arguments': arguments})

    def _send(self, message):
        self.qmp.write(json.dumps(message) + '\n')
        self.qmp.flush()
        while True:
            reply = json.loads(self.qmp.readline() or '{}')
            if 'return' in reply or 'error' in reply:
                return reply

    def screenshot(self, fast=False):
        """The screen as a PNG. `fast` trades file size for speed (live console frames)."""
        if not self.alive():
            return None
        target = self.work / 'screen.ppm'
        try:
            reply = self._qmp('screendump', filename=str(target))
            if 'error' in reply:
                return None
            return ppm_to_png(target.read_bytes(), 1 if fast else 6)
        except (OSError, ValueError):
            self.qmp = None
            return None

    def input(self, events):
        if not self.alive():
            raise ValueError('The virtual machine is not running')
        translated = qmp_input_events(events)
        if translated:
            reply = self._qmp('input-send-event', events=translated)
            if 'error' in reply:
                raise ValueError('The virtual machine rejected that input')

    def power(self, action):
        if not self.alive():
            raise ValueError('The virtual machine is not running')
        if action == 'ctrl-alt-del':
            keys = [('ctrl', True), ('alt', True), ('delete', True), ('delete', False), ('alt', False), ('ctrl', False)]
            self._qmp('input-send-event', events=[{'type': 'key', 'data': {'down': down, 'key': {'type': 'qcode', 'data': key}}} for key, down in keys])
        elif action == 'reset':
            self._qmp('system_reset')
        else:
            raise ValueError('Unknown power action')

    def stop(self):
        if self.qmp:
            try:
                self.qmp.close()
            except OSError:
                pass
            self.qmp = None
        if self.process and self.process.poll() is None:
            for stop_signal, wait in ((signal.SIGTERM, 10), (signal.SIGKILL, 5)):  # the whole group: QEMU and its forwarders
                try:
                    os.killpg(self.process.pid, stop_signal)
                except (ProcessLookupError, PermissionError):
                    pass
                try:
                    self.process.wait(timeout=wait)
                    break
                except subprocess.TimeoutExpired:
                    continue
        if self.work:
            shutil.rmtree(self.work, ignore_errors=True)
            self.work = None


def make_provider(name):
    """A fresh provider for one test (providers keep per-test state), or None for an unknown name."""
    factory = {'manual': Manual, 'qemu': LocalQemu}.get(name)
    return factory() if factory else None


def capabilities():
    from ollypxe import boottest
    return {
        'providers': [Manual().describe(), LocalQemu().describe()],
        'ocr': boottest.ocr_available(),
    }
