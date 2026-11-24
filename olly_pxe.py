#!/usr/bin/env python3
"""OllyPXE entry point: HTTP boot server, ISO catalogue and netconsole listener."""
import logging
import os
import threading
from http.server import ThreadingHTTPServer

from ollypxe.config import HOST, HOST_CONFIGURED, PORT
from ollypxe.db import PASSWORD
from ollypxe.detector import SCAN_VERSION
from ollypxe.server import App, start_netconsole
from ollypxe.tasks import ISOS, ROOT, iso_names, kick_scan, metadata, refresh_catalog_loop


def main():
    level = os.getenv('OLLY_PXE_LOG_LEVEL', 'INFO').upper()
    logging.basicConfig(level=getattr(logging, level, logging.INFO), format='%(levelname)s %(message)s')
    if not HOST_CONFIGURED:
        logging.getLogger('olly-pxe').warning('OLLY_PXE_HOST is not set; generated boot scripts will point clients at %s', HOST)
    if PASSWORD in ('', 'change-me-on-the-host'):
        logging.getLogger('olly-pxe').warning('OLLY_PXE_PASSWORD is unset or still the example value; set a real bootstrap password')
    ROOT.mkdir(parents=True, exist_ok=True)
    ISOS.mkdir(parents=True, exist_ok=True)
    for name in iso_names():
        if metadata().get(name, {}).get('scan_version') != SCAN_VERSION:
            kick_scan(name)
    threading.Thread(target=refresh_catalog_loop, daemon=True).start()
    start_netconsole()
    ThreadingHTTPServer(('0.0.0.0', PORT), App).serve_forever()  # nosec B104  # noqa: S104


if __name__ == '__main__':
    main()
