# probe: exercise the path-filtered pull request jobs
"""The OllyPXE version: the VERSION file, overridden by OLLY_PXE_VERSION for tagged builds."""
import os
from pathlib import Path


def read_version():
    value = os.getenv('OLLY_PXE_VERSION', '').strip()
    if not value:
        try:
            value = (Path(__file__).resolve().parent.parent / 'VERSION').read_text().strip()
        except OSError:
            value = 'dev'
    return value[1:] if value[:1] == 'v' and value[1:2].isdigit() else value


VERSION = read_version()
