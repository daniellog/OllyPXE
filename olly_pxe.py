#!/usr/bin/env python3
"""OllyPXE entry point: HTTP boot server, ISO catalogue and netconsole listener."""
import logging
import os
import signal
import sys
import threading
from http.server import ThreadingHTTPServer

from ollypxe import boottest, services
from ollypxe.config import HOST, PORT, host_is_suspect
from ollypxe.db import PASSWORD, setup_needed, setup_token
from ollypxe.detector import SCAN_VERSION
from ollypxe.server import App, start_netconsole
from ollypxe.tasks import ISOS, ROOT, iso_names, kick_scan, metadata, refresh_catalog_loop
from ollypxe.version import VERSION


def main():
    level = os.getenv('OLLY_PXE_LOG_LEVEL', 'INFO').upper()
    logging.basicConfig(level=getattr(logging, level, logging.INFO), format='%(levelname)s %(message)s')
    log = logging.getLogger('olly-pxe')
    if host_is_suspect():
        log.warning('OLLY_PXE_HOST is not set and %s looks like a container address; set it to the address clients use to reach this machine', HOST)
    if PASSWORD == 'change-me-on-the-host':  # noqa: S105
        log.warning('OLLY_PXE_PASSWORD is still the example value; set a real bootstrap password or remove it to use first-run setup')
    ROOT.mkdir(parents=True, exist_ok=True)
    ISOS.mkdir(parents=True, exist_ok=True)
    if setup_needed():
        log.warning('First-run setup: open http://%s:%s/ and enter this code to create the administrator account.', HOST, PORT)
        log.warning('Setup code: %s', setup_token())
    services.start_all(ROOT, ISOS)
    for name in iso_names():
        if metadata().get(name, {}).get('scan_version') != SCAN_VERSION:
            kick_scan(name)
    threading.Thread(target=refresh_catalog_loop, daemon=True).start()
    start_netconsole()
    server = ThreadingHTTPServer(('0.0.0.0', PORT), App)  # nosec B104  # noqa: S104
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
    try:
        server.serve_forever()
    finally:
        boottest.stop_all()
        services.stop_all()


if __name__ == '__main__':
    if '--version' in sys.argv[1:]:
        print(VERSION)
    else:
        main()
