#!/usr/bin/env python3
"""Generate assets/menu.png at 1920x1080 for OllyPXE iPXE framebuffer console.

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

ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / "assets"
BANNER_PATH = ASSETS / "banner.png"
OUTPUT_PATH = ASSETS / "menu.png"

W, H = 1920, 1080
SIDEBAR_W = 380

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

# Fonts
font_paths = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
]

f_title = ImageFont.truetype(font_paths[0], 15)
f_sub = ImageFont.truetype(font_paths[1], 13)
f_btn_title = ImageFont.truetype(font_paths[0], 14)
f_btn_sub = ImageFont.truetype(font_paths[1], 11)
f_btn_key = ImageFont.truetype(font_paths[2], 13)
f_sec = ImageFont.truetype(font_paths[0], 11)
f_stat_lbl = ImageFont.truetype(font_paths[1], 12)
f_stat_val = ImageFont.truetype(font_paths[3], 12)
f_foot = ImageFont.truetype(font_paths[1], 12)
f_foot_bold = ImageFont.truetype(font_paths[0], 12)


def generate():
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)

    # 1. Sidebar background and border
    draw.rectangle([0, 0, SIDEBAR_W, H], fill=PANEL)
    draw.line([SIDEBAR_W, 0, SIDEBAR_W, H], fill=LINE, width=1)

    # 2. Top-left Banner Logo
    if BANNER_PATH.exists():
        banner = Image.open(BANNER_PATH).convert("RGBA")
        bbox = banner.getbbox()
        if bbox:
            banner_cropped = banner.crop(bbox)
            bw = 330
            bh = int(bw * banner_cropped.height / banner_cropped.width)
            banner_resized = banner_cropped.resize((bw, bh), Image.Resampling.LANCZOS)
            img.paste(banner_resized, (25, 22), banner_resized)

    # Divider below banner
    draw.line([20, 125, 360, 125], fill=LINE, width=1)

    # Helper: draw interactive-styled button in sidebar
    def draw_nav_button(y, label, subtext, key, is_active=False):
        x1, x2 = 20, 360
        h = 48
        bg_col = HOVER if is_active else PANEL2
        draw.rounded_rectangle([x1, y, x2, y + h], radius=6, fill=bg_col, outline=LINE, width=1)

        draw.text((x1 + 14, y + 8), label, font=f_btn_title, fill=TEXT)
        draw.text((x1 + 14, y + 27), subtext, font=f_btn_sub, fill=MUTED)

        kw, kh = 28, 24
        kx = x2 - kw - 12
        ky = y + 12
        draw.rounded_rectangle([kx, ky, kx + kw, ky + kh], radius=4, fill=TAG_ACTIVE, outline=ACCENT if is_active else LINE, width=1)
        draw.text((kx + 8, ky + 4), key, font=f_btn_key, fill=ACCENT)

    # Section 1: Categories
    draw.text((24, 142), "BOOT NAVIGATION", font=f_sec, fill=MUTED)
    draw_nav_button(164, "All ISO Images", "Complete installer library", "A", is_active=True)
    draw_nav_button(220, "Operating Systems", "Linux, Windows, PVE, PBS", "O")
    draw_nav_button(276, "Utilities & Tools", "Clonezilla, Rescue & Diag", "U")

    # Section 2: System Targets
    draw.line([20, 338, 360, 338], fill=LINE, width=1)
    draw.text((24, 354), "SYSTEM TARGETS", font=f_sec, fill=MUTED)
    draw_nav_button(376, "Boot Local Disk", "Chainload HDD / SSD / NVMe", "L")
    draw_nav_button(432, "Return to Firmware", "Reboot to UEFI / BIOS setup", "F")

    # Section 3: Shortcuts Reference Card
    draw.line([20, 498, 360, 498], fill=LINE, width=1)
    draw.text((24, 514), "CONTROLS & SHORTCUTS", font=f_sec, fill=MUTED)

    card_y = 536
    draw.rounded_rectangle([20, card_y, 360, card_y + 195], radius=6, fill=PANEL2, outline=LINE, width=1)

    shortcuts = [
        ("Up / Down", "Navigate options"),
        ("Enter", "Boot selected item"),
        ("A", "Show all ISOs"),
        ("O", "Filter Operating Systems"),
        ("U", "Filter Utilities & Tools"),
        ("L", "Boot local disk"),
        ("F", "Enter UEFI setup"),
        ("Esc / Ctrl-C", "iPXE command shell"),
    ]

    sy = card_y + 12
    for k, desc in shortcuts:
        draw.text((32, sy), k, font=f_stat_val, fill=ACCENT)
        draw.text((140, sy), desc, font=f_stat_lbl, fill=MUTED)
        sy += 22

    # Section 4: Service Status (Jobs & Activity style from web UI)
    draw.line([20, 880, 360, 880], fill=LINE, width=1)
    draw.text((24, 896), "SERVICE STATUS", font=f_sec, fill=MUTED)

    # READY Pill tag
    tag_x, tag_y = 290, 892
    draw.rounded_rectangle([tag_x, tag_y, tag_x + 70, tag_y + 22], radius=4, fill="#0e2e22", outline=OK_COLOR, width=1)
    draw.ellipse([tag_x + 8, tag_y + 8, tag_x + 14, tag_y + 14], fill=OK_COLOR)
    draw.text((tag_x + 20, tag_y + 4), "READY", font=f_btn_key, fill=OK_COLOR)

    stat_y = 926
    draw.rounded_rectangle([20, stat_y, 360, stat_y + 130], radius=6, fill=PANEL2, outline=LINE, width=1)

    stats = [
        ("Host", "192.0.2.53:16001"),
        ("Mode", "iPXE 1080p Framebuffer"),
        ("Portal", "ollypxe.example.com"),
        ("Protocol", "HTTP & TFTP / SANBOOT"),
        ("Default", "Local HDD / SSD (60s)"),
    ]
    sty = stat_y + 12
    for lbl, val in stats:
        draw.text((32, sty), lbl, font=f_stat_lbl, fill=MUTED)
        draw.text((115, sty), val, font=f_stat_val, fill=TEXT)
        sty += 23

    # Main Area: Top Header Bar
    draw.rectangle([SIDEBAR_W + 1, 0, W, 52], fill=PANEL2)
    draw.line([SIDEBAR_W + 1, 52, W, 52], fill=LINE, width=1)

    draw.text((SIDEBAR_W + 25, 17), "OllyPXE Boot Manager", font=f_title, fill=TEXT)
    draw.text((SIDEBAR_W + 205, 18), "—   Automated OS & Utility Deployment Environment", font=f_sub, fill=MUTED)
    draw.text((W - 320, 18), "HomeLAN Infrastructure  •  1080p", font=f_sub, fill=ACCENT)

    # Main Area: Bottom Status Bar
    draw.rectangle([SIDEBAR_W + 1, H - 42, W, H], fill=PANEL2)
    draw.line([SIDEBAR_W + 1, H - 42, W, H - 42], fill=LINE, width=1)

    draw.text((SIDEBAR_W + 25, H - 28), "Navigation:", font=f_foot_bold, fill=ACCENT)
    draw.text(
        (SIDEBAR_W + 105, H - 28),
        "↑/↓ Move cursor   •   Enter Boot   •   [A] All   •   [O] OS   •   [U] Utilities   •   [L] Local   •   [F] Firmware",
        font=f_foot,
        fill=MUTED,
    )
    draw.text((W - 200, H - 28), "Esc / Ctrl-C : Shell", font=f_foot, fill=MUTED)

    # Save optimized PNG
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    img.save(OUTPUT_PATH, "PNG", optimize=True)
    print(f"Generated {OUTPUT_PATH} ({os.path.getsize(OUTPUT_PATH)} bytes, {W}x{H})")


if __name__ == "__main__":
    generate()
