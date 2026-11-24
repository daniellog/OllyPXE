"""Where a boot test's machine comes from.

`manual`  nothing is created: OllyPXE waits for a machine you power on (a real computer or any VM).
`qemu`    OllyPXE creates a disposable virtual machine with QEMU on the machine it runs on and boots it over a
          private virtual network that reaches this server. It works anywhere QEMU is installed, whatever the
          host is (a Proxmox container, Unraid, a Linux box, a Docker container); KVM makes it fast.

A provider is small on purpose so others (Proxmox API, libvirt, Hyper-V, VirtualBox) can be added later:
available(), start(test), alive(), screenshot(), stop(), plus the `manages_vm` and `screenshots` flags.
"""
import ipaddress
import json
import logging
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import zlib
from pathlib import Path

from ollypxe import config, services, tasks

LOG = logging.getLogger('olly-pxe')

MEMORY_MB = {'windows': 4096, 'pve-native': 8192, 'pbs-native': 4096}
DEFAULT_MEMORY_MB = 2048
DISK_BYTES = 64 * 1024**3  # sparse: only what the installer writes is stored
FIRST_STAGE = {'uefi': 'ipxe.efi', 'bios': 'undionly.kpxe'}
OVMF_CANDIDATES = [  # (code, vars)
    ('/usr/share/OVMF/OVMF_CODE_4M.fd', '/usr/share/OVMF/OVMF_VARS_4M.fd'),
    ('/usr/share/OVMF/OVMF_CODE.fd', '/usr/share/OVMF/OVMF_VARS.fd'),
    ('/usr/share/edk2/ovmf/OVMF_CODE.fd', '/usr/share/edk2/ovmf/OVMF_VARS.fd'),
    ('/usr/share/edk2-ovmf/x64/OVMF_CODE.fd', '/usr/share/edk2-ovmf/x64/OVMF_VARS.fd'),
    ('/usr/share/qemu/edk2-x86_64-code.fd', '/usr/share/qemu/edk2-i386-vars.fd'),
]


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
    """Addresses this machine's own connections come from. A guest on QEMU's private network reaches the server
    through the host, so the server sees it as one of these, never as a LAN client."""
    found = {'127.0.0.1', '::1'}
    candidates = [config.HOST]
    try:
        candidates += [info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None)]
        candidates.append(services.host_ip())
    except OSError:
        pass
    candidates.append(config._detect_host())
    for candidate in candidates:
        try:
            found.add(str(ipaddress.ip_address(candidate)))
        except ValueError:
            try:
                found.add(socket.gethostbyname(candidate))
            except OSError:
                pass
    return found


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


class LocalQemu:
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

    def available(self):
        if not self.binary():
            return False, 'QEMU is not installed on this machine (install qemu-system-x86 and ovmf, or use the vmtest image; see the boot test guide).'
        return True, ''

    def describe(self):
        ok, reason = self.available()
        notes = []
        if ok:
            if self.accel() == 'tcg':
                notes.append('No hardware acceleration (/dev/kvm): boots are slow and Windows is very slow.')
            if not self.ovmf():
                notes.append('UEFI firmware (ovmf) is not installed: only legacy BIOS tests are possible.')
        return {'name': self.name, 'label': 'A virtual machine OllyPXE creates here (QEMU)', 'available': ok, 'reason': reason, 'screenshots': True,
                'accel': self.accel() if ok else None, 'uefi': bool(self.ovmf()) if ok else False, 'notes': notes}

    def waiting_message(self, test):
        return f'Virtual machine started ({test.firmware.upper()}); waiting for it to network boot.'

    def command(self, test, tftp_dir):
        first_stage = FIRST_STAGE[test.firmware]
        if not (tftp_dir / first_stage).is_file():
            raise ValueError(f'{first_stage} is missing from the TFTP folder, so nothing can boot. See Network setup.')
        sock_dir = self.work
        nic = 'e1000e' if test.kind == 'windows' else 'virtio-net-pci'
        command = [
            self.binary(), '-accel', self.accel(), '-cpu', 'max', '-m', str(test.memory), '-smp', str(test.cpus),
            '-display', 'none', '-vga', 'std', '-name', 'olly-pxe-test',
            '-qmp', f'unix:{sock_dir / "qmp.sock"},server,nowait',
            '-netdev', f'user,id=n0,tftp={tftp_dir},bootfile={first_stage}',
            '-device', f'{nic},netdev=n0,mac=52:54:00:12:34:56',
            '-drive', f'if=none,id=d0,file={sock_dir / "disk.raw"},format=raw', '-device', 'ahci,id=ahci', '-device', 'ide-hd,drive=d0,bus=ahci.0',
        ]
        # An interactive machine tries its disk first so an installed system boots after the installer reboots; a blank
        # disk falls through to the network. A plain test only ever boots from the network, once.
        interactive = getattr(test, 'interactive', False)
        command += ['-boot', 'order=cn' if interactive else 'order=n']
        if not interactive:
            command.append('-no-reboot')
        command += ['-device', 'qemu-xhci', '-device', 'usb-tablet']  # absolute pointer: the console mouse lines up with the guest's
        if test.firmware == 'uefi':
            firmware = self.ovmf()
            if not firmware:
                raise ValueError('UEFI firmware (ovmf) is not installed here; choose legacy BIOS or install ovmf.')
            code, variables = firmware
            writable = sock_dir / 'OVMF_VARS.fd'
            shutil.copy(variables, writable)
            command += ['-machine', 'q35', '-drive', f'if=pflash,format=raw,unit=0,readonly=on,file={code}', '-drive', f'if=pflash,format=raw,unit=1,file={writable}']
        else:
            command += ['-machine', 'pc']
        return command

    @staticmethod
    def scratch_root():
        """Where test disks live: the data volume, because /tmp is a small tmpfs in the hardened container."""
        root = tasks.ROOT / 'vmtest'
        root.mkdir(parents=True, exist_ok=True)
        cutoff = time.time() - 24 * 3600
        for old in root.glob('olly-pxe-vmtest-*'):  # leftovers from a crash or a kill
            try:
                if old.is_dir() and old.stat().st_mtime < cutoff:
                    shutil.rmtree(old, ignore_errors=True)
            except OSError:
                pass
        return root

    def start(self, test):
        self.work = Path(tempfile.mkdtemp(prefix='olly-pxe-vmtest-', dir=self.scratch_root()))
        with open(self.work / 'disk.raw', 'wb') as disk:
            disk.truncate(DISK_BYTES)
        command = self.command(test, tasks.ROOT / 'tftp')
        self.log_path = self.work / 'qemu.log'
        with open(self.log_path, 'wb') as log:
            self.process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)  # noqa: S603  # nosec B603
        deadline = time.time() + 15
        while time.time() < deadline and not (self.work / 'qmp.sock').exists():
            if self.process.poll() is not None:
                raise ValueError('QEMU exited immediately: ' + self.log_path.read_text(errors='replace')[-400:].strip())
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
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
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
