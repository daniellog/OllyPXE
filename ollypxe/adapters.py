"""OllyPXE boot adapters and iPXE script generation."""

import io
import os
import sys
from urllib.parse import quote

_DRACUT_HOOK_CPIO = None


def _get_host_port():
    mod = sys.modules.get('olly_pxe')
    host = getattr(mod, 'HOST', None) if mod else None
    port = getattr(mod, 'PORT', None) if mod else None
    if host is None:
        host = os.environ.get('HOST', '192.0.2.53')
    if port is None:
        port = int(os.environ.get('PORT', '16001'))
    return host, port


def boot_script(profile):
    host, port = _get_host_port()
    base = f'http://{host}:{port}'
    slug = profile['slug']
    if profile['kind'] == 'generic-iso':
        return '\n'.join(['#!ipxe', f'sanboot {base}/isos/{quote(profile["filename"])} || goto failed', ':failed', 'shell', ''])
    if profile['kind'] == 'linux-casper':
        args = profile.get('args', f"boot=casper ip=dhcp iso-url={base}/isos/{quote(profile['filename'])} ---")
        return '\n'.join(['#!ipxe', f'kernel {base}/bootfiles/{slug}/vmlinuz {args} || goto failed', f'initrd {base}/bootfiles/{slug}/initrd || goto failed', 'boot || goto failed', ':failed', 'shell', ''])
    if profile['kind'] == 'clonezilla-live':
        args = profile['args']
        return '\n'.join(['#!ipxe', f'kernel {base}/bootfiles/{slug}/vmlinuz initrd=initrd.magic {args} fetch={base}/live/{slug}/filesystem.squashfs || goto failed', f'initrd {base}/bootfiles/{slug}/initrd || goto failed', 'boot || goto failed', ':failed', 'shell', ''])
    if profile['kind'] == 'dracut-cifs':
        vol = profile.get('volume') or 'Bazzite-Live'
        args = profile.get('args', f"root=live:CDLABEL={vol} rd.live.image rd.neednet=1 ip=dhcp cifsiso=//{host}/raw-isos/{profile['filename']} enforcing=0 quiet")
        return '\n'.join(['#!ipxe', f'kernel {base}/bootfiles/{slug}/vmlinuz {args} || goto failed', f'initrd {base}/bootfiles/{slug}/initrd || goto failed', f'initrd {base}/assets/dracut-cifs-hook.cpio || goto failed', 'boot || goto failed', ':failed', 'shell', ''])
    if profile['kind'] in ('pbs-native', 'pbs-iscsi', 'pve-native'):
        return '\n'.join(['#!ipxe', f'kernel {base}/bootfiles/{slug}/vmlinuz initrd=initrd.magic ramdisk_size=16777216 rw quiet splash=silent || goto failed', f'initrd {base}/bootfiles/{slug}/initrd || goto failed', f'initrd {base}/isos/{quote(profile["filename"])} /proxmox.iso || goto failed', 'boot || goto failed', ':failed', 'shell', ''])
    if profile['kind'] == 'archiso':
        basedir = profile.get('archisobasedir', 'arch')
        default_args = f'ip=dhcp BOOTIF=01-${{netX/mac:hexhyp}} archiso_http_srv={base}/bootfiles/{slug}/ archisobasedir={basedir} cow_spacesize=4G'
        args = profile.get('args', default_args)
        has_lts = profile.get('has_lts', False)
        title = profile.get('title') or slug
        items = ['item default Boot (Default Kernel)']
        if has_lts:
            items.append('item lts Boot (LTS Kernel)')
        items.append('item nomodeset Boot (Safe Graphics - nomodeset)')
        lines = [
            '#!ipxe',
            ':menu',
            f'menu {title}',
            *items,
            'choose --default default --timeout 10000 target || goto default',
            'goto ${target}',
            '',
            ':default',
            f'kernel {base}/bootfiles/{slug}/vmlinuz {args} || goto failed',
            f'initrd {base}/bootfiles/{slug}/initrd || goto failed',
            'boot || goto failed',
        ]
        if has_lts:
            lines.extend([
                '',
                ':lts',
                f'kernel {base}/bootfiles/{slug}/vmlinuz-lts {args} || goto failed',
                f'initrd {base}/bootfiles/{slug}/initrd-lts || goto failed',
                'boot || goto failed',
            ])
        lines.extend([
            '',
            ':nomodeset',
            f'kernel {base}/bootfiles/{slug}/vmlinuz {args} nomodeset || goto failed',
            f'initrd {base}/bootfiles/{slug}/initrd || goto failed',
            'boot || goto failed',
            '',
            ':failed',
            'shell',
            '',
        ])
        return '\n'.join(lines)
    return '\n'.join(['#!ipxe', f'kernel {base}/assets/wimboot || goto failed', f'initrd {base}/windows/{slug}/winpeshl.ini winpeshl.ini || goto failed', f'initrd {base}/windows/{slug}/startup.bat startup.bat || goto failed', f'initrd {base}/windows/{slug}/boot/bcd BCD || goto failed', f'initrd {base}/windows/{slug}/boot/boot.sdi boot.sdi || goto failed', f'initrd {base}/windows/{slug}/sources/boot.wim boot.wim || goto failed', 'boot || goto failed', ':failed', 'shell', ''])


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

    out = io.BytesIO()
    ino = 1

    def write_entry(path, data, mode):
        nonlocal ino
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

    dirs = [
        'var',
        'var/lib',
        'var/lib/dracut',
        'var/lib/dracut/hooks',
        'var/lib/dracut/hooks/initqueue',
        'var/lib/dracut/hooks/initqueue/online',
        'var/lib/dracut/hooks/initqueue/settled',
    ]
    for d in dirs:
        write_entry(d, b'', 0o040755)

    write_entry('var/lib/dracut/hooks/initqueue/online/01-cifs-iso.sh', script, 0o100755)
    write_entry('var/lib/dracut/hooks/initqueue/settled/01-cifs-iso.sh', script, 0o100755)

    trailer = b'TRAILER!!!\0'
    hdr = f"0707010000000000000000000000000000000000000001000000000000000000000000000000000000000000000000{len(trailer):08x}00000000".encode('ascii')
    out.write(hdr)
    out.write(trailer)
    if (110 + len(trailer)) % 4:
        out.write(b'\0' * (4 - ((110 + len(trailer)) % 4)))

    pad = (512 - (out.tell() % 512)) % 512
    if pad:
        out.write(b'\0' * pad)

    _DRACUT_HOOK_CPIO = out.getvalue()
    return _DRACUT_HOOK_CPIO
