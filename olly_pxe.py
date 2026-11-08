#!/usr/bin/env python3
"""HTTP boot server and ISO catalogue for OllyPXE.

This module serves as the primary entry point and backwards-compatible namespace
re-exporting components from the modular `ollypxe` package.
"""
import sys
import threading
from http.server import ThreadingHTTPServer

import ollypxe.tasks as _tasks_mod
import ollypxe.server as _server_mod
import ollypxe.db as _db_mod
import ollypxe.detector as _detector_mod
import ollypxe.adapters as _adapters_mod
import ollypxe.util as _util_mod

# --- Re-export adapter symbols ---
from ollypxe.adapters import (
    boot_script,
    build_debian_loop_hook,
    casper_cifs_hook_cpio,
    dracut_cifs_hook_cpio,
    grub_config,
)

# --- Re-export detector symbols ---
from ollypxe.detector import (
    ARCH_NAMES,
    INSPECT_BYTES,
    ISO_SECTOR,
    SCAN_LOCK,
    SCAN_VERSION,
    WIM_MAGIC,
    WIM_XML_CAP,
    WIM_XML_MAX,
    _bazzite_release,
    _int_or_none,
    _is_bazzite,
    _os_release,
    _parse_windows_xml,
    _readn,
    _shell_vals,
    _skip,
    _volume_identity,
    _wim_reshdr,
    _wim_xml_text,
    _xml_tag,
    apply_boot_record,
    clonezilla_args,
    detect_iso,
    detect_meta,
    el_torito,
    filename_hint,
    initrd_scripts,
    inspect_iso,
    iso_read,
    iso_scan,
    media_capability,
    volume_label,
    wim_info,
    windows_image_meta,
)

# --- Re-export database and auth symbols ---
from ollypxe.db import (
    AUTH_DB,
    AUTH_FAIL_DEBOUNCE_SEC,
    AUTH_FAIL_LOG,
    LOCK,
    LOGIN_ATTEMPTS,
    LOGIN_RATE_LIMIT_MAX,
    LOGIN_RATE_LIMIT_WINDOW,
    PASSWORD,
    RECENT_BOOTS,
    SESSION_TTL,
    SESSIONS,
    USER,
    USERNAME,
    auth_db,
    authenticate,
    change_own_password,
    change_password,
    create_user,
    delete_user,
    enabled_admin_count,
    list_boot_events,
    list_kernel_logs,
    list_users,
    password_hash,
    record_boot,
    record_kernel_log,
    set_user_enabled,
    valid_password,
    valid_username,
)

# --- Re-export tasks, deployment, catalog, and storage symbols ---
from ollypxe.tasks import (
    ASSETS,
    BOOT,
    CATALOG,
    CATALOG_FILE,
    DEFAULT_CATALOG,
    DEFAULT_DRIVER_CATALOG,
    DEFAULT_SETTINGS,
    DRIVER_CATALOG_FILE,
    DRIVERS,
    HOST,
    ISOS,
    LOG,
    METADATA,
    NAME,
    PORT,
    PROFILES,
    ROOT,
    SETTINGS,
    TASKS,
    VIRTIO_COMPONENTS,
    WINDOWS,
    WINPE_COMPONENTS,
    _SafeRedirect,
    _blocked_address,
    _extract_cab_component,
    auto_extract_driver_pack,
    boot_cell,
    delete_driver_package,
    delete_worker,
    deploy_iso,
    deploy_worker,
    driver_catalog_status,
    driver_package_names,
    ensure_winpe_drivers,
    event,
    extract_one,
    fetch_catalog_url,
    fetch_driver_url,
    fetch_driver_worker,
    fetch_url,
    fetch_worker,
    import_iso,
    import_worker,
    is_windows_iso,
    iso_library,
    iso_names,
    kick_scan,
    load_catalog,
    load_driver_catalog,
    load_settings,
    meta_cell,
    metadata,
    os_label,
    profiles,
    refresh_catalog,
    refresh_catalog_loop,
    remove_iso,
    rename_iso,
    save,
    save_catalog,
    save_settings,
    scan_iso,
    scan_worker,
    scrape_catalog_updates,
    support_label,
    task,
    undeploy_iso,
    unimport_iso,
    upload_driver_zip,
    validate_driver_fetch_url,
    validate_fetch_url,
)

# --- Re-export server, HTTP handler, and status symbols ---
from ollypxe.server import (
    DOCKER_LOG_DIR,
    TRUSTED_PROXIES,
    App,
    _systemctl,
    docker_logs,
    netconsole_listener,
    service_status,
    start_netconsole,
)

# --- Re-export utility symbols ---
from ollypxe.util import bounded_run, profile_category, safe_member


# Keep module attributes synchronized with submodules if tests reassign them on olly_pxe
class _ModuleProxy(sys.modules[__name__].__class__):
    def __setattr__(self, name, value):
        super().__setattr__(name, value)
        for mod in (_tasks_mod, _server_mod, _db_mod, _detector_mod, _adapters_mod, _util_mod):
            if hasattr(mod, name):
                setattr(mod, name, value)


sys.modules[__name__].__class__ = _ModuleProxy


if __name__ == '__main__':
    ROOT.mkdir(parents=True, exist_ok=True)
    ISOS.mkdir(parents=True, exist_ok=True)
    for name in iso_names():
        if metadata().get(name, {}).get('scan_version') != SCAN_VERSION:
            kick_scan(name)
    threading.Thread(target=refresh_catalog_loop, daemon=True).start()
    start_netconsole()
    ThreadingHTTPServer(('0.0.0.0', PORT), App).serve_forever()  # nosec B104
