"""Process-wide settings shared by the OllyPXE modules."""
import contextvars
import ipaddress
import os
import socket


def _detect_host():
    """Primary outbound IPv4 address (a UDP connect sends no packets); only a fallback for local runs."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(('192.0.2.1', 9))
            return probe.getsockname()[0]
    except OSError:
        return '127.0.0.1'


# The address PXE clients use to reach this server. Set OLLY_PXE_HOST in any real deployment: inside a
# container the detected address is the container's, not the host's.
HOST_CONFIGURED = bool(os.getenv('OLLY_PXE_HOST'))
HOST = os.getenv('OLLY_PXE_HOST') or _detect_host()
PORT = int(os.getenv('OLLY_PXE_PORT', '16001'))

# While answering a request from a test virtual machine, generated scripts name the address that machine can reach
# (it sits on an isolated network where the server's real address is not routable). See ollypxe/boottest.py.
HOST_OVERRIDE = contextvars.ContextVar('olly_pxe_host_override', default=None)


def advertised_host():
    """The server address to put in generated scripts for the client being answered."""
    return HOST_OVERRIDE.get() or HOST


def host_is_suspect():
    """True when the advertised address was guessed and looks like a container's rather than the machine's."""
    if HOST_CONFIGURED:
        return False
    try:
        address = ipaddress.ip_address(HOST)
    except ValueError:
        return False
    return address.is_loopback or address in ipaddress.ip_network('172.16.0.0/12')
