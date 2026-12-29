#!/usr/bin/env python3
"""fe_gen.py - bake M4 front-end art, boot intro, Mentat portraits,
Arrakis campaign territory map, cartridge briefings and passwords.

Reads cartridge-faithful assets from src/res/ and emits into --out-dir:
  * fe_data.bin + fe_data.mac   : Title logo/planet (4-col), house intros,
                                  29 passwords, VERSION string
  * briefings.bin               : 27 x 512 B mission briefings + advice
                                  (wrapped to 36 cols to fit above Mentat)
  * intro_data.mac              : Cyrillic 8x8 glyphs (from font8.txt) +
                                  centered Russian/English boot splash lines
  * virgin_img.bin              : 8-colour 3-plane IMG3 (Virgin + Westwood
                                  + copyright, 240x198 centered)
  * mentat_0/1/2.bin            : 8-colour 3-plane IMG3 House Mentat portraits
                                  (0=Harkonnen, 1=Atreides, 2=Ordos, 128x120
                                  with eyes_0 + mouth_0 composited)
  * camp_map.bin                : 27-mission Arrakis ownership/target table +
                                  4 cartridge target arrows (16x16) + 256x108
                                  10-territory + borders scanline RLE map

IMG3 binary format (even-col aligned, streamed via DUNE.DAT + COMMAND_7):
  +0  col0 (u8, even 0..38), y0 (u8), w_cols (u8, even 2..40), h_rows (u8)
  +4  p12_rle : word-RLE stream for Planes 1+2 (1..127 repeat, -1..-127 lit, 0 end)
  +.. p0_rle  : byte-RLE stream for Plane 0    (1..127 repeat, -1..-127 lit, 0 end)

Usage: python3 tools/fe_gen.py [--out-dir build] [--preview DIR]
"""

import argparse
import os
import re
import struct
import textwrap
from pathlib import Path
from PIL import Image

import font_gen
import map_view as mv

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "src/res"

# Ordered 4x4 Bayer matrix for clean shading
BAYER4 = [
    [0, 8, 2, 10],
    [12, 4, 14, 6],
    [3, 11, 1, 9],
    [15, 7, 13, 5],
]

# UKNC 8-colour machine palette (matches src/defs.mac PALWORD1/PALWORD2)
PAL8 = mv.PAL  # 0:blk 1:oli 2:yel 3:blu 4:red 5:gry 6:wht 7:mar

# Campaign map territory coordinates on the 320x224 Mega Drive screen
# (from src/res/art/ui.txt == campaign; map origin is (28, 48), size 259x109)
CAMP_ORIGIN = (28, 48)
CAMP_LAND_POS = [
    (51, 50),   # 0
    (107, 48),  # 1
    (176, 48),  # 2
    (80, 69),   # 3
    (152, 62),  # 4
    (203, 50),  # 5
    (28, 101),  # 6
    (99, 100),  # 7
    (173, 108), # 8
    (209, 75),  # 9
]
CAMP_BORDERS_POS = (28, 51)

# Target territory per mission 1..9 (ROM $095F70, keyed by FE_HOUSE 0=H,1=A,2=O)
CAMP_TARGETS = {
    0: [1, 2, 4, 3, 6, 5, 7, 9, 8],  # Harkonnen
    1: [5, 9, 4, 1, 3, 0, 8, 7, 6],  # Atreides
    2: [7, 6, 3, 4, 9, 0, 5, 2, 1],  # Ordos
}

# Exact Cyrillic ordering matching font_gen.CYR_ORDER (codes 96..127)
CYR_MAP = {ch: 96 + i for i, ch in enumerate(font_gen.CYR_ORDER)}
CYR_MAP["Ё"] = CYR_MAP["Е"]


def quantize_4c(im, target_size=None):
    """Quantize RGBA image to UKNC 4 even slots: 0 black, 1 yellow, 2 red, 3 white."""
    if target_size is not None:
        im = im.resize(target_size, Image.LANCZOS)
    im = im.convert("RGBA")
    w, h = im.size
    w8 = ((w + 7) // 8) * 8
    cols = w8 // 8
    px = im.load()
    words = []
    for y in range(h):
        for c in range(cols):
            p1 = p2 = 0
            for b in range(8):
                x = c * 8 + b
                if x >= w:
                    continue
                r, g, b_, a = px[x, y]
                if a < 128 or (r < 28 and g < 28 and b_ < 28):
                    slot = 0
                else:
                    t = (BAYER4[y & 3][x & 3] - 7.5) * 3.5
                    rr = max(0, min(255, r + t))
                    gg = max(0, min(255, g + t))
                    bb = max(0, min(255, b_ + t))
                    lum = 0.30 * rr + 0.59 * gg + 0.11 * bb
                    if lum < 48:
                        slot = 0
                    elif bb > 150 and rr > 150 and gg > 150:
                        slot = 3  # white highlight
                    elif gg >= 0.55 * rr and rr > 70:
                        slot = 1  # yellow/gold
                    elif rr > 65:
                        slot = 2  # red/brown/orange shadow
                    else:
                        slot = 0
                if slot & 1:
                    p1 |= 1 << b
                if slot & 2:
                    p2 |= 1 << b
            words.append(p1 | (p2 << 8))
    return cols, h, words


def quantize_8c(im, dither=2.4, lift=1.0, warm_skin=False):
    """Quantize RGBA image to full 8-colour UKNC palette PAL8 (3 planes).

    Returns (w_cols, h_rows, p12_words, p0_bytes, slot_grid) where w_cols is
    always even (for COMMAND_7 word-aligned Plane-0 uploads).
    """
    im = im.convert("RGBA")
    w, h = im.size
    cols = ((w + 15) // 16) * 2  # always even byte columns
    px = im.load()
    p12_words = []
    p0_bytes = []
    grid = []
    for y in range(h):
        row_s = []
        for c in range(cols):
            p0 = p1 = p2 = 0
            for b in range(8):
                x = c * 8 + b
                if x >= w:
                    slot = 0
                else:
                    r, g, b_, a = px[x, y]
                    if a < 128 or (r < 18 and g < 18 and b_ < 18):
                        slot = 0
                    else:
                        if lift != 1.0:
                            r = min(255, r * lift)
                            g = min(255, g * lift)
                            b_ = min(255, b_ * lift)
                        t = (BAYER4[y & 3][x & 3] - 7.5) * dither
                        rr = max(0, min(255, r + t))
                        gg = max(0, min(255, g + t))
                        bb = max(0, min(255, b_ + t))
                        # For portraits, discourage mapping warm skin (R > B + 25)
                        # onto neutral grey (slot 5) so cheeks stay warm gold/peach.
                        is_warm = warm_skin and (r - b_) > 25 and r > 70
                        best_s = 0
                        best_d = 1e18
                        for s, (pr, pg, pb) in enumerate(PAL8):
                            if is_warm and s == 5:
                                continue
                            dr = rr - pr
                            dg = gg - pg
                            db = bb - pb
                            d = 2.0 * dr * dr + 3.0 * dg * dg + 1.5 * db * db
                            if d < best_d:
                                best_d = d
                                best_s = s
                        slot = best_s
                if slot & 1:
                    p0 |= 1 << b
                if slot & 2:
                    p1 |= 1 << b
                if slot & 4:
                    p2 |= 1 << b
                row_s.append(slot)
            p12_words.append(p1 | (p2 << 8))
            p0_bytes.append(p0)
        grid.append(row_s)
    return cols, h, p12_words, p0_bytes, grid


def rle_encode_words_raw(words):
    """Encode word list as compact byte-control word-RLE stream (no header)."""
    out = bytearray()
    i, n = 0, len(words)
    while i < n:
        j = i + 1
        while j < n and words[j] == words[i] and (j - i) < 127:
            j += 1
        if j - i >= 2:
            out.append(j - i)
            out += struct.pack("<H", words[i])
            i = j
        else:
            start = i
            i += 1
            while i < n and (i - start) < 127:
                if i + 1 < n and words[i] == words[i + 1]:
                    break
                i += 1
            cnt = i - start
            out.append((256 - cnt) & 0xFF)
            for w in words[start:i]:
                out += struct.pack("<H", w)
    out.append(0)
    return bytes(out)


def rle_encode_words(cols, rows, words):
    """Word-RLE with legacy [cols, rows] header for FE_BLIT_RLE."""
    out = bytearray([cols, rows]) + rle_encode_words_raw(words)
    if len(out) & 1:
        out.append(0)
    return bytes(out)


def rle_encode_bytes_raw(data):
    """Encode byte list as byte-control byte-RLE stream (1..127 rep, -1..-127 lit, 0 end)."""
    out = bytearray()
    i, n = 0, len(data)
    while i < n:
        j = i + 1
        while j < n and data[j] == data[i] and (j - i) < 127:
            j += 1
        if j - i >= 3:
            out.append(j - i)
            out.append(data[i])
            i = j
        else:
            start = i
            i += 1
            while i < n and (i - start) < 127:
                if i + 2 < n and data[i] == data[i + 1] == data[i + 2]:
                    break
                i += 1
            cnt = i - start
            out.append((256 - cnt) & 0xFF)
            out += bytes(data[start:i])
    out.append(0)
    return bytes(out)


def pack_img3(col0, y0, im, dither=2.4, lift=1.0, warm_skin=False):
    """Quantize RGBA image to 8 colours and pack into IMG3 binary stream."""
    assert (col0 & 1) == 0, f"IMG3 col0={col0} must be even"
    cols, rows, p12, p0, grid = quantize_8c(im, dither=dither, lift=lift,
                                            warm_skin=warm_skin)
    assert (cols & 1) == 0
    blob = (bytes([col0, y0, cols, rows])
            + rle_encode_words_raw(p12)
            + rle_encode_bytes_raw(p0))
    if len(blob) & 1:
        blob += b"\0"
    return blob, cols, rows, grid


def grid_to_png(grid, pal, out_path):
    """Render a slot grid with palette pal to PNG for visual inspection."""
    h = len(grid)
    w = len(grid[0])
    im = Image.new("RGB", (w, h))
    px = im.load()
    for y in range(h):
        for x in range(w):
            px[x, y] = pal[grid[y][x]]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    im.save(out_path)


def build_virgin_img():
    """Composite cartridge Virgin + Westwood + Copyright opening screen (240x198)."""
    canvas = Image.new("RGBA", (240, 198), (0, 0, 0, 255))
    vi = Image.open(RES / "art/ui/title_virgin.png").convert("RGBA")
    ww = Image.open(RES / "art/ui/title_westwood.png").convert("RGBA")
    cp = Image.open(RES / "art/ui/title_copyright.png").convert("RGBA")
    canvas.alpha_composite(vi, ((240 - vi.width) // 2, 0))
    canvas.alpha_composite(ww, ((240 - ww.width) // 2, 92))
    canvas.alpha_composite(cp, ((240 - cp.width) // 2, 164))
    # Centered on 320x224: col0 = 4 (x = 32), y0 = 12, 30 cols = 240 px
    return pack_img3(4, 12, canvas, dither=2.0)


def build_mentat_imgs():
    """Composite cartridge Mentat portraits (eyes_0 + mouth_0) for H/A/O (128x120)."""
    specs = [
        # (house_id, base_name, base_pos, eyes_pos, mouth_pos) from ui.txt - (0, 80)
        (0, "harkonnen", (0, 7), (24, 48), (16, 72)),
        (1, "atreides",  (0, 0), (32, 32), (24, 56)),
        (2, "ordos",     (0, 0), (8, 32),  (8, 56)),
    ]
    out = {}
    for hid, name, bpos, epos, mpos in specs:
        canvas = Image.new("RGBA", (144, 144), (0, 0, 0, 255))
        base = Image.open(RES / f"art/ui/mentat_{name}.png").convert("RGBA")
        eyes = Image.open(RES / f"art/ui/mentat_{name}_eyes_0.png").convert("RGBA")
        mouth = Image.open(RES / f"art/ui/mentat_{name}_mouth_0.png").convert("RGBA")
        canvas.alpha_composite(base, bpos)
        canvas.alpha_composite(eyes, epos)
        canvas.alpha_composite(mouth, mpos)
        scaled = canvas.resize((128, 120), Image.LANCZOS)
        # col0 = 2 (x = 16), y0 = 100 (rows 100..219 inside 224-line playfield)
        out[hid] = pack_img3(2, 100, scaled, dither=3.4, lift=1.18, warm_skin=True)
    return out


def load_campaign_owners():
    """Parse table campaign_owner from src/res/data/tables.txt.

    ROM order is 3 blocks of 10 rows: Atreides (0..9), Ordos (10..19), Harkonnen (20..29).
    Returns dict {fe_house_id (0=H,1=A,2=O): [row_m1 .. row_m9]} (each row = 10 ints).
    """
    txt = (RES / "data/tables.txt").read_text(encoding="utf-8")
    m = re.search(r"table campaign_owner.*?^data\s*\n(.*?)^end\b", txt, re.S | re.M)
    if not m:
        raise SystemExit("error: table campaign_owner not found in src/res/data/tables.txt")
    rows = []
    for ln in m.group(1).splitlines():
        ln = ln.split(";", 1)[0].strip()
        if not ln:
            continue
        vals = [int(x) for x in ln.split()]
        if len(vals) == 10:
            rows.append(vals)
    if len(rows) != 30:
        raise SystemExit(f"error: campaign_owner has {len(rows)} rows, expected 30")
    return {
        1: rows[0:9],    # Atreides
        2: rows[10:19],  # Ordos
        0: rows[20:29],  # Harkonnen
    }


def build_campaign_map():
    """Build build/camp_map.bin: 27-mission table + 4 arrows + 256x108 RLE map.

    Layout of camp_map.bin:
      +0..377   : 27 x 14 B mission records (slot = FE_HOUSE*9 + (FE_MISSION-1)):
                    +0..9  owners[0..9] (0=neutral, 1=Hark, 2=Atr, 3=Ord)
                    +10    target_reg   (0..9)
                    +11    arrow_col    (screen col 4..34)
                    +12    arrow_y      (screen y 22..112)
                    +13    arrow_dir    (0=up, 1=right, 2=down, 3=left)
      +378..511 : 134 B zero pad (exact Block 0 = 512 B)
      +512..1023: 4 x 128 B (16x16 = 2 cols x 16 rows x (mask_w, p12_w)) arrow sprites
                  (exact Block 1 = 512 B)
      +1024..end: 256x108 scanline RLE stream of (count:u8, id:u8) pairs
                  (id: 0=bg, 1..10=territory 0..9, 11=border), ends with count=0.
    """
    ox, oy = CAMP_ORIGIN
    src_w, src_h = 259, 109
    id_src = [[0] * src_w for _ in range(src_h)]

    # Stamp all 10 territory shapes into 259x109 ID grid
    for tid in range(10):
        im = Image.open(RES / f"art/ui/campaign_land_{tid}.png").convert("RGBA")
        px = im.load()
        lx, ly = CAMP_LAND_POS[tid][0] - ox, CAMP_LAND_POS[tid][1] - oy
        for y in range(im.height):
            sy = ly + y
            if not (0 <= sy < src_h):
                continue
            for x in range(im.width):
                sx = lx + x
                if 0 <= sx < src_w and px[x, y][3] >= 128:
                    id_src[sy][sx] = tid + 1

    # Stamp crisp borders on top
    bim = Image.open(RES / "art/ui/campaign_borders.png").convert("RGBA")
    bpx = bim.load()
    bx, by = CAMP_BORDERS_POS[0] - ox, CAMP_BORDERS_POS[1] - oy
    for y in range(bim.height):
        sy = by + y
        if not (0 <= sy < src_h):
            continue
        for x in range(bim.width):
            sx = bx + x
            if 0 <= sx < src_w and bpx[x, y][3] >= 128:
                id_src[sy][sx] = 11

    # Resample to exact 256x108 (32 cols x 108 rows), keeping borders intact
    dst_w, dst_h = 256, 108
    id_dst = [[0] * dst_w for _ in range(dst_h)]
    centroids = {t: [0, 0, 0] for t in range(10)}
    for y in range(dst_h):
        sy = min(src_h - 1, (y * src_h) // dst_h)
        for x in range(dst_w):
            sx = min(src_w - 1, (x * src_w) // dst_w)
            v = id_src[sy][sx]
            id_dst[y][x] = v
            if 1 <= v <= 10:
                c = centroids[v - 1]
                c[0] += x; c[1] += y; c[2] += 1

    reg_cx = {}
    for t in range(10):
        sx, sy, cnt = centroids[t]
        reg_cx[t] = (sx // max(1, cnt), sy // max(1, cnt))

    # Build 27 x 14 B mission table (map drawn at col0=4 -> x=32, y0=20)
    map_x0, map_y0 = 32, 20
    owners_by_h = load_campaign_owners()
    mis_tab = bytearray()
    for hid in range(3):
        for m_idx in range(9):
            own = owners_by_h[hid][m_idx]
            tgt = CAMP_TARGETS[hid][m_idx]
            cx, cy = reg_cx[tgt]
            # Place 16x16 directional arrow cleanly pointing into territory centroid
            if cy < 45:
                adir = 0  # UP arrow below target
                ax = map_x0 + cx - 8
                ay = map_y0 + cy + 6
            elif cy > 72:
                adir = 2  # DOWN arrow above target
                ax = map_x0 + cx - 8
                ay = map_y0 + cy - 20
            elif cx < 128:
                adir = 3  # LEFT arrow to the right of target
                ax = map_x0 + cx + 6
                ay = map_y0 + cy - 8
            else:
                adir = 1  # RIGHT arrow to the left of target
                ax = map_x0 + cx - 22
                ay = map_y0 + cy - 8
            acol = max(4, min(34, ax // 8))
            ay = max(20, min(110, ay))
            mis_tab += bytes(own) + bytes([tgt, acol, ay, adir])
    mis_tab += b"\0" * (512 - len(mis_tab))  # exact Block 0 (512 B)

    # Bake the 4 cartridge directional arrows (16x16 = 2 cols x 16 rows).
    # Each cell stores (mask_w: u16, p12_w: u16) -> 4 words/row = 128 B/arrow,
    # 4 x 128 = 512 B (exact Block 1!).  A 1-px black outline is dilated into
    # mask_w around the bright white/yellow arrow so it pops cleanly over every
    # territory colour including the red/white target checkerboard.
    arrows_bin = bytearray()
    for nm in ("up", "right", "down", "left"):
        aim = Image.open(RES / f"art/ui/campaign_arrow_{nm}.png").convert("RGBA")
        aim = aim.resize((14, 14), Image.NEAREST)
        canvas = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
        canvas.alpha_composite(aim, (1, 1))
        apx = canvas.load()
        # Exclude opaque black 3D shadow/extrusion pixels so they aren't filled yellow
        solid = [[apx[x, y][3] >= 128 and max(apx[x, y][:3]) >= 32
                  for x in range(16)] for y in range(16)]
        for y in range(16):
            for col in range(2):
                msk = p1 = p2 = 0
                for b in range(8):
                    x = col * 8 + b
                    if solid[y][x]:
                        msk |= 1 << b
                        r, g, b_, _a = apx[x, y]
                        if r > 180 and g > 180 and b_ > 180:
                            p1 |= 1 << b; p2 |= 1 << b  # white highlight
                        else:
                            p1 |= 1 << b                # bright yellow body
                    else:
                        # 1-px black outline if any 4-neighbour is solid
                        if ((x > 0 and solid[y][x - 1])
                                or (x < 15 and solid[y][x + 1])
                                or (y > 0 and solid[y - 1][x])
                                or (y < 15 and solid[y + 1][x])):
                            msk |= 1 << b               # outline: clear bg to black
                arrows_bin += struct.pack("<HH", msk | (msk << 8), p1 | (p2 << 8))
    assert len(arrows_bin) == 512  # exact Block 1 (512 B)

    # Encode 256x108 scanline RLE (starts at exact Block 2): (count: u8, id: u8) pairs
    rle = bytearray()
    for y in range(dst_h):
        row = id_dst[y]
        x = 0
        while x < dst_w:
            v = row[x]
            j = x + 1
            while j < dst_w and row[j] == v and (j - x) < 255:
                j += 1
            rle.append(j - x)
            rle.append(v)
            x = j
    rle += b"\0\0"
    blob = bytes(mis_tab) + bytes(arrows_bin) + bytes(rle)
    if len(blob) & 1:
        blob += b"\0"
    return blob, id_dst, owners_by_h, reg_cx


_FE_FONT_GLYPHS = None

def _fe_glyphs():
    global _FE_FONT_GLYPHS
    if _FE_FONT_GLYPHS is None:
        _FE_FONT_GLYPHS = set(font_gen.parse(RES / "font/font8.txt").keys())
    return _FE_FONT_GLYPHS


def encode_cyr_string(s):
    """Encode uppercase Russian + ASCII string to font8 codes (32..90, 96..127)."""
    glyphs = _fe_glyphs()
    out = []
    for ch in s.upper():
        if ch in CYR_MAP:
            if ch not in glyphs:
                raise SystemExit(f"error: intro Cyrillic char {ch!r} missing from FONT8")
            out.append(CYR_MAP[ch])
        else:
            code = ord(ch)
            if not (32 <= code <= 90) or ch not in glyphs:
                raise SystemExit(f"error: intro char {ch!r} ({code}) unsupported or missing from FONT8")
            out.append(code)
    return out


def build_intro_data_mac(ver, virgin_blks):
    """Emit build/intro_data.mac with Cyrillic glyphs (96..127) and splash lines."""
    glyphs = font_gen.parse(RES / "font/font8.txt")
    # Exact requested intro text + original authors + Penza date + press any key
    # Tuple: (y, color_id: 0=sand 1=white 2=red, text)
    splash_lines = [
        (10,  0, "DUNE II - THE BATTLE FOR ARRAKIS"),
        (28,  1, "ВСЕМ ПРИВЕТ."),
        (40,  1, "РАД ПРЕДСТАВИТЬ ВАШЕМУ ВНИМАНИЮ"),
        (50,  1, "ПОРТ МОЕЙ ЛЮБИМОЙ ИГРЫ"),
        (60,  1, "НА МОЙ ЛЮБИМЫЙ КОМПЬЮТЕР."),
        (78,  0, "АВТОРЫ ПОРТА:"),
        (90,  1, "СЕРГЕЙ ЛЕМЕШЕВ, ВЛАД КОНОВАЛОВ,"),
        (100, 1, "CLAUDE, CHATGPT CODEX, DEEPSEEK,"),
        (110, 1, "GOOGLE GEMINI NEON"),
        (128, 0, "ОРИГИНАЛ (1992-1993):"),
        (140, 1, "WESTWOOD STUDIOS, VIRGIN GAMES"),
        (150, 1, "ПО МОТИВАМ РОМАНА ФРЭНКА ГЕРБЕРТА"),
        (172, 0, "ПЕНЗА, 31 ДЕКАБРЯ 2026Г"),
    ]
    out = [
        "; Generated by tools/fe_gen.py - boot intro Cyrillic font & splash lines.",
        "",
        "INTRO_CYR_FONT:",
    ]
    for i, ch in enumerate(font_gen.CYR_ORDER):
        rows = glyphs.get(ch, [0] * 8)
        out.append("\t.BYTE\t" + ",".join(f"{r:03o}" for r in rows)
                   + f"\t; {96 + i} '{ch}'")
    out.append("")
    out.append("INTRO_LINES:")
    for y, clr, txt in splash_lines:
        codes = encode_cyr_string(txt)
        if len(codes) > 38:
            raise SystemExit(f"error: splash line too wide ({len(codes)}): {txt!r}")
        col = (40 - len(codes)) // 2
        out.append(f"\t; {txt}")
        row_bytes = [col, y, clr] + codes + [0]
        for k in range(0, len(row_bytes), 16):
            out.append("\t.BYTE\t" + ",".join(f"{b}." for b in row_bytes[k:k + 16]))
    out.append("\t.BYTE\t255.")  # table end marker (col = 255)
    out.append("\t.EVEN")
    out.append(f"VIRGIN_IMG_BLKS = {virgin_blks}.")
    out.append(f"INTRO_VER_COL = {39 - len(ver)}.")
    out.append(f"INTRO_VER_STR:\t.ASCIZ\t/{ver}/")
    out.append("\t.EVEN")
    out.append("")
    return "\n".join(out)


def clean_wrap(text, width=36):
    """Normalize cartridge briefing prose and word-wrap to NUL-separated lines ("" ends)."""
    glyphs = _fe_glyphs()
    s = " ".join(text.split())
    s = re.sub(r"([.!?])([A-Za-z])", r"\1 \2", s)
    s = s.replace("`", "'").upper()
    lines = textwrap.wrap(s, width=width)
    raw = b"\0".join(ln.encode("ascii") for ln in lines) + b"\0\0"
    bad = [chr(b) for b in raw if b != 0 and (not (32 <= b <= 90) or chr(b) not in glyphs)]
    if bad:
        raise SystemExit(f"error: briefing char missing from FONT8: {bad[:5]}")
    return raw


def load_house_intros():
    txt = (RES / "data/text/briefings.txt").read_text()
    tags = ["house_H", "house_A", "house_O"]
    blob = bytearray()
    offs = []
    for tag in tags:
        m = re.search(rf"@{tag}\b[^\n]*\n(.*?)\n@end", txt, re.S)
        if not m:
            raise SystemExit(f"error: briefing tag @{tag} not found")
        offs.append(len(blob))
        blob += clean_wrap(m.group(1), width=34)
    if len(blob) & 1:
        blob.append(0)
    tab = b"".join(struct.pack("<H", o) for o in offs)
    return tab, bytes(blob)


def load_all_briefings(pw_map):
    """Build 27 x 512 B = 27-block briefings.bin for DUNE.DAT (all 3 houses x 9 missions)."""
    txt = (RES / "data/text/briefings.txt").read_text()
    letters = ("H", "A", "O")
    out = bytearray()
    max_used = 0
    for h_id, hl in enumerate(letters):
        for m in range(1, 10):
            def get_tag(suffix):
                tag = f"{hl}{m}_{suffix}"
                mo = re.search(rf"@{tag}\b[^\n]*\n(.*?)\n@end", txt, re.S)
                if not mo:
                    raise SystemExit(f"error: briefing tag @{tag} not found")
                return clean_wrap(mo.group(1), width=36)

            b_str = get_tag("brief")
            a_str = get_tag("advice")
            if m == 1:
                o1 = b"OBJECTIVE: HARVEST 1000 CREDITS\0"
                o2 = b"BUILD WINDTRAP AND REFINERY\0"
            elif m == 2:
                o1 = b"OBJECTIVE: DESTROY ENEMY BASE\0"
                o2 = b"OR HARVEST 2700 CREDITS\0"
            else:
                o1 = f"OBJECTIVE: CONQUER SECTOR {m}\0".encode("ascii")
                o2 = b"DESTROY ALL ENEMY STRUCTURES\0"
            next_pw = pw_map.get((h_id, m + 1), "")
            pw_bytes = next_pw.encode("ascii").ljust(12, b"\0")[:12]

            pos = 20
            off_b = pos; pos += len(b_str)
            off_a = pos; pos += len(a_str)
            off_o1 = pos; pos += len(o1)
            off_o2 = pos; pos += len(o2)
            if pos > 512:
                raise SystemExit(f"error: briefing {hl}{m} truncation: "
                                 f"{pos} B > 512 B slot (advice {len(a_str)} B)")
            max_used = max(max_used, pos)
            slot = (struct.pack("<4H", off_b, off_a, off_o1, off_o2)
                    + pw_bytes + b_str + a_str + o1 + o2)
            slot += b"\0" * (512 - len(slot))
            out += slot
    return bytes(out), max_used


def load_passwords():
    txt = (RES / "data/text/passwords.txt").read_text()
    out = bytearray()
    pw_map = {}
    count = 0
    for line in txt.splitlines():
        m = re.match(r'^@\S+\s+"([A-Z]{10})"\s+kind=(\d+)\s+value=(\d+)', line)
        if m:
            pw, kind, val = m.group(1), int(m.group(2)), int(m.group(3))
            out += pw.encode("ascii") + bytes([kind, val])
            if kind in (0, 1, 2):
                pw_map[(kind, val)] = pw
            count += 1
    return count, bytes(out), pw_map


REQUIRED_UI_PNGS = [
    "title_logo.png", "title_planet.png", "title_virgin.png",
    "title_westwood.png", "title_copyright.png",
    "mentat_harkonnen.png", "mentat_harkonnen_eyes_0.png", "mentat_harkonnen_mouth_0.png",
    "mentat_atreides.png", "mentat_atreides_eyes_0.png", "mentat_atreides_mouth_0.png",
    "mentat_ordos.png", "mentat_ordos_eyes_0.png", "mentat_ordos_mouth_0.png",
    "campaign_borders.png",
    "campaign_arrow_up.png", "campaign_arrow_down.png",
    "campaign_arrow_left.png", "campaign_arrow_right.png",
    *(f"campaign_land_{i}.png" for i in range(10)),
]


def _atomic_write(path: Path, data: bytes):
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def validate_version_str(ver: str, font_glyphs=None) -> str:
    ver = ver.strip().upper()
    ver_ok_chars = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.- ")
    if font_glyphs is None:
        font_glyphs = _fe_glyphs()
    if (not ver or len(ver) > 16
            or any(c not in ver_ok_chars or c not in font_glyphs for c in ver)):
        raise SystemExit(f"error: invalid VERSION string: {ver!r}")
    return ver


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out-dir", default="build")
    ap.add_argument("--preview", default=None,
                    help="optional directory to save PNG previews of 8-colour art")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    outputs = [
        out / "fe_data.bin", out / "fe_data.mac", out / "briefings.bin",
        out / "intro_data.mac", out / "virgin_img.bin",
        out / "mentat_0.bin", out / "mentat_1.bin", out / "mentat_2.bin",
        out / "camp_map.bin",
    ]
    if not args.force and not args.preview and all(p.exists() for p in outputs):
        deps = [
            Path(__file__),
            ROOT / "tools/font_gen.py",
            ROOT / "tools/map_view.py",
            ROOT / "VERSION",
            RES / "font/font8.txt",
            RES / "data/tables.txt",
            RES / "data/text/briefings.txt",
            RES / "data/text/passwords.txt",
            *(RES / "art/ui" / fn for fn in REQUIRED_UI_PNGS),
        ]
        if all(p.exists() for p in deps):
            newest = max(p.stat().st_mtime for p in deps)
            if min(p.stat().st_mtime for p in outputs) >= newest:
                print(f"fe_gen: cached (fe_data {(out / 'fe_data.bin').stat().st_size} B, "
                      f"briefings 27x512 B, 8-colour FE art up to date)")
                return 0

    # Title logo & planet (4-colour CPU-only)
    logo_im = Image.open(RES / "art/ui/title_logo.png")
    l_cols, l_rows, l_words = quantize_4c(logo_im, target_size=(224, 32))
    logo_rle = rle_encode_words(l_cols, l_rows, l_words)

    pl_im = Image.open(RES / "art/ui/title_planet.png")
    p_cols, p_rows, p_words = quantize_4c(pl_im, target_size=(88, 68))
    planet_rle = rle_encode_words(p_cols, p_rows, p_words)

    txt_tab, txt_blob = load_house_intros()
    pw_cnt, pw_tab, pw_map = load_passwords()
    brief_bin, brief_max = load_all_briefings(pw_map)
    ver = validate_version_str((ROOT / "VERSION").read_text(encoding="utf-8"))
    ver_col = 39 - len(ver)

    # New streamed 8-colour art + campaign map + boot intro data
    virgin_bin, v_cols, v_rows, v_grid = build_virgin_img()
    _atomic_write(out / "virgin_img.bin", virgin_bin)
    virgin_blks = (len(virgin_bin) + 511) // 512

    mentats = build_mentat_imgs()
    mentat_sizes = []
    for hid in range(3):
        mb, _mc, _mr, _mg = mentats[hid]
        _atomic_write(out / f"mentat_{hid}.bin", mb)
        mentat_sizes.append(len(mb))

    camp_bin, camp_grid, owners_by_h, _rcx = build_campaign_map()
    _atomic_write(out / "camp_map.bin", camp_bin)

    _atomic_write(out / "intro_data.mac",
                  build_intro_data_mac(ver, virgin_blks).encode("utf-8"))

    if args.preview:
        pdir = Path(args.preview)
        grid_to_png(v_grid, PAL8, pdir / "virgin_8c.png")
        for hid, nm in ((0, "harkonnen"), (1, "atreides"), (2, "ordos")):
            grid_to_png(mentats[hid][3], PAL8, pdir / f"mentat_{nm}_8c.png")
        # Preview Atreides M3 campaign map with CAMP_PAL1 (slot 1 = Bright Green!)
        camp_pal = list(PAL8)
        camp_pal[1] = (0, 255, 0)
        own = owners_by_h[1][2]  # Atreides M3
        tgt = CAMP_TARGETS[1][2]
        c_rgb = []
        for y, row in enumerate(camp_grid):
            crow = []
            for x, cid in enumerate(row):
                if cid == 0 or cid == 11:
                    s = 0
                else:
                    tid = cid - 1
                    if tid == tgt:
                        s = 6 if ((x + y) & 1) == 0 else 4
                    else:
                        o = own[tid]
                        s = {0: 2 if ((x + y) & 1) == 0 else 5,
                             1: 4, 2: 3, 3: 1}[o]
                crow.append(s)
            c_rgb.append(crow)
        grid_to_png(c_rgb, camp_pal, pdir / "campaign_A3_8c.png")

    # Static Title stars (50 B, word-aligned) & Redefine Keys printable scancodes (74 B)
    # packed into fe_data.bin's 5th-block slack BEFORE pw_tab (so pw_tab stays at tail).
    stars_xy = struct.pack(
        "<25h",
        2, 8, 37, 14, 4, 44, 36, 48, 8, 74, 31, 82,
        3, 112, 35, 120, 7, 146, 33, 142, 10, 100, 29, 110, -1)
    kn_chr = bytes([
        0o72, 65, 0o76, 66, 0o50, 67, 0o57, 68, 0o33, 69, 0o47, 70, 0o55, 71,
        0o156, 72, 0o73, 73, 0o27, 74, 0o52, 75, 0o56, 76, 0o112, 77, 0o54, 78,
        0o75, 79, 0o53, 80, 0o67, 81, 0o74, 82, 0o111, 83, 0o114, 84, 0o51, 85,
        0o137, 86, 0o71, 87, 0o115, 88, 0o70, 89, 0o157, 90,
        0o176, 48, 0o30, 49, 0o31, 50, 0o32, 51, 0o13, 52, 0o34, 53,
        0o35, 54, 0o16, 55, 0o17, 56, 0o177, 57, 0, 0])

    # Legacy fe_data.bin + fe_data.mac (write fe_data.mac last as cache sentinel)
    pre_stars = logo_rle + planet_rle + txt_tab
    if len(pre_stars) & 1:
        pre_stars += b"\0"
    p0_blob = pre_stars + stars_xy + kn_chr + pw_tab
    _atomic_write(out / "fe_data.bin", p0_blob)
    _atomic_write(out / "briefings.bin", brief_bin)
    logo_off = 0
    planet_off = logo_off + len(logo_rle)
    txt_tab_off = planet_off + len(planet_rle)
    stars_off = len(pre_stars)
    kn_chr_off = stars_off + len(stars_xy)
    pw_tab_off = kn_chr_off + len(kn_chr)
    assert (stars_off & 1) == 0
    out_lines = [
        "; Generated by tools/fe_gen.py - M4 front-end art, house intros & passwords.",
        f"FE_PW_CNT = {pw_cnt}.",
        f"FE_VER_COL = {ver_col}.",
        f"MENTAT0_BLKS = {(mentat_sizes[0] + 511) // 512}.",
        f"MENTAT1_BLKS = {(mentat_sizes[1] + 511) // 512}.",
        f"MENTAT2_BLKS = {(mentat_sizes[2] + 511) // 512}.",
        f"CAMP_MAP_BLKS = {(len(camp_bin) + 511) // 512}.",
        "FE_DATA_BASE = P0_STAGE+1536.",
        f"FE_LOGO_RLE = FE_DATA_BASE+{logo_off}.",
        f"FE_PLANET_RLE = FE_DATA_BASE+{planet_off}.",
        f"FE_TXT_TAB = FE_DATA_BASE+{txt_tab_off}.",
        f"STARS_XY = FE_DATA_BASE+{stars_off}.",
        f"KN_CHR = FE_DATA_BASE+{kn_chr_off}.",
        f"FE_PW_TAB = FE_DATA_BASE+{pw_tab_off}.",
        "FE_TXT_BLOB:",
    ]
    for i in range(0, len(txt_blob), 16):
        out_lines.append("\t.BYTE\t" +
                         ",".join(f"{b}." for b in txt_blob[i:i + 16]))
    out_lines += [f"FE_VER_STR:\t.ASCIZ\t/{ver}/", "\t.EVEN", ""]
    _atomic_write(out / "fe_data.mac", "\n".join(out_lines).encode("utf-8"))
    print(f"fe_gen: ver {ver}, logo {len(logo_rle)} B, planet {len(planet_rle)} B, "
          f"fe_data {len(p0_blob)} B, briefings 27x512 B (max {brief_max} B); "
          f"virgin {len(virgin_bin)} B, mentats {mentat_sizes} B, camp_map {len(camp_bin)} B")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
