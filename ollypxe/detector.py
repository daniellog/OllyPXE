import os
import re
import shlex
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from ollypxe.util import bounded_run, safe_member

SCAN_VERSION = 8
SCAN_LOCK = threading.Lock()
INSPECT_BYTES = 512 * 1024 * 1024
WIM_MAGIC = b'MSWIM\0\0\0'
WIM_XML_CAP = 768 * 1024 * 1024
WIM_XML_MAX = 4 * 1024 * 1024
ARCH_NAMES = {'9': 'amd64', '0': 'x86', '5': 'arm', '12': 'arm64', '6': 'ia64'}
ISO_SECTOR = 2048

def _get_sym(name, default):
    mod = sys.modules.get('olly_pxe')
    return getattr(mod, name, default) if mod is not None else default

def initrd_scripts(data):
    scripts, count, total, layers = {}, 0, 0, 0
    deadline = time.monotonic() + 45
    bounded_run_fn = _get_sym('bounded_run', bounded_run)
    safe_member_fn = _get_sym('safe_member', safe_member)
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
                tmp.write(data)
                tmp.flush()
                data = bounded_run_fn(['7z', 'x', '-so', '-t'+fmt, tmp.name], INSPECT_BYTES - total, min(30, max(0.01, deadline-time.monotonic())), prefix=True)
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
            if not safe_member_fn(name):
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

def iso_scan(iso):
    bounded_run_fn = _get_sym('bounded_run', bounded_run)
    volume_label_fn = _get_sym('volume_label', volume_label)
    listing = bounded_run_fn(['7z','l','-slt',str(iso)], 8 * 1024 * 1024).decode('utf-8', 'replace')
    paths, header, sizes, seen, current = {}, {}, {}, False, None
    for line in listing.splitlines():
        if line.startswith('Path = '):
            p = line[7:].strip().replace('\\','/')
            current = None
            if not seen:
                seen = True
                header['path'] = p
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
        header['volume'] = volume_label_fn(iso)
    return paths, header

def iso_read(iso, internal):
    safe_member_fn = _get_sym('safe_member', safe_member)
    bounded_run_fn = _get_sym('bounded_run', bounded_run)
    if not safe_member_fn(internal): return None
    try:
        return bounded_run_fn(['7z','x','-so','-spd',str(iso),internal], 256 * 1024).decode('utf-8', 'replace')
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
    wim_info_fn = _get_sym('wim_info', wim_info)
    parse_xml_fn = _get_sym('_parse_windows_xml', _parse_windows_xml)
    boot = 'sources/boot.wim' if 'sources/boot.wim' in paths else None
    inst = next((p for p in ('sources/install.wim', 'sources/install.esd') if p in paths), None)
    if boot:
        xml, hi = wim_info_fn(iso, paths[boot])
        if xml:
            w = parse_xml_fn(xml)
            info.update(major=w['major'], minor=w['minor'], build=w['build'],
                        spbuild=w['spbuild'], arch=w['arch'], build_source='boot.wim XML')
        elif hi:
            notes.append(f"boot.wim XML not read (offset {hi['xml_offset']}, size {hi['xml_size']})")
    if inst:
        _, hi = wim_info_fn(iso, paths[inst], cap=208)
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

def _clean_archiso_args(raw_args):
    if len(raw_args) > 4096 or re.search(r'[$`;&|<>\x00-\x1f]', raw_args):
        return None
    try:
        tokens = shlex.split(raw_args)
    except ValueError:
        return None
    filtered = []
    for token in tokens:
        if token.startswith(('archisosearchuuid=', 'archisodevice=', 'archisobasedir=')):
            continue
        filtered.append(token)
    return ' '.join(filtered) if filtered else None

def archiso_args(paths, read):
    for path in sorted(paths.keys()):
        if path.startswith('loader/entries/') and path.endswith('.conf'):
            text = read(paths[path]) or ''
            match = re.search(r'(?im)^\s*options\s+([^\r\n]+)', text)
            if match:
                args = _clean_archiso_args(match.group(1).strip())
                if args:
                    return args

    for grub_path in ('boot/grub/grub.cfg', 'boot/grub2/grub.cfg', 'EFI/BOOT/grub.cfg'):
        if grub_path in paths:
            text = read(paths[grub_path]) or ''
            match = re.search(r'(?im)^\s*linux\s+\S+\s+([^\r\n]+)', text)
            if match:
                args = _clean_archiso_args(match.group(1).strip())
                if args:
                    return args

    for sys_path in ('boot/syslinux/archiso_sys-linux.cfg', 'boot/syslinux/archiso_sys.cfg', 'boot/syslinux/syslinux.cfg'):
        if sys_path in paths:
            text = read(paths[sys_path]) or ''
            match = re.search(r'(?im)^\s*APPEND\s+([^\r\n]+)', text)
            if match:
                args = _clean_archiso_args(match.group(1).strip())
                if args:
                    return args
    return None

def _volume_identity(label):
    match = re.match(r'^alpine-\w+\s+(\d+(?:\.\d+)+)', label, re.IGNORECASE)
    if match: return 'Alpine Linux', match.group(1)
    match = re.match(r'^COS[_-]?(\d{6})$', label, re.IGNORECASE)
    if match: return 'CachyOS', match.group(1)
    match = re.match(r'^EOS[_-]?(\w+)$', label, re.IGNORECASE)
    if match: return 'EndeavourOS', match.group(1)
    match = re.match(r'^ARCH[_-]?(\d{6})$', label, re.IGNORECASE)
    if match: return 'Arch Linux', match.group(1)
    match = re.match(r'^Debian\s+(\d+(?:\.\d+)+)', label, re.IGNORECASE)
    if match: return 'Debian', match.group(1)
    match = re.match(r'^Fedora-(?:WS|Workstation|Server|Silverblue|Kinoite)-Live-(\d+)', label, re.IGNORECASE)
    if match: return 'Fedora', match.group(1)
    if re.match(r'^(?:CorePure64|CorePlus|TinyCore|Core)\b', label, re.IGNORECASE): return 'Tiny Core Linux', None
    return None

def detect_meta(paths, header, read, scripts=None, notes=None, windows=None, filename=None):
    clonezilla_args_fn = _get_sym('clonezilla_args', clonezilla_args)
    archiso_args_fn = _get_sym('archiso_args', archiso_args)
    media_capability_fn = _get_sym('media_capability', media_capability)
    filename_hint_fn = _get_sym('filename_hint', filename_hint)

    meta = {'os': 'unknown', 'version': 'unknown', 'codename': None, 'source': 'none',
            'confidence': 'none', 'adapter': 'unsupported', 'injection': None, 'arch': None, 'scan_version': SCAN_VERSION}
    has_dracut_boot = (
        ('images/pxeboot/vmlinuz' in paths and 'images/pxeboot/initrd.img' in paths) or
        ('boot/x86_64/loader/linux' in paths and 'boot/x86_64/loader/initrd' in paths)
    )
    has_archiso = any(k.endswith(('/airootfs.sfs', '/airootfs.erofs')) for k in paths) and any(k.startswith('arch/boot/') and 'vmlinuz' in k for k in paths)
    has_debian_installer = (
        ('install.amd/vmlinuz' in paths and 'install.amd/initrd.gz' in paths) or
        ('install.386/vmlinuz' in paths and 'install.386/initrd.gz' in paths) or
        ('install/vmlinuz' in paths and 'install/initrd.gz' in paths)
    )
    if 'sources/boot.wim' in paths and 'setup.exe' in paths:
        meta['adapter'] = 'windows'
    elif all(k in paths for k in ('boot/linux26', 'boot/initrd.img', 'pbs-installer.squashfs')):
        meta['adapter'] = 'pbs-native'
    elif all(k in paths for k in ('boot/linux26', 'boot/initrd.img', 'pve-installer.squashfs', 'pve-base.squashfs')):
        meta['adapter'] = 'pve-native'
    elif all(k in paths for k in ('live/vmlinuz', 'live/initrd.img', 'live/filesystem.squashfs', 'live/clonezilla-live-version')):
        args = clonezilla_args_fn(paths, read)
        if args:
            meta.update(adapter='clonezilla-live', boot_args=args)
    elif 'casper/vmlinuz' in paths and ('casper/initrd' in paths or 'casper/initrd.lz' in paths):
        meta['adapter'] = 'linux-casper'
    elif has_dracut_boot and ('liveos/squashfs.img' in paths or 'LiveOS/squashfs.img' in paths or _is_bazzite(header.get('volume') or '')):
        meta['adapter'] = 'dracut-cifs'
    elif has_archiso:
        meta['adapter'] = 'archiso-nbd'
    elif has_debian_installer:
        meta['adapter'] = 'debian-installer'
    layout_adapter = meta['adapter']
    meta.update(media_capability_fn(paths, read, scripts or {}, notes or []))
    meta['adapter_status'] = 'candidate-needs-validation'
    if layout_adapter == 'windows':
        meta.update(injection=False, injection_state='not-required', adapter_status='supported-static', capability_confidence='high', rationale='Existing Windows wimboot/SMB adapter uses extracted setup media, not ISO injection.')
        meta['evidence'].append('sources/boot.wim + setup.exe: existing Windows adapter layout')
    elif layout_adapter in ('pbs-native', 'pve-native') and meta['injection_state'] == 'required' or layout_adapter in ('linux-casper', 'clonezilla-live') and meta['injection_state'] == 'not-required':
        meta['adapter_status'] = 'supported-static'
    elif layout_adapter == 'dracut-cifs':
        meta.update(injection=False, injection_state='not-required', adapter_status='supported-static', capability_confidence='high', rationale='Dracut live ISO loopback via guest CIFS share.')
        meta['evidence'].append('dracut live boot files + LiveOS/squashfs.img: dracut live CIFS loopback layout')
    elif layout_adapter in ('archiso', 'archiso-nbd'):
        airootfs_path = next((p for p in paths if p.endswith(('/airootfs.sfs', '/airootfs.erofs'))), None)
        basedir = airootfs_path.split('/')[0] if airootfs_path and '/' in airootfs_path else 'arch'
        meta['archisobasedir'] = basedir
        k_list = [p for p in paths if p.startswith('arch/boot/') and 'vmlinuz' in p]
        i_list = [p for p in paths if p.startswith('arch/boot/') and ('initramfs' in p or 'initrd' in p)]
        default_k = next((p for p in k_list if 'lts' not in p.lower()), k_list[0] if k_list else None)
        default_i = next((p for p in i_list if 'lts' not in p.lower() and 'fallback' not in p.lower()), i_list[0] if i_list else None)
        if default_k:
            meta['kernel_path'] = '/' + default_k
        if default_i:
            meta['initrd_path'] = '/' + default_i
        args = archiso_args_fn(paths, read)
        if args:
            meta['boot_args'] = args
        meta.update(injection=False, injection_state='not-required', adapter_status='supported-static', capability_confidence='high', rationale='Archiso zero-extraction boot via HTTP loopback and NBD.')
        meta['evidence'].append('archiso layout with airootfs and kernel: direct boot via HTTP loopback + NBD')
    elif layout_adapter == 'linux-casper':
        if 'casper/vmlinuz' in paths:
            meta['kernel_path'] = '/casper/vmlinuz'
        key = 'casper/initrd' if 'casper/initrd' in paths else ('casper/initrd.lz' if 'casper/initrd.lz' in paths else None)
        if key:
            meta['initrd_path'] = '/' + key
    elif layout_adapter == 'dracut-cifs':
        vmlinuz_path = paths.get('images/pxeboot/vmlinuz') or paths.get('boot/x86_64/loader/linux')
        initrd_path = paths.get('images/pxeboot/initrd.img') or paths.get('boot/x86_64/loader/initrd')
        if vmlinuz_path:
            meta['kernel_path'] = '/' + vmlinuz_path
        if initrd_path:
            meta['initrd_path'] = '/' + initrd_path
    elif layout_adapter == 'debian-installer':
        meta.update(injection=False, injection_state='not-required', adapter_status='supported-static', capability_confidence='high', rationale='Debian debian-installer netinst with loop-mounted ISO.')
        meta['evidence'].append('install.amd/{vmlinuz,initrd.gz}: debian-installer netinst layout')
    else:
        meta['adapter'] = 'generic-iso'
        if layout_adapter == 'unsupported':
            meta['evidence'].append('No proven adapter layout; falling back to direct ISO boot (sanboot) over HTTP for any bootable ISO')
    meta['boot_verification'] = 'Not hardware-verified by static inspection'
    if layout_adapter == 'clonezilla-live' and meta['adapter'] == 'clonezilla-live':
        meta['evidence'].append('syslinux/isolinux.cfg: KMS live/vmlinuz entry (default fallback); interactive Clonezilla args preserved, initrd path replaced for PXE')
    meta['candidate_adapter'] = layout_adapter if layout_adapter in ('windows', 'pbs-native', 'pve-native', 'clonezilla-live', 'linux-casper', 'dracut-cifs', 'archiso', 'archiso-nbd', 'debian-installer') else 'generic-iso'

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
    identity = _volume_identity(vol) if vol else None
    if meta['os'] == 'unknown' and vol:
        if identity:
            meta.update(os=identity[0], version=identity[1] or 'unknown', source='volume-label', confidence='medium')
        elif vol.lower() not in ('udf volume', 'cdrom', 'cd_rom'):
            meta['os'] = vol; meta['source'] = 'volume-label'; meta['confidence'] = 'low'
    elif meta['os'] == 'Arch Linux' and identity and identity[0] != 'Arch Linux':
        meta['os'] = identity[0]

    fn_lower = (filename or '').lower()
    if meta['os'] in ('unknown', 'Arch Linux'):
        if (vol and vol.upper().startswith('COS_')) or 'cachyos' in fn_lower or any('cachyos' in k for k in paths):
            meta['os'] = 'CachyOS'
            if meta['source'] == 'none': meta['source'] = 'volume-label' if vol.upper().startswith('COS_') else 'layout'
            if meta['confidence'] in ('none', 'low'): meta['confidence'] = 'high'
        elif (vol and vol.upper().startswith('EOS_')) or 'endeavouros' in fn_lower or any('endeavour' in k for k in paths):
            meta['os'] = 'EndeavourOS'
            if meta['source'] == 'none': meta['source'] = 'volume-label' if vol.upper().startswith('EOS_') else 'layout'
            if meta['confidence'] in ('none', 'low'): meta['confidence'] = 'high'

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
        hint = filename_hint_fn(filename or '')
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
        layout_os = {'pbs-native': 'Proxmox Backup Server', 'linux-casper': 'Debian/Ubuntu (casper)', 'windows': 'Windows', 'archiso': 'Arch Linux', 'archiso-nbd': 'Arch Linux', 'debian-installer': 'Debian'}.get(meta['adapter'])
        if layout_os:
            meta['os'] = layout_os
            if meta['source'] == 'none': meta['source'] = 'layout'
            if meta['confidence'] == 'none': meta['confidence'] = 'low'
    return meta

def volume_label(iso):
    """Read the ISO9660 primary volume descriptor's volume identifier."""
    try:
        with Path(iso).open('rb') as handle:
            handle.seek(16 * ISO_SECTOR)
            pvd = handle.read(72)
    except OSError:
        return ''
    if len(pvd) < 72 or pvd[0] != 1 or pvd[1:6] != b'CD001':
        return ''
    return pvd[40:72].decode('ascii', 'replace').strip()

def el_torito(iso):
    """True when the image has an ISO9660 El Torito boot record (what iPXE sanboot chains)."""
    try:
        with Path(iso).open('rb') as handle:
            handle.seek(16 * ISO_SECTOR)
            pvd = handle.read(ISO_SECTOR)
            handle.seek(17 * ISO_SECTOR)
            brvd = handle.read(ISO_SECTOR)
    except OSError:
        return False
    return (len(pvd) == ISO_SECTOR and pvd[0] == 1 and pvd[1:6] == b'CD001'
            and len(brvd) == ISO_SECTOR and brvd[0] == 0 and brvd[1:6] == b'CD001'
            and brvd[7:39].startswith(b'EL TORITO SPECIFICATION'))

def apply_boot_record(meta, iso):
    """Promote a generic-iso adapter when the image is independently bootable."""
    el_torito_fn = _get_sym('el_torito', el_torito)
    if meta.get('adapter') == 'generic-iso' and el_torito_fn(iso):
        meta['adapter_status'] = 'supported-static'
        meta.setdefault('evidence', []).append('ISO9660 El Torito boot record present; iPXE sanboot can chain the boot image')
        meta['rationale'] = 'Valid El Torito boot catalog detected; the ISO is booted directly as a network block device.'
    return meta

def inspect_iso(iso):
    scan_fn = _get_sym('iso_scan', iso_scan)
    safe_member_fn = _get_sym('safe_member', safe_member)
    bounded_run_fn = _get_sym('bounded_run', bounded_run)
    initrd_scripts_fn = _get_sym('initrd_scripts', initrd_scripts)
    win_meta_fn = _get_sym('windows_image_meta', windows_image_meta)
    read_fn = _get_sym('iso_read', iso_read)
    detect_meta_fn = _get_sym('detect_meta', detect_meta)
    apply_record_fn = _get_sym('apply_boot_record', apply_boot_record)
    scan_lock = _get_sym('SCAN_LOCK', SCAN_LOCK)

    with scan_lock:
        paths, header = scan_fn(iso)
        scripts, notes = {}, []
        candidates = [p for p in paths if re.search(r'(^|/)(initrd[^/]*|initramfs[^/]*)$', p)]
        preferred = next((p for p in ('boot/initrd.img', 'casper/initrd', 'casper/initrd.lz') if p in paths), None)
        chosen = preferred or (candidates[0] if len(candidates) == 1 else None)
        if chosen:
            try:
                if not safe_member_fn(paths[chosen]): raise ValueError('Unsafe ISO member path')
                data = bounded_run_fn(['7z','x','-so','-spd',str(iso),paths[chosen]], 128 * 1024 * 1024)
                scripts = initrd_scripts_fn(data)
                notes.append(chosen + ': static prefix inspection; compressed input <=128 MiB, decoded budget <=512 MiB; absence is inconclusive')
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                notes.append(chosen + ': inspection incomplete: ' + str(exc)[:160])
        else:
            notes.append('No unique initrd selected; ambiguous or missing layout')
        win = win_meta_fn(iso, paths) if any(k in paths for k in ('sources/boot.wim', 'sources/install.wim', 'sources/install.esd')) else None
        meta = detect_meta_fn(paths, header, lambda internal: read_fn(iso, internal), scripts, notes, windows=win, filename=iso.name)
        return apply_record_fn(meta, iso), paths

def detect_iso(iso):
    inspect_iso_fn = _get_sym('inspect_iso', inspect_iso)
    return inspect_iso_fn(iso)[0]
