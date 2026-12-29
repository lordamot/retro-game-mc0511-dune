#!/usr/bin/env python3
"""sprite_gen.py - sprite atlas -> UKNC masked-sprite plane data.

The pixel source is the committed, hand-editable atlas src/res/tiles/
units.bmp + units.txt (the quantised source frames tools/art_prebuild.py
packed from the cartridge sheets); the cartridge catalog sprites.txt is
still read for the structural anchors (dx, dy).  An off-palette, non-
marker atlas pixel is a hard error.  Emits the mission-1 unit sprites
(Soldier, Infantry, Trike: 8 facings, walk-0 frames), the Bullet (type
23), explosion frames 288/289/290 and the square/crosshair cursors, as
variable-size masked sprites:

  CPU planes 1+2: per row `cols` words of (mask word, data word); the mask
                  byte is duplicated into both planes' bytes.
  PPU plane 0:    per row `cols` bytes of (mask byte, data byte).

Each type is normalised to one canvas (W = cols*8, H rows) with a fixed
anchor (DX, DY): the frame's top-left goes at position+(dx,dy) per the
cartridge catalog, so the canvas top-left is position+(DX,DY) with DX a
multiple of 8 (word grid).  Descriptors (SPR_DESC, 48 entries = 3 types x
2 house slots x 8 dirs, aliases for ungenerated combos) give the runtime
the CPU/P0 offsets, size and anchor.  House slot 0 = Atreides line 1,
slot 1 = Ordos line 3 (mission 1); enemy Soldier gets dir 0 only (no AI
movement yet), Infantry/Trike are player-only in this mission.

  build/sprites.bin  CPU section then P0 section (blocks in generation
                     order); build/sprites.mac reservations + offset
                     words + descriptors (no P0 upload table - the
                     runtime derives uploads from the descriptors).
Usage: python3 tools/sprite_gen.py
"""

import argparse
import re
import sys
from pathlib import Path

from PIL import Image

import samples_tank as st
import map_view as mv
import artlib

ROOT = st.ROOT
ART = ROOT / "src/res/art"
ZART = st.ZART
# the machine's slot order (defs.mac PALWORD): samples_tank.PAL swaps
# slots 3/7 (maroon/blue), and the plane bits ARE the slot index
PAL = mv.PAL
PAL_SET = frozenset(PAL)        # membership test when rebuilding atlas px
PAL_IDX = {rgb: i for i, rgb in enumerate(PAL)}

# cartridge type -> (dir -> walk-0 frame id), from sprites.txt "== units"
UNIT_DEFS = [
    (4, {0: 64, 1: 67, 2: 67, 3: 67, 4: 70, 5: 73, 6: 73, 7: 73}),   # Soldier
    (2, {0: 40, 1: 43, 2: 43, 3: 43, 4: 46, 5: 49, 6: 49, 7: 49}),   # Infantry
    # Trike is a 16-direction unit (frames 124-139 = dirs 0-15).  The
    # engine moves in 8 octants (facing = octant*32), so pick the 8 frames
    # at 16-dir dirs 0,2,4,..14 (= N,NE,E,SE,S,SW,W,NW), NOT the first 8
    # consecutive frames (those are the N->SE east half -> wrong facing).
    (13, {0: 124, 1: 126, 2: 128, 3: 130, 4: 132, 5: 134, 6: 136, 7: 138}),  # Trike
    # Harvester: 8-direction (frames 156-163 = dirs 0-7, "base animation
    # 248" in the cartridge catalog).
    (16, {0: 156, 1: 157, 2: 158, 3: 159, 4: 160, 5: 161, 6: 162, 7: 163}),
    # Carryall: 8-direction empty (frames 0-7 in slot 0); loaded (frames 8-15)
    # live in slot 1 of Carryall's SPR_IDX block.
    (0, {0: 0, 1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6, 7: 7}),
]
# Full M1-M9 unit frame map (all 3 houses: Harkonnen, Atreides, Ordos + Sardaukar)
# Tuple (hull_fid, turret_fid) composes hull+turret at their cartridge (dx,dy).
UNIT_DEFS_ALL = {
    0:  {0: 0, 1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6, 7: 7},                 # Carryall
    1:  {0: 16, 1: 19, 2: 22, 3: 25, 4: 28, 5: 31, 6: 34, 7: 37},         # Thopter
    2:  {0: 40, 1: 43, 2: 43, 3: 43, 4: 46, 5: 49, 6: 49, 7: 49},         # Infantry
    3:  {0: 52, 1: 55, 2: 55, 3: 55, 4: 58, 5: 61, 6: 61, 7: 61},         # Troopers
    4:  {0: 64, 1: 67, 2: 67, 3: 67, 4: 70, 5: 73, 6: 73, 7: 73},         # Soldier
    5:  {0: 76, 1: 79, 2: 79, 3: 79, 4: 82, 5: 85, 6: 85, 7: 85},         # Trooper
    7:  {0: 100, 1: 101, 2: 102, 3: 103, 4: 104, 5: 105, 6: 106, 7: 107}, # Launcher
    8:  {0: 100, 1: 101, 2: 102, 3: 103, 4: 104, 5: 105, 6: 106, 7: 107}, # Deviator
    9:  {0: (249, 250), 1: (258, 251), 2: (259, 252), 3: (260, 253),
         4: (261, 254), 5: (262, 255), 6: (263, 256), 7: (264, 257)},     # Tank
    10: {0: (265, 266), 1: (274, 267), 2: (275, 268), 3: (276, 269),
         4: (277, 270), 5: (278, 271), 6: (279, 272), 7: (280, 273)},     # SiegeTank
    11: {0: 108, 1: 109, 2: 110, 3: 111, 4: 112, 5: 113, 6: 114, 7: 115}, # Devastator
    12: {0: 116, 1: 117, 2: 118, 3: 119, 4: 120, 5: 121, 6: 122, 7: 123}, # SonicTank
    13: {0: 124, 1: 126, 2: 128, 3: 130, 4: 132, 5: 134, 6: 136, 7: 138}, # Trike
    14: {0: 124, 1: 126, 2: 128, 3: 130, 4: 132, 5: 134, 6: 136, 7: 138}, # RaiderTrike
    15: {0: 140, 1: 142, 2: 144, 3: 146, 4: 148, 5: 150, 6: 152, 7: 154}, # Quad
    16: {0: 156, 1: 157, 2: 158, 3: 159, 4: 160, 5: 161, 6: 162, 7: 163}, # Harvester
    17: {0: 164, 1: 165, 2: 166, 3: 167, 4: 168, 5: 169, 6: 170, 7: 171}, # MCV
    25: {d: 281 for d in range(8)},                                       # Sandworm (fixed)
}
FIXED_UNIT_TYPES = frozenset((25,))
ROCKET_FRAMES = {0: 188, 1: 190, 2: 192, 3: 194, 4: 196, 5: 198, 6: 200, 7: 202}
ROCKET_TYPES = (18, 19, 20, 21, 22)
SONIC_TYPE = 24
SONIC_FRAME = 288
CARRY_TYPE = 0
THOPTER_TYPE = 1
CARRY_LOADED = {0: 8, 1: 9, 2: 10, 3: 11, 4: 12, 5: 13, 6: 14, 7: 15}

# The owner knob: cartridge house_marker.f0 (frame 319, 14x14 round orb at
# dx=1, dy=1 inside the bottom-left 16x16 quarter of the structure's
# bottom-left square; static - no rotation).
KNOB_FRAME = 319
KNOB_LINES = (1, 3)                 # M1 default (Atreides/Ordos)
ALL_HOUSE_LINES = (0, 1, 3)         # Harkonnen (0), Atreides (1), Ordos (3)
HOUSE_LINE = {0: 0, 1: 1, 2: 3, 3: 1, 4: 0, 5: 3}
CURSOR_FRAMES = [330, 331]          # square, crosshair (selected)
BULLET_TYPE = 23                    # cartridge unit type of the bullet
BULLET_FRAME = 220                  # fixed sheet, no house palette
EXP_FRAMES = [288, 289, 290]        # fx 0/1 steps (effects.txt), fixed sheet
HARV_FX_FRAMES = [282, 283, 284]    # Harvester harvesting dust (fixed.png)


def _iter_fids(spec):
    return spec if isinstance(spec, tuple) else (spec,)


def needed_frames():
    """Every (frame_id, line) the sprite build reads across M1-M9 houses."""
    reqs = []
    for ln in ALL_HOUSE_LINES:
        for ctype, dirs in UNIT_DEFS_ALL.items():
            if ctype in FIXED_UNIT_TYPES:
                continue
            for spec in dirs.values():
                for fid in _iter_fids(spec):
                    reqs.append((fid, ln))
            if ctype == CARRY_TYPE:
                reqs += [(fid, ln) for fid in CARRY_LOADED.values()]
        reqs.append((KNOB_FRAME, ln))
    for ctype in FIXED_UNIT_TYPES:
        for spec in UNIT_DEFS_ALL[ctype].values():
            for fid in _iter_fids(spec):
                reqs.append((fid, None))
    reqs += [(fid, None) for fid in ROCKET_FRAMES.values()]
    reqs.append((BULLET_FRAME, None))
    reqs += [(fid, None) for fid in EXP_FRAMES]
    reqs += [(fid, None) for fid in HARV_FX_FRAMES]
    reqs += [(fid, None) for fid in CURSOR_FRAMES]
    seen, uniq = set(), []
    for key in reqs:
        if key not in seen:
            seen.add(key)
            uniq.append(key)
    return uniq


_CATALOG = None
_FRAME_PIC_CACHE = {}
_SPR_PLANES_CACHE = {}
_SPR_FLIPS_CACHE = {}
_FONT8_GLYPHS = None
_REV_LUT = bytes(int(f"{b:08b}"[::-1], 2) for b in range(256))


def load_catalog():
    global _CATALOG
    if _CATALOG is None:
        frames = {}
        for line in (ART / "sprites.txt").read_text().splitlines():
            m = re.match(r"\s*(\d+)\s+(\S+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)"
                         r"\s+(-?\d+)\s+(-?\d+)\s+(\S+)", line)
            if m:
                i = int(m.group(1))
                frames[i] = (m.group(2), *map(int, m.groups()[2:8]))
        _CATALOG = frames
    return _CATALOG


_ATLAS = None                        # (RGB image, {name: (x,y,w,h)}, marker)


def sprite_atlas():
    """Load the committed units.bmp + units.txt sprite atlas (cached).

    The atlas is the hand-editable pixel source for every sprite: the
    quantised source frames art_prebuild packed from the cartridge sheets.
    """
    global _ATLAS
    if _ATLAS is None:
        base = ROOT / "src/res/tiles/units"
        try:
            transparent, entries = artlib.read_atlas_txt(
                base.with_suffix(".txt"))
        except (ValueError, OSError) as e:
            sys.exit(f"error: {e}")
        if transparent in PAL_SET:
            sys.exit("error: units.txt transparent colour is a machine "
                     "palette colour - it must be distinct from all 8")
        bmp = base.with_suffix(".bmp")
        if not bmp.exists():
            sys.exit(f"error: {bmp} missing - run `make art` first")
        _ATLAS = (Image.open(bmp).convert("RGB"), entries, transparent)
    return _ATLAS


def frame_pic(frames, i, line=None):
    """Frame i's pixels from units.bmp, rebuilt as RGBA + the cartridge
    (dx, dy) anchor.

    The atlas holds each pixel as a machine-palette colour, or the
    transparent marker where the cartridge pixel was alpha 0.  Rebuild RGBA
    - marker -> alpha 0, palette colour -> alpha 255 - and sprite_planes'
    st.nearest is idempotent on the exact palette colours, so the encoded
    planes come out byte-identical to reading the cartridge PNGs (compose
    is a hard overwrite on binary alpha, and the mask pattern is preserved).
    An off-palette, non-marker pixel is a hard error: hand edits must stay
    in palette.
    """
    key = (i, line)
    cached = _FRAME_PIC_CACHE.get(key)
    if cached is not None:
        return cached
    im, entries, transparent = sprite_atlas()
    name = str(i) if line is None else f"{i}@{line}"
    if name not in entries:
        sys.exit(f"error: sprite frame {name} has no units.txt entry - "
                 f"run `make art`")
    x, y, w, h, _usage = entries[name]   # sprite atlas: usage always plain
    cp = im.crop((x, y, x + w, y + h)).load()
    out = Image.new("RGBA", (w, h))
    op = out.load()
    for yy in range(h):
        for xx in range(w):
            rgb = cp[xx, yy]
            if rgb == transparent:
                op[xx, yy] = (0, 0, 0, 0)
            elif rgb in PAL_SET:
                op[xx, yy] = (rgb[0], rgb[1], rgb[2], 255)
            else:
                sys.exit(f"error: units.bmp frame {name}: pixel ({xx},{yy}) "
                         f"is #{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}, not a "
                         f"machine palette colour or the transparent marker")
    dx, dy = frames[i][5], frames[i][6]
    res = (out, dx, dy)
    _FRAME_PIC_CACHE[key] = res
    return res


def canvas_for(pics):
    """Normalise (pic, dx, dy) frames to one canvas + anchor."""
    dxs = [dx for _, dx, _ in pics]
    dys = [dy for _, _, dy in pics]
    DX = min(dxs) & ~7
    DY = min(dys)
    W = ((max(dx + p.width for p, dx, _ in pics) - DX) + 7) & ~7
    H = max(dy + p.height for p, _, dy in pics) - DY
    return W, H, DX, DY


def compose_on(pics, W, H, DX, DY):
    out = []
    for pic, dx, dy in pics:
        spr = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        spr.paste(pic, (dx - DX, dy - DY), pic)
        out.append(spr)
    return out


def sprite_planes(spr, cols, rows):
    """WxH RGBA -> (mask_cpu_1b, data_cpu_2b, mask_p0, data_p0) byte arrays.

    mask_cpu_1b stores 1 mask byte per 8-px column (SPR_BLIT expands partial
    masks to both planes on the fly, halving mask RAM vs duplicated words).
    """
    px = spr.load()
    slots = [[-1] * (cols * 8) for _ in range(rows)]
    for y in range(rows):
        for x in range(cols * 8):
            r, g, b, a = px[x, y]
            if a >= 128:
                s = PAL_IDX.get((r, g, b))
                slots[y][x] = s if s is not None else st.nearest((r, g, b), PAL)
    mcpu, dcpu, mp0, dp0 = bytearray(), bytearray(), bytearray(), bytearray()
    for y in range(rows):
        for col in range(cols):
            mw = dw = mb = db = 0
            for bit in range(8):
                s = slots[y][col * 8 + bit]
                if s >= 0:
                    mw |= 1 << bit
                    mb |= 1 << bit
                    dw |= ((s >> 1) & 1) << bit          # plane1 (green bit)
                    dw |= ((s >> 2) & 1) << (bit + 8)    # plane2 (red bit)
                    db |= (s & 1) << bit                 # plane0 (blue bit)
            mcpu.append(mw)
            dcpu += bytes((dw & 0xFF, dw >> 8))
            mp0.append(mb)
            dp0.append(db)
    return bytes(mcpu), bytes(dcpu), bytes(mp0), bytes(dp0)


def _flip_cpu(mc, dc, cols, rows, vflip=False, hflip=False):
    """Return the transformed (mc, dc) if drawn with vflip/hflip in SPR_BLIT."""
    om, od = bytearray(), bytearray()
    row_order = range(rows - 1, -1, -1) if vflip else range(rows)
    if hflip:
        mc_r = mc.translate(_REV_LUT)
        dc_r = dc.translate(_REV_LUT)
        col_order = range(cols - 1, -1, -1)
        for y in row_order:
            base = y * cols
            for c in col_order:
                idx = base + c
                om.append(mc_r[idx])
                od.extend(dc_r[idx * 2:idx * 2 + 2])
    else:
        for y in row_order:
            base = y * cols
            om.extend(mc[base:base + cols])
            od.extend(dc[base * 2:(base + cols) * 2])
    return bytes(om), bytes(od)


def _flip_p0(mp, dp, cols, rows, vflip=False, hflip=False):
    """Return the transformed (mp, dp) if drawn with vflip/hflip in PPU SPRPASS_FL."""
    om, od = bytearray(), bytearray()
    row_order = range(rows - 1, -1, -1) if vflip else range(rows)
    if hflip:
        mp_r = mp.translate(_REV_LUT)
        dp_r = dp.translate(_REV_LUT)
        col_order = range(cols - 1, -1, -1)
        for y in row_order:
            base = y * cols
            for c in col_order:
                idx = base + c
                om.append(mp_r[idx])
                od.append(dp_r[idx])
    else:
        for y in row_order:
            base = y * cols
            om.extend(mp[base:base + cols])
            od.extend(dp[base:base + cols])
    return bytes(om), bytes(od)


def _sprite_variants(tag, spr, cols, rows):
    """Return (mc, dc, mp, dp) and cached flip variants for (tag, cols, rows)."""
    pk = (tag, cols, rows)
    pl = _SPR_PLANES_CACHE.get(pk)
    if pl is None:
        pl = sprite_planes(spr, cols, rows)
        _SPR_PLANES_CACHE[pk] = pl
    flips = _SPR_FLIPS_CACHE.get(pk)
    if flips is None:
        mc, dc, mp, dp = pl
        flips = [(0, mc, dc, mp, dp)]
        for vf, hf, fl in ((True, False, 0x8000),
                           (False, True, 0x4000),
                           (True, True, 0xC000)):
            km, kd = _flip_cpu(mc, dc, cols, rows, vf, hf)
            kmp, kdp = _flip_p0(mp, dp, cols, rows, vf, hf)
            flips.append((fl, km, kd, kmp, kdp))
        _SPR_FLIPS_CACHE[pk] = flips
    return pl, flips


TIGHT_TYPES = frozenset((1, 7, 8, 9, 10, 11, 12, 17))


def compose_spec(frames, spec, line=None, tight=False):
    """Single frame id or (hull_fid, turret_fid) tuple -> (spr, W//8, H, DX, DY)."""
    if isinstance(spec, tuple):
        pics = [frame_pic(frames, fid, line=line) for fid in spec]
        W, H, DX, DY = canvas_for(pics)
        spr = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        for pic, dx, dy in pics:
            spr.paste(pic, (dx - DX, dy - DY), pic)
    else:
        pic = frame_pic(frames, spec, line=line)
        W, H, DX, DY = canvas_for([pic])
        spr = compose_on([pic], W, H, DX, DY)[0]
    if tight:
        bbox = spr.getbbox()
        if bbox:
            bx0, _by0, bx1, _by1 = bbox
            bw = bx1 - bx0
            tW = ((bw + 7) // 8) * 8
            if tW < W:
                orig_x0 = DX + bx0
                base = orig_x0 & ~7
                rem = orig_x0 - base
                slack = tW - bw
                if rem <= slack:
                    nDX, pad_x = base, rem
                elif (rem - slack) <= (8 - rem):
                    nDX, pad_x = base, slack
                else:
                    nDX, pad_x = base + 8, 0
                nspr = Image.new("RGBA", (tW, H), (0, 0, 0, 0))
                nspr.paste(spr.crop((bx0, 0, bx1, H)), (pad_x, 0))
                return nspr, tW // 8, H, nDX, DY
    return spr, W // 8, H, DX, DY


def build_sprites(bank0, pl_house=1, en_house=2, pl_units=None, en_units=None,
                  need_rockets=False, need_sonic=False):
    """Compile one mission's sprite pack with joint CPU+P0 H/V-flip dedup.

    Returns dict with keys: cpu, p0, pool_bin, idx_bin, type_bin, house_bin,
    cur_bin, fx_bin, knob_bin, place_bin, harv_fx_bin, n_entries, n_uniq.
    """
    import struct as st_
    if pl_units is None:
        pl_units = [4, 2, 13, 16, 0]
    if en_units is None:
        en_units = [4]
    pl_set = set(pl_units)
    en_set = set(en_units)
    # Deduplicate identical-art unit types in TYPE_IDX (RaiderTrike==Trike, Deviator==Launcher, Saboteur==Soldier)
    # Normalize unconditionally: a side with only Saboteur(6) still needs
    # Soldier(4) sprites because type 6 aliases 4 in TYPE_IDX.
    alias_of = {14: 13, 8: 7, 6: 4}
    for src_t, dst_t in alias_of.items():
        if src_t in pl_set:
            pl_set.discard(src_t)
            pl_set.add(dst_t)
        if src_t in en_set:
            en_set.discard(src_t)
            en_set.add(dst_t)
    # Order active unit types deterministically
    active_types = [t for t in (4, 2, 5, 3, 13, 14, 15, 16, 0, 1,
                                9, 10, 7, 8, 11, 12, 17, 25)
                    if t in pl_set or t in en_set]
    pl_line = HOUSE_LINE[pl_house]
    en_line = HOUSE_LINE[en_house]
    if en_line == pl_line:
        en_line = 1 if pl_line == 0 else 0

    frames = load_catalog()
    entries = []
    desc = {}
    for ti, ctype in enumerate(active_types):
        dirs = UNIT_DEFS_ALL[ctype]
        if ctype == CARRY_TYPE:
            for d in range(5):
                fid = dirs[d]
                spr, cols, H, DX, DY = compose_spec(frames, fid, line=pl_line)
                desc[(ti, 0, d)] = len(entries)
                entries.append((spr, cols, H, DX, DY, f"u0h{pl_line}d{d}"))
            for d in range(5):
                fid = CARRY_LOADED[d]
                spr, cols, H, DX, DY = compose_spec(frames, fid, line=pl_line)
                desc[(ti, 1, d)] = len(entries)
                entries.append((spr, cols, H, DX, DY, f"u0lh{pl_line}d{d}"))
        elif ctype == THOPTER_TYPE:
            for d in range(5):
                fid = dirs[d]
                spr, cols, H, DX, DY = compose_spec(frames, fid, line=pl_line, tight=True)
                ei = len(entries)
                entries.append((spr, cols, H, DX, DY, f"u1h{pl_line}d{d}"))
                desc[(ti, 0, d)] = ei
                desc[(ti, 1, d)] = ei
        elif ctype in FIXED_UNIT_TYPES:
            for d in range(5):
                spec = dirs[d]
                spr, cols, H, DX, DY = compose_spec(frames, spec, line=None)
                ei = len(entries)
                entries.append((spr, cols, H, DX, DY, f"u{ctype}d{d}"))
                desc[(ti, 0, d)] = ei
                desc[(ti, 1, d)] = ei
        else:
            use_tight = ctype in TIGHT_TYPES
            for slot, ln, uset in ((0, pl_line, pl_set), (1, en_line, en_set)):
                if ctype not in uset:
                    continue
                for d in range(5):
                    spec = dirs[d]
                    spr, cols, H, DX, DY = compose_spec(frames, spec, line=ln, tight=use_tight)
                    desc[(ti, slot, d)] = len(entries)
                    entries.append((spr, cols, H, DX, DY, f"u{ctype}h{ln}d{d}"))

    # Projectile sprite types: Bullet (always), Rocket (M3+), SonicBlast (if SonicTank)
    n_idx_types = len(active_types)
    tmap = {ct: ti for ti, ct in enumerate(active_types)}
    for src_t, dst_t in alias_of.items():
        if src_t not in tmap and dst_t in tmap:
            tmap[src_t] = tmap[dst_t]

    # Bullet (type 23)
    bpic = frame_pic(frames, BULLET_FRAME)
    W, H, DX, DY = canvas_for([bpic])
    bspr = compose_on([bpic], W, H, DX, DY)[0]
    bi = len(entries)
    entries.append((bspr, W // 8, H, DX, DY, "bullet"))
    bul_ti = n_idx_types; n_idx_types += 1
    tmap[BULLET_TYPE] = bul_ti
    for slot in range(2):
        for d in range(5):
            desc[(bul_ti, slot, d)] = bi

    # Rockets (types 19, 20, 21, 22 share one 5-dir mirrored fixed-sheet sprite type)
    if need_rockets:
        rkt_ti = n_idx_types; n_idx_types += 1
        for rt in ROCKET_TYPES:
            tmap[rt] = rkt_ti
        for d in range(5):
            fid = ROCKET_FRAMES[d]
            spr, cols, H, DX, DY = compose_spec(frames, fid, line=None)
            ri = len(entries)
            entries.append((spr, cols, H, DX, DY, f"rkt{d}"))
            desc[(rkt_ti, 0, d)] = ri
            desc[(rkt_ti, 1, d)] = ri
    else:
        for rt in ROCKET_TYPES:
            tmap[rt] = bul_ti

    # SonicBlast (type 24) reuses frame 288 (0 extra sprite bytes)
    if need_sonic:
        spic = frame_pic(frames, SONIC_FRAME)
        W, H, DX, DY = canvas_for([spic])
        sspr = compose_on([spic], W, H, DX, DY)[0]
        si = len(entries)
        entries.append((sspr, W // 8, H, DX, DY, "sonic"))
        son_ti = n_idx_types; n_idx_types += 1
        tmap[SONIC_TYPE] = son_ti
        for slot in range(2):
            for d in range(5):
                desc[(son_ti, slot, d)] = si
    else:
        tmap[SONIC_TYPE] = bul_ti

    fx_idx = []
    for fid in EXP_FRAMES:
        ep = frame_pic(frames, fid)
        W, H, DX, DY = canvas_for([ep])
        fx_idx.append(len(entries))
        entries.append((compose_on([ep], W, H, DX, DY)[0], W // 8, H, DX, DY, f"fx{fid}"))

    cpics = [frame_pic(frames, fid) for fid in CURSOR_FRAMES]
    W, H, DX, DY = canvas_for(cpics)
    cur_idx = len(entries)
    for k, spr in enumerate(compose_on(cpics, W, H, DX, DY)):
        entries.append((spr, W // 8, H, DX, DY, f"cur{k}"))

    kpics = [frame_pic(frames, KNOB_FRAME, line=ln) for ln in (pl_line, en_line)]
    W, H, DX, DY = canvas_for(kpics)
    knob_idx = []
    for ln, spr in zip((pl_line, en_line), compose_on(kpics, W, H, DX, DY)):
        knob_idx.append(len(entries))
        entries.append((spr, W // 8, H, DX, DY, f"knob{ln}"))

    place_idx = []
    for kind in (0, 1):
        spr = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
        px = spr.load()
        outer = mv.PAL[2 if kind == 0 else 4] + (255,)
        inner = mv.PAL[1 if kind == 0 else 7] + (255,)
        for y in range(32):
            for x in range(32):
                d = min(x, y, 31 - x, 31 - y)
                if d < 2:
                    px[x, y] = outer
                elif d == 2:
                    px[x, y] = inner
                elif kind == 1 and (x == y or x == 31 - y) and 5 <= x <= 26:
                    px[x, y] = outer
        place_idx.append(len(entries))
        entries.append((spr, 4, 32, 0, 0, f"place{kind}"))

    harv_fx_idx = []
    for fid in HARV_FX_FRAMES:
        hp = frame_pic(frames, fid)
        W, H, DX, DY = canvas_for([hp])
        harv_fx_idx.append(len(entries))
        entries.append((compose_on([hp], W, H, DX, DY)[0], W // 8, H, DX, DY, f"hdust{fid}"))

    # ConYard READY badge (48x11 UI label from font8.txt: yellow border, black
    # fill, crisp white "READY" text — all even slots so P0 mask clears P0).
    global _FONT8_GLYPHS
    if _FONT8_GLYPHS is None:
        import font_gen
        _FONT8_GLYPHS = font_gen.parse(ROOT / "src/res/font/font8.txt")
    glyphs = _FONT8_GLYPHS
    rspr = Image.new("RGBA", (48, 11), (0, 0, 0, 0))
    rpx = rspr.load()
    y_col = mv.PAL[2] + (255,)
    k_col = mv.PAL[0] + (255,)
    w_col = mv.PAL[6] + (255,)
    for y in range(11):
        for x in range(48):
            rpx[x, y] = y_col if (x == 0 or x == 47 or y == 0 or y == 10) else k_col
    for ci, ch in enumerate("READY"):
        rows_g = glyphs[ch]
        gx0 = 5 + ci * 8
        for gy in range(7):
            rb = rows_g[gy]
            for gx in range(7):
                if rb & (1 << gx):
                    rpx[gx0 + gx, 2 + gy] = w_col
    ready_idx = len(entries)
    entries.append((rspr, 6, 11, 8, 6, "ready"))

    # Joint CPU+P0 H/V-flip deduplication + independent mask & unflipped P0 dedup
    cpu_data, cpu_mask, p0 = bytearray(), bytearray(), bytearray()
    ref = {}        # i -> (doff, moff, p0off, flags)
    joint_seen = {} # (cols, rows, mc, dc, mp, dp) -> (doff, moff, p0off)
    mask_seen = {}  # (cols, rows, mc) -> moff
    p0_seen = {}    # (cols, rows, mp, dp) -> p0off
    meta = []
    for i, (spr, cols, rows, DX, DY, tag) in enumerate(entries):
        if not (1 <= cols <= 63 and 1 <= rows <= 32 and cols * rows <= 128):
            sys.exit(f"error: sprite {tag} size {cols}x{rows} exceeds cols*rows<=128")
        if not (-128 <= DX <= 127 and -128 <= DY <= 127):
            sys.exit(f"error: sprite {tag} anchor ({DX},{DY}) exceeds signed byte")
        if bank0 < 0 or bank0 >= 0x8000:
            sys.exit(f"error: sprite bank0 {bank0} out of range")
        pl, flips = _sprite_variants(tag, spr, cols, rows)
        mc, dc, mp, dp = pl
        meta.append((cols, rows, DX, DY))
        found = None
        for fl, km, kd, kmp, kdp in flips:
            hit = joint_seen.get((cols, rows, km, kd, kmp, kdp))
            if hit is not None:
                found = (hit[0], hit[1], hit[2], fl)
                break
        if found is None:
            doff = len(cpu_data); cpu_data += dc
            moff = mask_seen.get((cols, rows, mc))
            if moff is None:
                if len(cpu_mask) & 1:
                    cpu_mask.append(0)       # even-align every mask for gap2 word fetch
                moff = len(cpu_mask); cpu_mask += mc
                mask_seen[(cols, rows, mc)] = moff
            p0off = p0_seen.get((cols, rows, mp, dp))
            if p0off is None:
                if len(p0) & 1:
                    p0.append(0)
                p0off = len(p0); p0 += mp + dp
                p0_seen[(cols, rows, mp, dp)] = p0off
            joint_seen[(cols, rows, mc, dc, mp, dp)] = (doff, moff, p0off)
            found = (doff, moff, p0off, 0)
        ref[i] = found
    if len(cpu_mask) & 1:
        cpu_mask.append(0)
    if len(p0) & 1:
        p0.append(0)
    mask_base = len(cpu_data)
    cpu = bytes(cpu_data) + bytes(cpu_mask)

    def pack_desc(i):
        # 10-byte descriptor: mask_off(w), data_off(w), p0_off(w),
        # cols|(V<<7)|(H<<6)(b), rows(b), dx(sb), dy(sb).
        # Word at +6 matches PPU COMMAND_13 TQUEUE size word directly!
        cols, rows, DX, DY = meta[i]
        doff, moff, p0off, fl = ref[i]
        p0_field = bank0 + p0off
        if not (0 <= p0_field < 0x8000):
            sys.exit(f"error: sprite {i} p0 offset {p0_field} exceeds 0x7FFF")
        return st_.pack("<HHHBBbb", mask_base + moff, doff,
                        p0_field, cols | (fl >> 8), rows, DX, DY)

    # Deduplicate descriptor pool by exact bytes AND V-flip symmetry
    # (SPR_IDX bit 7 toggles V-flip & reflects dy -> -(dy + rows) at runtime;
    # fixed non-directional sprites are detected by O_TYPE >= 23 in SPR_DESC_OF).
    desc_bytes = {}
    pool_list = []

    def pool_idx_v(i):
        cols, rows, DX, DY = meta[i]
        doff, moff, p0off, fl = ref[i]
        p0_field = bank0 + p0off
        b = pack_desc(i)
        k = desc_bytes.get(b)
        if k is not None:
            return k, 0
        dy_v = -(DY + rows)
        if -128 <= dy_v <= 127:
            b_v = st_.pack("<HHHBBbb", mask_base + moff, doff,
                           p0_field, (cols | (fl >> 8)) ^ 0x80, rows, DX, dy_v)
            kv = desc_bytes.get(b_v)
            if kv is not None:
                return kv, 0x80
        k = len(pool_list)
        desc_bytes[b] = k
        pool_list.append(b)
        return k, 0

    idx_bin = bytearray()
    if n_idx_types > 20:
        sys.exit(f"error: sprite type count {n_idx_types} > 20 (idx cap 200 B)")
    for ti in range(n_idx_types):
        for slot in range(2):
            for d in range(5):
                i = desc.get((ti, slot, d))
                if i is None:
                    for key in ((ti, slot, 0), (ti, 1 - slot, d), (ti, 1 - slot, 0)):
                        if key in desc:
                            i = desc[key]
                            break
                pi, vbit = pool_idx_v(i)
                assert pi < 128, f"5-dir pool overflow ({pi} >= 128)"
                idx_bin.append(pi | vbit)
    if len(pool_list) > 82:
        sys.exit(f"error: sprite pool has {len(pool_list)} descriptors > 82 cap")
    pool_bin = b"".join(pool_list)
    fx_bin = b"".join(pack_desc(i) for i in fx_idx)
    knob_bin = b"".join(pack_desc(i) for i in knob_idx)
    place_bin = b"".join(pack_desc(i) for i in place_idx)
    harv_fx_bin = b"".join(pack_desc(i) for i in harv_fx_idx)
    ready_bin = pack_desc(ready_idx)
    type_bin = bytes(tmap.get(t, 255) for t in range(27)) + b"\0"
    house_bin = bytes(0 if (h == pl_house or (pl_house == 1 and h == 3)) else 1
                      for h in range(6)) + b"\0\0"
    cur_bin = b"".join(pack_desc(cur_idx + k) for k in range(2))
    return {
        "cpu": cpu, "p0": bytes(p0),
        "pool_bin": pool_bin, "idx_bin": bytes(idx_bin),
        "type_bin": type_bin, "house_bin": house_bin,
        "cur_bin": cur_bin, "fx_bin": fx_bin,
        "knob_bin": knob_bin, "place_bin": place_bin,
        "harv_fx_bin": harv_fx_bin, "ready_bin": ready_bin,
        "n_entries": len(entries), "n_uniq": len(joint_seen),
        "n_pool": len(pool_list), "mask_base": mask_base,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out-dir", default="build")
    ap.add_argument("--bank0", type=int, default=0,
                    help="PPU bank byte offset for sprite P0 (default: 0)")
    args = ap.parse_args(argv)
    out = Path(args.out_dir); out.mkdir(parents=True, exist_ok=True)

    res = build_sprites(args.bank0)
    cpu, p0 = res["cpu"], res["p0"]
    blob = (cpu + p0 + res["pool_bin"] + res["idx_bin"] + res["type_bin"]
            + res["house_bin"] + res["cur_bin"] + res["fx_bin"]
            + res["knob_bin"] + res["place_bin"] + res["harv_fx_bin"]
            + res["ready_bin"])
    (out / "sprites.bin").write_bytes(blob)
    import json
    (out / "sprite_sections.json").write_text(json.dumps(
        {"cpu_len": len(cpu), "p0_off": len(cpu), "p0_len": len(p0)}))
    mac = ["; Generated by sprite_gen.py - reservations; data in sprites.bin.",
           f"SPR_P0W:\t.WORD\t{len(p0)//2}.",
           f"UNIT_CPU:\t.BLKB\t{len(cpu)}.",
           f"SPR_POOL:\t.BLKB\t{len(res['pool_bin'])}.",
           f"SPR_IDX:\t.BLKB\t{len(res['idx_bin'])}.",
           f"TYPE_IDX:\t.BLKB\t{len(res['type_bin'])}.",
           f"HOUSE_SLOT:\t.BLKB\t{len(res['house_bin'])}.",
           f"CUR_DESC:\t.BLKB\t{len(res['cur_bin'])}.",
           f"FX_DESC:\t.BLKB\t{len(res['fx_bin'])}.",
           f"KNOB_DESC:\t.BLKB\t{len(res['knob_bin'])}.",
           f"PLACE_DESC:\t.BLKB\t{len(res['place_bin'])}.",
           f"HARV_DESC:\t.BLKB\t{len(res['harv_fx_bin'])}.",
           f"READY_DESC:\t.BLKB\t{len(res['ready_bin'])}.",
           f"NPOOL = {res['n_pool']}.",
           f"SPR_END = READY_DESC+{len(res['ready_bin'])}.",
           "\t.EVEN"]
    (out / "sprites.mac").write_text("\n".join(mac) + "\n")
    print(f"sprite_gen: {res['n_entries']} sprites ({res['n_uniq']} unique); "
          f"sprites.bin {len(blob)} B (CPU {len(cpu)}, P0 {len(p0)}, "
          f"tables {len(blob)-len(cpu)-len(p0)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
