#!/usr/bin/env python3
"""art_prebuild.py - cartridge map icons -> editable BMP tilesets (make art).

A pre-build maintenance step, NOT part of `make build`: it quantises the
cartridge 32x32 map icons to the machine's 8-colour YRGB palette (the
family-coherent dither in map_view.py) and packs them into hand-editable
24-bit BMPs under src/res/tiles/, one tileset per content family:

  terrain.bmp    every map-grid icon (sand/rock/spice ground, craters, ...)
  buildings.bmp  the structicon family (structure stamp icons)
  other.bmp      everything else (today: the fog tile)

Each tile sits in its own cell with a 3 px black margin - a frame so tiles
never bleed into each other while editing.  The cell coordinates live in
the paired .txt, which also carries the transparent colour.  Every tileset
gets reference swatches after its real tiles: a "transparent marker" tile
(a very bright magenta that never occurs in the machine palette - pixels
painted with it bake to slot 0, like the cartridge's alpha-0 pixels) and
one solid tile per palette colour the tileset actually uses, so an editor
can eyedrop exact machine colours.

The committed BMPs + .txt files are the build's pixel source of truth:
edit them by hand, then `make build` (tools/art_bake.py) bakes them into
the UKNC plane binaries.  Re-run this only when the cartridge art itself
changes (a new icons.png, a new mission map) - it OVERWRITES the tilesets,
so pass --only to regenerate a subset and keep a hand-redrawn tileset
(e.g. `--only terrain` when buildings.bmp carries hand edits).
The structural split (which tiles are resident vs window-resident) is not
here: art_bake derives it from the map grid + structicons.txt, so editing
or reordering tile cells never changes tile indices.

Usage:
    python3 tools/art_prebuild.py [--out-dir src/res/tiles]
                                  [--only terrain,buildings,other,units]
"""

import argparse
import re
import sys
from pathlib import Path

from PIL import Image

import artlib
import map_view as mv
import samples_tank as st
import sprite_gen as sg

ROOT = Path(__file__).resolve().parent.parent

TILE = 32
MARGIN = 3                      # black frame around every tile cell
PITCH = TILE + 2 * MARGIN       # 38 px cell-to-cell
COLS = 16                       # cells per BMP row (the icons.png convention)

# The transparent marker: very bright magenta, deliberately absent from the
# machine palette (map_view.PAL), so it can never be confused with a real
# colour.  art_bake maps it to slot 0 (black), like the cartridge's alpha-0.
MARKER = (255, 0, 255)
MARKER_HEX = "ff00ff"

# Palette slot names for the reference swatches (map_view.PAL order).
SLOT_NAMES = ["black", "olive", "yellow", "blue", "red", "grey", "white",
              "maroon"]

FOG_COMMENT = "fog of war - tile 0, painted over unexplored cells"


def icon_descriptions(path):
    """Cartridge icon number -> description, from icons.txt (best effort)."""
    out = {}
    if not path.exists():
        return out
    for raw in path.read_text().splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        fields = raw.split()
        if len(fields) < 2 or not fields[0].isdigit():
            continue
        seen_i = None
        for i, f in enumerate(fields):
            if re.match(r"^\d+/\d+$", f):
                seen_i = i
                break
        if seen_i is None:
            continue
        desc = " ".join(fields[seen_i + 1:])
        if desc:
            out[int(fields[0])] = desc
    return out


# Cartridge RGB colours in icons.png for dedicated rock/mountain/spice styling.
# The generic warm/neutral quantiser collapses MD rock brown (109,72,0) and
# bright spice orange (218,109,0) onto solid olive (identical to sand), hiding
# rock plateaus and reducing lower spice tiles to hollow frame-like borders.
C_SAND_HI = (218, 182, 109)
C_SAND_DK = (145, 109, 36)
C_ROCK_BODY = (109, 72, 0)
C_ROCK_SHAD = (72, 36, 36)
C_SPICE_LT = (218, 109, 0)
C_SPICE_DK = (182, 36, 0)

ROCK_ICONS = set(range(60, 64)) | set(range(128, 144))
MOUNTAIN_ICONS = {100} | set(range(160, 176))
SPICE_ICONS = set(range(64, 68)) | set(range(176, 192))
THICK_SPICE_ICONS = set(range(68, 72)) | set(range(192, 208))
RUBBLE_ICONS = {125} | set(range(347, 357))

# Sparse organic rock facets (maroon on grey plateau; P0=1 for olive/grey/maroon
# so all 20 rock tiles share the single all-1s P0 slot and compress tightly).
ROCK_PEBBLES = {
    (5, 6), (6, 6), (7, 6), (6, 7),
    (21, 11), (22, 11), (23, 11), (22, 12),
    (11, 20), (12, 20), (13, 20), (12, 21),
    (26, 26), (27, 26), (28, 26), (27, 27),
}


def _morph_close(mask, r=2):
    dil = [[False] * TILE for _ in range(TILE)]
    for y in range(TILE):
        for x in range(TILE):
            v = False
            for dy in range(-r, r + 1):
                for dx in range(-r, r + 1):
                    if dx * dx + dy * dy <= r * r + 1:
                        yy, xx = y + dy, x + dx
                        if 0 <= yy < TILE and 0 <= xx < TILE and mask[yy][xx]:
                            v = True
                            break
                if v:
                    break
            dil[y][x] = v
    ero = [[False] * TILE for _ in range(TILE)]
    for y in range(TILE):
        for x in range(TILE):
            v = True
            for dy in range(-r, r + 1):
                for dx in range(-r, r + 1):
                    if dx * dx + dy * dy <= r * r + 1:
                        yy, xx = y + dy, x + dx
                        if 0 <= yy < TILE and 0 <= xx < TILE and not dil[yy][xx]:
                            v = False
                            break
                if not v:
                    break
            ero[y][x] = v
    return ero


def _smooth_mask(mask, passes=2):
    cur = [row[:] for row in mask]
    for _ in range(passes):
        nxt = [row[:] for row in cur]
        for y in range(TILE):
            for x in range(TILE):
                s = 0
                tot = 0
                for dy in (-1, 0, 1):
                    for dx in (-1, 0, 1):
                        yy, xx = y + dy, x + dx
                        if 0 <= yy < TILE and 0 <= xx < TILE:
                            s += 1 if cur[yy][xx] else 0
                            tot += 1
                if s * 2 > tot:
                    nxt[y][x] = True
                elif s * 2 < tot:
                    nxt[y][x] = False
        cur = nxt
    return cur


def terrain_tile_rgb(im, n, quant):
    """Terrain icon -> 32x32 RGB with high-contrast rock/mountains and filled spice."""
    if n not in (ROCK_ICONS | MOUNTAIN_ICONS | SPICE_ICONS | THICK_SPICE_ICONS):
        return tile_rgb(im, n, quant)
    px = mv.icon_pixels(im, n).load()
    md = [[px[x, y][:3] for x in range(TILE)] for y in range(TILE)]
    if n in ROCK_ICONS:
        if n == 143:
            rock = [[True] * TILE for _ in range(TILE)]
        else:
            raw = [[md[y][x] in (C_ROCK_BODY, C_ROCK_SHAD) for x in range(TILE)]
                   for y in range(TILE)]
            rock = _smooth_mask(raw, passes=2)
        grid = [[1] * TILE for _ in range(TILE)]
        for y in range(TILE):
            for x in range(TILE):
                if rock[y][x]:
                    edge = any(0 <= y + dy < TILE and 0 <= x + dx < TILE
                               and not rock[y + dy][x + dx]
                               for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)))
                    grid[y][x] = 7 if edge else (7 if (x, y) in ROCK_PEBBLES else 5)
    elif n in MOUNTAIN_ICONS:
        grid = [[5] * TILE for _ in range(TILE)]
        for y in range(TILE):
            for x in range(TILE):
                c = md[y][x]
                if c in ((0, 0, 0), (36, 0, 0)):
                    grid[y][x] = 0
                elif c in (C_ROCK_SHAD, C_SAND_DK):
                    grid[y][x] = 7
                elif c == C_SAND_HI:
                    grid[y][x] = 6
                else:
                    grid[y][x] = 5
        grid = mv.majority(mv.majority(grid))
    elif n in SPICE_ICONS:
        raw = [[md[y][x] in (C_SPICE_LT, C_SPICE_DK) for x in range(TILE)]
               for y in range(TILE)]
        closed = _morph_close(raw, r=2)
        mask = _smooth_mask([[closed[y][x] or raw[y][x] for x in range(TILE)]
                             for y in range(TILE)], passes=2)
        grid = [[(7 if ((x + y) & 1) == 0 else 1) if mask[y][x] else 1
                 for x in range(TILE)] for y in range(TILE)]
    else:  # THICK_SPICE_ICONS
        dk = [[1 if md[y][x] == C_SPICE_DK else 0 for x in range(TILE)]
              for y in range(TILE)]
        core = [[False] * TILE for _ in range(TILE)]
        for y in range(TILE):
            for x in range(TILE):
                s = 0
                cnt = 0
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        yy, xx = y + dy, x + dx
                        if 0 <= yy < TILE and 0 <= xx < TILE:
                            s += dk[yy][xx]
                            cnt += 1
                core[y][x] = (s * 10 >= cnt * 3)
        core = _smooth_mask(core, passes=2)
        grid = [[7 if core[y][x] else (7 if ((x + y) & 1) == 0 else 1)
                 for x in range(TILE)] for y in range(TILE)]
    return [[mv.PAL[grid[y][x]] for x in range(TILE)] for y in range(TILE)]


def building_tile_rgb(im, n, quant):
    """Building icon -> 32x32 RGB; rubble icons use rock-grey/concrete tones
    matching ROCK_ICONS (so destroyed buildings never reveal olive sand)."""
    if n not in RUBBLE_ICONS:
        return tile_rgb(im, n, quant)
    px = mv.icon_pixels(im, n).load()
    grid = [[5] * TILE for _ in range(TILE)]
    for y in range(TILE):
        for x in range(TILE):
            c = px[x, y][:3]
            if c in ((0, 0, 0), (36, 0, 0), (36, 36, 72)):
                grid[y][x] = 0          # crater pits & dark concrete shadows
            elif c == C_ROCK_SHAD:
                grid[y][x] = 7          # blast cracks & rock shadows (maroon)
            elif c in ((145, 145, 182), (255, 255, 255)):
                grid[y][x] = 6          # broken concrete & metal debris (white)
            else:
                grid[y][x] = 5          # rock plateau body (grey, matches ROCK_ICONS)
    grid = mv.majority(grid)
    return [[mv.PAL[grid[y][x]] for x in range(TILE)] for y in range(TILE)]


def tile_rgb(im, n, quant):
    """One cartridge icon -> 32x32 of RGB, quantised and smoothed.

    The slot grid gets the family-coherent solid/dither decision (same
    (x+y)&1 checkerboard parity as the ZX port's quantiser, cutoff
    map_view.SOLID_CUTOFF) plus a 3x3 majority vote that drops the
    cartridge's isolated texture dots for better LZ compression.  Emits
    the palette RGB of each final slot, and the marker colour where the
    cartridge pixel was transparent (alpha 0; a transparent pixel votes
    as slot 0 in the majority pass, but keeps its marker in the output).
    """
    px = mv.icon_pixels(im, n).load()
    grid = [[0] * TILE for _ in range(TILE)]
    opaque = [[True] * TILE for _ in range(TILE)]
    for y in range(TILE):
        for x in range(TILE):
            r, g, b, a = px[x, y]
            if a == 0:
                grid[y][x] = 0              # probe rule: transparent -> slot 0
                opaque[y][x] = False
            else:
                sa, sb = quant((r, g, b))
                grid[y][x] = sa if (x + y) & 1 == 0 else sb
    grid = mv.majority(grid)
    return [[MARKER if not opaque[y][x] else mv.PAL[grid[y][x]]
             for x in range(TILE)] for y in range(TILE)]


def solid_tile(rgb):
    return [[rgb] * TILE for _ in range(TILE)]


def pack_tileset(entries, path_bmp, path_txt):
    """Pack (name, rows, comment) tiles + swatches into a BMP and a .txt.

    entries: list of (name, rows, comment) - the real tiles, in order.
    Swatches (transparent marker + one per palette slot used) are appended
    after the real tiles and flagged "fake" in the .txt (never baked).

    The .txt records top-left-origin coordinates of each 32x32 tile itself
    (the 3 px margin is never read); the BMP is 24-bit RGB (BI_RGB).
    """
    # palette slots actually used by the real tiles (for the swatches)
    used_slots = sorted({mv.PAL.index(rgb)
                         for _, rows, _ in entries
                         for row in rows for rgb in row
                         if rgb != MARKER})
    fakes = [("trans", solid_tile(MARKER),
              f"transparent-marker reference ({MARKER_HEX})")]
    fakes += [(f"pal_{SLOT_NAMES[s]}", solid_tile(mv.PAL[s]),
               f"palette slot {s} ({mv.PAL[s][0]:02x}"
               f"{mv.PAL[s][1]:02x}{mv.PAL[s][2]:02x})")
              for s in used_slots]

    cells = [("tile", e) for e in entries] + [("fake", e) for e in fakes]
    rows_n = (len(cells) + COLS - 1) // COLS
    im = Image.new("RGB", (COLS * PITCH, rows_n * PITCH), (0, 0, 0))
    px = im.load()
    txt = [f"# {path_bmp.stem}.txt - pixel directory for {path_bmp.name}.",
           "# Coordinates: top-left origin, pixels; they point at the 32x32",
           "# tile itself (each cell carries a 3 px black margin that is",
           "# never read).  'transparent' is the marker colour: pixels",
           "# painted with it bake to palette slot 0 (like the cartridge's",
           "# alpha-0).  Entry kinds:",
           f"#   tile <name> <x> <y> <w> <h> usage=<opt>   a real tile (name =",
           "#                                  cartridge icon number, or",
           "#                                  'fog').  usage is the conversion",
           f"#                                  mode; '{artlib.USAGE_DEFAULT}' =",
           "#                                  straight to UKNC plane data",
           "#                                  (more options to come)",
           "#   fake <name> <x> <y> <w> <h>   a reference swatch, never baked",
           f"transparent = {MARKER_HEX}",
           ""]
    for i, (kind, (name, rows, comment)) in enumerate(cells):
        col, row = i % COLS, i // COLS
        x0, y0 = col * PITCH + MARGIN, row * PITCH + MARGIN
        for dy in range(TILE):
            for dx in range(TILE):
                px[x0 + dx, y0 + dy] = rows[dy][dx]
        entry = f"{kind} {name} {x0} {y0} {TILE} {TILE}"
        if kind == "tile":
            entry += f" usage={artlib.USAGE_DEFAULT}"
        txt.append(f"{entry}   # {comment}" if comment else entry)
    im.save(path_bmp, "BMP")
    path_txt.write_text("\n".join(txt) + "\n")
    return len(entries), len(fakes)


# ---- the sprite atlas (units.bmp) ----------------------------------------
# Sprites are variable-size masked frames, not fixed 32x32 tiles, so they
# shelf-pack (3 px gutters) instead of using the tile grid.  Each cell is one
# SOURCE frame exactly as sprite_gen consumes it (a unit facing on a house
# palette line, or a fixed-sheet bullet/explosion/cursor); sprite_gen does
# the canvas composition + anchoring + plane encoding from these pixels.

SPRITE_GUTTER = 3
SPRITE_MAX_W = 256

UNIT_LABEL = {0: "Carryall", 1: "Thopter", 2: "Infantry", 3: "Troopers", 4: "Soldier",
              5: "Trooper", 7: "Launcher", 8: "Deviator", 9: "Tank",
              10: "SiegeTank", 11: "Devastator", 12: "SonicTank",
              13: "Trike", 14: "RaiderTrike", 15: "Quad", 16: "Harvester",
              17: "MCV", 25: "Sandworm"}
# frame id -> owning unit
FID_UNIT = {}
for ct, dirs in sg.UNIT_DEFS_ALL.items():
    for spec in dirs.values():
        for fid in (spec if isinstance(spec, tuple) else (spec,)):
            FID_UNIT[fid] = UNIT_LABEL[ct]
for fid in sg.CARRY_LOADED.values():
    FID_UNIT[fid] = "Carryall loaded"
for fid in sg.ROCKET_FRAMES.values():
    FID_UNIT[fid] = "Rocket"


def sprite_label(fid, line):
    """A short human label for one source frame (the .txt comment)."""
    if line is None:
        if fid == sg.BULLET_FRAME:
            return "bullet (fixed sheet)"
        if fid in sg.EXP_FRAMES:
            return f"explosion frame {fid} (fixed sheet)"
        if fid in sg.HARV_FX_FRAMES:
            return f"harvest dust frame {fid} (fixed sheet)"
        if fid in sg.CURSOR_FRAMES:
            return f"cursor {fid} (fixed sheet)"
        return "fixed-sheet frame"
    house = {0: "Harkonnen", 1: "Atreides", 3: "Ordos"}.get(line, f"line {line}")
    if fid == sg.KNOB_FRAME:
        return f"house marker orb (frame {fid}), {house}"
    unit = FID_UNIT.get(fid, "unit")
    return f"{unit} frame, {house}"


_SHEET_CACHE = {}


def sprite_frame_pixels(frames, fid, line):
    """Crop frame (fid, line) from the cartridge sheet and quantise it.

    Alpha >= 128 -> the nearest machine-palette colour (st.nearest, the
    same quantiser sprite_gen's sprite_planes uses); alpha < 128 -> the
    transparent marker.  Returns (rows, w, h); rows[dy][dx] is an RGB tuple.
    """
    sheet, x, y, w, h, _dx, _dy = frames[fid]
    name = sheet.replace("{L}", str(line)) if "{L}" in sheet else sheet
    im = _SHEET_CACHE.get(name)
    if im is None:
        sheet_path = sg.ZART / "sprites" / f"{name}.png"
        if not sheet_path.exists():
            sys.exit(f"error: missing cartridge sprite sheet {sheet_path} "
                     f"(needs sibling repo ../retro-game-zxevo-dune)")
        im = Image.open(sheet_path).convert("RGBA")
        _SHEET_CACHE[name] = im
    cp = im.crop((x, y, x + w, y + h)).load()
    rows = []
    for yy in range(h):
        row = []
        for xx in range(w):
            r, g, b, a = cp[xx, yy]
            row.append(mv.PAL[st.nearest((r, g, b), mv.PAL)] if a >= 128
                       else MARKER)
        rows.append(row)
    return rows, w, h


def pack_sprites(items, path_bmp, path_txt):
    """Shelf-pack (name, w, h, rows, comment) sprite frames + swatches.

    items: the real frames, in order.  Like pack_tileset, a transparent-
    marker swatch and one solid tile per palette slot used are appended as
    "fake" reference cells (never baked).  The .txt records each frame's
    top-left origin + its own w/h (the 3 px gutter is never read); the BMP
    is 24-bit RGB (BI_RGB).
    """
    used_slots = sorted({mv.PAL.index(rgb)
                         for _, _, _, rows, _ in items
                         for row in rows for rgb in row if rgb != MARKER})
    fakes = [("trans", MARKER, solid_tile(MARKER),
              f"transparent-marker reference ({MARKER_HEX})")]
    fakes += [(f"pal_{SLOT_NAMES[s]}", None, solid_tile(mv.PAL[s]),
               f"palette slot {s} ({mv.PAL[s][0]:02x}"
               f"{mv.PAL[s][1]:02x}{mv.PAL[s][2]:02x})")
              for s in used_slots]

    # shelf-pack: left to right, wrap at SPRITE_MAX_W, row height = tallest
    cells = []                       # (kind, name, x, y, w, h, rows, comment)
    x = y = SPRITE_GUTTER
    row_h = 0
    for kind, name, w, h, rows, comment in (
            [("tile", n, w, h, r, c) for n, w, h, r, c in items] +
            [("fake", n, 32, 32, r, c) for n, _s, r, c in fakes]):
        if x > SPRITE_GUTTER and x + w + SPRITE_GUTTER > SPRITE_MAX_W:
            x = SPRITE_GUTTER
            y += row_h + SPRITE_GUTTER
            row_h = 0
        cells.append((kind, name, x, y, w, h, rows, comment))
        x += w + SPRITE_GUTTER
        row_h = max(row_h, h)
    total_h = y + row_h + SPRITE_GUTTER

    im = Image.new("RGB", (SPRITE_MAX_W, total_h), (0, 0, 0))
    px = im.load()
    txt = [f"# {path_bmp.stem}.txt - pixel directory for {path_bmp.name}.",
           "# The sprite atlas: one SOURCE frame per cell (a unit facing on",
           "# a house palette line, or a fixed-sheet bullet/explosion/",
           "# cursor).  sprite_gen composes + anchors + encodes these.  Co-",
           "# ordinates: top-left origin, pointing at the frame's own w x h",
           "# (3 px gutters are never read).  'transparent' is the marker:",
           "# pixels painted with it become sprite mask (not drawn).",
           "#   tile <name> <x> <y> <w> <h>   a real frame (name = cartridge",
           "#                                  frame id, or <id>@<line>)",
           "#   fake <name> <x> <y> <w> <h>   a reference swatch, never baked",
           f"transparent = {MARKER_HEX}",
           ""]
    for kind, name, x0, y0, w, h, rows, comment in cells:
        for dy in range(h):
            for dx in range(w):
                px[x0 + dx, y0 + dy] = rows[dy][dx]
        entry = f"{kind} {name} {x0} {y0} {w} {h}"
        txt.append(f"{entry}   # {comment}" if comment else entry)
    im.save(path_bmp, "BMP")
    path_txt.write_text("\n".join(txt) + "\n")
    return len(items), len(fakes)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out-dir", default="src/res/tiles")
    ap.add_argument("--only", default=None,
                    help="regenerate only these tilesets (comma-separated: "
                         "terrain,buildings,other,units); the rest are kept as-is "
                         "- use it when a tileset carries hand edits")
    args = ap.parse_args(argv)
    only = None
    if args.only:
        only = [s.strip() for s in args.only.split(",")]
        bad = [s for s in only if s not in ("terrain", "buildings", "other", "units")]
        if bad:
            sys.exit(f"error: unknown tileset(s) {', '.join(bad)}")
    out = Path(args.out_dir)
    if not out.is_absolute():
        out = ROOT / out
    out.mkdir(parents=True, exist_ok=True)

    icons_png = ROOT / "src/res/art/icons.png"
    if not icons_png.exists():
        icons_png = mv.ZART / "icons.png"
    if not icons_png.exists():
        sys.exit("error: no icons.png (src/res/art or the ZX reference repo)")
    im = Image.open(icons_png).convert("RGBA")
    quant = mv.build_quant()

    # Collect ALL 116 terrain icons across all 27 cartridge maps + ALL 66
    # built structure icons + concrete slabs (125..126) + walls (300..315)
    # + rubble (347..356) so every M1-M9 mission bakes from the committed BMPs.
    map_icons_set = set()
    for mi in range(1, 28):
        mp = ROOT / f"src/res/data/maps/map{mi:02d}.txt"
        if mp.exists():
            g = mv.read_map(mp)
            map_icons_set.update(n for row in g for n in row)
    map_icons = sorted(map_icons_set)

    sa_txt = (mv.ART / "structanims.txt").read_text()
    sic_icons = (set(range(347, 357)) | {34, 125, 126, 208, 209}
                 | set(range(300, 316)))
    for m in re.finditer(r"\s*built:\s+([\$0-9A-Fa-f ]+)", sa_txt):
        for v in m.group(1).split():
            sic_icons.add(int(v.lstrip("$"), 16))

    # content membership (residency stays structural, in art_bake): every
    # map-grid icon is terrain (evicted ones included - they are terrain
    # too, just cold); structicon-only icons are buildings; a structicon
    # that also appears in the grid stays terrain (it is drawn as ground).
    desc = icon_descriptions(ROOT / "src/res/art/icons.txt")
    terrain = [(str(n), terrain_tile_rgb(im, n, quant), desc.get(n, ""))
               for n in map_icons]
    buildings = [(str(n), building_tile_rgb(im, n, quant), desc.get(n, ""))
                 for n in sorted(sic_icons - set(map_icons))]
    other = [("fog", solid_tile(mv.PAL[0]), FOG_COMMENT)]

    total = 0
    for stem, entries in (("terrain", terrain), ("buildings", buildings),
                          ("other", other)):
        if only is not None and stem not in only:
            print(f"art_prebuild: {stem} kept as-is (--only)")
            continue
        nt, nf = pack_tileset(entries, out / f"{stem}.bmp",
                              out / f"{stem}.txt")
        total += nt
        print(f"art_prebuild: {stem}.bmp {nt} tiles + {nf} swatches")

    # the sprite atlas: the source frames sprite_gen reads (units on house
    # palette lines + fixed-sheet bullet/explosions/cursors + house marker
    # orb).  The frame list comes from sprite_gen.needed_frames(), so it
    # cannot drift.
    ns = 0
    if only is not None and "units" not in only:
        print("art_prebuild: units kept as-is (--only)")
    else:
        frames = sg.load_catalog()
        sprites = []
        for fid, line in sg.needed_frames():
            rows, w, h = sprite_frame_pixels(frames, fid, line)
            name = str(fid) if line is None else f"{fid}@{line}"
            sprites.append((name, w, h, rows, sprite_label(fid, line)))
        ns, nfs = pack_sprites(sprites, out / "units.bmp", out / "units.txt")
        print(f"art_prebuild: units.bmp {ns} sprite frames + {nfs} swatches")

    print(f"art_prebuild: all 27 maps -> {total} tiles + {ns} sprites "
          f"in {out.relative_to(ROOT)}/ (committed; edit by hand, then "
          f"make build)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())