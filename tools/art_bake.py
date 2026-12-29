#!/usr/bin/env python3
"""art_bake.py - editable 24-bit BMP tilesets -> UKNC universal tile atlas.

Reads the hand-editable 24-bit BMP tilesets under src/res/tiles/
(terrain / buildings / other, produced by tools/art_prebuild.py) and
their paired .txt files, and bakes ONE universal 194-tile atlas shared
across all 27 campaign missions (cached in build/uni_tiles.cache):

  * Plane-0 halves (<= 128 unique x 128 B = 16 KB) -> RAM0 P0_TILE_BASE
  * Planes 1+2 halves (all 194 tiles tiny-LZ compressed) -> gap2 WIN_TILE_BASE
  * CPU lookup tables (RES_OFF + icons + LAND_OF) -> TILES_UNI

Pixel rule: every tile pixel is either one of the 8 machine palette
colours (exact match -> that slot) or the tileset's transparent marker
colour (-> slot 0, like the cartridge's alpha-0).  Anything else is a hard
error naming the tile and the pixel - hand edits must stay in palette.

Usage:
    python3 tools/art_bake.py [--cache-dir build] [--force]
"""

import argparse
import os
import sys
from pathlib import Path

from PIL import Image

import map_view as mv
import artlib

ROOT = Path(__file__).resolve().parent.parent

TILESETS = ("terrain", "buildings", "other")

# RGB -> slot for the machine palette (map_view.PAL); the transparent
# marker maps to slot 0, like the cartridge's alpha-0 pixels.
PAL_SLOT = {rgb: i for i, rgb in enumerate(mv.PAL)}


def read_tileset_txt(path):
    """One tileset .txt -> (transparent RGB, {name: (x, y, w, h, usage)})."""
    try:
        return artlib.read_atlas_txt(path)
    except (ValueError, OSError) as e:
        sys.exit(f"error: {e}")


class Tileset:
    """One .bmp + .txt pair: pixel lookup by tile name."""

    def __init__(self, stem, dirpath):
        self.stem = stem
        bmp, txt = dirpath / f"{stem}.bmp", dirpath / f"{stem}.txt"
        if not bmp.exists() or not txt.exists():
            sys.exit(f"error: missing {bmp} / {txt} - run `make art`")
        self.transparent, self.entries = read_tileset_txt(txt)
        if self.transparent in PAL_SLOT:
            sys.exit(f"error: {txt.name}: transparent colour "
                     f"#{self.transparent[0]:02x}{self.transparent[1]:02x}"
                     f"{self.transparent[2]:02x} is a machine palette "
                     f"colour - pick one that is not (slot "
                     f"{PAL_SLOT[self.transparent]})")
        self.im = Image.open(bmp).convert("RGB")
        self.px = self.im.load()

    def tile(self, name):
        """The 32x32 slot rows of one tile, or None if not in this set."""
        if name not in self.entries:
            return None
        x, y, w, h, _usage = self.entries[name]
        # _usage is the forward hook (artlib.USAGE_OPTIONS); every tile is
        # "plain" for now, so the conversion below is the whole story.
        if w != 32 or h != 32:
            sys.exit(f"error: {self.stem}.txt: tile {name} is {w}x{h}, "
                     f"not 32x32")
        rows = []
        for dy in range(32):
            row = []
            for dx in range(32):
                rgb = self.px[x + dx, y + dy]
                if rgb == self.transparent:
                    row.append(0)               # marker -> slot 0 (black)
                elif rgb in PAL_SLOT:
                    row.append(PAL_SLOT[rgb])
                else:
                    sys.exit(f"error: {self.stem}.bmp tile {name}: pixel "
                             f"({dx},{dy}) is #{rgb[0]:02x}{rgb[1]:02x}"
                             f"{rgb[2]:02x}, not a machine palette colour "
                             f"or the transparent marker "
                             f"#{self.transparent[0]:02x}"
                             f"{self.transparent[1]:02x}"
                             f"{self.transparent[2]:02x}")
            rows.append(row)
        return rows


_TILESET_CACHE = None


def _get_tileset_lookup():
    global _TILESET_CACHE
    if _TILESET_CACHE is None:
        sets = [Tileset(s, ROOT / "src/res/tiles") for s in TILESETS]
        lookup = {}
        for st in sets:
            for name in st.entries:
                if name in lookup:
                    sys.exit(f"error: tile name {name} appears in more than one tileset")
                lookup[name] = st
        il = artlib.read_icon_landscape(ROOT / "src/res/data/tables.txt")
        _TILESET_CACHE = (lookup, il, {})
    return _TILESET_CACHE


_UNI_CACHE = None


def _uni_dep_mtime():
    deps = [
        Path(__file__),
        ROOT / "tools/artlib.py",
        ROOT / "tools/map_view.py",
        ROOT / "src/res/data/tables.txt",
        mv.ART / "structanims.txt",
    ]
    for stem in TILESETS:
        deps.append(ROOT / f"src/res/tiles/{stem}.bmp")
        deps.append(ROOT / f"src/res/tiles/{stem}.txt")
    for m in range(1, 28):
        deps.append(ROOT / f"src/res/data/maps/map{m:02d}.txt")
    return max(p.stat().st_mtime for p in deps)


def bake_universal_tiles(cache_dir=None, force=False):
    """Build ONE universal 194-tile atlas shared across all 27 missions.

    All 116 terrain icons (map01..map27) + all 77 built/rubble/slab/wall/bloom
    icons + fog = 194 tiles:
      - 128 unique Plane-0 halves (16,384 B = 32 blocks) -> RAM0 P0_TILE_BASE
      - ALL 194 tiles tiny-LZ compressed (~23.8 KB = 47 blocks) -> gap2 WIN_TILE_BASE
      - 0 bytes of TILES_RLE in CPU RAM! Only RES_OFF (388 B) + TILE_P0_IDX (194 B)
        + LAND_OF (194 B) = 776 B in CPU RAM!
    Rubble 347..352 and 353..356 stay contiguous in idx_of.
    """
    global _UNI_CACHE, _TILESET_CACHE
    if force:
        _UNI_CACHE = None
        _TILESET_CACHE = None
    if _UNI_CACHE is not None:
        return _UNI_CACHE
    import pickle
    cache_path = Path(cache_dir) / "uni_tiles.cache" if cache_dir else None
    if not force and cache_path and cache_path.exists():
        try:
            if cache_path.stat().st_mtime >= _uni_dep_mtime():
                with open(cache_path, "rb") as f:
                    cached = pickle.load(f)
                if isinstance(cached, dict) and cached.get("_ver") == 1:
                    _UNI_CACHE = cached
                    return _UNI_CACHE
        except Exception:
            pass
    import re
    lookup, il, tile_cache = _get_tileset_lookup()
    all_map_ic = set()
    for m in range(1, 28):
        g = mv.read_map(ROOT / f"src/res/data/maps/map{m:02d}.txt")
        all_map_ic |= {n for row in g for n in row}
    sa = (mv.ART / "structanims.txt").read_text()
    b_ic = set(range(347, 357)) | {34, 126, 208}
    for m in re.finditer(r"\s*built:\s+([\$0-9A-Fa-f ]+)", sa):
        for v in m.group(1).split():
            ic = int(v.lstrip("$"), 16)
            if ic in (235, 236, 237, 238):   # unused blank House of IX icons
                continue
            b_ic.add(ic)
    # Non-player GEN slabs/walls get distinct universal tile slots sharing
    # the same art/landscape as 126/34 (ownership marker for CHECK_TOUCH).
    ENEMY_GEN_ALIAS = {1126: 126, 1034: 34}
    all_icons = sorted(all_map_ic | b_ic | set(ENEMY_GEN_ALIAS))

    def tile_halves(name):
        if name not in tile_cache:
            st = lookup.get(name)
            if st is None:
                sys.exit(f"error: universal tile {name!r} missing in src/res/tiles")
            h, p0 = artlib.tile_bytes(st.tile(name))
            s = artlib.lz_compress(h)
            if artlib.lz_decompress(s, 256) != h:
                sys.exit(f"error: LZ round-trip failed for tile {name}")
            tile_cache[name] = (bytes(h), bytes(p0), s)
        return tile_cache[name]

    def icon_name(n):
        return str(ENEMY_GEN_ALIAS.get(n, n))

    used = all_icons
    ntiles = 1 + len(used)
    idx_of = {n: i + 1 for i, n in enumerate(used)}

    win_blob = bytearray()
    seen_win = {}
    res_off = [0]                           # tile 0 (fog) draws direct 0-fill, never unpacked
    for n in used:
        h, _p0, s = tile_halves(icon_name(n))
        woff = seen_win.get(h)
        if woff is None:
            woff = len(win_blob) // 2       # window word offset from WIN_TILE_BASE
            seen_win[h] = woff
            win_blob += s
            if len(win_blob) & 1:
                win_blob.append(0)          # even-align every gap2 LZ stream
        res_off.append(woff)

    res_off_bin = b"".join(o.to_bytes(2, "little") for o in res_off)

    # Deduplicate Plane-0 halves (tile 0 = fog at slot 0)
    p0_uniq, p0_map, p0_idx = [], {}, bytearray()
    for n in [None] + list(used):
        _, p0, _ = tile_halves("fog" if n is None else icon_name(n))
        u = p0_map.get(p0)
        if u is None:
            u = len(p0_uniq)
            p0_map[p0] = u
            p0_uniq.append(p0)
        p0_idx.append(u)
    if len(p0_uniq) > 255:
        sys.exit(f"error: universal P0 unique tile count {len(p0_uniq)} > 255")
    p0_blob = bytearray(b"".join(p0_uniq))
    p0_pad = ((len(p0_blob) + 511) // 512) * 512
    p0_blob += b"\0" * (p0_pad - len(p0_blob))

    rubble_base = [0] * 7
    for lay, start, cnt in ((3, 353, 4), (5, 347, 6)):
        b = idx_of[start]
        if any(idx_of.get(start + k) != b + k for k in range(cnt)):
            sys.exit(f"error: rubble icons {start}..{start+cnt-1} not contiguous")
        rubble_base[lay] = b

    land = bytearray([255] * ntiles)
    for n in used:
        src = ENEMY_GEN_ALIAS.get(n, n)
        t = il[src] if src < len(il) else -1
        land[idx_of[n]] = t if t >= 0 else 255
    if len(p0_idx) & 1:
        p0_idx.append(0)
    if len(land) & 1:
        land.append(255)

    _UNI_CACHE = {
        "_ver": 1,
        "ntiles": ntiles, "tile_split": 0,
        "tile_p0w": p0_pad // 2, "tile_p0b": p0_pad,
        "tile_win_w": len(win_blob) // 2,
        "rubble_base": rubble_base,
        "rle_blob": b"", "res_off_bin": res_off_bin,
        "p0_idx_bin": bytes(p0_idx), "land_bin": bytes(land),
        "tiles_p0": bytes(p0_blob), "tiles_win": bytes(win_blob),
        "slab_tile": idx_of[126], "wall_tile": idx_of[34],
        "enemy_slab_tile": idx_of[1126], "enemy_wall_tile": idx_of[1034],
        "bloom_tile": idx_of[208],
        "idx_of": idx_of,
    }
    if cache_path:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache_path.with_name(f".{cache_path.name}.{os.getpid()}.tmp")
            with open(tmp, "wb") as f:
                pickle.dump(_UNI_CACHE, f, protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(tmp, cache_path)
        except OSError:
            pass
    return _UNI_CACHE


def remap_bstamp(raw, idx_of):
    """Remap raw bstamp icons and pack to compact 2 B headers/entries.

    Raw compile_mission layout: count(w), per type type(w)/n(b)/pad(b),
    n x (offset(w), icon(w)).  Compact runtime layout: count(w), per type
    type(b)/n(b), n x (offset(b), icon(b)).
    """
    pos = 0
    nb = int.from_bytes(raw[pos:pos + 2], "little"); pos += 2
    out = bytearray(raw[0:2])
    for _ in range(nb):
        t = int.from_bytes(raw[pos:pos + 2], "little")
        n = raw[pos + 2]; pos += 4
        if t > 255 or n > 255:
            sys.exit(f"error: bstamp type/count out of byte range: {t}/{n}")
        out += bytes((t, n))
        for _j in range(n):
            off = int.from_bytes(raw[pos:pos + 2], "little")
            ic = int.from_bytes(raw[pos + 2:pos + 4], "little")
            pos += 4
            ti = idx_of[ic]
            if off > 255 or ti > 255:
                sys.exit(f"error: bstamp offset/icon out of byte range: {off}/{ti}")
            out += bytes((off, ti))
    return bytes(out)


def remap_mission(seed, mis_res, uni):
    """Map one mission's grid, stamps, bstamp, and gens onto the universal tiles."""
    idx_of = uni["idx_of"]
    grid = mv.read_map(ROOT / f"src/res/data/maps/map{seed:02d}.txt")
    H, W = len(grid), len(grid[0])
    map_icon_raw = bytes(idx_of[n] for row in grid for n in row)
    map_icon_64 = bytearray(4096)
    for y, row in enumerate(grid):
        for x, n in enumerate(row):
            map_icon_64[y * 64 + x] = idx_of[n]

    stamps_b = bytearray(mis_res["stamps_bin"])
    pos = 0
    nst = int.from_bytes(stamps_b[pos:pos + 2], "little"); pos += 2
    for _ in range(nst):
        k = int.from_bytes(stamps_b[pos + 4:pos + 6], "little"); pos += 6
        for _j in range(k):
            ic = int.from_bytes(stamps_b[pos + 2:pos + 4], "little")
            stamps_b[pos + 2:pos + 4] = idx_of[ic].to_bytes(2, "little")
            pos += 4

    bstamp_b = remap_bstamp(mis_res["bstamp_bin"], idx_of)

    gens_b = bytearray(mis_res["gens_bin"])
    pos = 0
    ng = int.from_bytes(gens_b[pos:pos + 2], "little"); pos += 2
    for _ in range(ng):
        ic = int.from_bytes(gens_b[pos + 2:pos + 4], "little")
        gens_b[pos + 2:pos + 4] = idx_of[ic].to_bytes(2, "little")
        pos += 4

    return {
        "map_w": W, "map_h": H,
        "map_icon": bytes(map_icon_64), "map_icon_raw": map_icon_raw,
        "stamps_bin": bytes(stamps_b), "bstamp_bin": bytes(bstamp_b),
        "gens_bin": bytes(gens_b),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="Bake universal UKNC tile atlas from src/res/tiles.")
    ap.add_argument("--cache-dir", default="build",
                    help="directory for uni_tiles.cache (default: build)")
    ap.add_argument("--force", action="store_true",
                    help="ignore uni_tiles.cache and rebake all tiles")
    args = ap.parse_args(argv)
    cache_dir = Path(args.cache_dir)
    if not cache_dir.is_absolute():
        cache_dir = ROOT / cache_dir
    if args.force:
        (cache_dir / "uni_tiles.cache").unlink(missing_ok=True)
    uni = bake_universal_tiles(cache_dir=cache_dir, force=args.force)
    print(f"art_bake: universal {uni['ntiles']} tiles, "
          f"P0 {uni['tile_p0b']}/16384 B, gap2 win {len(uni['tiles_win'])} B")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())