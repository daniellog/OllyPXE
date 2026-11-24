"""A small iPXE script interpreter for testing the PXE chain without real hardware.

It executes the scripts OllyPXE serves (boot.ipxe and the per-profile scripts) the way iPXE would,
over real HTTP, for a chosen firmware platform: ``efi`` (UEFI) or ``pcbios`` (legacy BIOS). It does not
boot anything; it follows the chain until iPXE would hand control to a kernel, an EFI application,
a SAN-booted ISO or the local disk, and records everything that was requested on the way.

Only the commands OllyPXE emits are implemented; anything else raises IpxeError so a new command in a
generated script fails loudly instead of being silently skipped.
"""
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlsplit

PLATFORMS = ('pcbios', 'efi')
FAKE_MAC_HEXHYP = '52-54-00-12-34-56'
_OPERATOR = re.compile(r'\s+(&&|\|\|)(?=\s|$)')
_VARIABLE = re.compile(r'\$\{([^}]+)\}')
_FULL_FETCH_SUFFIXES = ('.ipxe', '.cfg', '.bat', '.ini', '.cpio')


class IpxeError(AssertionError):
    pass


class _Goto(Exception):
    def __init__(self, label):
        self.label = label


class _Exit(Exception):
    pass


class _Shell(Exception):
    pass


class _Booted(Exception):
    def __init__(self, handoff):
        self.handoff = handoff


@dataclass
class MenuItem:
    name: str
    label: str
    key: str = ''
    gap: bool = False


@dataclass
class Handoff:
    """What iPXE would transfer control to."""
    kind: str  # linux, wimboot, efi-app, sanboot-iso, local-disk
    kernel: str = ''
    cmdline: str = ''
    initrds: list = field(default_factory=list)  # (url, name)
    url: str = ''
    drive: str = ''


@dataclass
class Outcome:
    platform: str
    handoff: Handoff | None = None
    shell: bool = False
    returned_to_firmware: bool = False
    commands: list = field(default_factory=list)  # every executed command, in order
    requests: list = field(default_factory=list)  # (url, status, bytes)
    menus: list = field(default_factory=list)  # list of [MenuItem]
    messages: list = field(default_factory=list)
    console: list = field(default_factory=list)

    @property
    def failed_requests(self):
        return [r for r in self.requests if r[1] >= 400]

    def command_before(self, prefix):
        """The executed command immediately before the first command starting with `prefix`."""
        for index, command in enumerate(self.commands):
            if command.startswith(prefix):
                return self.commands[index - 1] if index else None
        return None


class IpxeClient:
    def __init__(self, platform, selections=(), console_supported=True):
        if platform not in PLATFORMS:
            raise ValueError(platform)
        self.platform = platform
        self.selections = list(selections)
        self.console_supported = console_supported
        self.vars = {'platform': platform, 'netX/mac:hexhyp': FAKE_MAC_HEXHYP}
        self.outcome = Outcome(platform)
        self._items = []
        self._image = None
        self._steps = 0

    # --- public API ---

    def run(self, url):
        """Execute the script at `url` and return an Outcome."""
        try:
            status, body = self._fetch(url, full=True)
            if status >= 400:
                raise IpxeError(f'initial script {url} returned {status}')
            self._run_script(body.decode(), depth=0)
        except _Booted as booted:
            self.outcome.handoff = booted.handoff
        except _Shell:
            self.outcome.shell = True
        return self.outcome

    # --- plumbing ---

    def _fetch(self, url, full=False):
        full = full or urlsplit(url).path.endswith(_FULL_FETCH_SUFFIXES)
        request = urllib.request.Request(url, headers={} if full else {'Range': 'bytes=0-4095'})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
                status, body = response.status, response.read()
        except urllib.error.HTTPError as error:
            status, body = error.code, b''
        self.outcome.requests.append((url, status, len(body)))
        return status, body

    def _expand(self, text):
        return _VARIABLE.sub(lambda m: str(self.vars.get(m.group(1), '')), text)

    def _run_script(self, text, depth):
        lines = [line.strip() for line in text.splitlines()]
        lines = [line for line in lines if line and not line.startswith('#')]
        labels = {line[1:]: index for index, line in enumerate(lines) if line.startswith(':')}
        pc = 0
        try:
            while pc < len(lines):
                self._steps += 1
                if self._steps > 5000:
                    raise IpxeError('script loop did not terminate')
                line = lines[pc]
                pc += 1
                if line.startswith(':'):
                    continue
                try:
                    self._execute_line(line)
                except _Goto as goto:
                    if goto.label not in labels:
                        raise IpxeError(f'goto to unknown label {goto.label!r}') from None
                    pc = labels[goto.label]
        except _Exit:
            if depth == 0:
                self.outcome.returned_to_firmware = True
        return True

    def _execute_line(self, line):
        parts = _OPERATOR.split(line)
        ok = True
        for index in range(0, len(parts), 2):
            operator = parts[index - 1] if index else None
            command = parts[index].strip()
            if operator == '&&' and not ok or operator == '||' and ok or not command:
                continue
            ok = self._command(self._expand(command))
        return ok

    def _command(self, line):
        name, _, rest = line.partition(' ')
        rest = rest.strip()
        handler = getattr(self, 'cmd_' + name.replace('-', '_'), None)
        if handler is None:
            raise IpxeError(f'unsupported iPXE command: {line!r}')
        self.outcome.commands.append(line)
        return handler(rest)

    # --- flow control ---

    def cmd_goto(self, rest):
        raise _Goto(rest)

    def cmd_iseq(self, rest):
        left, right = rest.split(None, 1)
        return left == right

    def cmd_exit(self, rest):
        raise _Exit

    def cmd_shell(self, rest):
        raise _Shell

    def cmd_dhcp(self, rest):
        return True

    def cmd_echo(self, rest):
        self.outcome.messages.append(rest)
        return True

    def cmd_prompt(self, rest):
        return True

    # --- menus ---

    def cmd_menu(self, rest):
        self._items = []
        return True

    def cmd_item(self, rest):
        key, gap = '', False
        tokens = rest.split()
        while tokens and tokens[0].startswith('--'):
            flag = tokens.pop(0)
            if flag == '--key':
                key = tokens.pop(0)
            elif flag == '--gap':
                gap = True
            elif flag == '--':
                break
        name = tokens[0] if tokens else ''
        self._items.append(MenuItem(name, ' '.join(tokens[1:]) if not gap else ' '.join(tokens), key, gap))
        return True

    def cmd_choose(self, rest):
        tokens = rest.split()
        default = None
        while tokens and tokens[0].startswith('--'):
            flag = tokens.pop(0)
            if flag in ('--timeout', '--default'):
                value = tokens.pop(0)
                if flag == '--default':
                    default = value
        variable = tokens[-1]
        selectable = [item for item in self._items if not item.gap]
        self.outcome.menus.append(list(selectable))
        choice = default
        if self.selections:
            wanted = self.selections.pop(0)
            match = next((i for i in selectable if i.name == wanted), None) or next((i for i in selectable if i.key and i.key == wanted), None)
            if match is None:
                raise IpxeError(f'selection {wanted!r} is not a menu item or hotkey; menu has {[i.name for i in selectable]}')
            choice = match.name
        if choice is None or choice not in {i.name for i in selectable}:
            return False
        self.vars[variable] = choice
        return True

    # --- display ---

    # iPXE's own `console` options (src/hci/commands/console_cmd.c), plus `--scale` from
    # ipxe/patches/ipxe-fbcon-scale.patch. Anything else is a usage error, as in real iPXE.
    console_opts = ('--x', '--y', '--left', '--right', '--top', '--bottom', '--depth',
                    '--picture', '--keep', '--scale')

    def cmd_console(self, rest):
        self.outcome.console.append(rest)
        words = rest.split()
        if any(word.startswith('-') and word not in self.console_opts for word in words):
            return False
        if not words:
            return True  # bare `console` resets the framebuffer
        if not self.console_supported:
            return False
        picture = words[words.index('--picture') + 1] if '--picture' in words[:-1] else None
        if picture:
            status, _ = self._fetch(picture)
            return status < 400
        return True

    # --- booting ---

    def cmd_chain(self, rest):
        url = rest.split()[0]
        path = urlsplit(url).path
        status, body = self._fetch(url, full=True)
        if status >= 400:
            return False
        if path.endswith('.efi'):
            if self.platform != 'efi':
                return False  # a legacy BIOS cannot execute an EFI application
            raise _Booted(Handoff('efi-app', url=url))
        return self._run_script(body.decode(), depth=1)

    def cmd_kernel(self, rest):
        url, _, cmdline = rest.partition(' ')
        status, _ = self._fetch(url)
        if status >= 400:
            return False
        self._image = Handoff('wimboot' if urlsplit(url).path.endswith('/wimboot') else 'linux', kernel=url, cmdline=cmdline.strip())
        return True

    def cmd_initrd(self, rest):
        tokens = rest.split()
        status, _ = self._fetch(tokens[0])
        if status >= 400 or self._image is None:
            return False
        self._image.initrds.append((tokens[0], tokens[1] if len(tokens) > 1 else tokens[0].rsplit('/', 1)[-1]))
        return True

    def cmd_boot(self, rest):
        if self._image is None:
            return False
        raise _Booted(self._image)

    def cmd_sanboot(self, rest):
        tokens = [t for t in rest.split() if not t.startswith('--no-')]
        if '--drive' in tokens:
            drive = tokens[tokens.index('--drive') + 1]
            raise _Booted(Handoff('local-disk', drive=drive))
        url = tokens[0]
        status, _ = self._fetch(url)
        if status >= 400:
            return False
        raise _Booted(Handoff('sanboot-iso', url=url))
