#!/usr/bin/env python3
"""tut_gen.py - compile the 6 Mega Drive Dune II Tutorial scripts
(ui_tutorial $030674: scripts 0, 1, 3, 5, 6, 7) using 100% native UKNC
in-game graphics:

  * Terrain & buildings : committed src/res/tiles/{terrain,buildings}.bmp
                          (via art_bake._get_tileset_lookup & mission_gen.struct_art)
  * Units, orbs, cursors,
    bullets, explosions,
    harvester dust      : committed src/res/tiles/units.bmp (via sprite_gen)
  * Placement boxes &
    ConYard READY badge : identical pixels to sprite_gen.py
  * Text & frames       : committed src/res/font/font8.txt (FONT8) inside
                          exact 1-px yellow battle-modal boxes

Emits into --out-dir (default build/):
  * tut_data.bin  - block-aligned payload packed into DUNE.DAT:
                      6 contiguous scenes, each packing (p12_lz + p0_lz +
                      bc_lz) 2 KB-window tiny-LZ streams sequentially
  * tut_dir.mac   - MACRO-11 directory tables included ONLY inside ov_tut.mac
                    (0 B permanent resident CPU RAM!)

Usage: python3 tools/tut_gen.py [--out-dir build] [--preview PATH] [--force]
"""

import argparse
from collections import deque
import os
import struct
from pathlib import Path

import numpy as np
from PIL import Image

import art_bake
import font_gen
import map_view as mv
import mission_gen
import sprite_gen as sg

ROOT = Path(__file__).resolve().parent.parent

# Caps matching UKNC outside-battle scratch regions
MAX_CELLS = 800          # WIN_SPR_BASE = 12,800 B = 800 x 16 B (TQBANK holds 1,180 x 8 B)
MAX_SEG_BYTES = 5120     # 10 blocks inside BATTLE_ARENA+1536..FE_OVL_END (6,010 B)
LZ_WINDOW = 2048

# UKNC 8-colour palette (slot order: 0:blk 1:oli 2:yel 3:blu 4:red 5:gry 6:wht 7:mar)
PAL8 = np.array(mv.PAL, dtype=np.uint8)
RGB_TO_SLOT = {rgb: i for i, rgb in enumerate(mv.PAL)}

BLK, OLI, YEL, BLU, RED, GRY, WHT, MAR = range(8)

# SFX_* IDs derived dynamically from tools/sound_gen.py
import sound_gen
_SFX_IDS = {nm: sid for sid, (nm, _ch, _sl) in enumerate(sound_gen.build_sfx_scripts(sound_gen.DEFAULT_CLOCK))}
SFX_CLICK   = _SFX_IDS["CLICK"]
SFX_SELECT  = _SFX_IDS["SELECT"]
SFX_PLACE   = _SFX_IDS["PLACE"]
SFX_CANNON  = _SFX_IDS["CANNON"]
SFX_EXPLODE = _SFX_IDS["EXPLODE"]

# Scene bytecode opcodes (matches src/ov_tut.mac)
OP_END     = 0
OP_FRAME   = 1
OP_WAIT    = 2
OP_TEXT    = 3
OP_TEXTOFF = 4
OP_PAD     = 5
OP_SFX     = 6

# Live UKNC control indicator states (matches src/ov_tut.mac OT_OP_PAD)
PAD_OFF   = 255
PAD_IDLE  = 0
PAD_UP    = 1
PAD_DOWN  = 2
PAD_RIGHT = 3
PAD_LEFT  = 4
PAD_A     = 5

SEG_SUFFIXES = [
    "TERRAIN AND UNITS",
    "BUILDINGS",
    "CONSTRUCTING BUILDINGS",
    "HARVESTING SPICE",
    "ATTACKING AND GUARDING",
    "YOUR BATTLE BEGINS",
]
SEG_TITLES = [f"TUTORIAL {i + 1}/6: {s}" for i, s in enumerate(SEG_SUFFIXES)]

# Exact 10x7 game-icon terrain maps matched 1:1 from Mega Drive tutorial pictures 0, 3, 6, 9
MAP_PIC0 = [
    [159, 158, 159, 159, 159, 159, 154, 155,  86, 134],
    [ 89,  85,  89, 146, 158, 154, 155, 208, 130, 143],
    [ 67, 127, 180,  88,  89, 153, 127, 127, 132, 133],
    [191, 190, 191, 188, 127, 127, 127,  61, 160, 161],
    [192, 191, 191, 191, 184, 128, 134, 143, 170, 171],
    [206, 204, 192, 189, 127,  61, 143, 173, 174, 175],
    [207, 207,  71, 189,  61, 143, 143, 175, 167, 143],
]
MAP_PIC3 = [
    [143, 140, 127, 127, 127, 128, 132, 134, 143, 143],
    [143, 143, 140, 132, 134, 142, 143, 143, 143, 143],
    [143, 143, 143, 143, 143, 143, 143, 143, 143, 143],
    [143, 143, 143, 143, 143, 143, 143, 143, 143, 143],
    [143, 143, 143, 143, 143, 143, 143, 143, 143, 139],
    [143, 143, 143, 143, 143, 143, 143, 137, 129, 127],
    [143, 143, 143, 139, 137, 129, 129, 127, 128, 127],
]
MAP_PIC6 = [
    [143, 143, 143, 143, 143, 143, 143, 143, 143, 143],
    [143, 143, 143, 143, 143, 143, 143, 143, 143, 139],
    [143, 143, 143, 143, 143, 143, 143, 139, 137, 128],
    [143, 143, 143, 143, 137, 129, 129, 127, 127, 180],
    [139, 143, 137, 129, 176, 180, 127, 182, 190, 191],
    [128, 129, 127, 127,  65, 191, 190, 191, 191, 196],
    [127, 128, 127, 182, 191, 191, 196, 198, 206, 207],
]
MAP_PIC9 = [
    [143, 143, 143, 143, 143, 143, 143, 143, 143, 143],
    [143, 139, 143, 143, 143, 139, 143, 143, 143, 143],
    [129, 127,  60, 143, 137, 127, 131, 143, 139, 143],
    [127, 127, 127, 129, 127, 127, 127, 129, 127, 129],
    [184, 127, 127, 127, 127, 127, 127, 127, 127, 128],
    [188, 127, 127, 127, 127, 127, 127, 127, 127, 127],
    [ 71, 184, 127, 127, 127, 127, 127, 127, 127, 127],
]

# Crisp 8x8 directional pointer arrows ('.' transparent, '0' black outline, '6' white fill)
ARROW_N = [
    "...00...",
    "..0660..",
    ".066660.",
    "06666660",
    "00066000",
    "..0660..",
    "..0660..",
    "..0000..",
]
ARROW_S = list(reversed(ARROW_N))
ARROW_W = ["".join(ARROW_N[c][r] for c in range(8)) for r in range(8)]
ARROW_E = ["".join(ARROW_N[7 - c][r] for c in range(8)) for r in range(8)]
ARROWS = {"N": ARROW_N, "S": ARROW_S, "E": ARROW_E, "W": ARROW_W}


# ------------------------------------------------------------ native UKNC canvas

class GameArt:
    """Loads exact committed UKNC tiles, structures, sprites, and FONT8."""

    def __init__(self):
        self.lookup, _, _ = art_bake._get_tileset_lookup()
        self.structs = mission_gen.struct_art()
        self.frames = sg.load_catalog()
        self.glyphs = font_gen.parse(ROOT / "src/res/font/font8.txt")
        self._tile_cache = {}
        self._spr_cache = {}

    def tile(self, icon_id):
        key = str(icon_id)
        arr = self._tile_cache.get(key)
        if arr is None:
            arr = np.array(self.lookup[key].tile(key), dtype=np.uint8)
            self._tile_cache[key] = arr
        return arr

    def sprite(self, fid, line=None):
        key = (fid, line)
        res = self._spr_cache.get(key)
        if res is None:
            im, dx, dy = sg.frame_pic(self.frames, fid, line)
            rgba = np.asarray(im)
            h, w, _ = rgba.shape
            slots = np.zeros((h, w), dtype=np.uint8)
            mask = rgba[:, :, 3] >= 128
            for y in range(h):
                for x in range(w):
                    if mask[y, x]:
                        slots[y, x] = RGB_TO_SLOT[(int(rgba[y, x, 0]), int(rgba[y, x, 1]), int(rgba[y, x, 2]))]
            res = (slots, mask, dx, dy)
            self._spr_cache[key] = res
        return res

    def draw_map(self, fb, grid):
        for ty, row in enumerate(grid):
            for tx, ic in enumerate(row):
                fb[ty * 32:(ty + 1) * 32, tx * 32:(tx + 1) * 32] = self.tile(ic)

    def draw_tile(self, fb, tx, ty, icon_id):
        fb[ty * 32:(ty + 1) * 32, tx * 32:(tx + 1) * 32] = self.tile(icon_id)

    def draw_sprite(self, fb, cx, cy, fid, line=None):
        slots, mask, dx, dy = self.sprite(fid, line)
        h, w = slots.shape
        x0 = int(cx) + dx
        y0 = int(cy) + dy
        for y in range(h):
            yy = y0 + y
            if not (0 <= yy < 224):
                continue
            for x in range(w):
                xx = x0 + x
                if 0 <= xx < 320 and mask[y, x]:
                    fb[yy, xx] = slots[y, x]

    def draw_unit(self, fb, cx, cy, utype, facing=0, line=0):
        spec = sg.UNIT_DEFS_ALL[utype][facing]
        fids = spec if isinstance(spec, tuple) else (spec,)
        for fid in fids:
            self.draw_sprite(fb, cx, cy, fid, line)

    def draw_struct(self, fb, tx, ty, st_type, house_line=1, knob=True):
        offs, icons = self.structs[st_type]
        max_dy = 0
        for off, ic in zip(offs, icons):
            dx, dy = off % 64, off // 64
            max_dy = max(max_dy, dy)
            self.draw_tile(fb, tx + dx, ty + dy, ic)
        if knob:
            # Exact cartridge house orb (frame 319) in bottom-left 16x16 quarter
            slots, mask, _, _ = self.sprite(sg.KNOB_FRAME, house_line)
            h, w = slots.shape
            x0 = tx * 32 + 1
            y0 = (ty + max_dy) * 32 + 17
            for y in range(h):
                yy = y0 + y
                if 0 <= yy < 224:
                    for x in range(w):
                        xx = x0 + x
                        if 0 <= xx < 320 and mask[y, x]:
                            fb[yy, xx] = slots[y, x]

    def draw_place_box(self, fb, tx, ty, valid=True):
        """Identical pixels to sprite_gen.py place0 (yellow/olive) & place1 (red + X)."""
        outer = YEL if valid else RED
        inner = OLI if valid else MAR
        x0, y0 = tx * 32, ty * 32
        for y in range(32):
            for x in range(32):
                d = min(x, y, 31 - x, 31 - y)
                if d < 2:
                    fb[y0 + y, x0 + x] = outer
                elif d == 2:
                    fb[y0 + y, x0 + x] = inner
                elif (not valid) and (x == y or x == 31 - y) and 5 <= x <= 26:
                    fb[y0 + y, x0 + x] = outer

    def draw_ready_badge(self, fb, tx, ty):
        """Identical pixels to sprite_gen.py ConYard READY badge."""
        x0, y0 = tx * 32 + 8, ty * 32 + 6
        fb[y0:y0 + 11, x0:x0 + 48] = BLK
        fb[y0, x0:x0 + 48] = YEL
        fb[y0 + 10, x0:x0 + 48] = YEL
        fb[y0:y0 + 11, x0] = YEL
        fb[y0:y0 + 11, x0 + 47] = YEL
        self.draw_text(fb, x0 + 5, y0 + 2, "READY", WHT)

    def draw_text(self, fb, x, y, text, slot=WHT):
        for i, ch in enumerate(text.upper()):
            rows = self.glyphs.get(ch)
            if rows is None:
                raise SystemExit(f"error: tutorial glyph {ch!r} missing from font8.txt")
            gx0 = x + i * 8
            for gy, bits in enumerate(rows):
                yy = y + gy
                if not (0 <= yy < 224):
                    continue
                for gx in range(8):
                    if bits & (1 << gx):
                        xx = gx0 + gx
                        if 0 <= xx < 320:
                            fb[yy, xx] = slot

    def draw_modal_box(self, fb, cx, y0, lines, title=None, pad_x=6, pad_y=4,
                       title_slot=YEL, body_slot=WHT, min_w=0, align="center"):
        """Draw an exact 8x8-cell-aligned 1-px yellow battle-modal frame with FONT8 text."""
        all_lines = ([title] if title else []) + list(lines)
        inner_cols = max((len(s) for s in all_lines), default=0)
        if min_w:
            inner_cols = max(inner_cols, (min_w + 7) // 8 - 2)
        w_cols = inner_cols + 2  # 1-col border/padding each side (matches FE_FRAME/MD_BOX_DRAW!)
        col0 = max(1, min(39 - w_cols, cx // 8 - w_cols // 2))
        x0 = col0 * 8
        w = w_cols * 8
        n_rows = len(lines) + (2 if (title and lines) else (1 if title else 0))
        # Compact 8x8-cell-aligned height: top border at row0+4, text on row0+1..row0+n_rows,
        # bottom border at bottom_row+3 (tight 4-px padding, 100% 8x8 cell reuse!)
        row0 = max(0, min(28 - (n_rows + 2), y0 // 8))
        ty_top = row0 * 8 + 4
        by_bot = (row0 + n_rows + 1) * 8 + 3
        fb[ty_top:by_bot + 1, x0:x0 + w] = BLK
        # 1-px yellow outline inside outer cols (col0 & col0+w_cols-1)
        fb[ty_top, x0:x0 + w] = YEL
        fb[by_bot, x0:x0 + w] = YEL
        fb[ty_top:by_bot + 1, x0] = YEL
        fb[ty_top:by_bot + 1, x0 + w - 1] = YEL
        cur_row = row0 + 1
        if title:
            tc = col0 + 1 + (inner_cols - len(title)) // 2
            self.draw_text(fb, tc * 8, cur_row * 8, title, title_slot)
            cur_row += 1
            if lines:
                # Dedicated 8-px separator row with centered 1-px yellow rule (no glyph touch!)
                fb[cur_row * 8 + 3, x0 + 2:x0 + w - 2] = YEL
                cur_row += 1
        for ln in lines:
            if align == "left":
                lc = col0 + 1
            else:
                lc = col0 + 1 + (inner_cols - len(ln)) // 2
            self.draw_text(fb, lc * 8, cur_row * 8, ln, body_slot)
            cur_row += 1
        return (x0, ty_top, w, by_bot - ty_top + 1)

    def draw_banner(self, fb, text):
        """Top-centered 1-px yellow title banner (replaces Sega green header)."""
        self.draw_modal_box(fb, 160, 0, [], title=text, title_slot=WHT)

    def draw_arrow(self, fb, cx, cy, direction):
        """Draw crisp 8x8-cell-aligned black-outlined white pointer arrow."""
        pat = ARROWS[direction]
        x0 = max(0, min(312, (int(cx) // 8) * 8))
        y0 = max(0, min(216, (int(cy) // 8) * 8))
        for y, row in enumerate(pat):
            for x, ch in enumerate(row):
                if ch != ".":
                    fb[y0 + y, x0 + x] = BLK if ch == "0" else WHT


# ------------------------------------------------------------ plane + LZ packing

def fb_to_planes(fb):
    """(224, 320) slot indices 0..7 -> (p0[224,40] u8, p12[224,40] u16)."""
    idx8 = fb.reshape(224, 40, 8)
    bits = 1 << np.arange(8, dtype=np.uint16)
    p0 = ((idx8 & 1) * bits).sum(-1).astype(np.uint8)
    p1 = (((idx8 >> 1) & 1) * bits).sum(-1).astype(np.uint16)
    p2 = (((idx8 >> 2) & 1) * bits).sum(-1).astype(np.uint16)
    p12 = p1 | (p2 << 8)
    return p0, p12


def lz_pack(data: bytes, max_dist: int = LZ_WINDOW) -> bytes:
    """Exact optimal-DP self-terminating (0x00) tiny-LZ encoder (<= 2 KB window)."""
    n = len(data)
    if n == 0:
        return b"\0"

    # Forward pass: for each position i, record best short (dist<=256, cost 2 B)
    # and best long (dist<=max_dist, cost 3 B) match lengths & distances.
    s_len = [0] * n
    s_dst = [0] * n
    l_len = [0] * n
    l_dst = [0] * n
    ht = {}
    for i in range(n - 2):
        key = data[i:i + 3]
        cands = ht.get(key)
        if cands:
            bsl = bsd = bll = bld = 0
            lim = 66 if n - i >= 66 else n - i
            for pos in reversed(cands):
                dist = i - pos
                if dist > max_dist:
                    break
                if dist <= 256:
                    if bsl >= lim:
                        continue
                    if bsl >= 3 and data[pos + bsl] != data[i + bsl]:
                        continue
                    ml = 3
                    while ml < lim and data[pos + ml] == data[i + ml]:
                        ml += 1
                    if ml > bsl:
                        bsl = ml
                        bsd = dist
                else:
                    if bll >= lim or bsl >= lim:
                        break
                    if bll >= 3 and data[pos + bll] != data[i + bll]:
                        continue
                    ml = 3
                    while ml < lim and data[pos + ml] == data[i + ml]:
                        ml += 1
                    if ml > bll:
                        bll = ml
                        bld = dist
            if bsl >= 3:
                s_len[i] = bsl
                s_dst[i] = bsd
            if bll >= 3 and bll > bsl:
                l_len[i] = bll
                l_dst[i] = bld
            cands.append(i)
        else:
            ht[key] = [i]

    # Backward DP with O(1) monotonic deque for 1..127 literal runs
    INF = 1 << 30
    dp = [INF] * (n + 1)
    dp[n] = 0
    c_kind = [0] * n
    c_len = [0] * n
    c_dst = [0] * n
    dq = deque([(n, n)])

    for i in range(n - 1, -1, -1):
        max_j = i + 127
        while dq and dq[0][1] > max_j:
            dq.popleft()
        best_val, best_j = dq[0]
        best = 1 - i + best_val
        bk = 0
        bl = best_j - i
        bd = 0

        sl = s_len[i]
        if sl:
            sd = s_dst[i]
            for ml in range(3, sl + 1):
                c = 2 + dp[i + ml]
                if c < best:
                    best = c
                    bk = 1
                    bl = ml
                    bd = sd

        ll = l_len[i]
        if ll:
            ld = l_dst[i]
            for ml in range(3, ll + 1):
                c = 3 + dp[i + ml]
                if c < best:
                    best = c
                    bk = 2
                    bl = ml
                    bd = ld

        dp[i] = best
        c_kind[i] = bk
        c_len[i] = bl
        c_dst[i] = bd

        v = best + i
        while dq and dq[-1][0] >= v:
            dq.pop()
        dq.append((v, i))

    out = bytearray()
    i = 0
    while i < n:
        k = c_kind[i]
        bl = c_len[i]
        if k == 0:
            out.append(bl)
            out.extend(data[i:i + bl])
        elif k == 1:
            out.append(0x80 | (bl - 3))
            out.append(c_dst[i] - 1)
        else:
            out.append(0xC0 | (bl - 3))
            out.extend((c_dst[i] - 1).to_bytes(2, "little"))
        i += bl
    out.append(0)
    return bytes(out)


def lz_unpack(stream: bytes, max_dist: int = LZ_WINDOW) -> bytes:
    """Reference decoder matching ov_tut.mac LZ_NEXT."""
    out = bytearray()
    ring = bytearray(max_dist)
    rpos = 0
    mask = max_dist - 1
    p = 0
    while True:
        tok = stream[p]
        p += 1
        if tok == 0:
            break
        if tok < 0x80:
            for _ in range(tok):
                b = stream[p]; p += 1
                out.append(b)
                ring[rpos] = b
                rpos = (rpos + 1) & mask
        else:
            ml = (tok & 0x3F) + 3
            if tok < 0xC0:
                dist = stream[p] + 1
                p += 1
            else:
                dist = int.from_bytes(stream[p:p + 2], "little") + 1
                p += 2
            assert 1 <= dist <= max_dist
            src = (rpos - dist) & mask
            for _ in range(ml):
                b = ring[src]
                src = (src + 1) & mask
                out.append(b)
                ring[rpos] = b
                rpos = (rpos + 1) & mask
    return bytes(out)


def pad512(b: bytes) -> bytes:
    rem = len(b) % 512
    return b if rem == 0 else b + b"\0" * (512 - rem)


_FONT_GLYPHS = None

def _font_glyph_set():
    global _FONT_GLYPHS
    if _FONT_GLYPHS is None:
        _FONT_GLYPHS = set(font_gen.parse(ROOT / "src/res/font/font8.txt").keys())
    return _FONT_GLYPHS


def encode_text_lines(line1, line2=""):
    glyphs = _font_glyph_set()
    out = bytearray()
    for ln in (line1.strip().upper(), line2.strip().upper()):
        if len(ln) > 38:
            raise SystemExit(f"error: tutorial prompt line too wide ({len(ln)} > 38): {ln!r}")
        for ch in ln:
            if not (32 <= ord(ch) <= 90) or ch not in glyphs:
                raise SystemExit(f"error: bottom-bar char {ch!r} missing from FONT8")
        out.append((40 - len(ln)) // 2)
        out.extend(ln.encode("ascii"))
        out.append(0)
    return bytes(out)


def encode_frame_delta(cur_ids, prev_ids):
    ds = bytearray()
    k = 0
    while k < 1120:
        if cur_ids[k] == prev_ids[k]:
            s = 0
            while k < 1120 and cur_ids[k] == prev_ids[k]:
                s += 1
                k += 1
            ds.extend((0x8000 | s).to_bytes(2, "little"))
        else:
            v = cur_ids[k]
            rlen = 1
            while (k + rlen < 1120 and cur_ids[k + rlen] == v
                   and cur_ids[k + rlen] != prev_ids[k + rlen]):
                rlen += 1
            if rlen >= 3:
                ds.extend((0x4000 | rlen).to_bytes(2, "little"))
                ds.extend(v.to_bytes(2, "little"))
                k += rlen
            else:
                ds.extend(v.to_bytes(2, "little"))
                k += 1
    return bytes(ds)


def _order_cells_trigram(cells12, cells0):
    """Greedy trigram-window cell ordering to maximize 2 KB LZ match locality."""
    nc = len(cells12)
    if nc <= 2:
        return list(range(nc))
    t12 = [{c[j:j + 3] for j in range(14)} for c in cells12]
    t0  = [{c[j:j + 3] for j in range(6)} for c in cells0]
    inv12 = {}
    inv0 = {}
    for cid in range(nc):
        for tri in t12[cid]:
            inv12.setdefault(tri, []).append(cid)
        for tri in t0[cid]:
            inv0.setdefault(tri, []).append(cid)
    score = [0] * nc
    cnt12 = {}
    cnt0 = {}
    order = []
    rem = set(range(nc))

    def _add(cid):
        order.append(cid)
        rem.remove(cid)
        for tri in t12[cid]:
            v = cnt12.get(tri, 0) + 1
            cnt12[tri] = v
            if v == 1:
                for u in inv12[tri]:
                    score[u] += 2
        for tri in t0[cid]:
            v = cnt0.get(tri, 0) + 1
            cnt0[tri] = v
            if v == 1:
                for u in inv0[tri]:
                    score[u] += 1
        if len(order) > 128:
            old = order[-129]
            for tri in t12[old]:
                v = cnt12[tri] - 1
                cnt12[tri] = v
                if v == 0:
                    for u in inv12[tri]:
                        score[u] -= 2
        if len(order) > 256:
            old = order[-257]
            for tri in t0[old]:
                v = cnt0[tri] - 1
                cnt0[tri] = v
                if v == 0:
                    for u in inv0[tri]:
                        score[u] -= 1

    _add(0)
    while rem:
        # Pick highest active-window trigram overlap (break ties by original cid)
        best = max(rem, key=lambda u: (score[u], -u))
        _add(best)
    return order


class SceneBuilder:
    """Records a tutorial segment's frames, waits, prompts, pad states, and SFX."""

    def __init__(self, preview_pick=3):
        self.c2i = {}
        self.cells12 = []
        self.cells0 = []
        self.prev_ids = [-1] * 1120
        self.events = []
        self.n_frames = 0
        self.preview_pick = preview_pick
        self.preview_fb = None

    def show(self, fb):
        p0, p12 = fb_to_planes(fb)
        cur_ids = []
        for r in range(28):
            for c in range(40):
                b12 = p12[r * 8:r * 8 + 8, c].tobytes()
                b0  = p0[r * 8:r * 8 + 8, c].tobytes()
                key = b12 + b0
                cid = self.c2i.get(key)
                if cid is None:
                    cid = len(self.c2i)
                    self.c2i[key] = cid
                    self.cells12.append(b12)
                    self.cells0.append(b0)
                cur_ids.append(cid)
        if cur_ids != self.prev_ids:
            self.events.append(("F", cur_ids))
            self.prev_ids = cur_ids
            self.n_frames += 1
            if self.preview_fb is None or self.n_frames == self.preview_pick:
                self.preview_fb = fb.copy()

    def wait(self, frames_60hz):
        t50 = max(4, (frames_60hz * 5 + 3) // 6)
        self.events.append(("B", struct.pack("<BH", OP_WAIT, t50)))

    def text(self, line1, line2=""):
        self.events.append(("B", bytes([OP_TEXT]) + encode_text_lines(line1, line2)))

    def textoff(self):
        self.events.append(("B", bytes([OP_TEXTOFF])))

    def pad(self, state):
        self.events.append(("B", bytes((OP_PAD, state))))

    def sfx(self, sfx_id):
        self.events.append(("B", bytes((OP_SFX, sfx_id))))

    def _emit_with_order(self, order):
        inv = [0] * len(order)
        for new_i, old_i in enumerate(order):
            inv[old_i] = new_i
        raw12 = b"".join(self.cells12[i] for i in order)
        raw0 = b"".join(self.cells0[i] for i in order)
        bc = bytearray()
        prev = [-1] * 1120
        for kind, payload in self.events:
            if kind == "F":
                cur = [inv[c] for c in payload]
                bc.append(OP_FRAME)
                bc.extend(encode_frame_delta(cur, prev))
                prev = cur
            else:
                bc.extend(payload)
        bc.append(OP_END)
        return raw12, raw0, bytes(bc)

    def finish(self):
        nc = len(self.c2i)
        r12_a, r0_a, bc_a = self._emit_with_order(list(range(nc)))
        order_b = _order_cells_trigram(self.cells12, self.cells0)
        r12_b, r0_b, bc_b = self._emit_with_order(order_b)
        # Pick strictly smaller packed (p12_lz + p0_lz + bc_lz) ordering!
        pk_a = (lz_pack(r12_a), lz_pack(r0_a), lz_pack(bc_a))
        pk_b = (lz_pack(r12_b), lz_pack(r0_b), lz_pack(bc_b))
        if (sum(len(x) for x in pk_b) < sum(len(x) for x in pk_a)
                and len(pk_b[2]) <= MAX_SEG_BYTES):
            return nc, r12_b, r0_b, bc_b, pk_b, self.n_frames, self.preview_fb
        return nc, r12_a, r0_a, bc_a, pk_a, self.n_frames, self.preview_fb


# ------------------------------------------------------------ 6 tutorial scenes

def build_scene_0(art: GameArt):
    """Script 0: Descriptions of Terrain, then of Units (14 in-game units)."""
    sb = SceneBuilder(preview_pick=8)
    base = np.zeros((224, 320), dtype=np.uint8)
    art.draw_map(base, MAP_PIC0)

    # Intro card
    fb = base.copy()
    art.draw_modal_box(fb, 160, 82, ["DESCRIPTIONS", "OF", "TERRAIN:"])
    sb.show(fb); sb.wait(150)

    # 5 Terrain cards (exact Mega Drive script 0 sequence)
    terrain_cards = [
        (112,  72, "SAND", ["ALL UNITS CAN TRAVEL", "ON THIS TERRAIN"], (216, 80, "E")),
        (176,  96, "SPICE", ["HARVEST SPICE", "FOR CREDITS"], (96, 112, "W")),
        (168,  56, "SAND DUNES", ["SLOWS ALL", "UNITS DOWN"], (168, 48, "N")),
        (160, 112, "ROCK", ["BUILD BUILDINGS", "ON ROCK"], (200, 160, "S")),
        (136, 112, "MOUNTAINS", ["IMPASSABLE BY VEHICLES", "PASSABLE BY INFANTRY"], (248, 136, "E")),
    ]
    for cx, y0, title, lines, (ax, ay, adir) in terrain_cards:
        fb = base.copy()
        art.draw_modal_box(fb, cx, y0, lines, title=title)
        art.draw_arrow(fb, ax, ay, adir)
        sb.show(fb); sb.wait(300)

    # Units intro card
    fb = base.copy()
    art.draw_modal_box(fb, 160, 82, ["DESCRIPTIONS", "OF", "UNITS:"])
    sb.show(fb); sb.wait(180)

    # 14 Units cumulative showcase (exact Mega Drive script 0 order & descriptions!)
    row1_xs = [40, 80, 120, 160, 200, 240, 280]
    row2_xs = [40, 80, 120, 160, 200, 240, 280]
    unit_specs = [
        (row1_xs[0], 48, 16, "HARVESTER",    ["HARVESTS SPICE"]),
        (row1_xs[1], 48, 17, "MCV",          ["CREATES NEW OR ADDITIONAL", "CONSTRUCTION SITE"]),
        (row1_xs[2], 48,  2, "INFANTRY",     ["ARMOR: LIGHT"]),
        (row1_xs[3], 48,  5, "TROOPER",      ["ARMOR: LIGHT"]),
        (row1_xs[4], 48, 13, "TRIKE",        ["ARMOR: LIGHT"]),
        (row1_xs[5], 48, 15, "QUAD",         ["ARMOR: LIGHT"]),
        (row1_xs[6], 48,  7, "MISSILE TANK", ["ARMOR: LIGHT"]),
        (row2_xs[0], 112, 9, "COMBAT TANK",  ["ARMOR: MEDIUM"]),
        (row2_xs[1], 112, 10, "SIEGE TANK",  ["ARMOR: HEAVY"]),
        (row2_xs[2], 112, 0, "CARRYALL",     ["TRANSPORTS VEHICLES"]),
        (row2_xs[3], 112, 1, "ORNITHOPTER",  ["ARMOR: LIGHT"]),
        (row2_xs[4], 112, 12, "SONIC TANK",  ["ARMOR: MEDIUM"]),
        (row2_xs[5], 112, -18, "DEATH HAND", ["BATTLEFIELD", "SUPPORT MISSILE"]),
        (row2_xs[6], 112, 11, "DEVASTATOR",  ["ARMOR: HEAVY"]),
    ]
    cur_map = base.copy()
    for ux, uy, ut, name, desc in unit_specs:
        if ut == -18:
            art.draw_sprite(cur_map, ux, uy, sg.ROCKET_FRAMES[0], None)
        else:
            art.draw_unit(cur_map, ux, uy, ut, facing=0, line=0)  # Harkonnen red (MD showcase)
        fb = cur_map.copy()
        art.draw_arrow(fb, ux, uy + 24, "N")
        art.draw_modal_box(fb, ux, uy + 32, desc, title=name)
        sb.sfx(SFX_SELECT)
        sb.show(fb); sb.wait(280)

    return sb.finish()


def build_scene_1(art: GameArt):
    """Script 1: Descriptions of Buildings (14 in-game buildings + Walls)."""
    sb = SceneBuilder(preview_pick=7)
    rock = np.zeros((224, 320), dtype=np.uint8)
    for ty in range(7):
        for tx in range(10):
            art.draw_tile(rock, tx, ty, 143)

    # Intro card on plain rock
    fb = rock.copy()
    art.draw_modal_box(fb, 160, 82, ["DESCRIPTIONS", "OF", "BUILDINGS:"])
    sb.show(fb); sb.wait(160)

    # Lay 8x6 Concrete Slab grid (tx=1..8, ty=1..6) using exact game Slab icon 126
    slabs = rock.copy()
    for ty in range(1, 7):
        for tx in range(1, 9):
            art.draw_tile(slabs, tx, ty, 126)
    fb = slabs.copy()
    art.draw_arrow(fb, 160, 74, "N")
    art.draw_modal_box(fb, 160, 82, ["FOUNDATION USED TO MAKE", "STRONGER BUILDINGS", "AND ROADWAYS"],
                       title="CONCRETE SLABS")
    sb.show(fb); sb.wait(260)

    # Group A (top row + mid row): ConYard, WindTrap, Outpost, Barracks, Refinery, Silos
    cur = slabs.copy()
    group_a = [
        (1, 1,  8, 2, 2, "CONSTRUCTION YARD", ["USED TO BUILD ANY", "NEW STRUCTURES"],   64, 104, 114),
        (3, 1,  9, 2, 2, "WIND TRAP",         ["SUPPLIES POWER TO ALL", "OF YOUR BUILDINGS"], 128, 104, 114),
        (5, 1, 18, 2, 2, "OUTPOST",           ["DISPLAYS TERRITORY", "OVERVIEW MAP"],     192, 104, 114),
        (7, 1, 10, 2, 2, "BARRACKS",          ["PRODUCES INFANTRY", "UNITS"],             256, 104, 114),
        (2, 3, 12, 3, 2, "REFINERY",          ["REFINES SPICE INTO CREDITS"],             112, 166, 174),
        (6, 3, 17, 2, 2, "SILOS",             ["EXTRA STORAGE FOR SPICE"],                224, 166, 174),
    ]
    for tx, ty, st, w, h, title, desc, ax, ay, by in group_a:
        art.draw_struct(cur, tx, ty, st, house_line=1)
        fb = cur.copy()
        art.draw_arrow(fb, ax, ay, "N")
        art.draw_modal_box(fb, ax, by, desc, title=title)
        sb.sfx(SFX_PLACE)
        sb.show(fb); sb.wait(260)

    # Group B: Vehicle Factory, Repair Facility, Hi-Tech Factory, Turret, Rocket Turret
    cur = slabs.copy()
    group_b = [
        (2, 1,  4, 3, 2, "VEHICLE FACTORY",   ["PRODUCES VEHICLES"],                      112, 104, 114),
        (5, 1, 13, 3, 2, "REPAIR FACILITY",   ["REPAIRS DAMAGED", "VEHICLES"],            208, 104, 114),
        (5, 3,  5, 2, 2, "HIGH TECH FACTORY", ["PRODUCES AIRBORNE", "UNITS"],             192, 166, 174),
        (3, 3, 15, 1, 1, "TURRET",            ["CLOSE RANGE", "DEFENSE"],                 112, 136, 146),
        (7, 3, 16, 1, 1, "ROCKET TURRET",     ["LONG RANGE", "DEFENSE"],                  240, 136, 146),
    ]
    for tx, ty, st, w, h, title, desc, ax, ay, by in group_b:
        art.draw_struct(cur, tx, ty, st, house_line=1, knob=(st not in (15, 16)))
        fb = cur.copy()
        art.draw_arrow(fb, ax, ay, "N")
        art.draw_modal_box(fb, ax, by, desc, title=title)
        sb.sfx(SFX_PLACE)
        sb.show(fb); sb.wait(260)

    # Group C: Starport, Palace, Defensive Wall (3 segments placed step-by-step)
    cur = slabs.copy()
    group_c = [
        (2, 1, 11, 3, 3, "STARPORT", ["ALLOWS YOU TO", "PURCHASE VEHICLES"],              112, 134, 144),
        (5, 1,  2, 3, 3, "PALACE",   ["COMMAND CENTERS AWARDED", "TO CHOSEN LEADERS"],    208, 134, 144),
    ]
    for tx, ty, st, w, h, title, desc, ax, ay, by in group_c:
        art.draw_struct(cur, tx, ty, st, house_line=1)
        fb = cur.copy()
        art.draw_arrow(fb, ax, ay, "N")
        art.draw_modal_box(fb, ax, by, desc, title=title)
        sb.sfx(SFX_PLACE)
        sb.show(fb); sb.wait(260)

    wall_steps = [(1, 3), (1, 4), (2, 4)]
    for i, (wx, wy) in enumerate(wall_steps):
        art.draw_tile(cur, wx, wy, 34)  # exact in-game Wall icon 34!
        fb = cur.copy()
        art.draw_arrow(fb, wx * 32 + 16, wy * 32 + 36, "N")
        art.draw_modal_box(fb, 184, 168, ["BUILD FOR BETTER DEFENSE"], title="DEFENSIVE WALL")
        sb.sfx(SFX_PLACE)
        sb.show(fb); sb.wait(30 if i < 2 else 180)

    return sb.finish()


def draw_radar_box(fb, art: GameArt, phase):
    """Draw a 64x64 1-px yellow-framed tactical radar box (matches COMMAND_15)."""
    x0, y0 = 240, 144
    fb[y0:y0 + 64, x0:x0 + 64] = BLK
    fb[y0, x0:x0 + 64] = YEL
    fb[y0 + 63, x0:x0 + 64] = YEL
    fb[y0:y0 + 64, x0] = YEL
    fb[y0:y0 + 64, x0 + 63] = YEL
    if phase == 0:
        fb[y0 + 31:y0 + 33, x0 + 31:x0 + 33] = WHT
    elif phase == 1:
        fb[y0 + 31:y0 + 33, x0 + 20:x0 + 44] = WHT
    elif phase == 2:
        fb[y0 + 31:y0 + 33, x0 + 4:x0 + 60] = WHT
    elif phase in (3, 4):
        rng = np.random.RandomState(42 + phase)
        noise = rng.choice([BLK, GRY, WHT], size=(62, 62), p=[0.4, 0.35, 0.25])
        fb[y0 + 1:y0 + 63, x0 + 1:x0 + 63] = noise
    else:
        # Live 7-colour tactical radar matching our game's base map!
        fb[y0 + 1:y0 + 63, x0 + 1:x0 + 63] = OLI
        fb[y0 + 10:y0 + 50, x0 + 8:x0 + 54] = MAR   # rock plateau
        fb[y0 + 48:y0 + 62, x0 + 40:x0 + 62] = RED  # spice field
        fb[y0 + 20:y0 + 32, x0 + 20:x0 + 36] = BLU  # Atreides base (ConYard/Windtrap/Outpost)
        fb[y0 + 32:y0 + 42, x0 + 20:x0 + 30] = BLU
        fb[y0 + 14:y0 + 16, x0 + 12:x0 + 14] = WHT  # friendly units
        fb[y0 + 30:y0 + 32, x0 + 44:x0 + 46] = WHT
        # Viewport white reticle matching COMMAND_15
        fb[y0 + 14, x0 + 10:x0 + 50] = WHT
        fb[y0 + 48, x0 + 10:x0 + 50] = WHT
        fb[y0 + 14:y0 + 49, x0 + 10] = WHT
        fb[y0 + 14:y0 + 49, x0 + 49] = WHT


def draw_build_modal(fb, art: GameArt, sel_idx):
    """Draw our exact UKNC 1-px yellow ConYard Build Modal (MD_PITCH=10) over the map!"""
    items = [
        ("SLAB 2X2", "15"),
        ("WINDTRAP", "300"),
        ("OUTPOST",  "400"),
        ("BARRACKS", "300"),
        ("REFINERY", "400"),
    ]
    x0, y0, w, h = 64, 48, 192, 108  # cols 8..31, exact battle modal proportions
    fb[y0:y0 + h, x0:x0 + w] = BLK
    fb[y0, x0:x0 + w] = YEL
    fb[y0 + h - 1, x0:x0 + w] = YEL
    fb[y0:y0 + h, x0] = YEL
    fb[y0:y0 + h, x0 + w - 1] = YEL
    art.draw_text(fb, 136, y0 + 6, "CONYARD", WHT)
    fb[y0 + 17, x0 + 2:x0 + w - 2] = YEL
    for i, (name, price) in enumerate(items):
        ry = y0 + 24 + i * 12
        col = WHT if i == sel_idx else YEL
        mark = ">" if i == sel_idx else " "
        art.draw_text(fb, 80, ry, f"{mark} {name:<10s}{price:>5s}", col)
    fb[y0 + h - 18, x0 + 2:x0 + w - 2] = YEL
    art.draw_text(fb, 96, y0 + h - 12, "A:OK     B:EXIT", YEL)


def build_scene_3(art: GameArt):
    """Script 3: Constructing Buildings + Native UKNC Build Modal + Radar."""
    sb = SceneBuilder(preview_pick=6)
    base = np.zeros((224, 320), dtype=np.uint8)
    art.draw_map(base, MAP_PIC3)
    # 2x2 Concrete Slabs ready for Outpost at (3..4, 4..5)
    for ty in (4, 5):
        for tx in (3, 4):
            art.draw_tile(base, tx, ty, 126)
    # Atreides ConYard (3..4, 2..3) + Windtrap (5..6, 2..3) + defending units
    art.draw_struct(base, 3, 2, 8, house_line=1)
    art.draw_struct(base, 5, 2, 9, house_line=1)
    art.draw_unit(base, 1 * 32 + 24, 1 * 32 + 16, 13, facing=2, line=1)
    art.draw_unit(base, 2 * 32 + 8,  4 * 32 + 20, 13, facing=0, line=1)
    art.draw_unit(base, 7 * 32 + 12, 3 * 32 + 16, 13, facing=6, line=1)
    art.draw_unit(base, 7 * 32 + 8,  2 * 32 + 8,   4, facing=0, line=1)
    art.draw_banner(base, "CONSTRUCTING BUILDINGS")

    # 1. Show base & prompt to move cursor onto Construction Yard
    sb.show(base); sb.wait(100)
    sb.pad(PAD_IDLE); sb.wait(40)
    sb.text("POSITION THE CURSOR OVER THE", "CONSTRUCTION YARD")
    sb.wait(220); sb.textoff(); sb.wait(20)

    # Move white cursor (330) left then down onto ConYard (3,2)
    sb.pad(PAD_LEFT)
    for cx, cy in [(5 * 32 + 16, 1 * 32 + 16), (4 * 32 + 16, 1 * 32 + 16),
                   (3 * 32 + 16, 1 * 32 + 16)]:
        fb = base.copy(); art.draw_sprite(fb, cx, cy, 330)
        sb.show(fb); sb.wait(20)
    sb.pad(PAD_DOWN)
    fb = base.copy(); art.draw_sprite(fb, 3 * 32 + 16, 2 * 32 + 16, 330)
    sb.show(fb); sb.wait(20)
    sb.pad(PAD_IDLE); sb.wait(40)

    # 2. Press A to open Build Modal
    sb.text("PRESS THE A BUTTON TO SELECT THE", "BUILDING")
    sb.wait(220); sb.textoff(); sb.wait(20)
    sb.pad(PAD_A); sb.sfx(SFX_SELECT); sb.wait(40)
    sb.pad(PAD_IDLE)

    # 3. Native UKNC 1-px yellow ConYard Build Modal!
    fb = base.copy(); draw_build_modal(fb, art, 0)
    sb.show(fb); sb.wait(60)
    sb.text("POSITION THE CURSOR OVER THE", "ITEM TO BUILD")
    sb.wait(200); sb.textoff(); sb.wait(20)

    sb.pad(PAD_DOWN)
    for sel in (1, 2):
        fb = base.copy(); draw_build_modal(fb, art, sel)
        sb.sfx(SFX_CLICK); sb.show(fb); sb.wait(30)
    sb.pad(PAD_IDLE); sb.wait(50)

    sb.text("PRESS THE A BUTTON TO BEGIN", "CONSTRUCTION")
    sb.wait(200); sb.textoff(); sb.wait(20)
    sb.pad(PAD_A); sb.sfx(SFX_SELECT); sb.wait(45)
    sb.pad(PAD_IDLE)

    # 4. Back to map: Outpost builds -> READY badge appears on ConYard!
    fb = base.copy(); art.draw_sprite(fb, 3 * 32 + 16, 2 * 32 + 16, 330)
    sb.sfx(SFX_CLICK); sb.show(fb); sb.wait(60)
    fb = base.copy(); art.draw_ready_badge(fb, 3, 2)
    art.draw_sprite(fb, 3 * 32 + 16, 2 * 32 + 16, 330)
    sb.sfx(SFX_SELECT); sb.show(fb); sb.wait(80)

    # Press A on READY ConYard -> enters 2x2 Placement Mode!
    sb.pad(PAD_A); sb.sfx(SFX_SELECT)
    fb = base.copy()
    for dy in (0, 1):
        for dx in (0, 1):
            art.draw_place_box(fb, 3 + dx, 2 + dy, valid=False)
    sb.show(fb); sb.wait(45)
    sb.pad(PAD_IDLE); sb.wait(40)

    # 5. Move placement box down onto the 2x2 Concrete Slabs -> turns valid!
    sb.text("MOVE THE PLACEMENT CURSOR TO THE", "LOCATION TO PLACE THE BUILDING")
    sb.wait(220); sb.textoff(); sb.wait(20)
    sb.pad(PAD_DOWN)
    for py, vmask in [(3, [False, False, True, True]), (4, [True, True, True, True])]:
        fb = base.copy()
        for dy in (0, 1):
            for dx in (0, 1):
                art.draw_place_box(fb, 3 + dx, py + dy, valid=vmask[dy * 2 + dx])
        sb.show(fb); sb.wait(30)
    sb.pad(PAD_IDLE); sb.wait(50)

    # 6. Press A to place the Outpost -> Radar turns on!
    sb.text("PRESS THE A BUTTON TO PLACE THE", "BUILDING")
    sb.wait(220); sb.textoff(); sb.wait(20)
    sb.pad(PAD_A); sb.sfx(SFX_PLACE); sb.wait(35)
    sb.pad(PAD_OFF)

    built = base.copy()
    art.draw_struct(built, 3, 4, 18, house_line=1)  # Outpost placed on slabs!
    sb.show(built); sb.wait(40)

    # Tactical radar boot sequence (scanline -> static -> live 7-colour radar!)
    sb.sfx(SFX_CLICK)
    for ph, w in [(0, 14), (1, 14), (2, 14), (3, 18), (4, 18), (5, 160)]:
        fb = built.copy()
        draw_radar_box(fb, art, ph)
        sb.show(fb); sb.wait(w)

    return sb.finish()


def build_scene_5(art: GameArt):
    """Script 5: Harvesting Spice (select Harvester -> Spice -> harvest -> Refinery)."""
    sb = SceneBuilder(preview_pick=10)
    base = np.zeros((224, 320), dtype=np.uint8)
    art.draw_map(base, MAP_PIC6)
    # Atreides base: ConYard (0..1, 1..2), Refinery (2..4, 1..2), Windtrap (0..1, 3..4)
    art.draw_struct(base, 0, 1,  8, house_line=1)
    art.draw_struct(base, 2, 1, 12, house_line=1)
    art.draw_struct(base, 0, 3,  9, house_line=1)
    art.draw_unit(base, 5 * 32 + 16, 1 * 32 + 16, 13, facing=0, line=1)
    art.draw_unit(base, 1 * 32 + 16, 5 * 32 + 16, 13, facing=2, line=1)
    art.draw_banner(base, "HARVESTING SPICE")

    def frame_with(hx, hy, hdir, cur=None, hdust=None, dock_phase=None):
        fb = base.copy()
        if dock_phase is not None:
            # Refinery docking pad icons 312/313 or 314/315
            top_ic, bot_ic = (312, 313) if dock_phase == 0 else (314, 315)
            art.draw_tile(fb, 4, 1, top_ic)
            art.draw_tile(fb, 4, 2, bot_ic)
        if hx is not None:
            art.draw_unit(fb, hx, hy, 16, facing=hdir, line=1)
        if hdust is not None:
            art.draw_sprite(fb, hx, hy + 6, sg.HARV_FX_FRAMES[hdust], None)
        if cur is not None:
            cx, cy, ctype = cur
            art.draw_sprite(fb, cx, cy, 330 if ctype == 0 else 331, None)
        return fb

    hx0, hy0 = 3 * 32 + 16, 4 * 32 + 16
    sb.show(frame_with(hx0, hy0, 2)); sb.wait(80)
    sb.pad(PAD_IDLE); sb.wait(40)

    # 1. Position cursor over Harvester & select with A
    sb.text("POSITION CURSOR OVER FRIENDLY", "HARVESTER")
    sb.wait(220); sb.textoff(); sb.wait(20)
    sb.pad(PAD_LEFT)
    for cx in (5 * 32 + 16, 4 * 32 + 16, hx0):
        sb.show(frame_with(hx0, hy0, 2, (cx, hy0, 0))); sb.wait(20)
    sb.pad(PAD_IDLE); sb.wait(40)

    sb.text("PRESS THE A BUTTON TO SELECT THE", "UNIT")
    sb.wait(220); sb.textoff(); sb.wait(20)
    sb.pad(PAD_A); sb.sfx(SFX_SELECT)
    sb.show(frame_with(hx0, hy0, 2, (hx0, hy0, 1))); sb.wait(45)
    sb.pad(PAD_IDLE); sb.wait(40)

    # 2. Move crosshair onto Spice & send Harvester
    sb.text("POSITION THE CURSOR OVER SPICE", "TO HARVEST")
    sb.wait(220); sb.textoff(); sb.wait(20)
    sb.pad(PAD_RIGHT)
    for cx in (4 * 32 + 16, 5 * 32 + 16, 6 * 32 + 16):
        sb.show(frame_with(hx0, hy0, 2, (cx, hy0, 1))); sb.wait(20)
    sb.pad(PAD_DOWN)
    sb.show(frame_with(hx0, hy0, 2, (6 * 32 + 16, 5 * 32 + 16, 1))); sb.wait(25)
    sb.pad(PAD_IDLE); sb.wait(40)

    sb.text("PRESS THE A BUTTON TO SEND THE", "HARVESTER TO THE SPICE")
    sb.wait(220); sb.textoff(); sb.wait(20)
    sb.pad(PAD_A); sb.sfx(SFX_PLACE)
    sb.show(frame_with(hx0, hy0, 3, (6 * 32 + 16, 5 * 32 + 16, 0))); sb.wait(40)
    sb.pad(PAD_IDLE)

    # 3. Harvester drives smoothly SE to spice & harvests with dust animation
    path_out = [
        (3 * 32 + 28, 4 * 32 + 20, 3),
        (4 * 32 + 16, 4 * 32 + 26, 3),
        (5 * 32 + 4,  5 * 32 + 4,  3),
        (5 * 32 + 24, 5 * 32 + 12, 2),
        (6 * 32 + 16, 5 * 32 + 16, 2),
    ]
    for x, y, d in path_out:
        sb.show(frame_with(x, y, d, (6 * 32 + 16, 5 * 32 + 16, 0))); sb.wait(18)
    for k in range(6):
        sb.show(frame_with(6 * 32 + 16, 5 * 32 + 16, 2, (6 * 32 + 16, 5 * 32 + 16, 0), hdust=k % 3))
        sb.wait(18)

    # 4. Return Harvester to Refinery
    sb.text("RETURN THE HARVESTER TO THE", "REFINERY")
    sb.wait(200); sb.textoff(); sb.wait(20)
    sb.text("PRESS THE A BUTTON TO SELECT THE", "UNIT")
    sb.wait(200); sb.textoff(); sb.wait(20)
    sb.pad(PAD_A); sb.sfx(SFX_SELECT)
    sb.show(frame_with(6 * 32 + 16, 5 * 32 + 16, 2, (6 * 32 + 16, 5 * 32 + 16, 1))); sb.wait(40)
    sb.pad(PAD_IDLE)

    sb.text("POSITION THE CURSOR OVER THE", "REFINERY")
    sb.wait(200); sb.textoff(); sb.wait(20)
    sb.pad(PAD_UP)
    for cy in (4 * 32 + 16, 3 * 32 + 16, 2 * 32 + 16):
        sb.show(frame_with(6 * 32 + 16, 5 * 32 + 16, 2, (6 * 32 + 16, cy, 1))); sb.wait(18)
    sb.pad(PAD_LEFT)
    for cx in (5 * 32 + 16, 4 * 32 + 16, 3 * 32 + 16):
        sb.show(frame_with(6 * 32 + 16, 5 * 32 + 16, 2, (cx, 2 * 32 + 16, 1))); sb.wait(18)
    sb.pad(PAD_IDLE); sb.wait(35)

    sb.text("PRESS THE A BUTTON TO SEND THE", "UNIT TO THE BUILDING")
    sb.wait(220); sb.textoff(); sb.wait(20)
    sb.pad(PAD_A); sb.sfx(SFX_PLACE)
    sb.show(frame_with(6 * 32 + 16, 5 * 32 + 16, 7, (3 * 32 + 16, 2 * 32 + 16, 0))); sb.wait(35)
    sb.pad(PAD_IDLE)

    # 5. Harvester drives back NW to Refinery pad & docks!
    path_back = [
        (5 * 32 + 24, 4 * 32 + 24, 7),
        (5 * 32 + 4,  4 * 32 + 4,  7),
        (4 * 32 + 20, 3 * 32 + 16, 7),
        (4 * 32 + 16, 2 * 32 + 24, 0),
        (4 * 32 + 16, 2 * 32 + 10, 0),
    ]
    for x, y, d in path_back:
        sb.show(frame_with(x, y, d)); sb.wait(20)
    sb.pad(PAD_OFF)
    for dp in (0, 1, 0, 1):
        sb.show(frame_with(4 * 32 + 16, 2 * 32 + 8, 0, dock_phase=dp)); sb.wait(22)
    sb.wait(60)
    return sb.finish()


def build_scene_6(art: GameArt):
    """Script 6: Attacking an Enemy Unit, then Guarding an Area."""
    sb = SceneBuilder(preview_pick=14)
    base = np.zeros((224, 320), dtype=np.uint8)
    art.draw_map(base, MAP_PIC9)
    for tx in range(2, 9):
        art.draw_tile(base, tx, 0, 126)  # Concrete slab row along top (pic 9)
    art.draw_banner(base, "ATTACKING AND GUARDING")

    def frame_combat(p_pos, p_dir, enemy=None, cur=None, bullet=None, exp=None):
        fb = base.copy()
        if enemy is not None:
            ex, ey, et, edir = enemy
            art.draw_unit(fb, ex, ey, et, facing=edir, line=0)  # Harkonnen red
        art.draw_unit(fb, p_pos[0], p_pos[1], 9, facing=p_dir, line=1)  # Atreides Combat Tank
        if bullet is not None:
            art.draw_sprite(fb, bullet[0], bullet[1], sg.BULLET_FRAME, None)
        if exp is not None:
            art.draw_sprite(fb, exp[0], exp[1], sg.EXP_FRAMES[exp[2]], None)
        if cur is not None:
            art.draw_sprite(fb, cur[0], cur[1], 330 if cur[2] == 0 else 331, None)
        return fb

    pt0 = (5 * 32 + 16, 5 * 32 + 16)
    et0 = (4 * 32 + 16, 3 * 32 + 16, 9, 4)  # Harkonnen Combat Tank

    # ---- Part A: Attacking an Enemy Unit ----
    sb.show(frame_combat(pt0, 0, et0)); sb.wait(70)
    sb.pad(PAD_IDLE); sb.wait(30)
    sb.text("ATTACKING AN ENEMY UNIT", "")
    sb.wait(160); sb.textoff(); sb.wait(15)
    sb.text("POSITION THE CURSOR OVER A", "FRIENDLY UNIT")
    sb.wait(200); sb.textoff(); sb.wait(15)

    sb.pad(PAD_DOWN)
    for cy in (3 * 32 + 16, 4 * 32 + 16, 5 * 32 + 16):
        sb.show(frame_combat(pt0, 0, et0, (pt0[0], cy, 0))); sb.wait(18)
    sb.pad(PAD_IDLE); sb.wait(35)

    sb.text("PRESS THE A BUTTON TO SELECT THE", "UNIT")
    sb.wait(200); sb.textoff(); sb.wait(15)
    sb.pad(PAD_A); sb.sfx(SFX_SELECT)
    sb.show(frame_combat(pt0, 0, et0, (pt0[0], pt0[1], 1))); sb.wait(40)
    sb.pad(PAD_IDLE)

    sb.text("POSITION THE CURSOR OVER THE", "ENEMY UNIT TO ATTACK")
    sb.wait(200); sb.textoff(); sb.wait(15)
    sb.pad(PAD_UP)
    for cy in (4 * 32 + 16, 3 * 32 + 16):
        sb.show(frame_combat(pt0, 0, et0, (pt0[0], cy, 1))); sb.wait(18)
    sb.pad(PAD_LEFT)
    sb.show(frame_combat(pt0, 0, et0, (et0[0], et0[1], 1))); sb.wait(25)
    sb.pad(PAD_IDLE); sb.wait(35)

    sb.text("PRESS THE A BUTTON TO TARGET", "THE UNIT")
    sb.wait(200); sb.textoff(); sb.wait(15)
    sb.pad(PAD_A); sb.sfx(SFX_PLACE)
    sb.show(frame_combat(pt0, 7, et0, (et0[0], et0[1], 0))); sb.wait(40)
    sb.pad(PAD_IDLE)

    # 3 cannon salvos + enemy destruction explosion!
    for salvo in range(3):
        sb.sfx(SFX_CANNON)
        for frac in (0.25, 0.55, 0.85):
            bx = int(pt0[0] + (et0[0] - pt0[0]) * frac)
            by = int(pt0[1] + (et0[1] - pt0[1]) * frac)
            sb.show(frame_combat(pt0, 7, et0, bullet=(bx, by))); sb.wait(8)
        if salvo < 2:
            sb.show(frame_combat(pt0, 7, et0, exp=(et0[0], et0[1], 0))); sb.wait(14)
            sb.show(frame_combat(pt0, 7, et0)); sb.wait(45)
        else:
            sb.sfx(SFX_EXPLODE)
            for ef in (0, 1, 2):
                sb.show(frame_combat(pt0, 7, et0 if ef == 0 else None, exp=(et0[0], et0[1], ef)))
                sb.wait(14)
            sb.show(frame_combat(pt0, 7, None)); sb.wait(40)

    # ---- Part B: Guarding an Area ----
    sb.text("GUARDING AN AREA", "")
    sb.wait(160); sb.textoff(); sb.wait(15)
    sb.text("POSITION THE CURSOR OVER THE", "UNIT TO MOVE")
    sb.wait(200); sb.textoff(); sb.wait(15)
    sb.pad(PAD_DOWN)
    sb.show(frame_combat(pt0, 7, None, (pt0[0], 4 * 32 + 16, 0))); sb.wait(18)
    sb.show(frame_combat(pt0, 7, None, (pt0[0], pt0[1], 0))); sb.wait(25)
    sb.pad(PAD_IDLE)

    sb.text("PRESS THE A BUTTON TO SELECT THE", "UNIT")
    sb.wait(200); sb.textoff(); sb.wait(15)
    sb.pad(PAD_A); sb.sfx(SFX_SELECT)
    sb.show(frame_combat(pt0, 7, None, (pt0[0], pt0[1], 1))); sb.wait(35)
    sb.pad(PAD_IDLE)

    sb.text("POSITION THE CURSOR OVER THE", "AREA TO GUARD")
    sb.wait(200); sb.textoff(); sb.wait(15)
    sb.pad(PAD_UP)
    for cy in (4 * 32 + 16, 3 * 32 + 16):
        sb.show(frame_combat(pt0, 7, None, (pt0[0], cy, 1))); sb.wait(18)
    sb.pad(PAD_LEFT)
    sb.show(frame_combat(pt0, 7, None, (4 * 32 + 16, 3 * 32 + 16, 1))); sb.wait(25)
    sb.pad(PAD_IDLE)

    sb.text("PRESS THE A BUTTON TO MOVE THE", "UNIT")
    sb.wait(200); sb.textoff(); sb.wait(15)
    sb.pad(PAD_A); sb.sfx(SFX_PLACE)
    sb.show(frame_combat(pt0, 7, None, (4 * 32 + 16, 3 * 32 + 16, 0))); sb.wait(30)
    sb.pad(PAD_IDLE)

    # Tank drives NW to (4, 3) & guards
    pt1 = (4 * 32 + 16, 3 * 32 + 16)
    for frac in (0.25, 0.5, 0.75, 1.0):
        px = int(pt0[0] + (pt1[0] - pt0[0]) * frac)
        py = int(pt0[1] + (pt1[1] - pt0[1]) * frac)
        sb.show(frame_combat((px, py), 7, None)); sb.wait(18)
    sb.pad(PAD_OFF)

    sb.text("THE TANK FIRES ON ANY ENEMY", "UNITS IN RANGE")
    sb.wait(200); sb.textoff(); sb.wait(15)

    # Enemy Harkonnen Trike drives in from the East -> auto-fired & destroyed!
    for tx_px in (9 * 32, 8 * 32 + 8, 7 * 32 + 16, 6 * 32 + 24):
        sb.show(frame_combat(pt1, 2, (tx_px, pt1[1], 13, 6))); sb.wait(16)
    et1 = (6 * 32 + 24, pt1[1], 13, 6)
    for salvo in range(2):
        sb.sfx(SFX_CANNON)
        for frac in (0.3, 0.65, 0.9):
            bx = int(pt1[0] + (et1[0] - pt1[0]) * frac)
            sb.show(frame_combat(pt1, 2, et1, bullet=(bx, pt1[1]))); sb.wait(8)
        if salvo == 0:
            sb.show(frame_combat(pt1, 2, et1, exp=(et1[0], et1[1], 0))); sb.wait(14)
            sb.show(frame_combat(pt1, 2, et1)); sb.wait(40)
        else:
            sb.sfx(SFX_EXPLODE)
            for ef in (0, 1, 2):
                sb.show(frame_combat(pt1, 2, et1 if ef == 0 else None, exp=(et1[0], et1[1], ef)))
                sb.wait(14)
            sb.show(frame_combat(pt1, 2, None)); sb.wait(90)

    return sb.finish()


def build_scene_7(art: GameArt):
    """Script 7: 'YOUR BATTLE BEGINS...' in crisp FONT8 + 1-px yellow modal."""
    sb = SceneBuilder(preview_pick=1)
    fb = np.zeros((224, 320), dtype=np.uint8)
    art.draw_modal_box(fb, 160, 96, ["YOUR BATTLE BEGINS..."],
                       pad_x=14, pad_y=10, body_slot=YEL)
    sb.show(fb); sb.wait(280)
    return sb.finish()


# ------------------------------------------------------------ build & pack

def compile_tutorial(preview_path=None):
    art = GameArt()
    builders = [
        build_scene_0,
        build_scene_1,
        build_scene_3,
        build_scene_5,
        build_scene_6,
        build_scene_7,
    ]
    results = [fn(art) for fn in builders]

    blob = bytearray()
    seg_dir = []
    previews = []

    # Pack all 6 scenes as ONE continuous stream of (p12_lz + p0_lz + bc_lz)
    # with a single 512 B pad at EOF (saves per-scene slack + 5 disk seeks).
    for idx, (nc, raw12, raw0, raw_bc, (lz12, lz0, lz_bc), nf, pfb) in enumerate(results):
        if nc > MAX_CELLS:
            raise SystemExit(f"error: tutorial scene {idx} has {nc} > {MAX_CELLS} cells")
        assert lz_unpack(lz12) == raw12, f"scene {idx} p12 LZ round-trip failed"
        assert lz_unpack(lz0)  == raw0,  f"scene {idx} p0 LZ round-trip failed"
        assert lz_unpack(lz_bc) == raw_bc, f"scene {idx} bytecode LZ round-trip failed"
        if len(lz_bc) > MAX_SEG_BYTES:
            raise SystemExit(f"error: tutorial scene {idx} ({len(lz_bc)} B) exceeds {MAX_SEG_BYTES} B cap")
        seg_dir.append((len(lz_bc), nc, nf, len(raw_bc)))
        blob.extend(lz12)
        blob.extend(lz0)
        blob.extend(lz_bc)
        if pfb is not None:
            previews.append(pfb)
    blob = bytearray(pad512(bytes(blob)))

    if preview_path and previews:
        grid = Image.new("RGB", (320 * 3, 224 * 2))
        for i, pfb in enumerate(previews[:6]):
            grid.paste(Image.fromarray(PAL8[pfb]), ((i % 3) * 320, (i // 3) * 224))
        Path(preview_path).parent.mkdir(parents=True, exist_ok=True)
        grid.save(preview_path)

    return bytes(blob), seg_dir


def emit_dir_mac(seg_dir, total_blks):
    glyphs = _font_glyph_set()
    lines = [
        "; Generated by tools/tut_gen.py - Tutorial directory (included inside ov_tut.mac).",
        f"TUT_NSEG = {len(seg_dir)}.",
        f"TUT_DATA_BLKS = {total_blks}.",
        "",
        "; 6 continuous-stream scenes: (bc_bytes, title_ptr)",
        "TUT_SEGS:",
    ]
    for i, (bc_b, _nc, _nf, _rb) in enumerate(seg_dir):
        lines.append(f"\t\t.WORD\t{bc_b}.,TUT_T{i}")
    lines.append("")
    for i, (title, suf) in enumerate(zip(SEG_TITLES, SEG_SUFFIXES)):
        if len(title) > 38 or any(ch not in glyphs for ch in title):
            raise SystemExit(f"error: invalid tutorial title: {title!r}")
        col = (40 - len(title)) // 2
        lines.append(f'TUT_T{i}:\t.BYTE\t{col}.\t\t; centered col ("{title}")')
        lines.append(f'\t\t.ASCIZ\t"{suf}"')
    lines.append("\t\t.EVEN")
    lines.append("")
    return "\n".join(lines)


def _atomic_write(path: Path, data: bytes):
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out-dir", default="build")
    ap.add_argument("--preview", default=None)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    bin_p = out / "tut_data.bin"
    mac_p = out / "tut_dir.mac"
    if not args.force and not args.preview and bin_p.exists() and mac_p.exists():
        deps = [
            Path(__file__),
            ROOT / "tools/art_bake.py",
            ROOT / "tools/artlib.py",
            ROOT / "tools/data_gen.py",
            ROOT / "tools/font_gen.py",
            ROOT / "tools/sprite_gen.py",
            ROOT / "tools/mission_gen.py",
            ROOT / "tools/map_view.py",
            ROOT / "tools/samples_tank.py",
            ROOT / "tools/sound_gen.py",
            ROOT / "src/res/data/tables.txt",
            ROOT / "src/res/tiles/terrain.bmp",
            ROOT / "src/res/tiles/terrain.txt",
            ROOT / "src/res/tiles/buildings.bmp",
            ROOT / "src/res/tiles/buildings.txt",
            ROOT / "src/res/tiles/other.bmp",
            ROOT / "src/res/tiles/other.txt",
            ROOT / "src/res/tiles/units.bmp",
            ROOT / "src/res/tiles/units.txt",
            ROOT / "src/res/art/structanims.txt",
            ROOT / "src/res/art/sprites.txt",
            ROOT / "src/res/font/font8.txt",
        ]
        if all(p.exists() for p in deps):
            newest = max(p.stat().st_mtime for p in deps)
            if min(bin_p.stat().st_mtime, mac_p.stat().st_mtime) >= newest:
                sz = bin_p.stat().st_size
                print(f"tut_gen: cached tut_data.bin {sz} B ({sz // 512} blk)")
                return

    blob, seg_dir = compile_tutorial(preview_path=args.preview)
    _atomic_write(bin_p, blob)
    _atomic_write(mac_p, emit_dir_mac(seg_dir, len(blob) // 512).encode("utf-8"))

    max_cells = max(s[1] for s in seg_dir)
    max_seg_b = max(s[0] for s in seg_dir)
    tot_fr = sum(s[2] for s in seg_dir)
    print(f"tut_gen: {len(seg_dir)} native scenes (max {max_cells}/{MAX_CELLS} cells, "
          f"{tot_fr} frames, max {max_seg_b}/{MAX_SEG_BYTES} B), "
          f"tut_data.bin {len(blob)} B ({len(blob) // 512} blk)")


if __name__ == "__main__":
    main()
