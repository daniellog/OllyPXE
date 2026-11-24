"""OllyPXE boot adapters and iPXE script generation."""

import io
import logging
import lzma
import re
from pathlib import Path
import subprocess
import tarfile
from urllib.parse import quote

from ollypxe import config

LOG = logging.getLogger('olly-pxe')
_DRACUT_HOOK_CPIO = None
_CASPER_HOOK_CPIO = None


_SAFE_VOLUME = re.compile(r'[A-Za-z0-9._:+@-]{1,64}')


def _get_host_port():
    return config.advertised_host(), config.PORT


def _live_volume(profile, default):
    """ISO volume label for root=live:CDLABEL=; labels with spaces or other cmdline-special characters would inject extra kernel arguments."""
    volume = profile.get('volume') or ''
    return volume if _SAFE_VOLUME.fullmatch(volume) else default


def grub_config(profile):
    """Generate dynamic GRUB configuration for zero-extraction HTTP loopback boot."""
    host, port = _get_host_port()
    filename = profile['filename']
    slug = profile['slug']
    kind = profile.get('kind', 'generic-iso')

    if kind == 'archiso-nbd':
        kernel_path = profile.get('kernel_path', '/arch/boot/x86_64/vmlinuz-linux-cachyos')
        initrd_path = profile.get('initrd_path', '/arch/boot/x86_64/initramfs-linux-cachyos.img')
        nbd_name = profile.get('nbd_export', slug)
        boot_args = profile.get('args', 'cow_spacesize=10G copytoram=n module_blacklist=pcspkr i915.modeset=1 amdgpu.modeset=1 nvme_load=yes')
        cmdline = f"ip=dhcp archiso_nbd_srv={host} archiso_nbd_name={nbd_name} {boot_args}"
    elif kind == 'linux-casper':
        kernel_path = profile.get('kernel_path', '/casper/vmlinuz')
        initrd_path = profile.get('initrd_path', '/casper/initrd')
        default_args = f"boot=casper ip=dhcp cifsiso=//{host}/raw-isos/{filename} ---"
        boot_args = profile.get('args') or default_args
        cmdline = f"{boot_args}"
    elif kind == 'dracut-cifs':
        kernel_path = profile.get('kernel_path', '/images/pxeboot/vmlinuz')
        initrd_path = profile.get('initrd_path', '/images/pxeboot/initrd.img')
        vol = _live_volume(profile, 'LiveOS')
        boot_args = profile.get('args', f"root=live:CDLABEL={vol} rd.live.image rd.neednet=1 ip=dhcp cifsiso=//{host}/raw-isos/{filename} enforcing=0 quiet")
        cmdline = f"{boot_args}"
    else:
        kernel_path = profile.get('kernel_path', '/boot/vmlinuz')
        initrd_path = profile.get('initrd_path', '/boot/initrd')
        cmdline = profile.get('args', 'ip=dhcp')

    return '\n'.join([
        'set timeout=0',
        'set default=0',
        f'menuentry "OllyPXE {slug}" {{',
        '    insmod http',
        '    insmod loopback',
        '    insmod iso9660',
        f'    loopback loop (http,{host}:{port})/isos/{filename}',
        f'    linux (loop){kernel_path} {cmdline}',
        f'    initrd (loop){initrd_path}',
        '}',
        ''
    ])


def boot_script(profile):
    host, port = _get_host_port()
    base = f'http://{host}:{port}'
    slug = profile['slug']
    if profile['kind'] == 'archiso-nbd':
        return '\n'.join([
            '#!ipxe',
            'iseq ${platform} efi || goto bios-unsupported',
            f'chain {base}/assets/grub.efi || goto failed',
            ':failed',
            'shell',
            ':bios-unsupported',
            'echo This entry boots through a UEFI GRUB loopback and cannot run on legacy BIOS.',
            'prompt Press any key to return to the menu ||',
            'exit',
            ''
        ])
    if profile['kind'] == 'generic-iso':
        return '\n'.join(['#!ipxe', f'sanboot {base}/isos/{quote(profile["filename"])} || goto failed', ':failed', 'shell', ''])
    if profile['kind'] == 'linux-casper':
        default_args = f"boot=casper ip=dhcp cifsiso=//{host}/raw-isos/{profile['filename']} ---"
        args = profile.get('args') or default_args
        return '\n'.join([
            '#!ipxe',
            f'kernel {base}/bootfiles/{slug}/vmlinuz {args} || goto failed',
            f'initrd {base}/bootfiles/{slug}/initrd || goto failed',
            f'initrd {base}/assets/casper-cifs-hook.cpio || goto failed',
            'console --reset ||',
            'boot || goto failed',
            ':failed',
            'shell',
            ''
        ])
    if profile['kind'] == 'clonezilla-live':
        raw_args = profile.get('args', '')
        args = ' '.join(tok for tok in raw_args.split() if not tok.startswith('vga='))
        return '\n'.join(['#!ipxe', f'kernel {base}/bootfiles/{slug}/vmlinuz initrd=initrd.magic {args} fetch={base}/live/{slug}/filesystem.squashfs || goto failed', f'initrd {base}/bootfiles/{slug}/initrd || goto failed', 'console --reset ||', 'boot || goto failed', ':failed', 'shell', ''])
    if profile['kind'] == 'dracut-cifs':
        vol = _live_volume(profile, 'Bazzite-Live')
        args = profile.get('args', f"root=live:CDLABEL={vol} rd.live.image rd.neednet=1 ip=dhcp cifsiso=//{host}/raw-isos/{profile['filename']} enforcing=0 quiet")
        return '\n'.join(['#!ipxe', f'kernel {base}/bootfiles/{slug}/vmlinuz {args} || goto failed', f'initrd {base}/bootfiles/{slug}/initrd || goto failed', f'initrd {base}/assets/dracut-cifs-hook.cpio || goto failed', 'console --reset ||', 'boot || goto failed', ':failed', 'shell', ''])
    if profile['kind'] in ('pbs-native', 'pbs-iscsi', 'pve-native'):
        return '\n'.join(['#!ipxe', f'kernel {base}/bootfiles/{slug}/vmlinuz initrd=initrd.magic ramdisk_size=16777216 rw console=tty0 earlycon=efifb || goto failed', f'initrd {base}/bootfiles/{slug}/initrd || goto failed', f'initrd {base}/isos/{quote(profile["filename"])} /proxmox.iso || goto failed', 'console --reset ||', 'boot || goto failed', ':failed', 'shell', ''])
    if profile['kind'] == 'debian-installer':
        raw_args = profile.get('args', 'preseed/early_command="insmod /loop.ko; mkdir -p /cdrom; mount -t iso9660 -o loop /debian.iso /cdrom" --- quiet')
        args = ' '.join(tok for tok in raw_args.split() if not tok.startswith('vga='))
        return '\n'.join(['#!ipxe', f'kernel {base}/bootfiles/{slug}/vmlinuz {args} || goto failed', f'initrd {base}/bootfiles/{slug}/initrd || goto failed', f'initrd {base}/bootfiles/{slug}/debian-loop-hook.cpio || goto failed', f'initrd {base}/isos/{quote(profile["filename"])} /debian.iso || goto failed', 'console --reset ||', 'boot || goto failed', ':failed', 'shell', ''])
    if profile['kind'] == 'archiso':
        basedir = profile.get('archisobasedir', 'arch')
        profile_args = profile.get('args')
        if profile_args:
            if 'archiso_http_srv=' in profile_args:
                args = profile_args
            else:
                args = f'ip=dhcp BOOTIF=01-${{netX/mac:hexhyp}} archiso_http_srv={base}/bootfiles/{slug}/ archisobasedir={basedir} {profile_args}'
        else:
            args = f'ip=dhcp BOOTIF=01-${{netX/mac:hexhyp}} archiso_http_srv={base}/bootfiles/{slug}/ archisobasedir={basedir} cow_spacesize=4G copytoram=auto'
        return '\n'.join([
            '#!ipxe',
            f'kernel {base}/bootfiles/{slug}/vmlinuz {args} || goto failed',
            f'initrd {base}/bootfiles/{slug}/initrd || goto failed',
            'console --reset ||',
            'boot || goto failed',
            ':failed',
            'shell',
            '',
        ])
    return '\n'.join(['#!ipxe', f'kernel {base}/assets/wimboot || goto failed', f'initrd {base}/windows/{slug}/winpeshl.ini winpeshl.ini || goto failed', f'initrd {base}/windows/{slug}/startup.bat startup.bat || goto failed', f'initrd {base}/windows/{slug}/boot/bcd BCD || goto failed', f'initrd {base}/windows/{slug}/boot/boot.sdi boot.sdi || goto failed', f'initrd {base}/windows/{slug}/sources/boot.wim boot.wim || goto failed', 'boot || goto failed', ':failed', 'shell', ''])


def winpe_startup_script(slug, host, inject_drivers=False):
    """startup.bat that WinPE runs to bring up networking, map the install share and launch Setup."""
    lines = ['@echo off', 'echo [OllyPXE] Initializing Windows PE...', 'wpeinit']
    if inject_drivers:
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
        'echo [OllyPXE] Connecting to install share on \\\\' + host + '\\isos...',
        'set RETRY=0',
        ':map_share',
        f'net use Z: \\\\{host}\\isos /user:guest "" >nul 2>&1',
        'if not errorlevel 1 goto share_mapped',
        f'net use Z: \\\\{host}\\isos >nul 2>&1',
        'if not errorlevel 1 goto share_mapped',
        'set /a RETRY+=1',
        'if %RETRY% gtr 30 goto map_failed',
        'echo [OllyPXE] Waiting for install share (attempt %RETRY%/30)...',
        'ping 127.0.0.1 -n 3 >nul 2>&1',
        'goto map_share',
        ':map_failed',
        'echo [OllyPXE] Failed to map install share. Diagnostic net use output:',
        f'net use Z: \\\\{host}\\isos /user:guest ""',
        'if errorlevel 1 echo [OllyPXE] Error: Failed to map install share & pause & exit /b 1',
        ':share_mapped',
        'echo [OllyPXE] Share mapped successfully as Z:. Starting setup...',
        f'Z:\\{slug}\\setup.exe',
        'if errorlevel 1 echo [OllyPXE] Windows Setup exited with error & pause',
    ]
    return '\r\n'.join(lines) + '\r\n'


def make_cpio(entries):
    """Serialize list of (path, data_bytes, mode) tuples into new-style portable CPIO format."""
    out = io.BytesIO()
    ino = 1
    for path, data, mode in entries:
        path_b = path.encode('utf-8') + b'\0'
        namesize = len(path_b)
        filesize = len(data)
        hdr = (
            f"070701{ino:08x}{mode:08x}00000000000000000000000100000000"
            f"{filesize:08x}00000000000000000000000000000000{namesize:08x}00000000"
        ).encode('ascii')
        out.write(hdr)
        out.write(path_b)
        if (110 + namesize) % 4:
            out.write(b'\0' * (4 - ((110 + namesize) % 4)))
        if filesize > 0:
            out.write(data)
            if filesize % 4:
                out.write(b'\0' * (4 - (filesize % 4)))
        ino += 1

    trailer = b'TRAILER!!!\0'
    hdr = f"0707010000000000000000000000000000000000000001000000000000000000000000000000000000000000000000{len(trailer):08x}00000000".encode('ascii')
    out.write(hdr)
    out.write(trailer)
    if (110 + len(trailer)) % 4:
        out.write(b'\0' * (4 - ((110 + len(trailer)) % 4)))

    pad = (512 - (out.tell() % 512)) % 512
    if pad:
        out.write(b'\0' * pad)

    return out.getvalue()


def dracut_cifs_hook_cpio():
    global _DRACUT_HOOK_CPIO
    if _DRACUT_HOOK_CPIO is not None:
        return _DRACUT_HOOK_CPIO

    script = b'''#!/bin/sh
type getarg >/dev/null 2>&1 || . /lib/dracut-lib.sh
type info >/dev/null 2>&1 || info() { echo "$@"; }
type warn >/dev/null 2>&1 || warn() { echo "$@" >&2; }

[ -e /run/cifs-iso-attached ] && exit 0

cifsiso=$(getarg cifsiso=)
[ -z "$cifsiso" ] && exit 0

share="${cifsiso%/*}"
isofile="${cifsiso##*/}"

if ! grep -q " /run/cifs-iso " /proc/mounts 2>/dev/null; then
    mkdir -p /run/cifs-iso
    if ! mount.cifs "$share" /run/cifs-iso -o ro,guest,vers=3.0,sec=none 2>/dev/null; then
        if ! mount.cifs "$share" /run/cifs-iso -o ro,guest 2>/dev/null; then
            exit 1
        fi
    fi
fi

isopath="/run/cifs-iso/$isofile"
if [ ! -f "$isopath" ]; then
    warn "OllyPXE: ISO $isofile not found in $share"
    exit 1
fi

modprobe loop 2>/dev/null || true
loopdev=$(losetup -j "$isopath" 2>/dev/null | while IFS=: read -r dev _; do echo "$dev"; break; done)
if [ -z "$loopdev" ]; then
    loopdev=$(losetup -f --show -r "$isopath")
fi

if [ -z "$loopdev" ]; then
    warn "OllyPXE: losetup failed for $isopath"
    exit 1
fi

info "OllyPXE: Attached $isopath as $loopdev"
: > /run/cifs-iso-attached

vol=$(blkid -s LABEL -o value "$loopdev" 2>/dev/null)
if [ -z "$vol" ]; then
    vol=$(getarg CDLABEL=)
fi
if [ -z "$vol" ]; then
    vol=$(getarg root=)
    case "$vol" in
        *CDLABEL=*) vol=${vol#*CDLABEL=} ;;
        *LABEL=*) vol=${vol#*LABEL=} ;;
        *) vol="" ;;
    esac
fi
if [ -n "$vol" ]; then
    mkdir -p /dev/disk/by-label
    ln -sf "$loopdev" "/dev/disk/by-label/$vol"
fi

udevadm trigger --action=change "$loopdev" 2>/dev/null || true
udevadm settle 2>/dev/null || true

if [ ! -b /dev/mapper/live-rw ]; then
    if [ -x /sbin/dmsquash-live-root ]; then
        /sbin/dmsquash-live-root "$loopdev" || true
    elif [ -x /usr/bin/dmsquash-live-root ]; then
        /usr/bin/dmsquash-live-root "$loopdev" || true
    fi
fi

[ -n "$job" ] && rm -f -- "$job"
: > "$hookdir"/initqueue/work
'''
    dirs = [
        'var',
        'var/lib',
        'var/lib/dracut',
        'var/lib/dracut/hooks',
        'var/lib/dracut/hooks/initqueue',
        'var/lib/dracut/hooks/initqueue/online',
        'var/lib/dracut/hooks/initqueue/settled',
    ]
    entries = [(d, b'', 0o040755) for d in dirs]
    entries.append(('var/lib/dracut/hooks/initqueue/online/01-cifs-iso.sh', script, 0o100755))
    entries.append(('var/lib/dracut/hooks/initqueue/settled/01-cifs-iso.sh', script, 0o100755))

    _DRACUT_HOOK_CPIO = make_cpio(entries)
    return _DRACUT_HOOK_CPIO


def casper_cifs_hook_cpio():
    global _CASPER_HOOK_CPIO
    if _CASPER_HOOK_CPIO is not None:
        return _CASPER_HOOK_CPIO

    script = b'''#!/bin/sh
PREREQ=""
prereqs() { echo "$PREREQ"; }
case $1 in prereqs) prereqs; exit 0 ;; esac

type log_begin_msg >/dev/null 2>&1 || log_begin_msg() { echo "$@"; }
type log_success_msg >/dev/null 2>&1 || log_success_msg() { echo "$@"; }
type log_failure_msg >/dev/null 2>&1 || log_failure_msg() { echo "$@"; }

cifsiso=
for x in $(cat /proc/cmdline); do
    case "$x" in
        cifsiso=*) cifsiso="${x#cifsiso=}" ;;
    esac
done

[ -z "$cifsiso" ] && exit 0

share="${cifsiso%/*}"
isofile="${cifsiso##*/}"

log_begin_msg "OllyPXE Casper CIFS: mounting $share"

modprobe -q loop 2>/dev/null || true
modprobe -q cifs 2>/dev/null || true

if ! ip -4 addr show 2>/dev/null | grep -q "inet " | grep -v "127.0.0.1"; then
    type configure_networking >/dev/null 2>&1 && configure_networking
fi

i=0
while [ $i -lt 15 ]; do
    if ip -4 addr show 2>/dev/null | grep -q "inet " | grep -v "127.0.0.1"; then
        break
    fi
    sleep 1
    i=$((i + 1))
done

mkdir -p /run/cifs-iso
if ! grep -q " /run/cifs-iso " /proc/mounts 2>/dev/null; then
    mount.cifs "$share" /run/cifs-iso -o ro,guest,vers=3.0,sec=none 2>/dev/null || \
    mount.cifs "$share" /run/cifs-iso -o ro,guest 2>/dev/null || \
    mount -t cifs "$share" /run/cifs-iso -o ro,guest 2>/dev/null
fi

if [ -f "/run/cifs-iso/$isofile" ]; then
    log_success_msg "OllyPXE Casper CIFS: Found /run/cifs-iso/$isofile"
    mkdir -p /conf
    echo "LIVEMEDIA=/run/cifs-iso/$isofile" >> /conf/param.conf
    echo "LIVEMEDIA_OFFSET=0" >> /conf/param.conf
    mkdir -p /etc
    echo "export LIVEMEDIA=/run/cifs-iso/$isofile" >> /etc/casper.conf
else
    log_failure_msg "OllyPXE Casper CIFS: ISO not found at /run/cifs-iso/$isofile"
fi
'''

    order = b'''[ -x /scripts/casper-premount/05cifs_loop ] && /scripts/casper-premount/05cifs_loop "$@"
[ -e /conf/param.conf ] && . /conf/param.conf
for s in /scripts/casper-premount/*; do
    case "$s" in
        */ORDER|*/05cifs_loop) continue ;;
        *) [ -x "$s" ] && "$s" "$@" && [ -e /conf/param.conf ] && . /conf/param.conf ;;
    esac
done
'''

    dirs = [
        'scripts',
        'scripts/casper-premount',
    ]
    entries = [(d, b'', 0o040755) for d in dirs]
    entries.append(('scripts/casper-premount/05cifs_loop', script, 0o100755))
    entries.append(('scripts/casper-premount/ORDER', order, 0o100644))

    _CASPER_HOOK_CPIO = make_cpio(entries)
    return _CASPER_HOOK_CPIO


def build_debian_loop_hook(iso_path, paths, target_file):
    """Build a CPIO containing loop.ko from the ISO's udeb packages and startup mount hook."""
    udeb_key = next((paths[p] for p in paths if 'loop-modules-' in p and p.endswith('.udeb')), None)
    loop_ko = b''
    kmod_subpath = None
    if udeb_key:
        try:
            res = subprocess.run(['7z', 'e', '-so', str(iso_path), udeb_key], capture_output=True, check=True)
            udeb_data = res.stdout
            if udeb_data[:8] == b'!<arch>\n':
                pos = 8
                data_tar = None
                while pos < len(udeb_data):
                    header = udeb_data[pos:pos+60]
                    if len(header) < 60:
                        break
                    name = header[:16].decode('ascii', errors='ignore').strip().rstrip('/')
                    size = int(header[48:58].decode('ascii', errors='ignore').strip())
                    pos += 60
                    if name.startswith('data.tar'):
                        data_tar = udeb_data[pos:pos+size]
                        break
                    pos += size
                    if pos % 2:
                        pos += 1
                if data_tar:
                    with tarfile.open(fileobj=io.BytesIO(data_tar), mode='r:*') as tar:
                        for m in tar.getmembers():
                            if 'loop.ko' in m.name:
                                f = tar.extractfile(m)
                                if f:
                                    raw = f.read()
                                    if m.name.endswith('.xz'):
                                        raw = lzma.decompress(raw)
                                    loop_ko = raw
                                    kmod_subpath = m.name.lstrip('./')
                                    if kmod_subpath.endswith('.xz'):
                                        kmod_subpath = kmod_subpath[:-3]
                                    break
        except Exception as e:
            LOG.warning('Failed to extract loop.ko from debian udeb: %s', e)

    startup_script = b'''#!/bin/sh
if [ -f /debian.iso ]; then
    [ -f /loop.ko ] && insmod /loop.ko 2>/dev/null
    modprobe loop 2>/dev/null || true
    mkdir -p /cdrom
    mount -t iso9660 -o loop,ro /debian.iso /cdrom 2>/dev/null || true
fi
'''
    entries = [
        ('usr', b'', 0o040755),
        ('usr/lib', b'', 0o040755),
        ('usr/lib/debian-installer-startup.d', b'', 0o040755),
        ('usr/lib/debian-installer-startup.d/S05mount-iso', startup_script, 0o100755),
    ]
    if loop_ko:
        entries.append(('loop.ko', loop_ko, 0o100644))
        if kmod_subpath:
            mod_path = kmod_subpath
            if mod_path.startswith('lib/'):
                mod_path = 'usr/' + mod_path
            parts = mod_path.split('/')
            cur = ''
            for p in parts[:-1]:
                cur = f"{cur}/{p}" if cur else p
                if cur not in ('usr', 'usr/lib'):
                    entries.append((cur, b'', 0o040755))
            entries.append((mod_path, loop_ko, 0o100644))

    cpio_bytes = make_cpio(entries)
    Path(target_file).parent.mkdir(parents=True, exist_ok=True)
    Path(target_file).write_bytes(cpio_bytes)
