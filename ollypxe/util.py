import os
import re
import selectors
import subprocess
import time

def profile_category(profile):
    if profile.get('category') in ('utility', 'os'):
        return profile['category']
    kind = profile.get('kind', '')
    if kind == 'clonezilla-live':
        return 'utility'
    slug = (profile.get('slug') or '').lower()
    fn = (profile.get('filename') or '').lower()
    title = (profile.get('title') or '').lower()
    combined = f'{slug} {fn} {title}'
    for word in ('clonezilla', 'gparted', 'dban', 'hiren', 'rescue', 'memtest', 'bootcd', 'utility', 'wipe'):
        if word in combined:
            return 'utility'
    return 'os'

def bounded_run(args, limit, timeout=30, prefix=False):
    with subprocess.Popen(['prlimit', '--as=805306368', '--cpu=30', '--', *args],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        output = bytearray()
        deadline = time.monotonic() + timeout
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            try:
                while True:
                    if time.monotonic() >= deadline:
                        raise ValueError('Inspection time limit')
                    if not selector.select(min(0.2, max(0, deadline - time.monotonic()))):
                        continue
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    if len(output) + len(chunk) > limit:
                        if prefix:
                            output.extend(chunk[:limit-len(output)])
                            proc.kill()
                            proc.wait()
                            return bytes(output)
                        raise ValueError('Inspection output size limit')
                    output.extend(chunk)
                if proc.wait(timeout=max(0.01, deadline - time.monotonic())):
                    raise ValueError('Inspection tool failed or resource limit')
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
        return bytes(output)

def safe_member(name):
    return bool(name) and not name.startswith(('/', '-')) and '\\' not in name and all(p not in ('', '..') for p in name.split('/')) and '\x00' not in name
