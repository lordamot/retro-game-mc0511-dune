#!/usr/bin/env python3
"""samples_tank.py - one feasible PNG: a Siege Tank standing on sand.

Independent graphics downgrade for the УКНЦ (NOT the ZX-port method).
Pure Floyd-Steinberg error diffusion straight to the machine's hardware
YRGB palette - the highest-quality reduction for a fixed small palette,
preserving shading/detail with blue-noise dither.  Alpha is preserved.

The palette is the УКНЦ's real YRGB colours (a channel is 128 without the
bright bit, 255 with it).  We pick the 8 slots that best serve a desert
battlefield; every output pixel is one of them, so the image is exactly
what the hardware can show.

Output: samples/siege-tank-on-sand.png
Usage: python3 tools/samples_tank.py [--scale 2]
"""

import argparse
import re
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
ZART = ROOT.parent / "retro-game-zxevo-dune/src/res/art"

# УКНЦ YRGB hardware colours chosen for a desert battlefield (8 slots).
PAL = [
    (0, 0, 0),        # black
    (128, 128, 0),    # olive  (dark yellow) - sand shadow
    (255, 255, 0),    # yellow - sand highlight
    (128, 0, 0),      # maroon - rock shadow / dark red
    (255, 0, 0),      # red    - spice / alerts
    (128, 128, 128),  # grey   - rock / metal
    (255, 255, 255),  # white  - metal highlight
    (0, 0, 255),      # blue   - house / UI
]


def dist2(a, b):
    return sum((x - y) ** 2 for x, y in zip(a, b))


def nearest(rgb, pal=None):
    pal = pal or PAL
    return min(range(len(pal)), key=lambda s: dist2(rgb, pal[s]))


def floyd_steinberg(im, pal=None):
    pal = pal or PAL
    im = im.convert("RGBA")
    w, h = im.size
    px = im.load()
    buf = [[list(px[x, y]) for x in range(w)] for y in range(h)]
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    op = out.load()
    for y in range(h):
        for x in range(w):
            r, g, b, a = buf[y][x]
            if a < 128:
                continue
            old = (r, g, b)
            new = pal[nearest(old, pal)]
            op[x, y] = new + (255,)
            err = [old[k] - new[k] for k in range(3)]
            for dx, dy, f in ((1, 0, 7 / 16), (-1, 1, 3 / 16),
                              (0, 1, 5 / 16), (1, 1, 1 / 16)):
                nx, ny = x + dx, y + dy
                if 0 <= nx < w and 0 <= ny < h and buf[ny][nx][3] >= 128:
                    for k in range(3):
                        buf[ny][nx][k] += err[k] * f
    return out


WARM = [(0,0,0),(128,128,0),(255,255,0),(128,0,0),(255,0,0),(255,255,255)]


def quantize_solid(im, pal=None):
    """Crisp nearest-colour for sprites (no diffusion -> clean edges)."""
    pal = pal or PAL
    im = im.convert("RGBA"); w,h = im.size; px = im.load()
    out = Image.new("RGBA",(w,h),(0,0,0,0)); op = out.load()
    for y in range(h):
        for x in range(w):
            r,g,b,a = px[x,y]
            if a >= 128:
                op[x,y] = pal[nearest((r,g,b),pal)] + (255,)
    return out


def load_frames():
    frames = {}
    for line in (ZART / "sprites.txt").read_text().splitlines():
        m = re.match(r"\s*(\d+)\s+house-p\{L\}\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(-?\d+)\s+(-?\d+)\s+(\S+)", line)
        if m:
            _, x, y, w, h, dx, dy, name = m.groups()
            frames[name] = (int(x), int(y), int(w), int(h), int(dx), int(dy))
    return frames


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--scale", type=int, default=3)
    ap.add_argument("--out", default="samples/siege-tank-on-sand.png")
    args = ap.parse_args(argv)

    frames = load_frames()
    sheet = Image.open(ZART / "sprites/house-p1.png").convert("RGBA")
    icons = Image.open(ZART / "icons.png").convert("RGBA")

    # ---- sand terrain: cartridge ground icons, error-diffused ----
    cols, rows = 6, 5
    terrain = Image.new("RGB", (cols * 32, rows * 32))
    seq = [0x7F, 0x8F, 0x7F, 0x9F, 0x7F, 0x8F, 0x9F, 0x7F]
    i = 0
    for r in range(rows):
        for c in range(cols):
            n = seq[i % len(seq)]; i += 1
            x, y = (n % 16) * 32, (n // 16) * 32
            tile = icons.crop((x, y, x + 32, y + 32))
            terrain.paste(floyd_steinberg(tile, WARM).convert("RGB"), (c * 32, r * 32))

    # ---- siege tank, stationary: hull + turret, error-diffused ----
    hb, tb = frames["siege.hull.o2"], frames["siege.turret.o2"]
    hull = sheet.crop((hb[0], hb[1], hb[0] + hb[2], hb[1] + hb[3]))
    turret = sheet.crop((tb[0], tb[1], tb[0] + tb[2], tb[1] + tb[3]))
    hull_q, turret_q = quantize_solid(hull), quantize_solid(turret)
    tank = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    tank.paste(hull_q, (hb[4] + 16, hb[5] + 16), hull_q)
    tank.paste(turret_q, (tb[4] + 16, tb[5] + 16), turret_q)

    sc = args.scale
    tank_big = tank.resize((32 * sc, 32 * sc), Image.NEAREST)
    tx = (terrain.width - tank_big.width) // 2
    ty = (terrain.height - tank_big.height) // 2
    terrain.paste(tank_big, (tx, ty), tank_big)

    out = ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    terrain.save(out)
    used = {terrain.getpixel((x, y)) for y in range(terrain.height)
            for x in range(terrain.width)}
    print(f"wrote {out} {terrain.size}")
    print(f"colors used: {len(used)}; all in hardware palette: {used <= set(PAL)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
