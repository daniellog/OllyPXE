"""Connect stdin/stdout to one fixed TCP address (standard library only).

QEMU starts this once per connection the guest makes to a forwarded address (`guestfwd=...-cmd:`), with the connection
as stdin and stdout. It is how a virtual machine on an otherwise isolated network reaches OllyPXE's HTTP and SMB ports
and nothing else. The destination comes from OllyPXE's own command line, never from the guest.

    python3 -m ollypxe.vmforward HOST PORT
"""
import select
import socket
import sys

CHUNK = 65536
CONNECT_TIMEOUT = 10


def bridge(upstream, stdin_fd=0, stdout_fd=1):
    """Copy both ways until the upstream side closes."""
    import os
    stdin_open = True
    while True:
        readable = [upstream] + ([stdin_fd] if stdin_open else [])
        ready, _, _ = select.select(readable, [], [])
        if upstream in ready:
            data = upstream.recv(CHUNK)
            if not data:
                return
            while data:
                data = data[os.write(stdout_fd, data):]
        if stdin_open and stdin_fd in ready:
            data = os.read(stdin_fd, CHUNK)
            if not data:
                stdin_open = False
                try:
                    upstream.shutdown(socket.SHUT_WR)
                except OSError:
                    return
            else:
                upstream.sendall(data)


def main(argv):
    if len(argv) != 3:
        sys.stderr.write('usage: python3 -m ollypxe.vmforward HOST PORT\n')
        return 2
    try:
        upstream = socket.create_connection((argv[1], int(argv[2])), timeout=CONNECT_TIMEOUT)
    except (OSError, ValueError):
        return 1
    upstream.settimeout(None)
    try:
        bridge(upstream)
    except OSError:
        return 1
    finally:
        upstream.close()
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
