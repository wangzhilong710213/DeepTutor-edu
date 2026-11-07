"""Generate logo_light.png — the white-line version of logo_black.png for
dark themes (Dark / Glass). The line pixels (opaque, non-near-white) are
inverted to white; the transparent background stays transparent.

Run once; the script is idempotent (re-derives from the current logo_black).
"""
from __future__ import annotations

import sys

from PIL import Image

SRC = "public/logo_black.png"
OUT = "public/logo_light.png"


def invert_lines(im: Image.Image) -> Image.Image:
    """Keep the alpha channel, set every opaque pixel's RGB to white."""
    im = im.convert("RGBA")
    px = im.load()
    w, h = im.size
    for y in range(h):
        for x in range(w):
            r, g, b, a = px[x, y]
            # Opaque-ish pixels become white. Semi-transparent edge pixels get
            # their RGB pushed toward white too, so the anti-aliased edge
            # reads as a clean white rim rather than a dark halo.
            if a > 0:
                # Blend toward white proportionally to opacity.
                t = a / 255
                nr = int(round((255 - r) * t + r))
                ng = int(round((255 - g) * t + g))
                nb = int(round((255 - b) * t + b))
                px[x, y] = (nr, ng, nb, a)
    return im


def main() -> int:
    src = Image.open(SRC)
    out = invert_lines(src)
    out.save(OUT, "PNG", optimize=True)
    import os
    print(f"{OUT}: {out.size[0]}x{out.size[1]}  {os.path.getsize(OUT)/1024:.0f} KB")
    print("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
