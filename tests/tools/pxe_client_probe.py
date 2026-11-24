#!/usr/bin/env python3
"""Pretend to be a PXE client and print what the network answers (standard library only).

Sends a DHCPDISCOVER carrying PXE vendor class and client-architecture options, collects the proxy offer and
then asks the proxy's port 4011 for the boot file, the way PXE firmware does.

    python3 pxe_client_probe.py --arch bios|efi64 [--ipxe] [--timeout 5]

Prints one JSON object. Run it on a host or container attached to the network you want to test; it needs
to bind UDP 68, so it normally runs as root and the real DHCP client on that machine should be idle.
"""
import argparse
import json
import os
import socket
import struct
import sys
import time

MAGIC = b'\x63\x82\x53\x63'
ARCH = {'bios': 0, 'efi64': 7}


def build(kind, xid, mac, arch, ipxe, requested_ip=None, server_ip=None, vendor=None, ciaddr='0.0.0.0'):
    packet = struct.pack('!BBBBIHHIIII16s64s128s', 1, 1, 6, 0, xid, 0, 0x8000, struct.unpack('!I', socket.inet_aton(ciaddr))[0], 0, 0, 0, mac + b'\0' * 10, b'', b'') + MAGIC
    options = [(53, bytes([kind])), (93, struct.pack('!H', ARCH[arch])), (94, b'\x01\x02\x01'),
               (60, f'PXEClient:Arch:{ARCH[arch]:05d}:UNDI:002001'.encode()), (55, bytes([1, 3, 6, 43, 54, 60, 66, 67]))]
    if ipxe:
        options.append((175, b'\x01\x01\x01'))
    if requested_ip:
        options.append((50, socket.inet_aton(requested_ip)))
    if server_ip:
        options.append((54, socket.inet_aton(server_ip)))
    if vendor:
        options.append((43, vendor))
    body = b''.join(bytes([code, len(value)]) + value for code, value in options)
    return packet + body + b'\xff'


def menu_types(vendor):
    """Boot server types offered in the PXE menu (sub-option 9) of option 43."""
    index, types = 0, []
    while index + 2 <= len(vendor):
        code, length = vendor[index], vendor[index + 1]
        value = vendor[index + 2:index + 2 + length]
        if code == 9:
            position = 0
            while position + 3 <= len(value):
                types.append(struct.unpack('!H', value[position:position + 2])[0])
                position += 3 + value[position + 2]
        index += 2 + length
    return types


def parse(data, xid):
    if len(data) < 240 or data[236:240] != MAGIC or struct.unpack('!I', data[4:8])[0] != xid:
        return None
    options, index = {}, 240
    while index < len(data) and data[index] != 255:
        if data[index] == 0:
            index += 1
            continue
        code, length = data[index], data[index + 1]
        options[code] = data[index + 2:index + 2 + length]
        index += 2 + length
    return {
        'message_type': options.get(53, b'\0')[0],
        'yiaddr': socket.inet_ntoa(data[16:20]),
        'next_server': socket.inet_ntoa(data[20:24]),
        'server_id': socket.inet_ntoa(options[54]) if 54 in options else None,
        'file': data[108:236].split(b'\0', 1)[0].decode(errors='replace') or None,
        'option_67': options[67].rstrip(b'\0').decode(errors='replace') if 67 in options else None,
        'has_option_43': 43 in options,
        'menu_types': menu_types(options.get(43, b'')),
        'vendor_class': options[60].decode(errors='replace') if 60 in options else None,
    }


def receive(sock, xid, deadline):
    while time.time() < deadline:
        sock.settimeout(max(0.1, deadline - time.time()))
        try:
            data, addr = sock.recvfrom(4096)
        except socket.timeout:
            return None
        reply = parse(data, xid)
        if reply:
            reply['from'] = addr[0]
            return reply
    return None


def own_address(peer):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect((peer, 4011))
        return probe.getsockname()[0]


def probe(arch, ipxe, timeout):
    xid = int.from_bytes(os.urandom(4), 'big')
    mac = bytes.fromhex('525400') + os.urandom(3)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.bind(('', 68))
    result = {'arch': arch, 'ipxe': ipxe}
    sock.sendto(build(1, xid, mac, arch, ipxe), ('255.255.255.255', 67))
    offer = receive(sock, xid, time.time() + timeout)
    result['offer'] = offer
    if not offer:
        return result
    target = offer['server_id'] or offer['from']
    vendor = None
    if offer['menu_types']:
        vendor = bytes([71, 4]) + struct.pack('!HH', offer['menu_types'][0], 0) + b'\xff'
        result['selected_type'] = offer['menu_types'][0]
    sock.sendto(build(3, xid, mac, arch, ipxe, server_ip=target, vendor=vendor, ciaddr=own_address(target)), (target, 4011))
    result['ack'] = receive(sock, xid, time.time() + timeout)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--arch', choices=sorted(ARCH), default='bios')
    parser.add_argument('--ipxe', action='store_true')
    parser.add_argument('--timeout', type=float, default=5)
    args = parser.parse_args()
    print(json.dumps(probe(args.arch, args.ipxe, args.timeout), indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
