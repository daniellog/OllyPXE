"""Process-wide settings shared by the OllyPXE modules."""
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
