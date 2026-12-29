#!/usr/bin/env python3
"""map_view.py - render a cartridge battlefield in the UKNC's 8 colours.

The M1 art-pipeline proof: read a map (src/res/data/maps/mapNN.txt, a 32x32
grid of ground-icon indices), cut each 32x32 icon out of the cartridge's
icons.png (RGBA in the Mega Drive's own colours), quantise it to the УКНЦ's
8-slot YRGB palette with the ZX port's nearest-colour + parity-checkerboard
dither, and compose the battlefield.  Writes a full-map preview and a
320x256 viewport crop, and prints the terrain spread + slot histogram so the
result is verified from pixels, not vision.

The palette is the emulator's exact YRGB->RGB (ScreenView_StandardRGBColors,
tools/uknc-emu): a channel is 128 when its YRGB bit is
set without the bright bit, 255 with it.  The 8 slots are src/defs.mac's
PALWORD1/2 (black, olive, yellow, blue, red, grey, white, maroon).

Usage:
    python3 tools/map_view.py [MAPNUM] [--out DIR] [--icons PNG]
"""

import argparse
from collections import Counter
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
ART = ROOT / "src/res/art"
ZART = ROOT.parent / "retro-game-zxevo-dune/src/res/art"

# slot -> RGB, exactly as the machine/emulator shows it (defs.mac PALWORD)
PAL = [
    (0, 0, 0),        # 0 black   (fog, backdrop)
    (128, 128, 0),    # 1 olive   (sand base, dune shadow)
    (255, 255, 0),    # 2 yellow  (sand highlight)
    (0, 0, 255),      # 3 blue    (player house)
    (255, 0, 0),      # 4 red     (spice, damage)
    (128, 128, 128),  # 5 grey    (rock, metal)
    (255, 255, 255),  # 6 white   (text, UI)
    (128, 0, 0),      # 7 maroon  (rock shadow, enemy house)
]


def dist2(a, b):
    return sum((x - y) ** 2 for x, y in zip(a, b))


# Squared-RGB distance within which a cartridge colour snaps to ONE slot
# instead of dithering.  1500 (~39 RGB units) kept a lot of the cartridge's
# checkerboard dither; 9000 snaps the cartridge's own flat colours (the
# dominant sand tan sits ~8400 from olive, the light tans ~19000 from
# yellow) to solid fills - the art becomes LZ-friendly while preserving contrast.
# measured the trade).  Pair the cutoff with majority() below: without the
# vote the cartridge's scattered single-pixel texture dots survive as
# salt-and-pepper and hole every run.
SOLID_CUTOFF = 9000


def build_quant():
    """For each MD colour decide: one slot, or a parity checkerboard of two.

    Same idea as the ZX port's dune_art.py, but family-coherent: the YRGB
    palette has no tan, so a pure nearest-mean dither puts grey (rock) into
    sand.  Warm colours (R>B: sand, dune, spice) dither only within the
    yellow/olive/red/maroon family; neutrals (rock, metal) within
    grey/white/black/maroon.  A colour within SOLID_CUTOFF of a slot is
    drawn solid; an in-between one is a fixed (x+y)&1 checkerboard of the
    two same-family slots whose mean is nearest.  Apply majority() to the
    slot grid afterwards to drop the source's isolated texture dots.
    """
    WARM = {1, 2, 4, 7}        # olive, yellow, red, maroon
    NEUT = {0, 5, 6, 7}        # black, grey, white, maroon (shadow)
    pairs = []
    for fam in (WARM, NEUT):
        fl = sorted(fam)
        for i, a in enumerate(fl):
            for b in fl[i + 1:]:
                mean = tuple((PAL[a][k] + PAL[b][k]) / 2 for k in range(3))
                pairs.append((a, b, mean, fam))
    cache = {}

    def quant(rgb):
        if rgb in cache:
            return cache[rgb]
        r, g, b = rgb
        fam = WARM if (r - b) > 40 else NEUT
        best_s = min(sorted(fam), key=lambda s: dist2(rgb, PAL[s]))
        e_s = dist2(rgb, PAL[best_s])
        if e_s <= SOLID_CUTOFF:             # close enough: solid slot
            rep = (best_s, best_s)
        else:
            fp = [p for p in pairs if p[3] is fam]
            a, b, _, _ = min(fp, key=lambda p: dist2(rgb, p[2]))
            rep = (a, b)
        cache[rgb] = rep
        return rep

    return quant


def majority(grid):
    """3x3 majority vote over a 2-D slot grid: drop isolated texture dots.

    The cartridge source carries scattered single-pixel dots (edge/texture
    colours); with the dither reduced they survive as salt-and-pepper on
    solid fill and hole every RLE run.  A pixel flips to the majority slot
    of its 3x3 neighbourhood only when that majority is >= 6 of 9, so edges
    and checkerboard dither (5 vs 4) survive and only lone dots die.
    Returns a new grid; the input is not modified.
    """
    out = [row[:] for row in grid]
    h, w = len(grid), len(grid[0])
    for y in range(h):
        for x in range(w):
            c = Counter()
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    yy, xx = y + dy, x + dx
                    if 0 <= yy < h and 0 <= xx < w:
                        c[grid[yy][xx]] += 1
            top, n = c.most_common(1)[0]
            if n >= 6 and top != grid[y][x]:
                out[y][x] = top
    return out


def load_icons(icons_png):
    im = Image.open(icons_png).convert("RGBA")
    return im


def icon_pixels(im, n):
    col, row = n % 16, n // 16
    return im.crop((col * 32, row * 32, col * 32 + 32, row * 32 + 32))


def read_map(path):
    rows = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("scale"):
            continue
        rows.append([int(x, 16) for x in line.split()])
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("mapnum", nargs="?", type=int, default=1)
    ap.add_argument("--out", default="tmp")
    ap.add_argument("--icons", default=None)
    args = ap.parse_args(argv)

    icons_png = Path(args.icons) if args.icons else (
        ART / "icons.png" if (ART / "icons.png").exists() else ZART / "icons.png")
    mapp = ROOT / f"src/res/data/maps/map{args.mapnum:02d}.txt"
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    grid = read_map(mapp)
    H, W = len(grid), len(grid[0])
    im = load_icons(icons_png)
    quant = build_quant()

    # quantise each distinct icon once (family-coherent Bayer dither)
    used = sorted({n for row in grid for n in row})
    tiles = {}
    for n in used:
        px = icon_pixels(im, n).load()
        tile = [[0] * 32 for _ in range(32)]
        for y in range(32):
            for x in range(32):
                r, g, b, a = px[x, y]
                if a == 0:
                    tile[y][x] = 0          # backdrop / transparent -> black
                else:
                    sa, sb = quant((r, g, b))
                    tile[y][x] = sa if (x + y) & 1 == 0 else sb
        tiles[n] = tile

    # compose the full battlefield (W*32 x H*32)
    full = Image.new("RGB", (W * 32, H * 32))
    fp = full.load()
    slotcount = Counter()
    for cy in range(H):
        for cx in range(W):
            tile = tiles[grid[cy][cx]]
            for y in range(32):
                for x in range(32):
                    s = tile[y][x]
                    fp[cx * 32 + x, cy * 32 + y] = PAL[s]
                    slotcount[s] += 1
    full.save(out / f"map{args.mapnum:02d}-full.png")

    # a 320x256 viewport crop (10x8 cells) from the top-left
    view = full.crop((0, 0, 320, 256))
    view.save(out / f"map{args.mapnum:02d}-view.png")

    print(f"map{args.mapnum:02d}: {W}x{H} cells, {len(used)} distinct icons")
    print(f"  full {full.size} -> {out}/map{args.mapnum:02d}-full.png")
    print(f"  view 320x256 -> {out}/map{args.mapnum:02d}-view.png")
    tot = sum(slotcount.values())
    print("  slot histogram (palette index: share):")
    for s in range(8):
        print(f"    {s} {PAL[s]}: {slotcount[s]*100//tot}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
