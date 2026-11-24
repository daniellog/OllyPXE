#!/usr/bin/env python3
"""Generate assets/menu.png (1920x1080) and assets/menu-low.png (1024x768)
for OllyPXE iPXE framebuffer console.

Composites top-left banner branding, category navigation sidebar, shortcuts,
service status panel, and top/bottom framing matching the OllyPXE web UI.
"""
import os
import sys
from pathlib import Path

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    sys.exit("Pillow is required to generate menu.png. Run with a venv that has Pillow installed.")

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
BANNER_PATH = ASSETS / "banner.png"
OUTPUT_1080P = ASSETS / "menu.png"
OUTPUT_LOW = ASSETS / "menu-low.png"

# Web UI Palette
BG = "#0b1220"
PANEL = "#131c2e"
PANEL2 = "#0f1726"
LINE = "#24324a"
TEXT = "#e8eef6"
MUTED = "#8fa0b3"
ACCENT = "#4cc2e0"
ACCENT_INK = "#04131a"
OK_COLOR = "#3fbf7f"
WARN_COLOR = "#e0b24c"
BAD_COLOR = "#e06a5a"
HOVER = "#1b2740"
TAG_ACTIVE = "#0e3346"

FONT_DIRS = [
    Path(os.environ["OLLYPXE_FONT_DIR"]) if os.environ.get("OLLYPXE_FONT_DIR") else None,
    Path("/usr/share/fonts/truetype/dejavu"),  # Debian/Ubuntu: apt install fonts-dejavu-core
    Path("/Library/Fonts"),
]
FONT_FILES = ["DejaVuSans-Bold.ttf", "DejaVuSans.ttf", "DejaVuSansMono-Bold.ttf", "DejaVuSansMono.ttf"]


def _find_fonts():
    for directory in filter(None, FONT_DIRS):
        paths = [str(directory / name) for name in FONT_FILES]
        if all(Path(p).is_file() for p in paths):
            return paths
    sys.exit("DejaVu fonts not found. Install fonts-dejavu-core or set OLLYPXE_FONT_DIR to a directory containing " + ", ".join(FONT_FILES))


font_paths = _find_fonts()


def generate_1080p():
    w, h = 1920, 1080
    sidebar_w = 440

    f_head_title = ImageFont.truetype(font_paths[0], 26)
    f_head_sub = ImageFont.truetype(font_paths[1], 18)
    f_sec = ImageFont.truetype(font_paths[0], 16)
    f_btn_title = ImageFont.truetype(font_paths[0], 21)
    f_btn_sub = ImageFont.truetype(font_paths[1], 15)
    f_btn_key = ImageFont.truetype(font_paths[2], 17)
    f_card_key = ImageFont.truetype(font_paths[2], 16)
    f_card_desc = ImageFont.truetype(font_paths[1], 16)
    f_stat_lbl = ImageFont.truetype(font_paths[1], 16)
    f_stat_val = ImageFont.truetype(font_paths[3], 16)
    f_foot = ImageFont.truetype(font_paths[1], 17)
    f_foot_bold = ImageFont.truetype(font_paths[0], 17)

    img = Image.new("RGB", (w, h), BG)
    draw = ImageDraw.Draw(img)

    draw.rectangle([0, 0, sidebar_w, h], fill=PANEL)
    draw.line([sidebar_w, 0, sidebar_w, h], fill=LINE, width=1)

    if BANNER_PATH.exists():
        banner = Image.open(BANNER_PATH).convert("RGBA")
        bbox = banner.getbbox()
        if bbox:
            banner_cropped = banner.crop(bbox)
            bw = 390
            bh = int(bw * banner_cropped.height / banner_cropped.width)
            banner_resized = banner_cropped.resize((bw, bh), Image.Resampling.LANCZOS)
            img.paste(banner_resized, (25, 20), banner_resized)

    draw.line([20, 125, sidebar_w - 20, 125], fill=LINE, width=1)

    def draw_nav_button(y, label, subtext, key, is_active=False):
        x1, x2 = 20, sidebar_w - 20
        btn_h = 58
        bg_col = HOVER if is_active else PANEL2
        draw.rounded_rectangle([x1, y, x2, y + btn_h], radius=6, fill=bg_col, outline=LINE, width=1)
        draw.text((x1 + 16, y + 8), label, font=f_btn_title, fill=TEXT)
        draw.text((x1 + 16, y + 33), subtext, font=f_btn_sub, fill=MUTED)
        kw, kh = 36, 32
        kx, ky = x2 - kw - 14, y + 13
        draw.rounded_rectangle([kx, ky, kx + kw, ky + kh], radius=4, fill=TAG_ACTIVE, outline=ACCENT if is_active else LINE, width=1)
        draw.text((kx + 10, ky + 5), key, font=f_btn_key, fill=ACCENT)

    draw.text((24, 138), "BOOT NAVIGATION", font=f_sec, fill=MUTED)
    draw_nav_button(162, "All ISO Images", "Complete installer library", "A", is_active=True)
    draw_nav_button(226, "Operating Systems", "Linux, Windows, PVE, PBS", "O")
    draw_nav_button(290, "Utilities & Tools", "Clonezilla, Rescue & Diag", "U")

    draw.line([20, 360, sidebar_w - 20, 360], fill=LINE, width=1)
    draw.text((24, 372), "SYSTEM TARGETS", font=f_sec, fill=MUTED)
    draw_nav_button(396, "Boot Local Disk", "Chainload HDD / SSD / NVMe", "L")
    draw_nav_button(460, "Return to Firmware", "Reboot to UEFI / BIOS setup", "F")

    draw.line([20, 530, sidebar_w - 20, 530], fill=LINE, width=1)
    draw.text((24, 542), "CONTROLS & SHORTCUTS", font=f_sec, fill=MUTED)

    card_y = 568
    draw.rounded_rectangle([20, card_y, sidebar_w - 20, card_y + 230], radius=6, fill=PANEL2, outline=LINE, width=1)

    shortcuts = [
        ("Up / Down", "Navigate options"),
        ("Enter", "Boot selected item"),
        ("A", "Show all ISOs"),
        ("O", "Filter Operating Systems"),
        ("U", "Filter Utilities & Tools"),
        ("L", "Boot local disk"),
        ("F", "Enter UEFI setup"),
        ("M", "Switch display mode"),
        ("Esc", "iPXE command shell"),
    ]

    sy = card_y + 10
    for k, desc in shortcuts:
        draw.text((34, sy), k, font=f_card_key, fill=ACCENT)
        draw.text((156, sy), desc, font=f_card_desc, fill=MUTED)
        sy += 24

    draw.line([20, 810, sidebar_w - 20, 810], fill=LINE, width=1)
    draw.text((24, 822), "SERVICE STATUS", font=f_sec, fill=MUTED)

    tag_w, tag_h = 100, 28
    tag_x, tag_y = sidebar_w - 20 - tag_w, 818
    draw.rounded_rectangle([tag_x, tag_y, tag_x + tag_w, tag_y + tag_h], radius=4, fill="#0e2e22", outline=OK_COLOR, width=1)
    draw.ellipse([tag_x + 9, tag_y + 10, tag_x + 17, tag_y + 18], fill=OK_COLOR)
    draw.text((tag_x + 25, tag_y + 4), "READY", font=f_btn_key, fill=OK_COLOR)

    stat_y = 856
    draw.rounded_rectangle([20, stat_y, sidebar_w - 20, stat_y + 104], radius=6, fill=PANEL2, outline=LINE, width=1)

    stats = [
        ("Mode", "iPXE 1080p Framebuffer"),
        ("Protocol", "HTTP & TFTP / SANBOOT"),
        ("Default", "Local HDD / SSD (30s)"),
    ]
    sty = stat_y + 12
    for lbl, val in stats:
        draw.text((34, sty), lbl, font=f_stat_lbl, fill=MUTED)
        draw.text((130, sty), val, font=f_stat_val, fill=TEXT)
        sty += 29

    draw.rectangle([sidebar_w + 1, 0, w, 64], fill=PANEL2)
    draw.line([sidebar_w + 1, 64, w, 64], fill=LINE, width=1)
    draw.text((sidebar_w + 30, 18), "OllyPXE Boot Manager", font=f_head_title, fill=TEXT)
    draw.text((sidebar_w + 375, 24), "—   Automated OS & Utility Deployment Environment", font=f_head_sub, fill=MUTED)
    draw.text((w - 260, 24), "Network Boot  •  1080p", font=f_head_sub, fill=ACCENT)

    draw.rectangle([sidebar_w + 1, h - 54, w, h], fill=PANEL2)
    draw.line([sidebar_w + 1, h - 54, w, h - 54], fill=LINE, width=1)
    draw.text((sidebar_w + 30, h - 40), "Navigation:", font=f_foot_bold, fill=ACCENT)
    draw.text(
        (sidebar_w + 150, h - 40),
        "↑/↓ Move cursor   •   Enter Boot   •   [A] All   •   [O] OS   •   [U] Utilities   •   [L] Local   •   [F] Setup   •   [M] Mode",
        font=f_foot,
        fill=MUTED,
    )
    draw.text((w - 225, h - 40), "Esc / Ctrl-C : Shell", font=f_foot, fill=MUTED)

    OUTPUT_1080P.parent.mkdir(parents=True, exist_ok=True)
    img.save(OUTPUT_1080P, "PNG", optimize=True)
    print(f"Generated {OUTPUT_1080P} ({os.path.getsize(OUTPUT_1080P)} bytes, {w}x{h})")


def generate_low():
    w, h = 1024, 768
    sidebar_w = 280

    f_head_title = ImageFont.truetype(font_paths[0], 16)
    f_head_sub = ImageFont.truetype(font_paths[1], 12)
    f_sec = ImageFont.truetype(font_paths[0], 11)
    f_btn_title = ImageFont.truetype(font_paths[0], 13)
    f_btn_sub = ImageFont.truetype(font_paths[1], 10)
    f_btn_key = ImageFont.truetype(font_paths[2], 12)
    f_card_key = ImageFont.truetype(font_paths[2], 11)
    f_card_desc = ImageFont.truetype(font_paths[1], 11)
    f_stat_lbl = ImageFont.truetype(font_paths[1], 11)
    f_stat_val = ImageFont.truetype(font_paths[3], 11)
    f_foot = ImageFont.truetype(font_paths[1], 11)
    f_foot_bold = ImageFont.truetype(font_paths[0], 11)

    img = Image.new("RGB", (w, h), BG)
    draw = ImageDraw.Draw(img)

    draw.rectangle([0, 0, sidebar_w, h], fill=PANEL)
    draw.line([sidebar_w, 0, sidebar_w, h], fill=LINE, width=1)

    if BANNER_PATH.exists():
        banner = Image.open(BANNER_PATH).convert("RGBA")
        bbox = banner.getbbox()
        if bbox:
            banner_cropped = banner.crop(bbox)
            bw = 240
            bh = int(bw * banner_cropped.height / banner_cropped.width)
            banner_resized = banner_cropped.resize((bw, bh), Image.Resampling.LANCZOS)
            img.paste(banner_resized, (20, 10), banner_resized)

    draw.line([16, 84, sidebar_w - 16, 84], fill=LINE, width=1)

    def draw_nav_button(y, label, subtext, key, is_active=False):
        x1, x2 = 16, sidebar_w - 16
        btn_h = 36
        bg_col = HOVER if is_active else PANEL2
        draw.rounded_rectangle([x1, y, x2, y + btn_h], radius=4, fill=bg_col, outline=LINE, width=1)
        draw.text((x1 + 8, y + 4), label, font=f_btn_title, fill=TEXT)
        draw.text((x1 + 8, y + 20), subtext, font=f_btn_sub, fill=MUTED)
        kw, kh = 22, 20
        kx, ky = x2 - kw - 8, y + 8
        draw.rounded_rectangle([kx, ky, kx + kw, ky + kh], radius=3, fill=TAG_ACTIVE, outline=ACCENT if is_active else LINE, width=1)
        draw.text((kx + 6, ky + 3), key, font=f_btn_key, fill=ACCENT)

    draw.text((20, 92), "BOOT NAVIGATION", font=f_sec, fill=MUTED)
    draw_nav_button(110, "All ISO Images", "Complete installer library", "A", is_active=True)
    draw_nav_button(150, "Operating Systems", "Linux, Windows, PVE, PBS", "O")
    draw_nav_button(190, "Utilities & Tools", "Clonezilla, Rescue & Diag", "U")

    draw.line([16, 234, sidebar_w - 16, 234], fill=LINE, width=1)
    draw.text((20, 242), "SYSTEM TARGETS", font=f_sec, fill=MUTED)
    draw_nav_button(260, "Boot Local Disk", "Chainload HDD / SSD / NVMe", "L")
    draw_nav_button(300, "Return to Firmware", "Reboot to UEFI / BIOS setup", "F")
    draw_nav_button(340, "Switch Display Mode", "Change resolution / console", "M")

    draw.line([16, 384, sidebar_w - 16, 384], fill=LINE, width=1)
    draw.text((20, 392), "CONTROLS & SHORTCUTS", font=f_sec, fill=MUTED)

    card_y = 412
    draw.rounded_rectangle([16, card_y, sidebar_w - 16, card_y + 158], radius=5, fill=PANEL2, outline=LINE, width=1)

    shortcuts = [
        ("Up / Down", "Navigate options"),
        ("Enter", "Boot selected item"),
        ("A / O / U", "Filter category"),
        ("L", "Boot local disk"),
        ("F", "Enter UEFI setup"),
        ("M", "Switch display mode"),
        ("Esc", "iPXE command shell"),
    ]

    sy = card_y + 8
    for k, desc in shortcuts:
        draw.text((26, sy), k, font=f_card_key, fill=ACCENT)
        draw.text((105, sy), desc, font=f_card_desc, fill=MUTED)
        sy += 21

    draw.line([16, 580, sidebar_w - 16, 580], fill=LINE, width=1)
    draw.text((20, 588), "SERVICE STATUS", font=f_sec, fill=MUTED)

    tag_w, tag_h = 64, 18
    tag_x, tag_y = sidebar_w - 16 - tag_w, 586
    draw.rounded_rectangle([tag_x, tag_y, tag_x + tag_w, tag_y + tag_h], radius=3, fill="#0e2e22", outline=OK_COLOR, width=1)
    draw.ellipse([tag_x + 6, tag_y + 6, tag_x + 12, tag_y + 12], fill=OK_COLOR)
    draw.text((tag_x + 16, tag_y + 2), "READY", font=f_btn_key, fill=OK_COLOR)

    stat_y = 612
    draw.rounded_rectangle([16, stat_y, sidebar_w - 16, stat_y + 64], radius=5, fill=PANEL2, outline=LINE, width=1)

    stats = [
        ("Mode", "1024x768 Framebuffer"),
        ("Default", "Local Disk (30s)"),
    ]
    sty = stat_y + 8
    for lbl, val in stats:
        draw.text((26, sty), lbl, font=f_stat_lbl, fill=MUTED)
        draw.text((105, sty), val, font=f_stat_val, fill=TEXT)
        sty += 24

    draw.rectangle([sidebar_w + 1, 0, w, 42], fill=PANEL2)
    draw.line([sidebar_w + 1, 42, w, 42], fill=LINE, width=1)
    draw.text((sidebar_w + 16, 12), "OllyPXE Boot Manager", font=f_head_title, fill=TEXT)
    draw.text((sidebar_w + 225, 15), "— Automated Deployment", font=f_head_sub, fill=MUTED)
    draw.text((w - 215, 15), "Network Boot • 1024x768", font=f_head_sub, fill=ACCENT)

    draw.rectangle([sidebar_w + 1, h - 34, w, h], fill=PANEL2)
    draw.line([sidebar_w + 1, h - 34, w, h - 34], fill=LINE, width=1)
    draw.text((sidebar_w + 16, h - 24), "Navigation:", font=f_foot_bold, fill=ACCENT)
    draw.text((sidebar_w + 90, h - 24), "↑/↓ Move  •  Enter Boot  •  [A/O/U] Filter  •  [L] Local  •  [F] Setup  •  [M] Mode", font=f_foot, fill=MUTED)
    draw.text((w - 95, h - 24), "Esc: Shell", font=f_foot, fill=MUTED)

    OUTPUT_LOW.parent.mkdir(parents=True, exist_ok=True)
    img.save(OUTPUT_LOW, "PNG", optimize=True)
    print(f"Generated {OUTPUT_LOW} ({os.path.getsize(OUTPUT_LOW)} bytes, {w}x{h})")


def generate():
    generate_1080p()
    generate_low()


if __name__ == "__main__":
    generate()
