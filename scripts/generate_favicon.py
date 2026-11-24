#!/usr/bin/env python3
"""Generate the browser icons in assets/ from assets/logo.png.

The full logo (dog, disc and wordmark) is unreadable at 16 px, so the icons use just Olly's face, cropped
from the logo with a transparent background:

  assets/favicon.ico            16/32/48/64 px, for browsers that ask for /favicon.ico
  assets/favicon.png            192 px, transparent, for <link rel="icon">
  assets/apple-touch-icon.png   180 px on the UI background colour (iOS does not render transparency)

Run from the repository root with Pillow installed: python3 scripts/generate_favicon.py
"""
import sys
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    sys.exit("Pillow is required to generate the favicon. Run with a venv that has Pillow installed.")

ASSETS = Path(__file__).resolve().parent.parent / "assets"
LOGO = ASSETS / "logo.png"
# Olly's head and ears, in logo.png pixel coordinates (left, top, right, bottom). The wordmark sits below it.
FACE_BOX = (170, 10, 1000, 722)
# The CD overlaps the box on the right, below the floppy ear; its pixels are erased (left, top, right, bottom).
DISC_ERASE_BOX = (826, 336, 1000, 722)
# Share of the horizontal trim taken from the left (0 = all from the right edge, 1 = all from the left).
SIDE_BIAS = 0.5
UI_BACKGROUND = (11, 18, 32, 255)  # --bg in the web UI
ICO_SIZES = [(16, 16), (32, 32), (48, 48), (64, 64)]


def face_square(logo):
    """The face crop trimmed to its visible pixels, then cut to a square that fills the icon top to bottom.

    The face is wider than tall, so padding it to a square leaves blank bands above and below. Instead the
    square takes the full height and loses a sliver from each side (mostly the outer edge of the ears).
    """
    face = logo.crop(FACE_BOX)
    left, top = FACE_BOX[0], FACE_BOX[1]
    face.paste((0, 0, 0, 0), (DISC_ERASE_BOX[0] - left, DISC_ERASE_BOX[1] - top, DISC_ERASE_BOX[2] - left, DISC_ERASE_BOX[3] - top))
    face = face.crop(face.getchannel("A").getbbox())
    side = face.height
    excess = max(0, face.width - side)
    x = round(excess * SIDE_BIAS)
    return face.crop((x, 0, x + side, side)) if excess else face


def main():
    square = face_square(Image.open(LOGO).convert("RGBA"))

    square.resize((192, 192), Image.LANCZOS).save(ASSETS / "favicon.png", optimize=True)
    square.resize((256, 256), Image.LANCZOS).save(ASSETS / "favicon.ico", sizes=ICO_SIZES)

    touch = Image.new("RGBA", (180, 180), UI_BACKGROUND)
    inner = square.resize((164, 164), Image.LANCZOS)
    touch.paste(inner, (8, 8), inner)
    touch.convert("RGB").save(ASSETS / "apple-touch-icon.png", optimize=True)
    print("wrote favicon.ico, favicon.png and apple-touch-icon.png in", ASSETS)


if __name__ == "__main__":
    main()
