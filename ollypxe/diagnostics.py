"""Self-checks behind the "Network setup" page: is this install ready, and what must the DHCP server say?"""
import os
import socket
import struct
import time

from ollypxe import config, db, services, tasks


def tftp_read(host, filename, port=services.TFTP_PORT, timeout=2.0):
    """Ask a TFTP server for the first block of a file. Returns (ok, detail)."""
    request = b'\x00\x01' + filename.encode() + b'\x00octet\x00'
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        try:
            sock.sendto(request, (host, port))
            data, peer = sock.recvfrom(1024)
        except (socket.timeout, OSError) as exc:
            return False, 'no answer from ' + host + ' on UDP ' + str(port) + (' (' + str(exc) + ')' if not isinstance(exc, socket.timeout) else '')
        opcode = struct.unpack('!H', data[:2])[0] if len(data) >= 2 else 0
        if opcode == 3:
            sock.sendto(b'\x00\x05\x00\x00done\x00', peer)
            return True, 'served ' + filename
        if opcode == 5:
            return False, 'TFTP reachable but replied: ' + data[4:].rstrip(b'\x00').decode(errors='replace')
        return False, 'unexpected TFTP reply'


def tcp_open(host, port, timeout=1.5):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def dhcp_values():
    """What to configure on the router's DHCP server when proxy-DHCP is not used."""
    try:
        address = services.host_ip()
    except OSError:
        address = config.HOST
    return {
        'next_server': address,
        'bios_file': 'undionly.kpxe',
        'uefi_file': 'ipxe.efi',
        'boot_url': f'http://{config.HOST}:{config.PORT}/boot.ipxe',
    }


def collect():
    root = tasks.ROOT
    tftp_root = root / 'tftp'
    files = {
        'undionly.kpxe': (tftp_root / 'undionly.kpxe').is_file(),
        'ipxe.efi': (tftp_root / 'ipxe.efi').is_file(),
        'wimboot': (tasks.ASSETS / 'wimboot').is_file(),
        'grub.efi': (tasks.ASSETS / 'grub.efi').is_file(),
    }
    status = {name: dict(value) for name, value in services.STATUS.items()}
    tftp_host = '127.0.0.1' if status.get('tftp', {}).get('state') == 'running' else config.HOST
    tftp_ok, tftp_detail = tftp_read(tftp_host, 'ipxe.efi')
    events = db.list_boot_events(1)
    problems = []
    if config.host_is_suspect():
        problems.append(f'The server address was guessed as {config.HOST}, which looks like a container address. Set OLLY_PXE_HOST to the address other computers use to reach this machine.')
    if not (files['undionly.kpxe'] and files['ipxe.efi']):
        problems.append('The first-stage boot files (undionly.kpxe / ipxe.efi) are missing from the TFTP folder, so no computer can start booting.')
    if not tftp_ok:
        problems.append('TFTP is not answering: ' + tftp_detail + '.')
    if not files['wimboot']:
        problems.append('wimboot is missing, so Windows installers cannot be booted.')
    if status.get('smb', {}).get('state') in ('failed', 'skipped'):
        problems.append('The Windows file share is not running: ' + status['smb'].get('detail', ''))
    if db.setup_needed():
        problems.append('First-time setup has not been completed.')
    return {
        'host': config.HOST,
        'host_configured': config.HOST_CONFIGURED,
        'host_suspect': config.host_is_suspect(),
        'port': config.PORT,
        'files': files,
        'services': status,
        'tftp': {'ok': tftp_ok, 'detail': tftp_detail},
        'smb': {'open': tcp_open(config.HOST, services.SMB_PORT) if status.get('smb', {}).get('state') == 'running' else None},
        'pxe_client_seen': bool(events),
        'last_boot': events[0] if events else None,
        'dhcp': dhcp_values(),
        'proxy_dhcp': status.get('proxy_dhcp', {}).get('state') == 'running',
        'problems': problems,
        'checked_at': int(time.time()),
        'version': os.getenv('OLLY_PXE_VERSION', 'dev'),
    }
