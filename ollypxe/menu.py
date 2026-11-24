"""iPXE menu script generation for OllyPXE."""

HINT = 'Up/Down: select   Enter: boot   A/O/U: category   L: local disk   F: firmware   M: display mode'
DISPLAY_MODES = ('mode-1080p', 'mode-low', 'mode-text')
MODE_DESCRIPTIONS = {'mode-1080p': '1080p default', 'mode-low': '1024x768 default', 'mode-text': 'text mode default'}

_BIOS_CONSOLE = 'console --x 1024 --y 768 || console --x 800 --y 600 || console --reset ||'
_LOW_RES_ARGS = '--scale 1 --left 300 --right 24 --top 54 --bottom 44'


def _mode_select(settings, base):
    mode_timeout_sec = max(0, int(settings.get('mode_timeout_sec', 10)))
    default_mode = str(settings.get('default_mode', 'mode-1080p')).strip()
    if default_mode not in DISPLAY_MODES:
        default_mode = 'mode-1080p'
    suffix = lambda mode: ' (Default)' if default_mode == mode else ''
    timing = f'in {mode_timeout_sec}s' if mode_timeout_sec > 0 else 'immediately'
    low = f'--picture {base}/assets/menu-low.png {_LOW_RES_ARGS}'
    return [
        '#!ipxe',
        ':mode-select',
        'menu OllyPXE - Select Display Mode',
        f'item --gap -- Display mode (boots {MODE_DESCRIPTIONS[default_mode]} {timing}):',
        f'item --key 1 mode-1080p  [1] OllyPXE 1080p Graphical Menu{suffix("mode-1080p")}',
        f'item --key 2 mode-low    [2] OllyPXE Lower Resolution Menu (1024x768){suffix("mode-low")}',
        f'item --key 3 mode-text   [3] OllyPXE Legacy All-Text Menu{suffix("mode-text")}',
        f'choose --timeout {mode_timeout_sec * 1000} --default {default_mode} display_mode || goto {default_mode}',
        'iseq ${display_mode} mode-low && goto mode-low ||',
        'iseq ${display_mode} mode-text && goto mode-text ||',
        'goto mode-1080p',
        '',
        ':mode-1080p',
        'iseq ${platform} efi && goto console-efi || goto console-bios',
        ':console-efi',
        f'console --picture {base}/assets/menu.png --scale 2 --left 470 --right 40 --top 76 --bottom 64 || goto console-bios',
        'goto menu',
        ':console-bios',
        _BIOS_CONSOLE,
        'goto menu',
        '',
        ':mode-low',
        f'console --x 1024 --y 768 {low} || console --x 800 --y 600 {low} || console --x 1024 --y 768 || console --x 800 --y 600 || console --reset ||',
        'goto menu',
        '',
        ':mode-text',
        'console --reset ||',
        'goto menu',
    ]


def _category_menu(name, items, groups, menu_timeout_ms):
    """One menu screen; `name` is menu-all, menu-os or menu-util and is the screen the user stays on."""
    counts = {'menu-all': len(items), 'menu-os': len(groups['os'][1]), 'menu-util': len(groups['util'][1])}
    star = lambda menu: ' *' if name == menu and name != 'menu-all' else ''
    is_all = name == 'menu-all'
    lines = [':menu', ':menu-all'] if is_all else [f':{name}']
    lines += [
        'menu',
        'item --gap -- Categories:',
        f'item --key a menu-all     [A] All ISOs ({counts["menu-all"]})',
        f'item --key o menu-os      [O] Operating Systems ({counts["menu-os"]}){star("menu-os")}',
        f'item --key u menu-util    [U] Utilities & Diagnostics ({counts["menu-util"]}){star("menu-util")}',
        'item --gap -- Local system',
        f'item --key l local Boot local HDD / SSD{" (default)" if is_all else ""}',
        'item --key f firmware Return to firmware',
        'item --key m mode-select Switch display resolution / mode',
    ]
    shown = ('os', 'util') if is_all else ('os',) if name == 'menu-os' else ('util',)
    for key in shown:
        heading, group, empty = groups[key]
        if group:
            lines += [f'item --gap -- {heading}']
            lines += [f"item iso-{p['slug']} {p['title']}" for p in group]
        elif not is_all:
            lines += [f'item --gap -- {heading}', f'item --gap -- {empty}']
    if is_all and not items:
        lines += ['item --gap -- ISO installers', 'item --gap -- No enabled ISO installers']
    lines += ['item --gap --', f'item --gap -- {HINT}']
    if is_all:
        lines.append(f'choose --default local --timeout {menu_timeout_ms} selected || goto local')
    else:
        group = groups['os' if name == 'menu-os' else 'util'][1]
        lines.append(f'choose --default {"iso-" + group[0]["slug"] if group else "local"} selected || goto local')
    lines += [
        'iseq ${selected} local && goto local ||',
        'iseq ${selected} firmware && goto firmware ||',
        'iseq ${selected} mode-select && goto mode-select ||',
        'iseq ${selected} menu-all && goto menu ||',
        'iseq ${selected} menu-os && goto menu-os ||',
        'iseq ${selected} menu-util && goto menu-util ||',
    ]
    lines += [f'iseq ${{selected}} iso-{p["slug"]} && goto iso-{p["slug"]} ||' for p in items]
    lines.append('goto menu' if is_all else f'goto {name}')
    return lines


def boot_menu(items, settings, host, port, categorize):
    """Build the /boot.ipxe script for the enabled profiles in `items`."""
    base = f'http://{host}:{port}'
    menu_timeout_ms = max(0, int(settings.get('menu_timeout_sec', 30))) * 1000
    groups = {
        'os': ('Operating Systems (ISO installers)', [p for p in items if categorize(p) == 'os'], 'No enabled Operating System installers'),
        'util': ('Utilities & Diagnostics', [p for p in items if categorize(p) == 'utility'], 'No enabled Utility installers'),
    }
    lines = _mode_select(settings, base)
    for name in ('menu-all', 'menu-os', 'menu-util'):
        lines += _category_menu(name, items, groups, menu_timeout_ms)
    lines += [
        ':local',
        'iseq ${platform} efi && goto local-efi ||',
        'sanboot --no-describe --drive 0x80 || goto local-failed',
        'goto local-failed',
        ':local-efi',
        'sanboot --no-describe --drive 0 || goto local-failed',
        ':local-failed',
        'echo Local boot failed. Select firmware fallback or an ISO.',
        'prompt Press any key to return to menu ||',
        'goto menu',
        ':firmware',
        'echo Returning to firmware; network-first boot order may loop.',
        'exit',
    ]
    for p in items:
        lines += [f':iso-{p["slug"]}', f'chain {base}/boot/{p["slug"]}.ipxe || goto menu', 'goto menu']
    lines.append('')
    return '\n'.join(lines)
