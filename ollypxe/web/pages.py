"""Server-rendered dashboard HTML for the OllyPXE web UI."""
import html
import json

from ollypxe import tasks, web
from ollypxe.detector import SCAN_VERSION


def _attr(value):
    return html.escape(value, quote=True)


def _action(name, *args):
    """Button attributes for the delegated click handler in app.js (no inline JS, so the CSP can forbid it)."""
    return f'data-click={name} data-args="{_attr(json.dumps(list(args)))}"'


def _iso_rows(deployed):
    rows = []
    for name in tasks.iso_names():
        profile = deployed.get(name)
        state = (tasks.support_label(profile['kind']) + ' · ' + ('Enabled' if profile['enabled'] else 'Disabled')) if profile else 'Not deployed'
        size = (tasks.ISOS / name).stat().st_size / 1024**3
        quoted = _attr(name)
        driver_option = (
            f'<div class="win-drivers admin"><label><input type=checkbox class=inject-drivers data-file="{quoted}"> '
            f'Inject Windows drivers (virtio NIC/storage) into boot.wim on deploy</label></div>'
        ) if tasks.is_windows_iso(name, profile) else ''
        toggle_label = 'Disable' if profile and profile['enabled'] else 'Enable'
        rows.append(
            f'<tr data-file="{quoted}"><td><strong>{html.escape(name)}</strong><br><small>{size:.2f} GiB</small>{driver_option}</td>'
            f'{tasks.meta_cell(name, profile)}{tasks.boot_cell(name, profile)}<td><span class=rowstate data-file="{quoted}"></span>{html.escape(state)}</td>'
            f'<td class="manage admin"><button {_action("run", "scan", name)}>Scan</button> '
            f'<button {_action("deployIso", name)} {"disabled" if profile else ""}>Deploy</button> '
            f'<button {_action("run", "undeploy", name)} {"" if profile else "disabled"}>Undeploy</button> '
            f'<button {_action("run", "toggle", name)} {"" if profile else "disabled"}>{toggle_label}</button> '
            f'<button {_action("renameIso", name)}>Rename</button> '
            f'<button class=delete {_action("run", "delete", name)}>Delete</button></td></tr>'
        )
    return rows


def _catalog_rows():
    names = set(tasks.iso_names())
    rows = []
    for item in tasks.load_catalog():
        badge = 'OS' if item['category'] == 'os' else 'Utility'
        filename = item['filename']
        action = '<span class=tag>In library</span>' if filename in names else f'<button {_action("downloadCatalog", item["url"], filename)}>Download</button>'
        rows.append(
            f'<tr data-file="{_attr(filename)}"><td><strong>{html.escape(item["name"])}</strong><br><small>{html.escape(item["desc"])}</small></td>'
            f'<td><span class=tag>{badge}</span></td><td><code>{html.escape(filename)}</code></td>'
            f'<td class=admin>{action}<span class=rowstate data-file="{_attr(filename)}"></span></td></tr>'
        )
    return rows


def _driver_catalog_rows():
    rows = []
    for item in tasks.driver_catalog_status():
        filename = item['filename']
        vendor = item.get('vendor', 'Vendor')
        action = '<span class=tag>Downloaded</span>' if item.get('downloaded') else f'<button {_action("downloadDriverPack", item["url"], filename)}>Download</button>'
        rows.append(
            f'<tr data-file="{_attr(filename)}"><td><strong>{html.escape(item["name"])}</strong><br><small>{html.escape(item["desc"])}</small></td>'
            f'<td><span class=tag>{html.escape(vendor)}</span></td><td><code>{html.escape(filename)}</code></td>'
            f'<td class=admin>{action}<span class=rowstate data-file="{_attr(filename)}"></span></td></tr>'
        )
    return rows


def render_dashboard(role, csrf=None):
    """Full index page; `csrf` is only set for cookie sessions and is added to the logout form."""
    deployed = {p['filename']: p for p in tasks.profiles()}
    scanned = tasks.metadata()
    for name in tasks.iso_names():
        if scanned.get(name, {}).get('scan_version') != SCAN_VERSION:
            tasks.kick_scan(name)
    rows = ''.join(_iso_rows(deployed)) or '<tr><td colspan=5>No ISOs yet. <a href="#upload">Upload one</a> or pick one from the <a href="#catalog">Catalog</a>.</td></tr>'
    page = web.render_index(rows, ''.join(_catalog_rows()), ''.join(_driver_catalog_rows()))
    if csrf is not None:
        page = page.replace('<form method=post action=/logout>', f'<form method=post action=/logout><input type=hidden name=csrf value="{_attr(csrf)}">')
    if role != 'admin':
        page = page.replace('</style>', '.admin{display:none!important}</style>', 1)
    return page
