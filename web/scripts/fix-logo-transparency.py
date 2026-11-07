"""Make the white background of the new brand images transparent + downscale.

Flood-fills from the image border so only *background-connected* near-white
pixels become transparent. Interior white (e.g. the "AI" letters inside
logo_black.png) is preserved because it is not connected to the edge.
"""
from __future__ import annotations

import os
import sys
from collections import deque

from PIL import Image

# (input, output, target_max_edge, white_tolerance)
# 容差 60：吃掉线条边缘的抗锯齿灰白残边（原图 1285px 大图画到 22px 时
# 边缘浅灰像素在 20 容差下吃不掉，会留下毛糙白圈）。
JOBS = [
    ("public/logo.png", "public/logo.png", 512, 60),
    ("public/banner.png", "public/banner.png", 1024, 60),
    ("public/logo_black.png", "public/logo_black.png", 512, 60),
]


def is_white(r: int, g: int, b: int, tol: int) -> bool:
    return r >= 255 - tol and g >= 255 - tol and b >= 255 - tol


def flood_transparent(im: Image.Image, tol: int) -> Image.Image:
    """Set background-connected near-white pixels to fully transparent."""
    im = im.convert("RGBA")
    w, h = im.size
    px = im.load()

    seen = [[False] * w for _ in range(h)]
    queue: deque[tuple[int, int]] = deque()

    for x in range(w):
        for y in (0, h - 1):
            r, g, b, _a = px[x, y]
            if is_white(r, g, b, tol):
                queue.append((x, y))
                seen[y][x] = True
    for y in range(h):
        for x in (0, w - 1):
            if not seen[y][x]:
                r, g, b, _a = px[x, y]
                if is_white(r, g, b, tol):
                    queue.append((x, y))
                    seen[y][x] = True

    while queue:
        x, y = queue.popleft()
        r, g, b, _a = px[x, y]
        px[x, y] = (r, g, b, 0)
        for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if 0 <= nx < w and 0 <= ny < h and not seen[ny][nx]:
                r, g, b, _a = px[nx, ny]
                if is_white(r, g, b, tol):
                    seen[ny][nx] = True
                    queue.append((nx, ny))
    return im


def downscale(im: Image.Image, max_edge: int) -> Image.Image:
    w, h = im.size
    if max(w, h) <= max_edge:
        return im
    scale = max_edge / max(w, h)
    new_w = max(2, round(w * scale))
    new_h = max(2, round(h * scale))
    return im.resize((new_w, new_h), Image.LANCZOS)


def main() -> int:
    for src, out, max_edge, tol in JOBS:
        original = Image.open(src)
        im = flood_transparent(original, tol)
        im = downscale(im, max_edge)
        im.save(out, "PNG", optimize=True)
        alpha = im.getchannel("A")
        tr = sum(1 for v in alpha.getdata() if v == 0)
        total = im.size[0] * im.size[1]
        print(
            f"{out}: {im.size[0]}x{im.size[1]}  "
            f"{tr / total * 100:.0f}% transparent  "
            f"{os.path.getsize(out) / 1024:.0f} KB"
        )
    print("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
