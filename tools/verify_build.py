#!/usr/bin/env python3
"""verify_build.py - smoke-test the built disk (`make verify`).

Battle slice checks: boots build/dune.dsk headless (RT-11 -> R DUNE) and
verifies
  1. mission 1 spawned: 18 units + the ConstYard stamped into the map;
  2. no bus errors (RESTARTS == 0);
  3. the loop keeps up (FRAME_CNT rate over the emulator's 50 Hz clock);
  4. the cursor moves with the arrows;
  5. FIRE selects a player unit and a second FIRE gives a move order the
     unit actually walks (position advances toward the target);
  6. S4 combat: a Guard Soldier fights an Ambush Soldier - hp trajectory
     matches the host model (s4_model) over clock phases/RNG, a bullet
     (hp = damage) is seen in flight, the victim reacts and dies, the
     score/killed counters move; an enemy soldier ranks the ConstYard
     over a unit and destroys it (full damage, counters);
  7. the pixels are RIGHT: paused snapshots match an independent host
     composite (committed-tileset terrain + structure stamps + sprite_gen
     unit, bullet, explosion and cursor sprites at the peeked positions);
  8. the slice is silent (DC-blocked audio; music arrives with M5).

Screenshots land in samples/battle-01.png, battle-02-move.png and
battle-03-combat.png.  Exit 0 when every check passes, 1 otherwise.
"""

import struct
import subprocess
import sys
import tempfile
import wave
from collections import Counter
from pathlib import Path

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "tools"))
EMU = REPO_ROOT / "bin/ukncbtl/uknc-headless"
ROM = REPO_ROOT / "bin/ukncbtl/uknc_rom.bin"
DISK = REPO_ROOT / "build/dune.dsk"
failures = []


def check(ok, what, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'}  {what}{'  - ' + detail if detail else ''}")
    if not ok:
        failures.append(what)


def wav_peak(path):
    import array
    with wave.open(str(path)) as w:
        frames = w.readframes(w.getnframes()); width = w.getsampwidth()
    if width == 2 and frames:
        arr = array.array("h")
        arr.frombytes(frames)
        if sys.byteorder != "little":
            arr.byteswap()
        return max(abs(min(arr)), abs(max(arr)))
    return max((abs(int.from_bytes(frames[i:i + width], "little", signed=True))
                for i in range(0, len(frames) - width + 1, width)), default=0)


# ---- independent host composite -----------------------------------------

def build_map_full():
    """1024x1024 terrain render + (tile_idx -> 32x32 RGB rows, idx_of) for
    live MAP_ICON renders (Scene C after rubble).

    Pixels come from the committed BMP tilesets - the pixel source of
    truth that `make build` bakes (terrain cells for map-grid icons,
    buildings cells for the structicon stamps; a structicon that is also
    ground stays terrain).
    """
    import json
    import artlib
    import map_view as mv
    grid = mv.read_map(mv.ROOT / "src/res/data/maps/map01.txt")
    idx_path = REPO_ROOT / "build/idx_of.json"
    idx_of = {int(k): v for k, v in json.loads(idx_path.read_text()).items()}
    inv = {i: n for n, i in idx_of.items()}
    blob = (REPO_ROOT / "build/mission01.bin").read_bytes()
    nobj = struct.unpack("<2H", blob[12:16])
    pos = 64 + sum(nobj) * 12
    nst = struct.unpack("<H", blob[pos:pos + 2])[0]; pos += 2
    for _ in range(nst):
        x, y, k = struct.unpack("<3H", blob[pos:pos + 6]); pos += 6
        for j in range(k):
            off, tic = struct.unpack("<2H", blob[pos:pos + 4]); pos += 4
            grid[y + off // 32][x + off % 32] = inv[tic]
    # icon number -> 32x32 RGB rows from the tilesets; the transparent
    # marker bakes to slot 0 (black), exactly like art_bake does
    cells = {}
    for stem in ("buildings", "terrain"):        # terrain wins duplicates
        trans, entries = artlib.read_atlas_txt(
            REPO_ROOT / f"src/res/tiles/{stem}.txt")
        im = Image.open(REPO_ROOT / f"src/res/tiles/{stem}.bmp").convert("RGB")
        px = im.load()
        for name, (x, y, w, h, _u) in entries.items():
            cells[int(name)] = [
                [mv.PAL[0] if px[x + dx, y + dy] == trans
                 else px[x + dx, y + dy] for dx in range(w)]
                for dy in range(h)]
    black = [[(0, 0, 0)] * 32 for _ in range(32)]
    tile_rgb = {0: black}
    for n, ti in idx_of.items():
        cell_n = {1126: 126, 1034: 34}.get(n, n)
        if cell_n not in cells:
            raise SystemExit(f"verify: map icon {n} has no tileset cell")
        tile_rgb[ti] = cells[cell_n]
    full = Image.new("RGB", (1024, 1024)); fp = full.load()
    for cy in range(32):
        for cx in range(32):
            tile = cells[grid[cy][cx]]
            for y in range(32):
                for x in range(32):
                    fp[cx * 32 + x, cy * 32 + y] = tile[y][x]
    return full, tile_rgb, idx_of


def map_from_dump(map_icon, tile_rgb):
    """Render a 1024x1024 map image from a live 1024-byte MAP_ICON dump."""
    full = Image.new("RGB", (1024, 1024)); fp = full.load()
    for cy in range(32):
        for cx in range(32):
            tile = tile_rgb[map_icon[cy * 32 + cx]]
            for y in range(32):
                for x in range(32):
                    fp[cx * 32 + x, cy * 32 + y] = tile[y][x]
    return full


def build_unit_sprites():
    """(cartridge type, palette line, dir) -> (quantized RGBA, DX, DY)."""
    import map_view as mv
    import sprite_gen as sg
    import samples_tank as st
    frames = sg.load_catalog()
    out = {}
    for ti, (ctype, dirs) in enumerate(sg.UNIT_DEFS):
        for d, fid in dirs.items():
            pic = sg.frame_pic(frames, fid, line=1)
            W, H, DX, DY = sg.canvas_for([pic])
            spr = sg.compose_on([pic], W, H, DX, DY)[0]
            out[(ctype, 1, d)] = (st.quantize_solid(spr, mv.PAL), DX, DY)
        if ctype == 4:
            for d, fid in dirs.items():
                pic = sg.frame_pic(frames, fid, line=3)
                W, H, DX, DY = sg.canvas_for([pic])
                spr = sg.compose_on([pic], W, H, DX, DY)[0]
                out[(ctype, 3, d)] = (st.quantize_solid(spr, mv.PAL), DX, DY)
        if ctype == sg.CARRY_TYPE:
            for d, fid in sg.CARRY_LOADED.items():
                pic = sg.frame_pic(frames, fid, line=1)
                W, H, DX, DY = sg.canvas_for([pic])
                spr = sg.compose_on([pic], W, H, DX, DY)[0]
                out[(ctype, 3, d)] = (st.quantize_solid(spr, mv.PAL), DX, DY)
    # bullet (type 23): one house-independent frame, all dirs alias
    bpic = sg.frame_pic(frames, sg.BULLET_FRAME)
    W, H, DX, DY = sg.canvas_for([bpic])
    bspr = st.quantize_solid(sg.compose_on([bpic], W, H, DX, DY)[0], mv.PAL)
    for line in (1, 3):
        for d in range(8):
            out[(23, line, d)] = (bspr, DX, DY)
    return out


def build_fx_sprites():
    """explosion frame index -> (quantized RGBA, DX, DY), own canvas each."""
    import map_view as mv
    import sprite_gen as sg
    import samples_tank as st
    frames = sg.load_catalog()
    out = []
    for fid in sg.EXP_FRAMES:
        ep = sg.frame_pic(frames, fid)
        W, H, DX, DY = sg.canvas_for([ep])
        out.append((st.quantize_solid(sg.compose_on([ep], W, H, DX, DY)[0],
                                      mv.PAL), DX, DY))
    return out


def build_cursors():
    import map_view as mv
    import sprite_gen as sg
    import samples_tank as st
    frames = sg.load_catalog()
    pics = [sg.frame_pic(frames, fid) for fid in sg.CURSOR_FRAMES]
    W, H, DX, DY = sg.canvas_for(pics)
    return [(st.quantize_solid(s, mv.PAL), DX, DY)
            for s in sg.compose_on(pics, W, H, DX, DY)]


def build_knobs():
    """House slot -> (quantized RGBA, DX, DY) for house_marker.f0 (frame 319)."""
    import map_view as mv
    import sprite_gen as sg
    import samples_tank as st
    frames = sg.load_catalog()
    pics = [sg.frame_pic(frames, sg.KNOB_FRAME, line=ln)
            for ln in sg.KNOB_LINES]
    W, H, DX, DY = sg.canvas_for(pics)
    return [(st.quantize_solid(s, mv.PAL), DX, DY)
            for s in sg.compose_on(pics, W, H, DX, DY)]


def build_harv_dust():
    """Dust frame index 0..2 -> (quantized RGBA, DX, DY) for frames 282..284."""
    import map_view as mv
    import sprite_gen as sg
    import samples_tank as st
    frames = sg.load_catalog()
    out = []
    for fid in sg.HARV_FX_FRAMES:
        hp = sg.frame_pic(frames, fid)
        W, H, DX, DY = sg.canvas_for([hp])
        out.append((st.quantize_solid(sg.compose_on([hp], W, H, DX, DY)[0],
                                      mv.PAL), DX, DY))
    return out


from sprite_gen import HOUSE_LINE
NO_KNOB_TYPES = frozenset((0, 1, 14, 15, 16))   # Slab, Slab4, Wall, Turret, RTurret


def unit_sprite(sprites, ctype, house, face):
    line = HOUSE_LINE[house]
    d = ((face + 16) >> 5) & 7
    key = (ctype, line, d)
    if key not in sprites:                      # the machine's aliases
        key = (ctype, line, 0)
        if key not in sprites:
            key = (ctype, 1, 0)
    return sprites.get(key)


def composite(full, sprites, cursors, v, tag, fx=None, fxseq=None,
              knobs=None, struct_h=None, fog=None):
    import s8_model
    camx, camy = v[f"{tag}_camx"], v[f"{tag}_camy"]
    img = full.crop((camx, camy, camx + 320, camy + 224))
    if fog is not None:
        black_tile = Image.new("RGB", (32, 32), (0, 0, 0))
        for cy in range(camy // 32, min(32, (camy + 223) // 32 + 1)):
            for cx in range(camx // 32, min(32, (camx + 319) // 32 + 1)):
                if not s8_model.fog_get(fog, cx, cy):
                    img.paste(black_tile, (cx * 32 - camx, cy * 32 - camy))
    if knobs is not None and struct_h is not None:
        for i in range(4):
            if not v.get(f"{tag}_sfl{i}", 0) & 1:
                continue
            stype = v[f"{tag}_sty{i}"] & 0xFF
            if stype in NO_KNOB_TYPES:
                continue
            ho = v[f"{tag}_sho{i}"] & 0xFF
            h = struct_h[stype]
            if fog is not None and ho != 1:
                kx = v[f"{tag}_spx{i}"] >> 8
                ky = (v[f"{tag}_spy{i}"] >> 8) + h - 1
                if not s8_model.fog_get(fog, kx, ky):
                    continue
            slot = 1 if ho == 2 else 0
            kspr, DX, DY = knobs[slot]
            drawx = (v[f"{tag}_spx{i}"] >> 3) + DX
            dy = (v[f"{tag}_spy{i}"] >> 3) + h * 32 - 16 + DY
            if (drawx + kspr.width > camx and drawx < camx + 320
                    and dy + kspr.height > camy and dy < camy + 224):
                img.paste(kspr, ((drawx & ~7) - camx, dy - camy), kspr)
    for i in range(20):
        if not v[f"{tag}_fl{i}"] & 1:
            continue
        ho = v[f"{tag}_ho{i}"] & 0xFF
        if fog is not None and ho != 1:
            if not s8_model.fog_get(fog, v[f"{tag}_px{i}"] >> 8,
                                    v[f"{tag}_py{i}"] >> 8):
                continue
        us = unit_sprite(sprites, v[f"{tag}_ty{i}"] & 0xFF,
                         ho, v[f"{tag}_fa{i}"] >> 8)
        if us is None:                          # sprite-less type (Harvester)
            continue
        spr, DX, DY = us
        drawx = (v[f"{tag}_px{i}"] >> 3) + DX
        dy = (v[f"{tag}_py{i}"] >> 3) + DY
        if (drawx + spr.width > camx and drawx < camx + 320
                and dy + spr.height > camy and dy < camy + 224):
            img.paste(spr, ((drawx & ~7) - camx, dy - camy), spr)
    if fx is not None:
        for k in range(4):
            if not v.get(f"{tag}_fxfl{k}", 0) & 1:
                continue
            step = v[f"{tag}_fxst{k}"] & 0xFF
            frame = fxseq[v[f"{tag}_fxsq{k}"] + step * 2]
            spr, DX, DY = fx[frame]
            drawx = (v[f"{tag}_fxx{k}"] >> 3) + DX
            dy = (v[f"{tag}_fxy{k}"] >> 3) + DY
            if (drawx + spr.width > camx and drawx < camx + 320
                    and dy + spr.height > camy and dy < camy + 224):
                img.paste(spr, ((drawx & ~7) - camx, dy - camy), spr)
    sel = v[f"{tag}_sel"]
    cspr, DX, DY = cursors[1 if sel < 32768 else 0]
    drawx = v[f"{tag}_curx"] + DX
    dy = v[f"{tag}_cury"] + DY
    if (drawx + cspr.width > camx and drawx < camx + 320
            and dy + cspr.height > camy and dy < camy + 224):
        img.paste(cspr, ((drawx & ~7) - camx, dy - camy), cspr)
    return img


def shot_small(path):
    return Image.open(path).convert("RGB").crop((0, 0, 640, 224)).resize(
        (320, 224), Image.NEAREST)


def match_pct(a, b):
    ba, bb = a.tobytes(), b.tobytes()
    diff = sum(1 for i in range(0, len(ba), 3) if ba[i:i + 3] != bb[i:i + 3])
    return 100.0 * (1 - diff / (320 * 224)), diff


def main():
    if not DISK.exists():
        sys.exit("error: build/dune.dsk not found (run `make build`)")
    from symaddr import symbols
    sym = symbols()
    fe_sym = symbols(REPO_ROOT / "build/fe.lst")
    oi_sym = symbols(REPO_ROOT / "build/ov_intro.lst")
    show_splash = bool(oi_sym.get("OI_SPL", 1))
    u, stride = sym["UNITS"], sym["U_STRIDE"]
    NU = sym["MAX_UNIT"]
    shot0 = u + sym["U_CAP"] * stride              # first projectile-only slot
    FD, ACT = sym["U_FIREDEL"], sym["U_ACTION"]
    _mi = list((REPO_ROOT / "build/map01.bin").read_bytes()[:1024])
    _lo = list((REPO_ROOT / "build/land.bin").read_bytes())
    thick = next(i for i in range(1024) if _lo[_mi[i]] == 9)
    thick_x, thick_y = thick % 32, thick // 32
    # S5 refine poll samples: a full load refines in ~1500 loop ticks
    # (34 calls x REF_DIV 44), i.e. ~1400-2600 vsyncs across the loop-rate
    # range; 48 x 100 vsyncs covers the whole dock->refine->release cycle
    # even at a slow rate, and the cross-check reads the FIRST amount==0
    # sample so the transient release window is caught regardless.
    EC_N = 48

    peeks = []
    peek_meta = []
    u_lo, u_hi = u, u + NU * stride
    s_lo, s_hi = sym["STRUCTS"], sym["STRUCTS"] + sym["MAX_STRUCT"] * sym["S_STRIDE"]
    u_b_offs = {sym["U_GOALX"], sym["U_GOALY"]}
    s_b_offs = {sym["S_UPG"], sym["S_STATE"], sym["S_FLAGS2"],
                sym["S_OBJTYPE"], sym["S_BCREM"]}

    def _byte_kind(addr):
        if u_lo <= addr < u_hi and (addr - u_lo) % stride in u_b_offs:
            return "u8"
        if s_lo <= addr < s_hi:
            off = (addr - s_lo) % sym["S_STRIDE"]
            if off in s_b_offs:
                return "s8" if off == sym["S_OBJTYPE"] else "u8"
        return None

    # Firmware boot menu: "1" (030) selects the floppy, ENTER (153) confirms.
    # Boot + DUNE.DAT streaming loads the M4 Front End overlay into TILES_RLE
    # and lands on the Title Screen (FE_STATE == 0).
    lines = ["run 900", "press 030", "run 30", "press 153", "run 1350", "realhw", "realhw reset"]

    def peek(label, addr):
        peeks.append(label)
        peek_meta.append((_byte_kind(addr), addr & 1))
        lines.append(f"peekcpu {addr:o}")

    def poke(addr, val):
        if _byte_kind(addr) is not None:
            lines.append(f"ms cpu {addr:o}={val & 0xFF:o} bytes")
        else:
            lines.append(f"pokecpu {addr:o} {val & 0xFFFF:o}")

    def scene(tag, with_fx=False):
        for n, a in (("camx", sym["CAM_X"]), ("camy", sym["CAM_Y"]),
                     ("curx", sym["CUR_X"]), ("cury", sym["CUR_Y"]),
                     ("sel", sym["SELECTED"])):
            peek(f"{tag}_{n}", a)
        for i in range(NU):
            b = u + i * stride
            peek(f"{tag}_fl{i}", b + sym["O_FLAGS"])
            peek(f"{tag}_ty{i}", b + sym["O_TYPE"])
            peek(f"{tag}_ho{i}", b + sym["O_HOUSE"])
            peek(f"{tag}_px{i}", b + sym["O_POSX"])
            peek(f"{tag}_py{i}", b + sym["O_POSY"])
            peek(f"{tag}_fa{i}", b + FD)     # word: firedel | face<<8
        for i in range(sym["MAX_STRUCT"]):
            sb = sym["STRUCTS"] + i * sym["S_STRIDE"]
            peek(f"{tag}_sfl{i}", sb + sym["O_FLAGS"])
            peek(f"{tag}_sty{i}", sb + sym["O_TYPE"])
            peek(f"{tag}_sho{i}", sb + sym["O_HOUSE"])
            peek(f"{tag}_spx{i}", sb + sym["O_POSX"])
            peek(f"{tag}_spy{i}", sb + sym["O_POSY"])
        if with_fx:
            fp = sym["FX_POOL"]
            for k in range(4):
                b = fp + k * sym["FX_STRIDE"]
                peek(f"{tag}_fxx{k}", b)
                peek(f"{tag}_fxy{k}", b + 2)
                peek(f"{tag}_fxsq{k}", b + 4)
                peek(f"{tag}_fxst{k}", b + 6)
                peek(f"{tag}_fxfl{k}", b + 10)

    pause = f"pokecpu {sym['DEMO_PAUSE']:o} 1"
    resume = f"pokecpu {sym['DEMO_PAUSE']:o} 0"
    with tempfile.TemporaryDirectory() as td:
        td = Path(td); wav = td / "a.wav"
        lines.append(f"wav {wav}")
        # ---- Boot Intro overlay: optional Russian credits + snowfall -> Virgin/Westwood + SONG_VIRGIN
        if show_splash:
            peek("fe_sp_st", sym["FE_STATE"])
            peek("fe_sp_rs", sym["RESTARTS"])
            shotSplash1 = td / "fe_splash1.bmp"; lines.append(f"screenshot {shotSplash1}")
            lines.append("run 40")
            shotSplash2 = td / "fe_splash2.bmp"; lines.append(f"screenshot {shotSplash2}")
            # SPACE (113 octal) -> Virgin & Westwood opening screen with SONG_VIRGIN (3)
            lines += ["keydown 113", "run 8", "keyup 113", "run 220"]
        else:
            lines.append("run 220")
        peek("fe_vi_st", sym["FE_STATE"])
        peek("fe_vi_rs", sym["RESTARTS"])
        peek("snd_v_song", sym["CUR_SONG"]); peek("snd_v_tmp", sym["SND_TEMPO"])
        peek("snd_v_v1", sym["SND_VOL1"]); peek("snd_v_v2", sym["SND_VOL2"])
        shotVirgin = td / "fe_virgin.bmp"; lines.append(f"screenshot {shotVirgin}")
        # SPACE -> M4 Front End Title Screen (FE_STATE == 0, SONG_TITLE == 0)
        lines += ["keydown 113", "run 8", "keyup 113", "run 220"]
        # ---- M4 Front End flow (Title -> Options -> House -> Brief -> Launch)
        peek("fe_st0", sym["FE_STATE"])
        peek("fe_rs0", sym["RESTARTS"])
        peek("snd_t_song", sym["CUR_SONG"]); peek("snd_t_tmp", sym["SND_TEMPO"])
        peek("snd_t_v1", sym["SND_VOL1"]); peek("snd_t_v2", sym["SND_VOL2"])
        peek("snd_bar0", sym["SND_BAR"]); peek("snd_step0", sym["SND_STEP"])
        shotTitle = td / "fe_title.bmp"; lines.append(f"screenshot {shotTitle}")
        # Tutorial Demo (Title row 3: DOWN x 3 -> A -> ov_tut.bin -> SPACE skip -> B back to Title)
        lines += ["keydown 134", "run 12", "keyup 134", "run 10",
                  "keydown 134", "run 12", "keyup 134", "run 10",
                  "keydown 134", "run 12", "keyup 134", "run 10",
                  "keydown 113", "run 12", "keyup 113", "run 450"]
        peek("tut_st1", sym["FE_STATE"])
        peek("tut_rs1", sym["RESTARTS"])
        shotTut1 = td / "fe_tut1.bmp"; lines.append(f"screenshot {shotTut1}")
        lines += ["keydown 113", "run 8", "keyup 113", "run 35"]
        shotTut2 = td / "fe_tut2.bmp"; lines.append(f"screenshot {shotTut2}")
        lines += ["keydown 107", "run 15", "keyup 107", "run 240"]
        peek("tut_st0", sym["FE_STATE"])
        peek("tut_rs0", sym["RESTARTS"])
        # Options: DOWN x 2 -> A -> toggle MUSIC (1 -> 0 -> 1) -> B back to Title
        lines += ["keydown 134", "run 2"]
        peek("snd_sfx_v3", sym["SND_VOL3"])
        lines += ["run 18", "keyup 134", "run 10",
                  "keydown 134", "run 20", "keyup 134", "run 10",
                  "keydown 113", "run 20", "keyup 113", "run 20"]
        peek("fe_opt_st", sym["FE_STATE"])
        lines += ["keydown 113", "run 20", "keyup 113", "run 10"]
        peek("fe_opt_mus", sym["FE_OPT_MUS"])
        peek("snd_mut1", sym["SND_VOL1"]); peek("snd_mut2", sym["SND_VOL2"])
        # Re-enable MUSIC so Briefing & Battle streamed songs play live
        lines += ["keydown 113", "run 20", "keyup 113", "run 10"]
        # Options Row 1 (SOUNDS): DOWN -> ON->OFF stays silent, OFF->ON plays post-toggle SFX_SEL!
        lines += ["keydown 134", "run 15", "keyup 134", "run 15",
                  "keydown 113", "run 3"]
        peek("opt_snd0", sym["FE_OPT_SND"])
        peek("opt_sv0", sym["SND_VOL3"])
        lines += ["run 17", "keyup 113", "run 15",
                  "keydown 113", "run 3"]
        peek("opt_snd1", sym["FE_OPT_SND"])
        peek("opt_sv1", sym["SND_VOL3"])
        lines += ["run 17", "keyup 113", "run 10"]
        # Options Row 2 (COLOR: GRB <-> RGB): DOWN -> verify live palette swap & restore GRB
        lines += ["keydown 134", "run 15", "keyup 134", "run 10"]
        peek("opt_rgb0", sym["FE_OPT_RGB"])
        peek("opt_c2_0", sym["COLORWORD2"])
        peek("opt_c4_0", sym["COLORWORD4"])
        lines += ["keydown 113", "run 20", "keyup 113", "run 10"]
        peek("opt_rgb1", sym["FE_OPT_RGB"])
        peek("opt_c2_1", sym["COLORWORD2"])
        peek("opt_c4_1", sym["COLORWORD4"])
        lines += ["keydown 113", "run 20", "keyup 113", "run 10"]
        peek("opt_rgb2", sym["FE_OPT_RGB"])
        peek("opt_c2_2", sym["COLORWORD2"])
        # Options Row 3 (MOUSE: OFF <-> ON, default OFF): toggling ON under --no-mouse
        # must survive Trap-4 guard cleanly (RESTARTS==0), keep keyboard A/B/C/ENTER
        # and REDEFINE KEYS (row 4, sand/not red) enabled, exit Options cleanly via B,
        # and toggle cleanly back OFF via SPACE!
        peek("opt_mou0", sym["FE_OPT_MOU"])
        lines += ["keydown 134", "run 15", "keyup 134", "run 10",
                  "keydown 133", "run 15", "keyup 133", "run 15"]
        peek("opt_mou1", sym["FE_OPT_MOU"])
        shotOptMou = td / "fe_opt_mou.bmp"; lines.append(f"screenshot {shotOptMou}")
        # DOWN from row 3 lands on row 4 (REDEFINE KEYS stays enabled); B exits Options -> Title!
        lines += ["keydown 134", "run 15", "keyup 134", "run 10"]
        peek("opt_mou_dn", sym["FE_SEL"])
        lines += ["keydown 107", "run 15", "keyup 107", "run 35"]
        peek("opt_mou_ex", sym["FE_STATE"])
        lines += ["keydown 113", "run 15", "keyup 113", "run 35"]
        peek("opt_mou_re", sym["FE_STATE"])
        for _ in range(3):
            lines += ["keydown 134", "run 12", "keyup 134", "run 8"]
        # SPACE (A) stays active in mouse mode and toggles MOUSE back OFF (1 -> 0)!
        lines += ["keydown 113", "run 15", "keyup 113", "run 15"]
        peek("opt_mou2", sym["FE_OPT_MOU"])
        peek("opt_mou_rs", sym["RESTARTS"])
        # Options Row 4 -> Redefine Keys (DOWN -> A): rebind UP (154) -> W (71),
        # verify W works live as UP (row 1 -> row 0), reset DEFAULTS, B back!
        lines += ["keydown 134", "run 15", "keyup 134", "run 10",
                  "keydown 113", "run 15", "keyup 113", "run 20"]
        # Row 0 (UP): A -> capture W (071 octal)
        lines += ["keydown 113", "run 15", "keyup 113", "run 15",
                  "keydown 71", "run 15", "keyup 71", "run 15"]
        peek("rk_up1", sym["KEY_BIND"])
        shotRedef = td / "fe_redef.bmp"; lines.append(f"screenshot {shotRedef}")
        # Move DOWN (row 0 -> 1), then press newly-bound W (71) -> row 1 -> 0!
        lines += ["keydown 134", "run 15", "keyup 134", "run 10"]
        peek("rk_sel1", fe_sym["FR_SEL"])
        lines += ["keydown 71", "run 15", "keyup 71", "run 10"]
        peek("rk_sel0", fe_sym["FR_SEL"])
        # DOWN x 8 -> row 8 (DEFAULTS) -> A restores KEY_BIND[0] == 154 octal
        for _ in range(8):
            lines += ["keydown 134", "run 12", "keyup 134", "run 8"]
        lines += ["keydown 113", "run 15", "keyup 113", "run 15"]
        peek("rk_up0", sym["KEY_BIND"])
        peek("rk_a0", sym["KEY_BIND"] + 8); peek("rk_b0", sym["KEY_BIND"] + 10)
        peek("rk_c0", sym["KEY_BIND"] + 12); peek("rk_p0", sym["KEY_BIND"] + 14)
        # B exits Redefine Keys -> Options, B exits Options -> Title (FE_SEL == 2)
        # UP -> PASSWORD (FE_SEL == 1) -> A opens Password screen (FE_STATE == 5)
        # Verify "OK" leaves col 33 yellow border unbroken, then B -> Title -> UP -> START GAME
        lines += ["keydown 107", "run 20", "keyup 107", "run 20",
                  "keydown 107", "run 20", "keyup 107", "run 20",
                  "keydown 154", "run 20", "keyup 154", "run 10",
                  "keydown 113", "run 20", "keyup 113", "run 20"]
        peek("fe_pw_st", sym["FE_STATE"])
        shotPw = td / "fe_pw.bmp"; lines.append(f"screenshot {shotPw}")
        # SPLURGEOLA cheat: confirm FE_CHEAT_CR=1, FE_PW_OK=3, stays on Password (FE_STATE=5)!
        _spw = b"SPLURGEOLA"
        for _wi in range(0, 10, 2):
            poke(fe_sym["PW_BUF"] + _wi, _spw[_wi] | (_spw[_wi + 1] << 8))
        poke(fe_sym["PW_LEN"], 10)
        poke(sym["FE_SEL"], 27)             # OK button
        lines += ["keydown 113", "run 15", "keyup 113", "run 15"]
        peek("pw_cht_cr", sym["FE_CHEAT_CR"])
        peek("pw_cht_ok", sym["FE_PW_OK"])
        peek("pw_cht_st", sym["FE_STATE"])
        poke(sym["FE_CHEAT_CR"], 0)         # restore normal M1 credits for mission checks
        lines += ["keydown 107", "run 20", "keyup 107", "run 20",
                  "keydown 154", "run 20", "keyup 154", "run 10"]
        # START GAME -> House Select (defaults to Atreides = slot 0)
        lines += ["keydown 113", "run 20", "keyup 113", "run 25"]
        peek("fe_hs_st", sym["FE_STATE"])
        peek("fe_hs_sel", sym["FE_SEL"])
        shotHouse = td / "fe_house.bmp"; lines.append(f"screenshot {shotHouse}")
        # Confirm House Atreides (A, A) -> Mentat Briefing -> toggle Advice -> Proceed
        # Also sample AY1+AY2+AY3 volumes mid-switch to verify all sound mutes during loads!
        lines += ["keydown 113", "run 20", "keyup 113", "run 15",
                  "keydown 113", "run 6"]
        peek("sw_br_v1", sym["SND_VOL1"]); peek("sw_br_v2", sym["SND_VOL2"]); peek("sw_br_v3", sym["SND_VOL3"])
        lines += ["run 14", "keyup 113", "run 180"]
        peek("fe_br_st", sym["FE_STATE"])
        peek("fe_br_ho", sym["FE_HOUSE"])
        peek("snd_b_song", sym["CUR_SONG"]); peek("snd_b_tmp", sym["SND_TEMPO"])
        peek("snd_b_v1", sym["SND_VOL1"]); peek("snd_b_v2", sym["SND_VOL2"])
        lines += ["keydown 133", "run 20", "keyup 133", "run 10",
                  "keydown 113", "run 20", "keyup 113", "run 20",
                  "keydown 116", "run 20", "keyup 116", "run 10"]
        shotBrief = td / "fe_brief.bmp"; lines.append(f"screenshot {shotBrief}")
        # Proceed -> Campaign Map -> Launch Mission 1 (streams cpu+P0+win+battle song!)
        lines += ["keydown 113", "run 6"]
        peek("sw_cp_v1", sym["SND_VOL1"]); peek("sw_cp_v2", sym["SND_VOL2"]); peek("sw_cp_v3", sym["SND_VOL3"])
        lines += ["run 14", "keyup 113", "run 180"]
        peek("fe_cp_st", sym["FE_STATE"])
        shotCamp = td / "fe_camp.bmp"; lines.append(f"screenshot {shotCamp}")
        lines += ["keydown 113", "run 10"]
        peek("sw_bt_v1", sym["SND_VOL1"]); peek("sw_bt_v2", sym["SND_VOL2"]); peek("sw_bt_v3", sym["SND_VOL3"])
        lines.append("wavclose")  # a.wav now holds Virgin+Title+SFX+Brief (~2 MB vs 56 MB!)
        wav_load = td / "load.wav"
        lines += [f"wav {wav_load}", "run 10", "keyup 113", "run 40", "wavclose", "run 560"]
        peek("fe_ln_st", sym["FE_STATE"])
        peek("snd_m_song", sym["CUR_SONG"]); peek("snd_m_tmp", sym["SND_TEMPO"])
        peek("snd_m_v1", sym["SND_VOL1"]); peek("snd_m_v2", sym["SND_VOL2"])
        lines += [pause, "run 10"]
        shotA = td / "a.bmp"; lines.append(f"screenshot {shotA}")
        lines.append(f"dumpcpu {sym['MAP_FOG']:o} 512 {td / 'fogA.bin'}")
        scene("A")
        lines += [resume]
        peek("frame_a", sym["FRAME_CNT"])
        # S7 live Hunt check: Mission 1's northern Hunt Soldier (slot 0 at
        # (1,1), 19 squares away) acquires a player target across the map
        # and marches south-east during run 1000 without reaching base yet.
        b0 = u + 0 * stride
        peek("hu0_act0", b0 + ACT)
        peek("hu0_y0", b0 + sym["O_POSY"])
        lines.append("run 1000")
        peek("frame_b", sym["FRAME_CNT"])
        peek("hu0_act1", b0 + ACT)
        peek("hu0_t1", b0 + sym["U_TARGATK"])
        peek("hu0_y1", b0 + sym["O_POSY"])
        # cursor short tap moves exactly +8 px (never jumps over a 32-px unit),
        # and held arrow continues moving smoothly after repeat delay
        peek("curx0", sym["CUR_X"])
        lines += ["keydown 133", "run 8", "keyup 133", "run 10"]
        peek("curx_tap", sym["CUR_X"])
        lines += ["keydown 133", "run 30", "keyup 133", "run 10"]
        peek("curx1", sym["CUR_X"])
        # select the player Soldier at cell (6,18) center (6*32+16, 18*32+16).
        lines += [f"pokecpu {sym['CUR_X']:o} {6 * 32 + 16:o}",
                  f"pokecpu {sym['CUR_Y']:o} {18 * 32 + 16:o}",
                  "run 30"]
        lines += ["keydown 113", "run 20", "keyup 113", "run 20"]
        peek("selected", sym["SELECTED"])
        # order it 1 cell right to (7,18) center, let it walk
        peek("u8x_a", u + 8 * stride + sym["O_POSX"])
        lines += [f"pokecpu {sym['CUR_X']:o} {7 * 32 + 16:o}",
                  f"pokecpu {sym['CUR_Y']:o} {18 * 32 + 16:o}",
                  "run 10", "keydown 113", "run 20", "keyup 113",
                  f"pokecpu {sym['MV_CLK']:o} 0"]
        # capture u8's full S3 state at a reset movement clock
        b8 = u + 8 * stride
        for nm, off in (("ix", sym["O_POSX"]), ("iy", sym["O_POSY"]),
                        ("ihp", sym["O_HP"]), ("idestx", sym["U_DESTX"]),
                        ("idesty", sym["U_DESTY"]), ("idist", sym["U_DIST"]),
                        ("igoalx", sym["U_GOALX"]), ("igoaly", sym["U_GOALY"]),
                        ("w86", FD), ("w104", sym["U_TSPD"]),
                        ("w110", sym["U_SPDPT"]), ("w112", sym["U_SPEED"]),
                        ("w84", ACT)):
            peek(f"u8_{nm}", b8 + off)
        lines += ["run 60"]
        peek("u8_mx", b8 + sym["O_POSX"]); peek("u8_my", b8 + sym["O_POSY"])
        peek("u8_mf", b8 + FD)
        lines += ["run 110"]
        peek("u8x_b", b8 + sym["O_POSX"])
        peek("u8act", b8 + ACT)
        lines += [pause, "run 10"]
        shotB = td / "b.bmp"; lines.append(f"screenshot {shotB}")
        lines.append(f"dumpcpu {sym['MAP_FOG']:o} 512 {td / 'fogB.bin'}")
        scene("B", with_fx=True)
        peek("restarts", sym["RESTARTS"])
        peek("ay_found", sym["AY_FOUND"])
        # detour: place u8 at (6,20) and order it across the ConstYard to
        # (12,20) - straight east is blocked, the path finder must round it
        lines += [resume,
                  f"pokecpu {sym['SELECTED']:o} {8:o}",
                  f"pokecpu {b8 + sym['O_POSX']:o} {4 * 256 + 128:o}",
                  f"pokecpu {b8 + sym['O_POSY']:o} {20 * 256 + 128:o}",
                  f"pokecpu {b8 + sym['O_FLAGS']:o} 7",
                  f"pokecpu {b8 + ACT:o} 7",
                  f"pokecpu {sym['CUR_X']:o} {12 * 32 + 16:o}",
                  f"pokecpu {sym['CUR_Y']:o} {20 * 32 + 16:o}",
                  "run 30", "keydown 113", "run 20", "keyup 113",
                  f"pokecpu {sym['MV_CLK']:o} 0"]
        for nm, off in (("dx", sym["O_POSX"]), ("dy", sym["O_POSY"]),
                        ("dhp", sym["O_HP"]), ("dw86", FD)):
            peek(f"u8_{nm}", b8 + off)
        lines += ["run 1700"]
        peek("u8_detx", b8 + sym["O_POSX"]); peek("u8_dety", b8 + sym["O_POSY"])
        peek("u8_detf", b8 + FD); peek("u8_dact", b8 + ACT)
        peek("u8_dgx", b8 + sym["U_GOALX"]); peek("u8_dgy", b8 + sym["U_GOALY"])
        peek("u8_dri", b8 + sym["U_ROUTEI"])
        peek("u8_dtatk", b8 + sym["U_TARGATK"])
        lines += [pause, "run 2", resume]

        # ---- S3 regression: goal directly behind obstacle (ConYard at
        # (8..9,19..20), still intact before S4 destroys it to rubble): unit
        # at (7,19) ordered to (10,19) must round the yard and arrive right
        # on (10,19).  Park other stray units off (10,19) so unit collision
        # cannot randomly block the goal square. ----
        lines += [pause, "run 2"]
        for os_i in (0, 1, 2, 3, 4, 5, 6, 10, 11, 12, 13, 14, 15, 16, 17):
            bo = u + os_i * stride
            poke(bo + sym["O_POSX"], 1 * 256)
            poke(bo + sym["O_POSY"], 1 * 256)
            poke(bo + ACT, 7)
            poke(bo + sym["U_DESTX"], 0); poke(bo + sym["U_DESTY"], 0); poke(bo + sym["U_SPEED"], 0)
        b9 = u + 9 * stride
        lines += [f"pokecpu {b9 + sym['O_POSX']:o} {7 * 256 + 128:o}",
                  f"pokecpu {b9 + sym['O_POSY']:o} {19 * 256 + 128:o}",
                  f"pokecpu {b9 + sym['O_FLAGS']:o} 7",
                  f"pokecpu {b9 + ACT:o} 7",
                  f"pokecpu {sym['SELECTED']:o} {9:o}",
                  f"pokecpu {sym['CUR_X']:o} {10 * 32 + 16:o}",
                  f"pokecpu {sym['CUR_Y']:o} {19 * 32 + 16:o}",
                  resume, "run 30", "keydown 113", "run 20", "keyup 113",
                  "run 800", pause, "run 2"]
        peek("beh_x", b9 + sym["O_POSX"]); peek("beh_y", b9 + sym["O_POSY"])
        lines += [f"pokecpu {b9 + sym['O_POSX']:o} {10 * 256 + 128:o}",
                  f"pokecpu {b9 + sym['O_POSY']:o} {18 * 256 + 128:o}",
                  f"pokecpu {b9 + sym['O_FLAGS']:o} 7",
                  f"pokecpu {b9 + ACT:o} 3",
                  resume]

        # Isolate the S4 firefight (u8 vs u7) from Mission 1's other Ordos
        # units (which may have been woken by Hunt/sight during earlier runs)
        # and reset combat counters to 0 before the S4 model checks.  Pause
        # first, clear any in-flight bullets in 18/19, and restore slots 0..17
        # as live Soldiers at (1,1) so S4 bullets allocate cleanly into 18/19.
        lines += [pause, "run 2"]
        for bs in (18, 19):
            poke(u + bs * stride + sym["O_FLAGS"], 0)
        for ps in (9, 11, 12, 13):
            bp = u + ps * stride
            poke(bp + sym["O_FLAGS"], 7)
            poke(bp + sym["U_TARGATK"], 0)
        for hs in (0, 1, 2, 3, 4, 5, 6, 10, 14, 15, 16, 17):
            bh = u + hs * stride
            poke(bh + sym["O_FLAGS"], 3)
            poke(bh + sym["O_TYPE"], 4)
            poke(bh + sym["O_HOUSE"], 2 | (4 << 8))
            poke(bh + sym["O_HP"], 20)
            poke(bh + sym["O_POSX"], 1 * 256); poke(bh + sym["O_POSY"], 1 * 256)
            poke(bh + ACT, 7)
            poke(bh + sym["U_TARGATK"], 0)
            poke(bh + sym["U_DESTX"], 0); poke(bh + sym["U_DESTY"], 0); poke(bh + sym["U_SPEED"], 0)
            poke(bh + sym["U_ROUTEI"], 0)
        poke(sym["KILLED_ENEMY"], 0); poke(sym["KILLED_ALLIED"], 0)
        poke(sym["DESTROYED_ALLIED"], 0); poke(sym["SCORE"], 0)
        lines += [resume]

        # ---- S4 combat + S8 fog targeting gate: u8 (Guard) at (4,18) vs
        # u7 (Ambush) at (2,18).  First check that fogged (2,18) blocks u8
        # from auto-acquiring u7; then unveil (2,18) and run the firefight. ----
        b7 = u + 7 * stride
        lines += [f"pokecpu {b8 + sym['O_POSX']:o} {4 * 256:o}",
                  f"pokecpu {b8 + sym['O_POSY']:o} {18 * 256:o}",
                  f"pokecpu {b8 + sym['O_HP']:o} {20:o}",
                  f"pokecpu {b8 + sym['O_FLAGS']:o} 7",
                  f"pokecpu {b8 + ACT:o} 3",
                  f"pokecpu {b8 + FD:o} {64 * 256:o}",
                  f"pokecpu {b8 + sym['U_TARGATK']:o} 0",
                  f"pokecpu {b7 + sym['O_HP']:o} {20:o}",
                  f"pokecpu {b7 + ACT:o} {8:o}",
                  f"pokecpu {b7 + FD:o} {128 * 256:o}",
                  f"pokecpu {b7 + sym['U_TARGATK']:o} 0",
                  f"pokecpu {sym['CB_CLK']:o} 0",
                  "run 30", pause, "run 2"]
        peek("fog_blk_targ", b8 + sym["U_TARGATK"])
        # Unveil row 18 cols 0..15 (64-stride: MAP_FOG + 18*8 = +144) so u8 sees u7
        lines += [f"pokecpu {sym['MAP_FOG'] + 144:o} {0xFFFF:o}",
                  f"pokecpu {sym['MV_CLK']:o} 0",
                  f"pokecpu {sym['CB_CLK']:o} 0",
                  resume, "run 250", pause, "run 2"]
        peek("c_u8hp", b8 + sym["O_HP"]); peek("c_u7hp", b7 + sym["O_HP"])
        peek("c_u7act", b7 + ACT)
        peek("c_u7targ", b7 + sym["U_TARGATK"])
        lines += [resume]
        # catch a bullet in flight (hp = the shooter's damage)
        for k in range(10):
            lines += ["run 3"]
            for s in (18, 19):
                bb = shot0 + (s - 18) * stride
                peek(f"cb_t{k}_{s}", bb + sym["O_TYPE"])
                peek(f"cb_h{k}_{s}", bb + sym["O_HP"])
                peek(f"cb_o{k}_{s}", bb + sym["U_ORIGIN"])
        lines += ["run 4000", pause, "run 2"]
        peek("c2_u7fl", b7 + sym["O_FLAGS"])
        peek("c2_u8hp", b8 + sym["O_HP"])
        peek("c2_u8fl", b8 + sym["O_FLAGS"])
        peek("c2_ke", sym["KILLED_ENEMY"]); peek("c2_ka", sym["KILLED_ALLIED"])
        peek("c2_score", sym["SCORE"])
        lines += [resume]

        # ---- S4 structures: an Ordos Guard at (10,20) ranks the ConstYard
        # over the player Trike (score 300 vs 51) and destroys it; the
        # Trike's southward shot kills the attacker (hp poked to 4) ----
        b14 = u + 14 * stride
        st0 = sym["STRUCTS"]
        # Hold off S9 300-tick level-end check while synthetic S4/S5/HUD unit
        # tests run; dedicated S9 win/loss/replay tests follow at the end.
        poke(sym["END_CLK"], 0o140000)
        lines += [f"pokecpu {b14 + sym['O_POSX']:o} {10 * 256:o}",
                  f"pokecpu {b14 + sym['O_POSY']:o} {20 * 256:o}",
                  f"pokecpu {b14 + sym['O_FLAGS']:o} 7",
                  f"pokecpu {b14 + ACT:o} 3",
                  f"pokecpu {b14 + FD:o} {192 * 256:o}",
                  f"pokecpu {b14 + sym['U_TARGATK']:o} 0",
                  f"pokecpu {b14 + sym['O_HP']:o} {8:o}",
                  f"pokecpu {st0 + sym['O_HP']:o} 4",
                  "run 1200", pause, "run 2"]
        peek("st_fl", st0 + sym["O_FLAGS"])
        peek("st_da", sym["DESTROYED_ALLIED"])
        peek("st_ke", sym["KILLED_ENEMY"])
        peek("st_score", sym["SCORE"])
        peek("st_ka", sym["KILLED_ALLIED"])
        peek("s14_fl", b14 + sym["O_FLAGS"])
        # S8 rubble check: ConstYard (8..9,19..20) must now hold 2x2 rubble
        peek("rub_r0", sym["MAP_ICON"] + 19 * 64 + 8)   # bytes (8,19) | (9,19)<<8
        peek("rub_r1", sym["MAP_ICON"] + 20 * 64 + 8)   # bytes (8,20) | (9,20)<<8
        lines += [resume]

        # economy: a full Harvester (slot 18) docks with an idle Refinery
        # (STRUCTS slot 1) parked beside it and refines to credits (s5_model
        # cross-check).  The Refinery POSITION must be poked too: an idle
        # slot's residual position sends the Harvester on a long walk that
        # eats the refine budget.  The pair sits at (7,27)/(8,27) - FAR below
        # scene C's viewport (tiles x0-9,y14-21) - so the Refinery's owner
        # knob (KNOBS_DRAW scans STRUCTS every frame), the Harvester's stale
        # sprite after scene C teleports slot 18, and the spice depletion all
        # stay off the pixel snapshot (the host composite does not model any
        # of them).  amount==0 is a TRANSIENT window - the freed Harvester
        # re-harvests at once (EH_FINDSP's radius covers the whole map) - so
        # the cycle is POLLED and the cross-check reads the first amount==0
        # sample (there the load has just emptied: credits 700, released).
        hv = u + 18 * stride
        rf = sym["STRUCTS"] + sym["S_STRIDE"]
        h1 = sym["HOUSES"] + sym["H_STRIDE"]
        lines += [f"pokecpu {hv + sym['O_FLAGS']:o} {3:o}",
                  f"pokecpu {hv + 2:o} {16:o}",          # type Harvester
                  f"pokecpu {hv + sym['O_HOUSE']:o} {1:o}",
                  f"pokecpu {hv + sym['O_POSX']:o} {7 * 256:o}",
                  f"pokecpu {hv + sym['O_POSY']:o} {25 * 256:o}",
                  f"pokecpu {hv + ACT:o} {5:o}",         # Harvest
                  f"pokecpu {hv + sym['U_AMOUNT']:o} {100:o}",
                  f"pokecpu {hv + sym['U_REFINE']:o} {0:o}",
                  f"pokecpu {rf + sym['O_FLAGS']:o} {3:o}",
                  f"pokecpu {rf + 2:o} {12:o}",          # type Refinery
                  f"pokecpu {rf + sym['O_HOUSE']:o} {1:o}",
                  f"pokecpu {rf + sym['O_HP']:o} {900:o}",
                  f"ms cpu {rf + sym['S_STATE']:o}=0 bytes",
                  f"pokecpu {rf + sym['O_POSX']:o} {8 * 256:o}",
                  f"pokecpu {rf + sym['O_POSY']:o} {25 * 256:o}",
                  f"pokecpu {h1 + sym['H_CREDITS']:o} {0:o}",
                  f"pokecpu {h1 + sym['H_STORAGE']:o} {1005:o}"]
        for k in range(EC_N):
            lines += ["run 100", pause, "run 2"]
            peek(f"ec_a{k}", hv + sym["U_AMOUNT"])
            peek(f"ec_c{k}", h1 + sym["H_CREDITS"])
            peek(f"ec_s{k}", rf + sym["S_STATE"])
            lines += [resume]
        # harvest invariants: a Harvester (slot 19) on thick spice
        hv2 = u + 19 * stride
        lines += [f"pokecpu {hv2 + sym['O_FLAGS']:o} {3:o}",
                  f"pokecpu {hv2 + 2:o} {16:o}",
                  f"pokecpu {hv2 + sym['O_HOUSE']:o} {1:o}",
                  f"pokecpu {hv2 + sym['O_POSX']:o} {thick_x * 256:o}",
                  f"pokecpu {hv2 + sym['O_POSY']:o} {thick_y * 256:o}",
                  f"pokecpu {hv2 + ACT:o} {5:o}",
                  f"pokecpu {hv2 + sym['U_AMOUNT']:o} {0:o}",
                  f"pokecpu {hv2 + sym['U_REFINE']:o} {0:o}"]
        for k in range(8):
            lines += ["run 25", pause, "run 2"]
            peek(f"hv2_a{k}", hv2 + sym["U_AMOUNT"])
            lines += [resume]
        lines += ["run 6000", pause, "run 2"]
        peek("hv2_amt", hv2 + sym["U_AMOUNT"])
        peek("hv2_tile", sym["MAP_ICON"] + thick_y * 64 + thick_x)
        lines += [resume]

        # ---- B (ФИКС) cancels the selection; C (SHIFT) held fast-scrolls ----
        lines += [f"pokecpu {sym['SELECTED']:o} {8:o}",
                  "keydown 107", "run 20", "keyup 107", "run 5"]
        peek("b_sel", sym["SELECTED"])
        lines += [f"pokecpu {sym['CUR_X']:o} {16:o}", "run 35",
                  "keydown 133", "run 25", "keyup 133", "run 5"]
        peek("c_norm", sym["CUR_X"])
        lines += [f"pokecpu {sym['CUR_X']:o} {16:o}", "run 10",
                  "keydown 105", "run 4", "keydown 133", "run 25",
                  "keyup 133", "run 4", "keyup 105", "run 5"]
        peek("c_fast", sym["CUR_X"])

        # ---- S3 regression: a south-west order must go down-left.  A
        # sign-extension bug (MOVB heading >=128 -> negative octant) once
        # sent units north; the east-only walk test never caught it. ----
        b9 = u + 9 * stride
        lines += [f"pokecpu {b9 + sym['O_POSX']:o} {10 * 256 + 128:o}",
                  f"pokecpu {b9 + sym['O_POSY']:o} {18 * 256 + 128:o}",
                  f"pokecpu {b9 + sym['O_FLAGS']:o} 7",
                  f"pokecpu {b9 + ACT:o} 7",
                  f"pokecpu {sym['SELECTED']:o} {9:o}",
                  f"pokecpu {sym['CUR_X']:o} {4 * 32 + 16:o}",
                  f"pokecpu {sym['CUR_Y']:o} {20 * 32 + 16:o}",
                  "run 30", "keydown 113", "run 20", "keyup 113",
                  "run 1500", pause, "run 2"]
        peek("sw_x", b9 + sym["O_POSX"]); peek("sw_y", b9 + sym["O_POSY"])
        lines.append(f"dumpcpu {sym['MAP_FOG']:o} 512 {td / 'fogSW.bin'}")
        lines += [resume]

        # ---- forced combat snapshot: a bullet + an explosion frame ----
        # run 40, not 10: the cursor jump scrolls the camera 2 rows, and a
        # scroll repaint pass (CPU unpack + PPU tile/sprite batches + line
        # table) takes ~16-20 vsyncs - the snapshot must catch a SETTLED
        # display, not a pass in flight.  The post-poke window below stays
        # short so the bullet/FX snapshot stays crisp.
        lines += [f"pokecpu {sym['CUR_X']:o} {4 * 32:o}",
                  f"pokecpu {sym['CUR_Y']:o} {18 * 32:o}",
                  f"pokecpu {sym['DL']:o} 1",
                  f"pokecpu {sym['DR']:o} 0",
                  "run 40", pause, "run 2"]
        bb = u + 18 * stride
        lines += [f"pokecpu {bb + sym['O_FLAGS']:o} 7",
                  f"pokecpu {bb + sym['O_TYPE']:o} {23:o}",
                  f"pokecpu {bb + sym['O_HOUSE']:o} 1",
                  f"pokecpu {bb + sym['O_POSX']:o} {3 * 256:o}",
                  f"pokecpu {bb + sym['O_POSY']:o} {18 * 256:o}",
                  f"pokecpu {bb + sym['O_HP']:o} 4",
                  f"pokecpu {bb + FD:o} {192 * 256:o}",    # firedel 0 | face W<<8
                  f"pokecpu {bb + sym['U_DESTX']:o} {2 * 256:o}",
                  f"pokecpu {bb + sym['U_DESTY']:o} {18 * 256:o}",
                  f"pokecpu {bb + sym['U_DIST']:o} {256:o}",
                  f"pokecpu {bb + sym['U_SPEED']:o} {12:o}",
                  f"pokecpu {bb + sym['U_SPDPT']:o} {255:o}",
                  f"pokecpu {bb + sym['U_ORIGIN']:o} {9:o}"]
        fp = sym["FX_POOL"]
        lines += [f"pokecpu {fp:o} {2 * 256:o}",
                  f"pokecpu {fp + 2:o} {18 * 256:o}",
                  f"pokecpu {fp + 4:o} 1",               # fx 0 seq
                  f"pokecpu {fp + 6:o} 0",               # step 0
                  f"pokecpu {fp + 8:o} {10:o}",
                  f"pokecpu {fp + 10:o} 3",
                  resume, "run 3", pause, "run 2"]
        shotC = td / "c.bmp"; lines.append(f"screenshot {shotC}")
        lines.append(f"dumpcpu {sym['MAP_FOG']:o} 512 {td / 'fogC.bin'}")
        lines.append(f"dumpcpu {sym['MAP_ICON']:o} 4096 {td / 'mapC.bin'}")
        scene("C", with_fx=True)

        # ---- S6 production: the ConYard builds Windtrap + Refinery + a dup ----
        # Cross-checked against tools/s6_model.py below.  The build menu opens
        # with A (FIRE) over the idle player ConYard and A confirms the selected
        # item; the countdown pays the ITEM's rate and at completion (state 2)
        # the building WAITS for a manual placement: the cursor is moved to a
        # pre-chosen valid anchor and A places it there (FILL_STRUCT).  Kill
        # every unit (no occupancy), reset the structure pool, revive the
        # ConYard idle at (8,19) (2x2), and seed the house.
        st0 = sym["STRUCTS"]
        h1 = sym["HOUSES"] + sym["H_STRIDE"]
        for i in range(NU):                        # no unit occupancy
            poke(u + i * stride + sym["O_FLAGS"], 0)
        for i in range(sym["MAX_STRUCT"]):         # reset the structure pool
            poke(st0 + i * sym["S_STRIDE"] + sym["O_FLAGS"], 0)
        poke(st0 + sym["O_FLAGS"], 3)              # revive the ConYard
        poke(st0 + sym["O_TYPE"], 8)
        poke(st0 + sym["O_HOUSE"], 1)
        poke(st0 + sym["O_POSX"], 8 * 256)
        poke(st0 + sym["O_POSY"], 19 * 256)
        poke(st0 + sym["O_HP"], 800)
        poke(st0 + sym["S_STATE"], 0)
        poke(st0 + sym["S_OBJTYPE"], 0o177777)     # -1: nothing queued
        poke(h1 + sym["H_BUILT"], 0o400)           # bit 8: the ConYard
        poke(h1 + sym["H_CREDITS"], 1000)
        poke(sym["PROD_CLK"], 0)
        poke(sym["MENU_OPEN"], 0)                  # clean menu / ghost state
        poke(sym["GHOST_ON"], 0)
        poke(h1 + sym["H_STORAGE"], 0)             # verify STORAGE_RECOUNT sets it
        # the model's anchor-validity input: the machine's real MAP_ICON now
        lines.append(f"dumpcpu {sym['MAP_ICON']:o} 4096 {td / 's6_pre.bin'}")
        # The cursor is in PIXELS (cell = CUR>>5): the yard cell (8,19) is
        # (256,608).  Placement anchors (cells) - all landscape 5, mutually
        # disjoint and connected to the player's base: Windtrap (10,19) next
        # to ConYard (8..9,19..20), Refinery (8,21) below ConYard+Windtrap,
        # dup Windtrap (6,21) touching ConYard+Refinery.
        YX, YZ = 8 * 32, 19 * 32
        A1, A2, A3 = (10 * 32, 19 * 32), (8 * 32, 21 * 32), (6 * 32, 21 * 32)

        def cursor(x, y):
            return f"pokecpu {sym['CUR_X']:o} {x:o}", f"pokecpu {sym['CUR_Y']:o} {y:o}"

        # build 1 (Windtrap, item 0): A opens playfield modal, snapshot modal +
        # intact bottom status bar, then A confirms and waits for state 2.
        cx, cy = cursor(YX, YZ)
        lines += [resume, cx, cy, "run 40",
                  "keydown 113", "run 20", "keyup 113",     # A: open modal (ov_menu 4-blk load)
                  "run 40", pause, "run 2"]
        peek("md_open", sym["MENU_OPEN"])
        peek("md_col0", sym["MD_COL0"])
        shotModal = td / "modal.bmp"; lines.append(f"screenshot {shotModal}")
        lines += [resume, "run 5",
                  "keydown 113", "run 20", "keyup 113",     # A: confirm (+ RESTORE_ARENA_4)
                  "run 920"]                                # countdown -> state 2

        # --- strict placement rejections + green/red area cursor checks ---
        # 1) Disconnected from base: (13,21) is rock & empty, but does not
        #    touch ConYard (8..9,19..20) -> PL_MASK==0 (all red), FIRE rejected.
        cx, cy = cursor(13 * 32, 21 * 32)
        lines += [cx, cy, "run 40", pause, "run 2"]
        peek("pl_disc_kind", sym["CUR_KIND"])
        peek("pl_disc_mask", sym["PL_MASK"])
        peek("pl_disc_cx", sym["CAM_X"]); peek("pl_disc_cy", sym["CAM_Y"])
        shotP_bad = td / "p_bad.bmp"; lines.append(f"screenshot {shotP_bad}")
        lines += [resume, "keydown 113", "run 20", "keyup 113", "run 55", pause, "run 2"]
        peek("pl_disc_st", st0 + sym["S_STATE"])
        peek("pl_disc_go", sym["GHOST_ON"])
        # 2) Overlapping ConYard: (9,19) overlaps right column of ConYard ->
        #    PL_MASK==0b1010 (10), FIRE rejected.
        cx, cy = cursor(9 * 32, 19 * 32)
        lines += [resume, cx, cy, "run 15", pause, "run 2"]
        peek("pl_ovl_mask", sym["PL_MASK"])
        lines += [resume, "keydown 113", "run 20", "keyup 113", "run 55", pause, "run 2"]
        peek("pl_ovl_st", st0 + sym["S_STATE"])
        # 3) Player unit standing on (10,19) (top-left of A1): PL_MASK==0b1110
        #    (14), FIRE rejected; remove unit -> PL_MASK==0b1111 (15, valid),
        #    area cursor turns yellow/olive, FIRE places Windtrap at A1!
        u0 = u
        poke(u0 + sym["O_FLAGS"], 7)
        poke(u0 + sym["O_TYPE"], 4)                # Soldier
        poke(u0 + sym["O_HOUSE"], 1)               # player
        poke(u0 + sym["O_POSX"], 10 * 256)
        poke(u0 + sym["O_POSY"], 19 * 256)
        poke(u0 + ACT, 7)                          # ACT_STOP
        poke(u0 + sym["U_DESTX"], 0); poke(u0 + sym["U_DESTY"], 0); poke(u0 + sym["U_SPEED"], 0)
        poke(u0 + sym["U_ROUTEI"], 0)              # clears U_ROUTEI & U_ROUTEN
        cx, cy = cursor(*A1)
        lines += [resume, cx, cy, "run 15", pause, "run 2"]
        peek("pl_unit_mask", sym["PL_MASK"])
        lines += [resume, "keydown 113", "run 20", "keyup 113", "run 55", pause, "run 2"]
        peek("pl_unit_st", st0 + sym["S_STATE"])
        # Clear blocking unit -> all 4 cells valid, screenshot valid cursor
        poke(u0 + sym["O_FLAGS"], 0)
        lines += [resume, "run 15", pause, "run 2"]
        peek("pl_ok_mask", sym["PL_MASK"])
        peek("pl_ok_cx", sym["CAM_X"]); peek("pl_ok_cy", sym["CAM_Y"])
        shotP_ok = td / "p_ok.bmp"; lines.append(f"screenshot {shotP_ok}")
        # Now place Windtrap at A1
        lines += [resume, "keydown 113", "run 20", "keyup 113", "run 55",
                  pause, "run 2"]
        b1 = st0 + sym["S_STRIDE"]
        peek("s6_1fl", b1 + sym["O_FLAGS"]); peek("s6_1ty", b1 + sym["O_TYPE"])
        peek("s6_1ho", b1 + sym["O_HOUSE"]); peek("s6_1x", b1 + sym["O_POSX"])
        peek("s6_1y", b1 + sym["O_POSY"]); peek("s6_1hp", b1 + sym["O_HP"])
        peek("s6_1st", b1 + sym["S_STATE"])
        peek("s6_yst", st0 + sym["S_STATE"])       # the yard is idle again
        peek("s6_hb1", h1 + sym["H_BUILT"]); peek("s6_cr1", h1 + sym["H_CREDITS"])
        # build 2 (Refinery, item 1): A opens, DOWN steps to the Refinery,
        # A confirms; 20 build ticks; cursor to A2; A places (the Refinery
        # delivers a Harvester via HOUSE_ENSURE and STORAGE_RECOUNT sets
        # H_STORAGE = 1005).
        cx, cy = cursor(YX, YZ)
        lines += [resume, cx, cy, "run 40",
                  "keydown 113", "run 20", "keyup 113",     # A: open (ov_menu load)
                  "run 40", "keydown 134", "run 20", "keyup 134",  # DOWN: Refinery
                  "run 5", "keydown 113", "run 20", "keyup 113"]   # A: confirm
        cx, cy = cursor(*A2)
        lines += [cx, cy, "run 1520",                       # 20 build ticks
                  "keydown 113", "run 20", "keyup 113", "run 8",   # A: place at A2 (Phase 3 resident, 0 disk I/O)
                  pause, "run 2"]
        b2 = st0 + 2 * sym["S_STRIDE"]
        peek("s6_2fl", b2 + sym["O_FLAGS"]); peek("s6_2ty", b2 + sym["O_TYPE"])
        peek("s6_2x", b2 + sym["O_POSX"]); peek("s6_2y", b2 + sym["O_POSY"])
        peek("s6_2hp", b2 + sym["O_HP"])
        peek("s6_hb2", h1 + sym["H_BUILT"]); peek("s6_cr2", h1 + sym["H_CREDITS"])
        peek("s6_2stor", h1 + sym["H_STORAGE"])    # STORAGE_RECOUNT -> 1005!
        lines.append(f"dumpcpu {sym['MAP_FOG']:o} 512 {td / 'fogRef.bin'}")
        # Carryall delivery check (cartridge-faithful UF_SCEN delivery):
        # placing Refinery spawned hidden Harvester (slot 0) + loaded UF_SCEN
        # Carryall (slot 1) at nearest map edge (west edge x=0).  Watch it
        # fly in, drop the Harvester at park square, and fly off the map!
        u_hv0 = u + 0 * stride
        u_ca1 = u + 1 * stride
        peek("cd_hv_fl0", u_hv0 + sym["O_FLAGS"])
        peek("cd_hv_ty0", u_hv0 + sym["O_TYPE"])
        peek("cd_ca_fl0", u_ca1 + sym["O_FLAGS"])
        peek("cd_ca_ty0", u_ca1 + sym["O_TYPE"])
        peek("cd_ca_ld0", u_ca1 + sym["U_REFINE"])
        peek("cd_ca_st0", u_ca1 + sym["U_AMOUNT"])
        peek("cd_ca_x0", u_ca1 + sym["O_POSX"])
        # Fly ~450 vsyncs: Carryall drops Harvester and leaves west edge
        lines += [resume, "run 180", pause, "run 2"]
        peek("cd_hv_fl1", u_hv0 + sym["O_FLAGS"])
        peek("cd_ca_ld1", u_ca1 + sym["U_REFINE"])
        peek("cd_ca_st1", u_ca1 + sym["U_AMOUNT"])
        lines += [resume, "run 350", pause, "run 2"]
        peek("cd_hv_fl2", u_hv0 + sym["O_FLAGS"])
        peek("cd_ca_fl2", u_ca1 + sym["O_FLAGS"])
        # Live refine test on the newly-built Refinery WITHOUT poking H_STORAGE:
        # dock a Harvester with amount=10 into b2 at H_CREDITS=300 -> must
        # refine +70 credits to 370!
        for i in range(NU):
            poke(u + i * stride + sym["O_FLAGS"], 0)
        hv_live = u + 17 * stride
        poke(hv_live + sym["O_FLAGS"], 0o13)       # used + alloc + docked
        poke(hv_live + sym["O_TYPE"], 16)          # Harvester
        poke(hv_live + sym["O_HOUSE"], 1)
        poke(hv_live + sym["O_POSX"], 8 * 256)
        poke(hv_live + sym["O_POSY"], 21 * 256)
        poke(hv_live + sym["U_AMOUNT"], 10)
        poke(b2 + sym["O_HP"], 900)                # full-HP refine rate check (placed on bare rock -> 450 HP)
        poke(b2 + sym["S_STATE"], 2)               # docked
        poke(b2 + sym["O_TYPE"], 12 | (18 << 8))   # type 12 | linked slot 17+1
        lines += [resume, "run 260", pause, "run 2"]
        peek("s5_live_cr", h1 + sym["H_CREDITS"])
        peek("s5_live_amt", hv_live + sym["U_AMOUNT"])
        poke(b2 + sym["S_STATE"], 0)
        poke(b2 + sym["O_TYPE"], 12)               # clear S_LINKED
        # Owner knob placement + exclusion check: b2 is a 3x2 Refinery at
        # (8,21) -> round Atreides orb must sit in the bottom-left quarter of
        # (8,22); poke a dummy Slab (type 0) in free slot 3 at (6,21) -> must
        # draw NO knob.  Clear slot 3 immediately afterwards so build 3 works.
        b_sl = st0 + 3 * sym["S_STRIDE"]
        poke(b_sl + sym["O_FLAGS"], 3)
        poke(b_sl + sym["O_TYPE"], 0)              # Slab (no knob)
        poke(b_sl + sym["O_HOUSE"], 1)
        poke(b_sl + sym["O_POSX"], 6 * 256)
        poke(b_sl + sym["O_POSY"], 21 * 256)
        lines += [resume, "run 15", pause, "run 2"]
        peek("kn_cx", sym["CAM_X"]); peek("kn_cy", sym["CAM_Y"])
        shotKnob = td / "knob.bmp"; lines.append(f"screenshot {shotKnob}")
        poke(b_sl + sym["O_FLAGS"], 0)
        # build 3 (a duplicate Windtrap) with 25 credits: the 1st build tick
        # pays 25 (credits 0), the 2nd goes onHold (0 credits, paying slice),
        # freezes; the poke resumes it ($00C3A8) - the onHold round trip.
        # The Refinery delivery (HOUSE_ENSURE) allocated a Harvester that the
        # job loop walks onto spice and depletes (MAP_ICON landscape 9->8->0).
        # The grid check below compares the model's stamp-only prediction, so
        # kill the delivered Harvester before it mutates the map: it cannot
        # reach spice in the few vsyncs since placement, and build 3 is a
        # Windtrap, so no further delivery happens.
        for i in range(NU):
            poke(u + i * stride + sym["O_FLAGS"], 0)
        poke(h1 + sym["H_CREDITS"], 25)
        poke(sym["PROD_CLK"], 0)
        cx, cy = cursor(YX, YZ)
        lines += [resume, cx, cy, "run 40"]   # camera-jump repaint settles first
        lines += ["keydown 113", "run 20", "keyup 113"]        # A: open
        lines += ["run 40"]
        lines += ["keydown 113", "run 20", "keyup 113"]        # A: confirm
        lines += ["run 25"]
        lines += ["run 200", pause, "run 2"]
        peek("s6_3hold", st0 + sym["S_FLAGS2"])    # the yard is onHold
        peek("s6_3cd", st0 + sym["S_COUNTDN"])     # frozen at 2816
        poke(h1 + sym["H_CREDITS"], 300)
        cx, cy = cursor(*A3)
        lines += [resume, cx, cy, "run 900",               # countdown + settle
                  "keydown 113", "run 20", "keyup 113", "run 90",  # A: place at A3 (OVA 4+4 blk)
                  pause, "run 2"]
        b3 = st0 + 3 * sym["S_STRIDE"]
        peek("s6_3fl", b3 + sym["O_FLAGS"]); peek("s6_3ty", b3 + sym["O_TYPE"])
        peek("s6_3x", b3 + sym["O_POSX"]); peek("s6_3y", b3 + sym["O_POSY"])
        peek("s6_3hp", b3 + sym["O_HP"])
        peek("s6_cr3", h1 + sym["H_CREDITS"])
        lines.append(f"dumpcpu {sym['MAP_ICON']:o} 4096 {td / 's6_post.bin'}")

        # ---- Mission 1 Concrete 2x2 (Slab4) build, Slab-on-Slab reject & connectivity ----
        # Item 2 in M1 ConYard is Slab4 (type 1, 2x2, Mega Drive rule).  Build & place
        # Slab4 #1 at (11,22) (paves (11..12,22..23), touching Refinery at (8..10,21..22)),
        # then start Slab4 #2: hovering (11,22) must reject Slab-on-Slab (PL_MASK==0),
        # while hovering (13,22) (touches ONLY Slab4 #1, no structure!) must accept
        # (PL_MASK==0xF) and place Slab4 #2!
        poke(h1 + sym["H_CREDITS"], 500)
        poke(sym["PROD_CLK"], 0)
        cx, cy = cursor(YX, YZ)
        lines += [resume, cx, cy, "run 30",
                  "keydown 113", "run 20", "keyup 113", "run 65",   # A: open
                  "keydown 134", "run 20", "keyup 134", "run 5",    # DOWN: Refinery
                  "keydown 134", "run 20", "keyup 134", "run 5",    # DOWN: Slab4
                  "keydown 113", "run 20", "keyup 113",             # A: confirm Slab4
                  "run 380", pause, "run 6"]
        peek("sl_gty", sym["GHOST_TYPE"])
        peek("sl_st1", st0 + sym["S_STATE"])
        cx, cy = cursor(11 * 32, 22 * 32)
        lines += [resume, cx, cy, "run 45",                         # camera-jump repaint settles first
                  "keydown 113", "run 20", "keyup 113", "run 115",  # A: place Slab4 #1
                  pause, "run 6"]
        peek("sl_ic", sym["MIS_SLAB_IC"])
        peek("sl_w1", sym["MAP_ICON"] + 22 * 64 + 10)               # high byte = (11,22)
        # Start Slab4 #2 -> check Slab-on-Slab at (11,22) & Slab-connected at (13,22)
        cx, cy = cursor(YX, YZ)
        lines += [resume, cx, cy, "run 45",
                  "keydown 113", "run 20", "keyup 113", "run 95",
                  "keydown 134", "run 20", "keyup 134", "run 5",
                  "keydown 134", "run 20", "keyup 134", "run 5",
                  "keydown 113", "run 20", "keyup 113",
                  "run 380"]
        cx, cy = cursor(11 * 32, 22 * 32)
        lines += [cx, cy, "run 45", pause, "run 6"]
        peek("sl_dup_m", sym["PL_MASK"])                            # must be 0!
        cx, cy = cursor(13 * 32, 22 * 32)
        lines += [resume, cx, cy, "run 25", pause, "run 6"]
        peek("sl_fog_m", sym["PL_MASK"])                            # (14,23) under fog -> still 0xF (slabs ignore fog)
        # Building (Windtrap=9) over the SAME fogged (14,23) cell MUST reject fogged bit 3!
        poke(sym["GHOST_TYPE"], 9)
        lines += [resume, "run 16", pause, "run 4"]
        peek("sl_bfog_m", sym["PL_MASK"])                           # bit 3 (14,23 fog) must be 0!
        poke(sym["GHOST_TYPE"], 1)
        poke(sym["MAP_FOG"] + 23 * 8 + 0, 0xFFFF)                   # unveil row 23 (0..15)
        lines += [resume, "run 16", pause, "run 4"]
        peek("sl_con_m", sym["PL_MASK"])                            # now unveiled -> 0xF!
        lines += [resume, "keydown 113", "run 20", "keyup 113", "run 115", # A: place Slab4 #2
                  pause, "run 6"]
        peek("sl_w2", sym["MAP_ICON"] + 22 * 64 + 12)               # high byte = (13,22)

        # ---- 2-step placement exit (waiting READY), READY badge, Mode B modal Place/Cancel ----
        poke(h1 + sym["H_CREDITS"], 500)
        poke(sym["PROD_CLK"], 0)
        cx, cy = cursor(YX + 16, YZ + 16)
        lines += [resume, cx, cy, "run 45",                         # camera-jump repaint settles first
                  "keydown 113", "run 20", "keyup 113", "run 40",   # A: open ov_menu modal
                  "keydown 113", "run 20", "keyup 113", "run 920",  # A: build Windtrap -> READY
                  pause, "run 2"]
        peek("pc_g1", sym["GHOST_ON"])
        peek("pc_s1", st0 + sym["S_STATE"])
        peek("pc_cr1", h1 + sym["H_CREDITS"])
        # Press B while cursor is away from ConYard -> exits placement, stays waiting (S_STATE==2)
        # Capture READY badge on unobstructed ConYard!
        cx, cy = cursor(6 * 32 + 16, 19 * 32 + 16)
        lines += [resume, cx, cy, "run 40",
                  "keydown 107", "run 20", "keyup 107", "run 25",
                  pause, "run 4"]
        peek("pc_g2", sym["GHOST_ON"])
        peek("pc_s2", st0 + sym["S_STATE"])
        peek("pc_cr2", h1 + sym["H_CREDITS"])
        peek("pc_rcx", sym["CAM_X"]); peek("pc_rcy", sym["CAM_Y"])
        shotReady = td / "ready.bmp"; lines.append(f"screenshot {shotReady}")
        # Hover waiting ConYard -> HOV_FL == 2 (READY), then press A -> opens Mode B modal!
        cx, cy = cursor(YX + 16, YZ + 16)
        lines += [resume, cx, cy, "run 30", pause, "run 2"]
        peek("pc_hov_fl", sym["HOV_FL"])
        lines += [resume, "keydown 113", "run 20", "keyup 113", "run 45",
                  pause, "run 4"]
        peek("pc_g3", sym["GHOST_ON"])
        peek("pc_s3", st0 + sym["S_STATE"])
        peek("pc_m3", sym["MENU_OPEN"])
        peek("pc_mcol0", sym["MD_COL0"])
        shotReadyMod = td / "ready_mod.bmp"; lines.append(f"screenshot {shotReadyMod}")
        # Press A on row 0 (PLACE WINDTRAP) -> restores arena & enters placement (GHOST_ON==1)!
        lines += [resume, "keydown 113", "run 20", "keyup 113", "run 45",
                  pause, "run 2"]
        peek("pc_g3b", sym["GHOST_ON"])
        peek("pc_s3b", st0 + sym["S_STATE"])
        peek("pc_m3b", sym["MENU_OPEN"])
        # Press B (exit placement), A (open Mode B modal), DOWN (CANCEL WINDTRAP), A -> 100% refund!
        lines += [resume,
                  "keydown 107", "run 20", "keyup 107", "run 15",
                  "keydown 113", "run 20", "keyup 113", "run 45",
                  "keydown 134", "run 15", "keyup 134", "run 10",
                  "keydown 113", "run 20", "keyup 113", "run 50",
                  pause, "run 4"]
        peek("pc_g4", sym["GHOST_ON"])
        peek("pc_s4", st0 + sym["S_STATE"])
        peek("pc_m4", sym["MENU_OPEN"])
        peek("pc_cr4", h1 + sym["H_CREDITS"])
        # Move cursor away to verify READY badge was cleanly erased from ConYard!
        cx, cy = cursor(6 * 32 + 16, 19 * 32 + 16)
        lines += [resume, cx, cy, "run 25", pause, "run 4"]
        peek("pc_ccx", sym["CAM_X"]); peek("pc_ccy", sym["CAM_Y"])
        shotReadyClr = td / "ready_clr.bmp"; lines.append(f"screenshot {shotReadyClr}")

        # ---- Status-bar hover health display (HU_HOVER: struct, dmg, unit, fog) ----
        # 1) Hover healthy ConYard (8,19) -> white name + yellow 800/800 on bar row 2
        poke(sym["PWR_CLK"], 0)
        cx, cy = cursor(8 * 32 + 16, 19 * 32 + 16)
        lines += [resume, cx, cy, "run 35", pause, "run 2"]
        peek("hv_s_obj", sym["HOV_OBJ"])
        peek("hv_s_hp", sym["HOV_HP"])
        peek("hv_s_max", sym["HOV_MAX"])
        shotHovOk = td / "hov_ok.bmp"; lines.append(f"screenshot {shotHovOk}")
        # 2) Damage ConYard to 200/800 (<50%) -> red HP readout on bar row 2
        poke(st0 + sym["O_HP"], 200)
        lines += [resume, "run 45", pause, "run 2"]
        peek("hv_d_hp", sym["HOV_HP"])
        shotHovDmg = td / "hov_dmg.bmp"; lines.append(f"screenshot {shotHovDmg}")
        poke(st0 + sym["O_HP"], 800)
        # 3) Hover visible player Soldier at (10,18) -> HOV_OBJ == u, 20/20
        u_h0 = u + 0 * stride
        poke(u_h0 + sym["O_FLAGS"], 7); poke(u_h0 + sym["O_TYPE"], 4)
        poke(u_h0 + sym["O_HOUSE"], 1); poke(u_h0 + sym["O_HP"], 20)
        poke(u_h0 + sym["O_POSX"], 10 * 256); poke(u_h0 + sym["O_POSY"], 18 * 256)
        poke(u_h0 + ACT, 7); poke(u_h0 + sym["U_DESTX"], 0); poke(u_h0 + sym["U_DESTY"], 0); poke(u_h0 + sym["U_SPEED"], 0)
        cx, cy = cursor(10 * 32, 18 * 32)
        lines += [resume, cx, cy, "run 25", pause, "run 2"]
        peek("hv_u_obj", sym["HOV_OBJ"])
        peek("hv_u_hp", sym["HOV_HP"])
        peek("hv_u_max", sym["HOV_MAX"])
        # 3b) Centered cursor hitbox: (-8,-8) hits u_h0, (+16,0) & (+24,+24) miss!
        cx, cy = cursor(10 * 32 - 8, 18 * 32 - 8)
        lines += [resume, cx, cy, "run 25", pause, "run 2"]
        peek("hv_um8", sym["HOV_OBJ"])
        cx, cy = cursor(10 * 32 + 16, 18 * 32)
        lines += [resume, cx, cy, "run 25", pause, "run 2"]
        peek("hv_up16", sym["HOV_OBJ"])
        cx, cy = cursor(10 * 32 + 24, 18 * 32 + 24)
        lines += [resume, cx, cy, "run 25", pause, "run 2"]
        peek("hv_up24", sym["HOV_OBJ"])
        # 3c) Hover Harvester at (10,18) with load 42% -> HOV_FL == 0o1000 | 42
        poke(u_h0 + sym["O_TYPE"], 16); poke(u_h0 + sym["O_HP"], 150)
        poke(u_h0 + sym["U_AMOUNT"], 42); poke(u_h0 + sym["U_REFINE"], 0)
        poke(sym["HARV_CLK"], 0)
        cx, cy = cursor(10 * 32, 18 * 32)
        lines += [resume, cx, cy, "run 25", pause, "run 2"]
        peek("hv_h_fl", sym["HOV_FL"])
        poke(u_h0 + sym["O_TYPE"], 4); poke(u_h0 + sym["O_HP"], 20)
        poke(u_h0 + sym["U_AMOUNT"], 0)
        # 4) Hover fogged cell (0,0) with hidden enemy Soldier -> HOV_OBJ == 0!
        u_h1 = u + 1 * stride
        poke(u_h1 + sym["O_FLAGS"], 7); poke(u_h1 + sym["O_TYPE"], 4)
        poke(u_h1 + sym["O_HOUSE"], 2); poke(u_h1 + sym["O_HP"], 20)
        poke(u_h1 + sym["O_POSX"], 0); poke(u_h1 + sym["O_POSY"], 0)
        poke(u_h1 + ACT, 7); poke(u_h1 + sym["U_SPEED"], 0)
        cx, cy = cursor(0, 0)
        lines += [resume, cx, cy, "run 25", pause, "run 2"]
        peek("hv_f_obj", sym["HOV_OBJ"])

        # ---- Dead SELECTED clear + Destroyed Refinery cleanup (GHOST/Harv/H_BUILT) ----
        # Kill selected player Soldier (slot 0) via Ordos Soldier (slot 1) -> SELECTED == -1
        poke(sym["PWR_CLK"], 0)
        poke(u_h0 + sym["O_POSX"], 12 * 256 + 128); poke(u_h0 + sym["O_POSY"], 18 * 256 + 128)
        poke(u_h0 + sym["O_HP"], 1); poke(u_h0 + ACT, 7)
        poke(u_h1 + sym["O_POSX"], 13 * 256 + 128); poke(u_h1 + sym["O_POSY"], 18 * 256 + 128)
        poke(u_h1 + sym["O_HP"], 60); poke(u_h1 + ACT, 0)
        poke(u_h1 + sym["U_TARGATK"], 1); poke(u_h1 + FD, 192 * 256)
        poke(sym["SELECTED"], 0); poke(sym["CB_CLK"], 4)
        lines += [resume, "run 45", pause, "run 2"]
        peek("cl_u0fl", u_h0 + sym["O_FLAGS"])
        peek("cl_sel", sym["SELECTED"])
        # Dock Harvester (slot 2) in Refinery b2 (slot 2), set GHOST_ON on b2,
        # let Ordos Soldier destroy b2 -> GHOST_ON=0, Harvester ejected, H_BUILT cleared!
        u_h2 = u + 2 * stride
        poke(u_h2 + sym["O_FLAGS"], 0o13); poke(u_h2 + sym["O_TYPE"], 16)
        poke(u_h2 + sym["O_HOUSE"], 1); poke(u_h2 + sym["O_HP"], 150)
        poke(u_h2 + sym["O_POSX"], 8 * 256); poke(u_h2 + sym["O_POSY"], 21 * 256)
        poke(u_h2 + sym["U_REFINE"], b2); poke(u_h2 + ACT, 7)
        poke(b2 + sym["S_STATE"], 2); poke(b2 + sym["O_TYPE"], 12 | (3 << 8))
        poke(b2 + sym["O_HP"], 1)
        poke(sym["GHOST_ON"], 1); poke(sym["PC_YD"], b2)
        poke(u_h1 + sym["O_POSX"], 9 * 256); poke(u_h1 + sym["O_POSY"], 23 * 256)
        poke(u_h1 + sym["U_SPEED"], 0); poke(u_h1 + sym["U_ROUTEI"], 0)
        poke(u_h1 + ACT, 0); poke(u_h1 + sym["U_TARGATK"], 0x8000 | 3)
        poke(u_h1 + FD, 0); poke(sym["CB_CLK"], 4)
        lines += [resume, "run 90", pause, "run 2"]
        peek("cl_b2fl", b2 + sym["O_FLAGS"])
        peek("cl_gh", sym["GHOST_ON"])
        peek("cl_hvfl", u_h2 + sym["O_FLAGS"])
        peek("cl_hvrf", u_h2 + sym["U_REFINE"])
        peek("cl_hb", h1 + sym["H_BUILT"])
        poke(sym["GHOST_ON"], 0); poke(sym["PC_YD"], 0)
        lines += [resume]

        # ---- HUD credits counter (S10 ui_draw_credits; hud_model check) ----
        poke(sym["END_CLK"], 0o140000)
        # HUD_UPDATE runs every pass and paints the player's credits into the
        # status-bar field (row 12, col 1; 6 byte columns x 8 rows, white).
        # Freeze the economy (units are already dead from S6; idle the ConYard
        # so no build pays and no harvester refines) so credits stay constant,
        # then drive the roll from known states and cross-check the fixed
        # points and the bar bytes against tools/hud_model.py.
        lines += [pause, "run 2"]
        for i in range(NU):
            poke(u + i * stride + sym["O_FLAGS"], 0)
        poke(st0 + sym["S_OBJTYPE"], 0o177777)      # -1: the yard builds nothing
        HUDV, HUDS = sym["HUD_VAL"], sym["HUD_STEP"]
        BAR0 = sym["BAR_BASE"] + 12 * 40 + 1        # field cell (0,0) video addr

        # H1: cold roll-up 0 -> 25; converges to the fixed point (25, 0).
        poke(h1 + sym["H_CREDITS"], 25)
        poke(HUDV, 0); poke(HUDS, 0)
        lines += [resume, "run 600", pause, "run 2"]
        peek("hud_v1", HUDV); peek("hud_s1", HUDS)
        lines += [f"dump 1 {BAR0:o} 286 {td / 'hud_a1.bin'}",
                  f"dump 2 {BAR0:o} 286 {td / 'hud_a2.bin'}"]

        # H2: roll-DOWN 100 -> 0 (the negative-step path, landing on value 0).
        poke(h1 + sym["H_CREDITS"], 0)
        poke(HUDV, 100); poke(HUDS, 0)
        lines += [resume, "run 600", pause, "run 2"]
        peek("hud_v2", HUDV); peek("hud_s2", HUDS)

        # H3: roll-up 25 -> 3000.  Catch it mid-motion (the model window over
        # the FRAME_CNT delta), then settle to (3000, 0) and check the pixels.
        poke(sym["PWR_CLK"], 0)                    # prevent 900-tick storage clamp mid-roll
        poke(h1 + sym["H_CREDITS"], 3000)
        poke(HUDV, 25); poke(HUDS, 0)
        lines += [resume]
        peek("hud_ma", sym["FRAME_CNT"])
        lines += ["run 40", pause]
        peek("hud_mb", sym["FRAME_CNT"])
        peek("hud_mv", HUDV); peek("hud_ms", HUDS)
        lines += [resume, "run 600", pause, "run 2"]
        peek("hud_v3", HUDV); peek("hud_s3", HUDS)
        lines += [f"dump 1 {BAR0:o} 286 {td / 'hud_b1.bin'}",
                  f"dump 2 {BAR0:o} 286 {td / 'hud_b2.bin'}"]

        # ---- S3 long-range (>16 squares) automatic route re-planning ----
        # Trike (slot 9) at (4,17) ordered to (25,17) = 21 squares East
        # (exceeds PF_ROOM=16; must re-plan seamlessly and reach (25,17)).
        for i in range(NU):
            poke(u + i * stride + sym["O_FLAGS"], 0)
        poke(b9 + sym["O_FLAGS"], 7)
        poke(b9 + sym["O_TYPE"], 13)               # Trike
        poke(b9 + sym["O_HOUSE"], 1)
        poke(b9 + sym["O_HP"], 100)
        poke(b9 + sym["O_POSX"], 4 * 256 + 128)
        poke(b9 + sym["O_POSY"], 17 * 256 + 128)
        poke(b9 + ACT, 7)                          # ACT_STOP
        poke(b9 + sym["U_TARGATK"], 0)
        poke(b9 + sym["U_DESTX"], 0); poke(b9 + sym["U_DESTY"], 0); poke(b9 + sym["U_SPEED"], 0)
        poke(sym["SELECTED"], 9)
        cx, cy = cursor(25 * 32 + 16, 17 * 32 + 16)
        lines += [resume, cx, cy, "run 10",
                  "keydown 113", "run 20", "keyup 113",
                  "run 1200", pause, "run 2"]
        peek("lr_x", b9 + sym["O_POSX"]); peek("lr_y", b9 + sym["O_POSY"])

        # ---- Ground-unit collision: Harvester detour, occupied-goal stop & spice spread ----
        for i in range(NU):
            poke(u + i * stride + sym["O_FLAGS"], 0)
        for i in range(sym["MAX_STRUCT"]):
            poke(st0 + i * sym["S_STRIDE"] + sym["O_FLAGS"], 0)
        uc0, uc1 = u + 0 * stride, u + 1 * stride
        # Stationary blocking Trike at (7,17) + moving Trike at (5,17) ordered to (9,17)
        for rec, ty, sx, sy in ((uc0, 13, 7, 17), (uc1, 13, 5, 17)):
            poke(rec + sym["O_FLAGS"], 7); poke(rec + sym["O_TYPE"], ty)
            poke(rec + sym["O_HOUSE"], 1); poke(rec + sym["O_HP"], 100)
            poke(rec + sym["O_POSX"], sx * 256 + 128); poke(rec + sym["O_POSY"], sy * 256 + 128)
            poke(rec + ACT, 7); poke(rec + sym["U_TARGATK"], 0)
            poke(rec + sym["U_DESTX"], 0); poke(rec + sym["U_DESTY"], 0); poke(rec + sym["U_SPEED"], 0)
            poke(rec + sym["U_ROUTEI"], 0)
            poke(rec + sym["U_AMOUNT"], 0); poke(rec + sym["U_REFINE"], 0)
        poke(sym["SELECTED"], 1)
        cx, cy = cursor(9 * 32 + 16, 17 * 32 + 16)
        lines += [resume, cx, cy, "run 40",
                  "keydown 113", "run 20", "keyup 113"]
        UC_POLLS = 14
        for k in range(UC_POLLS):
            lines += ["run 35"]
            peek(f"uc_x{k}", uc1 + sym["O_POSX"])
            peek(f"uc_y{k}", uc1 + sym["O_POSY"])
        lines += [pause, "run 2"]
        peek("uc_arr_x", uc1 + sym["O_POSX"]); peek("uc_arr_y", uc1 + sym["O_POSY"])
        # Order uc1 to (7,17) while empty, then move uc0 onto (7,17) mid-transit:
        # START_STEP's live UNIT_OCC check must stop uc1 adjacent (never overlap!)
        poke(uc0 + sym["O_POSX"], 7 * 256 + 128); poke(uc0 + sym["O_POSY"], 15 * 256 + 128)
        poke(sym["SELECTED"], 1)
        cx, cy = cursor(7 * 32 + 16, 17 * 32 + 16)
        lines += [resume, cx, cy, "run 40",
                  "keydown 113", "run 15", "keyup 113",
                  pause, "run 2"]
        # Now uc0 steps onto (7,17) while uc1 is en route to goal (7,17)
        poke(uc0 + sym["O_POSX"], 7 * 256 + 128); poke(uc0 + sym["O_POSY"], 17 * 256 + 128)
        lines += [resume, "run 400", pause, "run 2"]
        peek("uc_occ_x", uc1 + sym["O_POSX"]); peek("uc_occ_y", uc1 + sym["O_POSY"])
        peek("uc_blk_x", uc0 + sym["O_POSX"]); peek("uc_blk_y", uc0 + sym["O_POSY"])
        # Two Harvesters searching spice from (5,18) & (6,18) must pick distinct squares
        for rec, sx, sy in ((uc0, 5, 18), (uc1, 6, 18)):
            poke(rec + sym["O_FLAGS"], 7); poke(rec + sym["O_TYPE"], 16)
            poke(rec + sym["O_HOUSE"], 1); poke(rec + sym["O_HP"], 150)
            poke(rec + sym["O_POSX"], sx * 256); poke(rec + sym["O_POSY"], sy * 256)
            poke(rec + ACT, 7); poke(rec + sym["U_TARGATK"], 0)
            poke(rec + sym["U_DESTX"], 0); poke(rec + sym["U_DESTY"], 0); poke(rec + sym["U_SPEED"], 0)
            poke(rec + sym["U_ROUTEI"], 0)
            poke(rec + sym["U_AMOUNT"], 0); poke(rec + sym["U_REFINE"], 0)
        poke(sym["SELECTED"], 65535)
        lines += [resume, "run 800", pause, "run 2"]
        peek("hs_x0", uc0 + sym["O_POSX"]); peek("hs_y0", uc0 + sym["O_POSY"])
        peek("hs_x1", uc1 + sym["O_POSX"]); peek("hs_y1", uc1 + sym["O_POSY"])
        peek("hs_gx0", uc0 + sym["U_GOALX"]); peek("hs_gy0", uc0 + sym["U_GOALY"])
        peek("hs_gx1", uc1 + sym["U_GOALX"]); peek("hs_gy1", uc1 + sym["U_GOALY"])

        # ---- 8-px scroll + TRY_HSHIFT zero-back-kick into fog + pixel-exactness ----
        for i in range(NU):
            poke(u + i * stride + sym["O_FLAGS"], 0)
        cx, cy = cursor(8 * 32, 19 * 32)
        poke(sym["DL"], 1); poke(sym["DR"], 0)
        lines += [resume, cx, cy, "run 55"]
        peek("sc_c0_0", sym["CANV_C0"])
        lines += ["keydown 133"]
        HS_N = 18
        hs_shots = []
        for k in range(HS_N):
            lines += ["run 4"]
            sp = td / f"hs_{k:02d}.bmp"
            hs_shots.append(sp)
            lines.append(f"screenshot {sp}")
            peek(f"sc_cx{k}", sym["CAM_X"]); peek(f"sc_cy{k}", sym["CAM_Y"])
            peek(f"sc_c0_{k + 1}", sym["CANV_C0"])
        peek("sc_ro_end", sym["RING_OFF"])
        lines += ["keyup 133", "run 25", pause, "run 2"]
        shotHShift = td / "hshift.bmp"; lines.append(f"screenshot {shotHShift}")
        lines.append(f"dumpcpu {sym['MAP_FOG']:o} 512 {td / 'fogHS.bin'}")
        lines.append(f"dumpcpu {sym['MAP_ICON']:o} 4096 {td / 'mapHS.bin'}")
        scene("HS")

        # ---- S4 multi-direction firing accuracy (knight-move & adjacent N) ----
        # Test 1: Trike (slot 0) at (4,18) vs Ordos Soldier (slot 1) at (6,19)
        #   dx=+2, dy=+1 (knight's move, packed dist 640 <= Trike range 768).
        #   Previously 8-octant bullet flight missed 380 units past target!
        # Test 2: Player Soldier (slot 2) at (12,17) vs Ordos Soldier (slot 3)
        #   at (12,16) (adjacent North, dx=0, dy=-1).  Previously overshot 208
        #   units behind target for 0 damage!
        for i in range(NU):
            poke(u + i * stride + sym["O_FLAGS"], 0)
        for i in range(sym["MAX_STRUCT"]):
            poke(st0 + i * sym["S_STRIDE"] + sym["O_FLAGS"], 0)
        s0, s1 = u + 0 * stride, u + 1 * stride
        poke(s0 + sym["O_FLAGS"], 7); poke(s0 + sym["O_TYPE"], 13)
        poke(s0 + sym["O_HOUSE"], 1); poke(s0 + sym["O_HP"], 100)
        poke(s0 + sym["O_POSX"], 4 * 256); poke(s0 + sym["O_POSY"], 18 * 256)
        poke(s0 + ACT, 0); poke(s0 + sym["U_TARGATK"], 2)  # attack slot 1+1
        poke(s0 + FD, 64 * 256)                            # firedel 0, face E
        poke(s0 + sym["U_DESTX"], 0); poke(s0 + sym["U_DESTY"], 0); poke(s0 + sym["U_SPEED"], 0)
        poke(s1 + sym["O_FLAGS"], 7); poke(s1 + sym["O_TYPE"], 4)
        poke(s1 + sym["O_HOUSE"], 2); poke(s1 + sym["O_HP"], 20)
        poke(s1 + sym["O_POSX"], 6 * 256); poke(s1 + sym["O_POSY"], 19 * 256)
        poke(s1 + ACT, 7); poke(s1 + sym["U_TARGATK"], 0)
        poke(s1 + sym["U_DESTX"], 0); poke(s1 + sym["U_DESTY"], 0); poke(s1 + sym["U_SPEED"], 0)

        s2, s3 = u + 2 * stride, u + 3 * stride
        poke(s2 + sym["O_FLAGS"], 7); poke(s2 + sym["O_TYPE"], 4)
        poke(s2 + sym["O_HOUSE"], 1); poke(s2 + sym["O_HP"], 20)
        poke(s2 + sym["O_POSX"], 12 * 256); poke(s2 + sym["O_POSY"], 17 * 256)
        poke(s2 + ACT, 0); poke(s2 + sym["U_TARGATK"], 4)  # attack slot 3+1
        poke(s2 + FD, 0)                                   # firedel 0, face N
        poke(s2 + sym["U_DESTX"], 0); poke(s2 + sym["U_DESTY"], 0); poke(s2 + sym["U_SPEED"], 0)
        poke(s3 + sym["O_FLAGS"], 7); poke(s3 + sym["O_TYPE"], 4)
        poke(s3 + sym["O_HOUSE"], 2); poke(s3 + sym["O_HP"], 20)
        poke(s3 + sym["O_POSX"], 12 * 256); poke(s3 + sym["O_POSY"], 16 * 256)
        poke(s3 + ACT, 7); poke(s3 + sym["U_TARGATK"], 0)
        poke(s3 + sym["U_DESTX"], 0); poke(s3 + sym["U_DESTY"], 0); poke(s3 + sym["U_SPEED"], 0)

        lines += [resume, "run 1800", pause, "run 2"]
        peek("md_kn_fl", s1 + sym["O_FLAGS"]); peek("md_kn_hp", s1 + sym["O_HP"])
        peek("md_no_fl", s3 + sym["O_FLAGS"]); peek("md_no_hp", s3 + sym["O_HP"])

        # ---- M3 / S7 compiled native AI checks (s7_model cross-check) ----
        # 1. Ambush wait under fog + wake-on-sight (UNFOG_RADIUS -> FOG_WAKE_RECT
        #    -> UNIT_SEEN_BY_HOUSE flips ACT_AMBUSH -> ACT_HUNT & wakes HF_ACTIVE)
        for i in range(NU):
            poke(u + i * stride + sym["O_FLAGS"], 0)
        for i in range(sym["MAX_STRUCT"]):
            poke(st0 + i * sym["S_STRIDE"] + sym["O_FLAGS"], 0)
        h2 = sym["HOUSES"] + 2 * sym["H_STRIDE"]
        poke(h1 + sym["H_FLAGS"], 2)               # HF_HUMAN only (HF_ACTIVE clear)
        poke(h2 + sym["H_FLAGS"], 0)               # Ordos HF_ACTIVE clear
        # Ensure cell (24,24) is fogged (64-stride: row 24*8 + 2 = 194, cols 16..31)
        poke(sym["MAP_FOG"] + 194, 0)
        # Ordos Ambush Soldier at (24,24), unseen by player (U_SEEN = 1<<2 = 4)
        poke(s0 + sym["O_FLAGS"], 7 | 0o1000)      # used+alloc+redraw+UF_SCEN
        poke(s0 + sym["O_TYPE"], 4)
        poke(s0 + sym["O_HOUSE"], 2 | (4 << 8))    # house=2 | U_SEEN=4
        poke(s0 + sym["O_HP"], 20)
        poke(s0 + sym["O_POSX"], 24 * 256); poke(s0 + sym["O_POSY"], 24 * 256)
        poke(s0 + sym["U_ORIGIN"], 24 * 64 + 24)
        poke(s0 + sym["U_DELAY"], 0)
        poke(s0 + ACT, 8)                          # ACT_AMBUSH
        poke(s0 + sym["U_TARGATK"], 0)
        poke(s0 + sym["U_DESTX"], 0); poke(s0 + sym["U_DESTY"], 0); poke(s0 + sym["U_SPEED"], 0)
        poke(s0 + sym["U_ROUTEI"], 0)
        # Player Soldier at (22,24) (sight=1 -> unveils up to x=23, NOT 24)
        poke(s1 + sym["O_FLAGS"], 7)
        poke(s1 + sym["O_TYPE"], 4)
        poke(s1 + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(s1 + sym["O_HP"], 20)
        poke(s1 + sym["O_POSX"], 22 * 256); poke(s1 + sym["O_POSY"], 24 * 256)
        poke(s1 + ACT, 7)                          # ACT_STOP
        poke(s1 + sym["U_TARGATK"], 0)
        poke(s1 + sym["U_DESTX"], 0); poke(s1 + sym["U_DESTY"], 0); poke(s1 + sym["U_SPEED"], 0)
        poke(s1 + sym["U_ROUTEI"], 0)
        poke(sym["CB_CLK"], 0)
        lines += [resume, "run 30", pause, "run 2"]
        peek("s7_amb_a0", s0 + ACT)                # still ACT_AMBUSH (8)
        peek("s7_amb_d0", s0 + sym["U_DELAY"])     # 12..23 delay armed
        peek("s7_amb_t0", s0 + sym["U_TARGATK"])   # 0
        # Walk player s1 1 square east to (23,24) -> unveils (24,24) -> wakes s0!
        poke(sym["SELECTED"], 1)
        cx, cy = cursor(23 * 32, 24 * 32)
        lines += [resume, cx, cy, "run 10",
                  "keydown 113", "run 20", "keyup 113",
                  "run 180", pause, "run 2"]
        peek("s7_amb_a1", s0 + ACT)                # flipped to ACT_HUNT (11)
        peek("s7_amb_sn", s0 + sym["O_HOUSE"])     # high byte U_SEEN has bit 1
        peek("s7_amb_h1", h1 + sym["H_FLAGS"])     # HF_ACTIVE (8) set
        peek("s7_amb_h2", h2 + sym["H_FLAGS"])     # HF_ACTIVE (8) set
        peek("s7_amb_t1", s0 + sym["U_TARGATK"])   # acquired player s1 (2)

        # 2. AreaGuard leash & return-to-origin (origin (20,10), fireRange=2 ->
        #    leash = 4 squares): acquires player at (23,10) (dist 3<=4), then
        #    when placed beyond leash at (25,10) (dist 5>4) drops target and
        #    walks back west toward origin (20,10).
        poke(s0 + sym["O_FLAGS"], 7)
        poke(s0 + sym["O_TYPE"], 4)
        poke(s0 + sym["O_HOUSE"], 2 | (6 << 8))
        poke(s0 + sym["O_HP"], 20)
        poke(s0 + sym["O_POSX"], 20 * 256); poke(s0 + sym["O_POSY"], 10 * 256)
        poke(s0 + sym["U_ORIGIN"], 10 * 64 + 20)
        poke(s0 + sym["U_DELAY"], 0)
        poke(s0 + ACT, 4)                          # ACT_AREAGUARD
        poke(s0 + sym["U_TARGATK"], 0)
        poke(s0 + sym["U_DESTX"], 0); poke(s0 + sym["U_DESTY"], 0); poke(s0 + sym["U_SPEED"], 0)
        poke(s0 + sym["U_ROUTEI"], 0)
        poke(s1 + sym["O_FLAGS"], 7)
        poke(s1 + sym["O_POSX"], 23 * 256); poke(s1 + sym["O_POSY"], 10 * 256)
        poke(s1 + ACT, 7); poke(s1 + sym["U_TARGATK"], 0)
        poke(s1 + sym["U_DESTX"], 0); poke(s1 + sym["U_DESTY"], 0); poke(s1 + sym["U_SPEED"], 0)
        poke(s1 + sym["U_ROUTEI"], 0)
        poke(sym["CB_CLK"], 0)
        lines += [resume, "run 120", pause, "run 2"]
        peek("s7_ag_t0", s0 + sym["U_TARGATK"])    # acquired s1 (2)
        peek("s7_ag_x0", s0 + sym["O_POSX"])       # chased east (> 20*256)
        # Now move s0 beyond leash (25,10 -> dist 5 > 4 from origin 20,10)
        # and move s1 far out of range to (29,10): must drop target & walk home!
        poke(s0 + sym["O_POSX"], 25 * 256); poke(s0 + sym["O_POSY"], 10 * 256)
        poke(s0 + sym["U_DESTX"], 0); poke(s0 + sym["U_DESTY"], 0); poke(s0 + sym["U_SPEED"], 0)
        poke(s0 + sym["U_ROUTEI"], 0); poke(s0 + sym["U_DELAY"], 0)
        poke(s1 + sym["O_POSX"], 29 * 256); poke(s1 + sym["O_POSY"], 10 * 256)
        poke(sym["CB_CLK"], 0)
        lines += [resume, "run 250", pause, "run 2"]
        peek("s7_ag_a1", s0 + ACT)                 # still ACT_AREAGUARD (4)
        peek("s7_ag_t1", s0 + sym["U_TARGATK"])    # dropped target (0)
        peek("s7_ag_x1", s0 + sym["O_POSX"])       # walked west (< 25*256)

        # 3. Retaliation rules: (a) byScenario Guard hit -> ACT_HUNT targeting
        #    cause; (b) Hunt unit whose current target is out of range retargets
        #    cause when hit.
        for i in range(NU):
            poke(u + i * stride + sym["O_FLAGS"], 0)
        # Unveil row 20 & 22 cols 16..31 (64-stride: 20*8+2=162, 22*8+2=178)
        poke(sym["MAP_FOG"] + 162, 0xFFFF); poke(sym["MAP_FOG"] + 178, 0xFFFF)
        # (a) s0: Ordos byScenario Guard at (20,20) hit by player s1 at (22,20)
        poke(s0 + sym["O_FLAGS"], 7 | 0o1000)      # UF_SCEN set
        poke(s0 + sym["O_TYPE"], 4); poke(s0 + sym["O_HOUSE"], 2 | (6 << 8))
        poke(s0 + sym["O_HP"], 20)
        poke(s0 + sym["O_POSX"], 20 * 256); poke(s0 + sym["O_POSY"], 20 * 256)
        poke(s0 + ACT, 3); poke(s0 + sym["U_TARGATK"], 0)  # ACT_GUARD
        poke(s0 + sym["U_DELAY"], 50)              # stall s0's own script
        poke(s0 + sym["U_DESTX"], 0); poke(s0 + sym["U_DESTY"], 0); poke(s0 + sym["U_SPEED"], 0)
        poke(s1 + sym["O_FLAGS"], 7); poke(s1 + sym["O_TYPE"], 4)
        poke(s1 + sym["O_HOUSE"], 1 | (0xFF << 8)); poke(s1 + sym["O_HP"], 20)
        poke(s1 + sym["O_POSX"], 22 * 256); poke(s1 + sym["O_POSY"], 20 * 256)
        poke(s1 + ACT, 0); poke(s1 + sym["U_TARGATK"], 1)  # attack s0
        poke(s1 + FD, 192 * 256)                   # face W, firedel 0
        poke(s1 + sym["U_DELAY"], 0)
        poke(s1 + sym["U_DESTX"], 0); poke(s1 + sym["U_DESTY"], 0); poke(s1 + sym["U_SPEED"], 0)
        # (b) s2: Ordos Hunt at (20,22) targeting far player s4 at (2,2), hit by s3 at (22,22)
        s4 = u + 4 * stride
        poke(s4 + sym["O_FLAGS"], 7); poke(s4 + sym["O_TYPE"], 4)
        poke(s4 + sym["O_HOUSE"], 1 | (0xFF << 8)); poke(s4 + sym["O_HP"], 20)
        poke(s4 + sym["O_POSX"], 2 * 256); poke(s4 + sym["O_POSY"], 2 * 256)
        poke(s4 + ACT, 7); poke(s4 + sym["U_TARGATK"], 0)
        poke(s2 + sym["O_FLAGS"], 7 | 0o1000); poke(s2 + sym["O_TYPE"], 4)
        poke(s2 + sym["O_HOUSE"], 2 | (6 << 8)); poke(s2 + sym["O_HP"], 20)
        poke(s2 + sym["O_POSX"], 20 * 256); poke(s2 + sym["O_POSY"], 22 * 256)
        poke(s2 + ACT, 11); poke(s2 + sym["U_TARGATK"], 5)  # hunting far s4
        poke(s2 + sym["U_DELAY"], 50)
        poke(s2 + sym["U_DESTX"], 0); poke(s2 + sym["U_DESTY"], 0); poke(s2 + sym["U_SPEED"], 0)
        poke(s3 + sym["O_FLAGS"], 7); poke(s3 + sym["O_TYPE"], 4)
        poke(s3 + sym["O_HOUSE"], 1 | (0xFF << 8)); poke(s3 + sym["O_HP"], 20)
        poke(s3 + sym["O_POSX"], 22 * 256); poke(s3 + sym["O_POSY"], 22 * 256)
        poke(s3 + ACT, 0); poke(s3 + sym["U_TARGATK"], 3)  # attack s2
        poke(s3 + FD, 192 * 256)                   # face W, firedel 0
        poke(s3 + sym["U_DELAY"], 0)
        poke(s3 + sym["U_DESTX"], 0); poke(s3 + sym["U_DESTY"], 0); poke(s3 + sym["U_SPEED"], 0)
        poke(sym["CB_CLK"], 0)
        lines += [resume, "run 120", pause, "run 2"]
        peek("s7_ret_ga", s0 + ACT)                # Guard -> ACT_HUNT (11)
        peek("s7_ret_gt", s0 + sym["U_TARGATK"])   # -> s1 (2)
        peek("s7_ret_ha", s2 + ACT)                # stays ACT_HUNT (11)
        peek("s7_ret_ht", s2 + sym["U_TARGATK"])   # retargeted s3 (4)

        # ---- Multi-builder status bar check: 2 simultaneous builders ----
        # ConYard (st0) producing Windtrap at 50% + second builder (st1)
        # producing Refinery at 25% -> both bar slots 0 & 1 render text!
        for i in range(NU):
            poke(u + i * stride + sym["O_FLAGS"], 0)
        for i in range(sym["MAX_STRUCT"]):
            poke(st0 + i * sym["S_STRIDE"] + sym["O_FLAGS"], 0)
        poke(st0 + sym["O_FLAGS"], 3); poke(st0 + sym["O_TYPE"], 8)
        poke(st0 + sym["O_HOUSE"], 1); poke(st0 + sym["O_HP"], 800)
        poke(st0 + sym["S_STATE"], 1); poke(st0 + sym["S_OBJTYPE"], 9)
        poke(st0 + sym["S_COUNTDN"], 6 * 256)      # 50% of 12
        st1 = st0 + sym["S_STRIDE"]
        poke(st1 + sym["O_FLAGS"], 3); poke(st1 + sym["O_TYPE"], 8)
        poke(st1 + sym["O_HOUSE"], 1); poke(st1 + sym["O_HP"], 800)
        poke(st1 + sym["S_STATE"], 1); poke(st1 + sym["S_OBJTYPE"], 12)
        poke(st1 + sym["S_COUNTDN"], 15 * 256)     # 25% of 20
        poke(h1 + sym["H_CREDITS"], 500)
        poke(sym["PROD_CLK"], 0)
        lines += [resume, "run 15", pause, "run 2"]
        shotMulti = td / "multi.bmp"; lines.append(f"screenshot {shotMulti}")

        # ---- Harvester harvesting dust animation check ----
        # Visible North-facing Harvester on an interior unveiled spice square
        # (ty >= 1 so Harvester's DY=-15 is strictly inside the viewport) with
        # amount=0 -> U_HF steps 1->2->3->1, dust pixels match frame 282..284
        # at (-8,+8), and clears to U_HF=0 when full (amount=100).
        for i in range(sym["MAX_STRUCT"]):
            poke(st0 + i * sym["S_STRIDE"] + sym["O_FLAGS"], 0)
        sp_in = next(i for i in range(64, 960) if _lo[_mi[i]] == 9)
        sp_x, sp_y = sp_in % 32, sp_in // 32
        sp_sq64 = sp_y * 64 + sp_x
        poke(sym["MAP_ICON"] + (sp_sq64 & ~1),
             (_mi[sp_y * 32 + (sp_x & ~1)]) | (_mi[sp_y * 32 + (sp_x & ~1) + 1] << 8))
        for fy in range(max(0, sp_y - 3), min(32, sp_y + 4)):
            poke(sym["MAP_FOG"] + fy * 8, 0xFFFF)
            poke(sym["MAP_FOG"] + fy * 8 + 2, 0xFFFF)
        hv_an = u + 0 * stride
        poke(hv_an + sym["O_FLAGS"], 7)
        poke(hv_an + sym["O_TYPE"], 16)
        poke(hv_an + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(hv_an + sym["O_HP"], 150)
        poke(hv_an + sym["O_POSX"], sp_x * 256)
        poke(hv_an + sym["O_POSY"], sp_y * 256)
        poke(hv_an + ACT, 5)                       # ACT_HARVEST, U_HF=0
        poke(hv_an + FD, 0)                        # face N (0)
        poke(hv_an + sym["U_AMOUNT"], 0)
        poke(hv_an + sym["U_REFINE"], 0)
        poke(hv_an + sym["U_DESTX"], 0); poke(hv_an + sym["U_DESTY"], 0); poke(hv_an + sym["U_SPEED"], 0)
        poke(sym["HARV_ACLK"], 0)
        # Park cursor 2 cells away so cursor sprite doesn't cover dust overlay
        cx, cy = cursor(max(0, sp_x - 2) * 32, sp_y * 32)
        lines += [cx, cy, f"pokecpu {sym['DL']:o} 1", f"pokecpu {sym['DR']:o} 0",
                  resume, "run 45", pause, "run 10"]
        peek("ha_f1", hv_an + ACT)                 # high byte = U_HF (1..3)
        peek("ha_cx", sym["CAM_X"]); peek("ha_cy", sym["CAM_Y"])
        shotHarv = td / "harv.bmp"; lines.append(f"screenshot {shotHarv}")
        lines += [resume, "run 18", pause, "run 2"]
        peek("ha_f2", hv_an + ACT)                 # advanced frame
        # Fill Harvester to 100 -> dust must turn off cleanly (U_HF == 0)
        poke(hv_an + sym["U_AMOUNT"], 100)
        lines += [resume, "run 20", pause, "run 2"]
        peek("ha_f3", hv_an + ACT)                 # high byte == 0

        # ---- Owned Carryall full Harvester ferry round-trip ----
        # Owned Carryall (slot 1, UF_SCEN=0, CA_IDLE) + full Harvester (slot 0)
        # on spice + idle Refinery (st0 at (8,21)) -> Carryall picks up Harv
        # (CA_PICK_FIELD), flies loaded to Refinery (CA_DELIV_DOCK), docks it
        # (S_STATE=2), Refinery refines +700 credits (0->700), then Carryall
        # lifts empty Harv out (CA_PICK_REF->CA_DELIV_SPICE) back onto spice!
        poke(st0 + sym["O_FLAGS"], 3)
        poke(st0 + sym["O_TYPE"], 12)              # Refinery
        poke(st0 + sym["O_HOUSE"], 1)
        poke(st0 + sym["O_POSX"], 8 * 256); poke(st0 + sym["O_POSY"], 21 * 256)
        poke(st0 + sym["O_HP"], 900); poke(st0 + sym["S_STATE"], 0)
        poke(st0 + sym["S_OBJTYPE"], 0o177777)
        poke(h1 + sym["H_CREDITS"], 0); poke(h1 + sym["H_STORAGE"], 1005)
        # Restore thick spice at (sp_x, sp_y) in case dust test degraded it
        poke(sym["MAP_ICON"] + (sp_sq64 & ~1),
             (_mi[sp_y * 32 + (sp_x & ~1)]) | (_mi[sp_y * 32 + (sp_x & ~1) + 1] << 8))
        # Full Harvester at (sp_x, sp_y)
        poke(hv_an + sym["O_FLAGS"], 7)
        poke(hv_an + sym["O_POSX"], sp_x * 256)
        poke(hv_an + sym["O_POSY"], sp_y * 256)
        poke(hv_an + ACT, 7)                       # ACT_STOP
        poke(hv_an + sym["U_AMOUNT"], 100)
        poke(hv_an + sym["U_REFINE"], 0)
        poke(hv_an + sym["U_ORIGIN"], sp_y * 64 + sp_x)
        # Owned idle Carryall at (8, 20)
        ca_ow = u + 1 * stride
        poke(ca_ow + sym["O_FLAGS"], 7)            # UF_SCEN clear -> owned!
        poke(ca_ow + sym["O_TYPE"], 0)             # CARRY_TYPE
        poke(ca_ow + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(ca_ow + sym["O_HP"], 100)
        poke(ca_ow + sym["O_POSX"], 8 * 256); poke(ca_ow + sym["O_POSY"], 20 * 256)
        poke(ca_ow + sym["U_ORIGIN"], 20 * 64 + 8)
        poke(ca_ow + sym["U_AMOUNT"], 0)           # CA_IDLE
        poke(ca_ow + sym["U_REFINE"], 0)           # empty
        poke(ca_ow + sym["U_TARGMOV"], 0); poke(ca_ow + sym["U_TARGATK"], 0)
        poke(sym["HARV_CLK"], 24)
        # Step 1: summon & lift Harvester from (30,0) -> fly 31 sq -> dock in Ref
        lines += [resume, "run 600", pause, "run 2"]
        peek("cf_st1", st0 + sym["S_STATE"])       # 2 = docked!
        peek("cf_hfl1", hv_an + sym["O_FLAGS"])    # bit 3 (0o10) = hidden inside Ref
        peek("cf_ca_fl1", ca_ow + sym["O_FLAGS"])  # Carryall still alive (owned)
        # Step 2: refine all 100 spice (+700 credits) & airlift 31 sq back to spice!
        lines += [resume, "run 3200", pause, "run 2"]
        peek("cf_cr2", h1 + sym["H_CREDITS"])      # >= 700
        peek("cf_hfl2", hv_an + sym["O_FLAGS"])    # unhidden on spice!
        peek("cf_hx2", hv_an + sym["O_POSX"])
        peek("cf_hy2", hv_an + sym["O_POSY"])
        peek("cf_ca_fl2", ca_ow + sym["O_FLAGS"])  # Carryall still alive (owned)

        # ---- 2nd Refinery parking + visible docked Harvester on pad ----
        # st0 = Refinery #1 at (8,21) BUSY (hv0 docked); st1 = Refinery #2 at
        # (11,21) IDLE; blocking Soldier on (10,20); full Harvester hv2 at
        # (11,20) must pick Refinery #2, avoid the occupied cell, dock on pad
        # (13,22) facing North (0), and render visibly on screen!
        for i in range(NU):
            poke(u + i * stride + sym["O_FLAGS"], 0)
        st1 = st0 + sym["S_STRIDE"]
        for k in range(2, sym["MAX_STRUCT"]):
            poke(st0 + k * sym["S_STRIDE"] + sym["O_FLAGS"], 0)
        hv0 = u + 0 * stride
        blk_u = u + 1 * stride
        hv2 = u + 2 * stride
        poke(st0 + sym["O_FLAGS"], 3); poke(st0 + sym["O_TYPE"], 12 | (1 << 8))
        poke(st0 + sym["O_HOUSE"], 1); poke(st0 + sym["O_HP"], 900)
        poke(st0 + sym["O_POSX"], 8 * 256); poke(st0 + sym["O_POSY"], 21 * 256)
        poke(st0 + sym["S_STATE"], 2)              # Refinery #1 BUSY
        poke(hv0 + sym["O_FLAGS"], 0o13); poke(hv0 + sym["O_TYPE"], 16)
        poke(hv0 + sym["O_HOUSE"], 1); poke(hv0 + sym["O_HP"], 150)
        poke(hv0 + sym["O_POSX"], 10 * 256); poke(hv0 + sym["O_POSY"], 22 * 256)
        poke(hv0 + sym["U_AMOUNT"], 100); poke(hv0 + sym["U_REFINE"], st0)
        poke(st1 + sym["O_FLAGS"], 3); poke(st1 + sym["O_TYPE"], 12)
        poke(st1 + sym["O_HOUSE"], 1); poke(st1 + sym["O_HP"], 900)
        poke(st1 + sym["O_POSX"], 11 * 256); poke(st1 + sym["O_POSY"], 21 * 256)
        poke(st1 + sym["S_STATE"], 0)              # Refinery #2 IDLE
        poke(blk_u + sym["O_FLAGS"], 7); poke(blk_u + sym["O_TYPE"], 4)
        poke(blk_u + sym["O_HOUSE"], 1); poke(blk_u + sym["O_HP"], 20)
        poke(blk_u + sym["O_POSX"], 10 * 256); poke(blk_u + sym["O_POSY"], 20 * 256)
        poke(blk_u + ACT, 7)
        poke(hv2 + sym["O_FLAGS"], 7); poke(hv2 + sym["O_TYPE"], 16)
        poke(hv2 + sym["O_HOUSE"], 1); poke(hv2 + sym["O_HP"], 150)
        poke(hv2 + sym["O_POSX"], 11 * 256); poke(hv2 + sym["O_POSY"], 20 * 256)
        poke(hv2 + ACT, 7); poke(hv2 + sym["U_AMOUNT"], 100)
        poke(hv2 + sym["U_REFINE"], 0); poke(hv2 + sym["U_DESTX"], 0); poke(hv2 + sym["U_SPEED"], 0)
        poke(hv2 + sym["U_DESTY"], 0)
        cx, cy = cursor(10 * 32, 20 * 32)
        poke(sym["HARV_CLK"], 24)
        poke(sym["END_CLK"], 0o140000)
        lines += [cx, cy, f"pokecpu {sym['DL']:o} 1", f"pokecpu {sym['DR']:o} 0",
                  resume, "run 60", pause, "run 2"]
        peek("r2_st", st1 + sym["S_STATE"])        # Refinery #2 docked (2)!
        peek("r2_hfl", hv2 + sym["O_FLAGS"])       # bit 3 set (0o10)
        peek("r2_href", hv2 + sym["U_REFINE"])     # == st1
        peek("r2_hx", hv2 + sym["O_POSX"])         # 13*256 (pad x = ax+2)
        peek("r2_hy", hv2 + sym["O_POSY"])         # 22*256 (pad y = ay+1)
        peek("r2_hfa", hv2 + FD)                   # high byte == 0 (North)
        peek("r2_cx", sym["CAM_X"]); peek("r2_cy", sym["CAM_Y"])
        shotDock = td / "dock.bmp"; lines.append(f"screenshot {shotDock}")
        # Nearest-corner Refinery approach: full Harvester at SE (15,24) heading to
        # idle Refinery st1 at (11,21) must aim at SE corner (14,23), not NW (10,20)!
        poke(st1 + sym["S_STATE"], 0); poke(st1 + sym["O_TYPE"], 12)
        poke(hv2 + sym["O_FLAGS"], 7); poke(hv2 + sym["O_POSX"], 15 * 256)
        poke(hv2 + sym["O_POSY"], 24 * 256); poke(hv2 + ACT, 7)
        poke(hv2 + sym["U_AMOUNT"], 100); poke(hv2 + sym["U_REFINE"], 0)
        poke(hv2 + sym["U_DESTX"], 0); poke(hv2 + sym["U_DESTY"], 0)
        poke(hv2 + sym["U_SPEED"], 0); poke(sym["HARV_CLK"], 24)
        lines += [resume, "run 6", pause, "run 2"]
        peek("r2_gx", hv2 + sym["U_GOALX"])
        peek("r2_gy", hv2 + sym["U_GOALY"])
        # Single busy Refinery queueing: disable st1 so ONLY busy st0 exists; full hv2
        # at (15,24) must auto-link st0, drive toward it, and dock once hv0 finishes!
        poke(st1 + sym["O_FLAGS"], 0)
        poke(hv0 + sym["U_AMOUNT"], 2)
        poke(hv2 + sym["O_FLAGS"], 7); poke(hv2 + sym["O_POSX"], 15 * 256)
        poke(hv2 + sym["O_POSY"], 24 * 256); poke(hv2 + ACT, 7)
        poke(hv2 + sym["U_AMOUNT"], 100); poke(hv2 + sym["U_REFINE"], 0)
        poke(hv2 + sym["U_DESTX"], 0); poke(hv2 + sym["U_DESTY"], 0)
        poke(hv2 + sym["U_SPEED"], 0); poke(sym["HARV_CLK"], 24)
        lines += [resume, "run 12", pause, "run 2"]
        peek("r2_bref", hv2 + sym["U_REFINE"])      # == st0 while st0 still busy!
        peek("r2_bact", hv2 + ACT)                  # 1 = ACT_MOVE toward st0
        lines += [resume, "run 700", pause, "run 2"]
        peek("r2_bst", st0 + sym["S_STATE"])        # 2 = hv2 docked!
        peek("r2_bfl", hv2 + sym["O_FLAGS"])        # bit 3 set (0o10)
        peek("r2_h0fl", hv0 + sym["O_FLAGS"])       # bit 3 clear (hv0 released!)

        # ---- S5 Power balance, power-to-health decay & status bar readout ----
        # st0 = Refinery (hp=900, powerUsage=+30); st1 = damaged Windtrap
        # (hp=200/400, powerUsage=-100 -> prod=50 >= 30 -> hpMax=900, bar "P:50/30")
        for i in range(NU):
            poke(u + i * stride + sym["O_FLAGS"], 0)
        poke(u + sym["O_FLAGS"], 3)                # keep 1 idle Harvester so 900t replace doesn't fire
        poke(u + sym["O_TYPE"], 16)
        poke(u + sym["O_HOUSE"], 1)
        poke(u + ACT, 7)
        for k in range(2, sym["MAX_STRUCT"]):
            poke(st0 + k * sym["S_STRIDE"] + sym["O_FLAGS"], 0)
        poke(st0 + sym["O_FLAGS"], 3)
        poke(st0 + sym["O_TYPE"], 12)              # Refinery
        poke(st0 + sym["O_HOUSE"], 1)
        poke(st0 + sym["O_HP"], 900)
        poke(st1 + sym["O_FLAGS"], 3)
        poke(st1 + sym["O_TYPE"], 9)               # Windtrap
        poke(st1 + sym["O_HOUSE"], 1)
        poke(st1 + sym["O_HP"], 200)               # half HP -> prod 50
        poke(sym["PWR_CLK"], 899)
        poke(sym["END_CLK"], 0o140000)
        lines += [resume, "run 20", pause, "run 2"]
        peek("pw_p1", h1 + sym["H_POWERPROD"])
        peek("pw_u1", h1 + sym["H_POWERUSE"])
        peek("pw_m1", st0 + sym["S_HPMAX"])
        peek("pw_h1", st0 + sym["O_HP"])
        shotPwrOk = td / "pwr_ok.bmp"; lines.append(f"screenshot {shotPwrOk}")
        # Remove Windtrap -> prod 0 < use 30 -> hpMax=450, decay -57 -> 843, bar "LOW PWR"
        poke(st1 + sym["O_FLAGS"], 0)
        poke(sym["PWR_CLK"], 899)
        lines += [resume, "run 20", pause, "run 2"]
        peek("pw_p2", h1 + sym["H_POWERPROD"])
        peek("pw_u2", h1 + sym["H_POWERUSE"])
        peek("pw_m2", st0 + sym["S_HPMAX"])
        peek("pw_h2", st0 + sym["O_HP"])
        shotPwrLow = td / "pwr_low.bmp"; lines.append(f"screenshot {shotPwrLow}")

        # ---- S10 Low-credits warning blink (armed >=50, blinks red '!' <50) ----
        poke(u + sym["O_FLAGS"], 0)                # clear S5 power Harvester so loop stays fast
        poke(h1 + sym["H_CREDITS"], 20)
        poke(sym["HUD_VAL"], 20)
        poke(sym["HUD_STEP"], 0)
        poke(sym["HUD_WARMED"], 1)
        poke(sym["HUD_W1ST"], 0)
        poke(sym["HUD_WCNT"], 0)
        poke(sym["HUD_WON"], 0)
        poke(sym["HUD_WLAST"], 0)
        lines += [resume, "run 15", pause, "run 2"]
        peek("wb_on", sym["HUD_WON"])
        shotWarnOn = td / "warn_on.bmp"; lines.append(f"screenshot {shotWarnOn}")
        lines += [resume, "run 155", pause, "run 2"]
        peek("wb_off", sym["HUD_WON"])
        shotWarnOff = td / "warn_off.bmp"; lines.append(f"screenshot {shotWarnOff}")
        poke(h1 + sym["H_CREDITS"], 60)
        poke(sym["HUD_VAL"], 60)
        lines += [resume, "run 15", pause, "run 2"]
        peek("wb_clr", sym["HUD_WON"])
        peek("wb_cnt", sym["HUD_WCNT"])

        # ---- Battle Pause text-modal (ENTER = 153 octal) ----
        # Press ENTER -> opens PAUSED modal, freezes sim (MV_CLK), keeps
        # status bar intact, toggles Music live, ENTER again resumes cleanly!
        # Also verify Phase 0 PPU music resume (cmd 3): song position advances
        # smoothly across Pause open & close without resetting to bar 0.
        lines += [resume, "run 120", pause, "run 2"]  # advance clear of 32-bar wrap
        peek("ps_mbar0", sym["SND_BAR"])
        peek("ps_mstp0", sym["SND_STEP"])
        lines += [resume, "keydown 153", "run 20", "keyup 153", "run 10"]
        peek("ps_op1", sym["PAUSE_OPEN"])
        peek("ps_col0", sym["MD_COL0"])
        peek("ps_gt0", sym["END_CLK"])
        peek("ps_mbar1", sym["SND_BAR"])
        peek("ps_mstp1", sym["SND_STEP"])
        lines += ["run 40"]
        peek("ps_gt1", sym["END_CLK"])
        shotPause = td / "pause.bmp"; lines.append(f"screenshot {shotPause}")
        # DOWN -> MUSIC row (1) -> A toggles MUSIC 1->0 -> A toggles back 0->1
        lines += ["keydown 134", "run 15", "keyup 134", "run 10",
                  "keydown 113", "run 15", "keyup 113", "run 10"]
        peek("ps_mus0", sym["FE_OPT_MUS"])
        lines += ["keydown 113", "run 15", "keyup 113", "run 10"]
        peek("ps_mus1", sym["FE_OPT_MUS"])
        # Press B (AP2) -> closes Pause modal, restores SPR_POOL & resumes simulation
        lines += ["keydown 107", "run 20", "keyup 107", "run 100", pause, "run 2"]
        peek("ps_op0", sym["PAUSE_OPEN"])
        peek("ps_gt2", sym["END_CLK"])
        peek("ps_mbar2", sym["SND_BAR"])
        peek("ps_mstp2", sym["SND_STEP"])

        # ---- S9 Mission 1 Defeat (0 structures) -> score/10 -> modal -> replay ----
        poke(st0 + sym["O_FLAGS"], 0)
        poke(sym["SCORE"], 50)
        poke(sym["LEVEL_OVER"], 0)
        poke(sym["END_WAS"], 0)
        poke(sym["END_CLK"], 298)
        lines += [resume, "run 120", pause, "run 2"]
        peek("lose_lo", sym["LEVEL_OVER"])
        peek("lose_col0", sym["MD_COL0"])
        peek("lose_sc", sym["SCORE"])
        shotLose = td / "lose.bmp"; lines.append(f"screenshot {shotLose}")
        # Press A (FIRE) -> replays Mission 1 cleanly (reloads pristine MAP_ICON!)
        lines += [resume, "keydown 113", "run 20", "keyup 113", "run 260",
                  pause, "run 2"]
        peek("rep2_lo", sym["LEVEL_OVER"])
        peek("rep2_cr", h1 + sym["H_CREDITS"])
        peek("rep2_sel", sym["SELECTED"])
        peek("rep2_st", st0 + sym["O_FLAGS"])

        # ---- S9 Mission 1 Quota Victory -> modal (w/ password) -> A advances M2 ----
        poke(h1 + sym["H_QUOTA"], 1000)
        poke(h1 + sym["H_CREDITS"], 1000)
        poke(sym["HUD_VAL"], 1000)
        poke(sym["HUD_STEP"], 0)
        poke(sym["SCORE"], 42)
        poke(sym["LEVEL_OVER"], 0)
        poke(sym["END_WAS"], 0)
        poke(sym["END_CLK"], 298)
        lines += [resume, "run 120", pause, "run 2"]
        peek("win_lo", sym["LEVEL_OVER"])
        peek("win_col0", sym["MD_COL0"])
        peek("win_sc", sym["SCORE"])
        shotWin = td / "win.bmp"; lines.append(f"screenshot {shotWin}")
        # RAM-unlock proof: dump gap2 while Mission 1 (SCENA001) is still loaded
        winb = REPO_ROOT / "build/tiles_win.bin"
        wb = winb.read_bytes() if winb.exists() else b""
        win_cells = len(wb) // 2
        if win_cells:
            wbase = sym["WIN_TILE_BASE"]
            lines += [f"dump 1 {wbase:o} {win_cells} {td / 'win_p1.bin'}",
                      f"dump 2 {wbase:o} {win_cells} {td / 'win_p2.bin'}"]

        # Press A (FIRE) -> advances FE_MISSION 1->2 & opens Mission 2 Mentat Briefing!
        lines += [resume, "keydown 113", "run 20", "keyup 113", "run 320"]
        peek("m2_fe_st", sym["FE_STATE"])
        peek("m2_fe_mi", sym["FE_MISSION"])
        peek("m2_fe_rs", sym["RESTARTS"])

        # ---- M4b-1: Launch Atreides Mission 2 (SCENA002) from M2 Briefing! ----
        # Proceed (A) -> Campaign Map -> Launch (A) -> stream SCENA002
        lines += ["keydown 113", "run 20", "keyup 113", "run 180",
                  "keydown 113", "run 20", "keyup 113", "run 240",
                  pause, "run 2"]
        peek("m2_seed", sym["MIS_HEADER"])
        peek("m2_pl", sym["MIS_HEADER"] + 10)
        peek("m2_nu", sym["MIS_HEADER"] + 12)
        peek("m2_ns", sym["MIS_HEADER"] + 14)
        peek("m2_rs0", sym["RESTARTS"])
        lines.append(f"dumpcpu {sym['MAP_ICON']:o} 4096 {td / 'm2_map.bin'}")
        lines.append(f"dumpcpu {sym['LAND_OF']:o} 194 {td / 'm2_land.bin'}")
        # Count initial active units & structures in SCENA002
        for i in range(NU):
            peek(f"m2_ufl{i}", u + i * stride + sym["O_FLAGS"])
        for i in range(sym["MAX_STRUCT"]):
            sb = st0 + i * sym["S_STRIDE"]
            peek(f"m2_sfl{i}", sb + sym["O_FLAGS"])
            peek(f"m2_sty{i}", sb + sym["O_TYPE"])
            peek(f"m2_sho{i}", sb + sym["O_HOUSE"])

        # ---- M4b-1: M2 Barracks unit production (modal -> builds Soldier) ----
        # Place an idle player Barracks at (18, 21) in free struct slot 7,
        # give Atreides 500 cr, open build modal with A, confirm Soldier (item 0),
        # run 600 vsyncs -> Barracks idles, credits 500->440, new Soldier spawns!
        b_bk = st0 + 7 * sym["S_STRIDE"]
        poke(b_bk + sym["O_FLAGS"], 7)
        poke(b_bk + sym["O_TYPE"], 10)             # Barracks
        poke(b_bk + sym["O_HOUSE"], 1)             # Atreides
        poke(b_bk + sym["O_POSX"], 18 * 256)
        poke(b_bk + sym["O_POSY"], 21 * 256)
        poke(b_bk + sym["O_HP"], 600)
        poke(b_bk + sym["S_STATE"], 0)
        poke(b_bk + sym["S_OBJTYPE"], 0o177777)
        poke(b_bk + sym["S_FLAGS2"], 0)
        poke(h1 + sym["H_CREDITS"], 500)
        poke(sym["PROD_CLK"], 0)
        poke(sym["END_CLK"], 0o140000)             # suppress end check during test
        # Also wake Ordos AI house (house 2) with 300 cr -> its Barracks (slot 5)
        # must start producing an enemy unit via AI_FACTORY_TICK!
        h2 = sym["HOUSES"] + 2 * sym["H_STRIDE"]
        poke(h2 + sym["H_FLAGS"], 0o10)            # HF_ACTIVE
        poke(h2 + sym["H_CREDITS"], 300)
        # Move cursor onto player Barracks (18,21) -> A opens modal -> A builds Soldier
        cx, cy = cursor(18 * 32, 21 * 32)
        lines += [cx, cy, resume, "run 45",
                  "keydown 113", "run 20", "keyup 113", "run 40",
                  pause, "run 2"]
        peek("m2_bk_mo", sym["MENU_OPEN"])
        lines += [resume, "keydown 113", "run 20", "keyup 113", "run 110",
                  pause, "run 2"]
        peek("m2_bk_st1", b_bk + sym["S_STATE"])
        peek("m2_bk_fl1", b_bk + sym["S_FLAGS2"])
        peek("m2_bk_ty1", b_bk + sym["S_OBJTYPE"])
        # Check Ordos Barracks (slot 5 in SCENA002) started AI unit build!
        b_ebk = st0 + 5 * sym["S_STRIDE"]
        peek("m2_ai_st", b_ebk + sym["S_STATE"])
        peek("m2_ai_fl", b_ebk + sym["S_FLAGS2"])
        # Run 600 vsyncs for Soldier (buildTime=8) to complete & spawn!
        lines += [resume, "run 600", pause, "run 2"]
        peek("m2_bk_st2", b_bk + sym["S_STATE"])
        peek("m2_bk_cr2", h1 + sym["H_CREDITS"])
        for i in range(NU):
            peek(f"m2_p_ufl{i}", u + i * stride + sym["O_FLAGS"])
            peek(f"m2_p_uty{i}", u + i * stride + sym["O_TYPE"])
            peek(f"m2_p_uho{i}", u + i * stride + sym["O_HOUSE"])

        # ---- M4b-1: M2 Spice Bloom pop (cell 578 = (2,9)) + ST_OT==0 Victory ----
        # Place player Soldier at (1, 9) and order move to bloom cell (2, 9)!
        u_bl = u + 20 * stride
        poke(u_bl + sym["O_FLAGS"], 7)
        poke(u_bl + sym["O_TYPE"], 4)
        poke(u_bl + sym["O_HOUSE"], 1)
        poke(u_bl + sym["O_POSX"], 1 * 256)
        poke(u_bl + sym["O_POSY"], 9 * 256)
        poke(u_bl + sym["O_HP"], 40)
        poke(u_bl + ACT, 1)                        # ACT_MOVE
        poke(u_bl + sym["U_GOALX"], 2); poke(u_bl + sym["U_GOALY"], 9)
        poke(u_bl + sym["U_DESTX"], 2 * 256); poke(u_bl + sym["U_DESTY"], 9 * 256)
        poke(u_bl + sym["U_DIST"], 256)
        poke(u_bl + sym["U_STEPX"], 32); poke(u_bl + sym["U_STEPY"], 0)
        poke(u_bl + sym["U_SPDPT"], 40); poke(u_bl + sym["U_SPEED"], 1)
        poke(u_bl + sym["U_ROUTEI"], 0)
        lines += [resume, "run 120", pause, "run 2"]
        lines.append(f"dumpcpu {sym['MAP_ICON']:o} 4096 {td / 'm2_map2.bin'}")
        # Now destroy all 6 enemy Ordos structures (slots 0..5) with credits < 2700
        for k in range(6):
            poke(st0 + k * sym["S_STRIDE"] + sym["O_FLAGS"], 0)
        poke(sym["HUD_VAL"], 440)
        poke(sym["LEVEL_OVER"], 0)
        poke(sym["END_WAS"], 0)
        poke(sym["END_CLK"], 298)
        lines += [resume, "run 45", pause, "run 2"]
        peek("m2_win_lo", sym["LEVEL_OVER"])

        # ---- M4b-1: Return to Title (B) -> Select Harkonnen -> Launch SCENH001 ----
        lines += [resume, "keydown 107", "run 20", "keyup 107", "run 200"]
        peek("fe_back_st", sym["FE_STATE"])
        peek("fe_back_rs", sym["RESTARTS"])
        poke(sym["FE_OPT_MUS"], 0)          # C1: launch this mission muted
        # Title (START GAME) -> House Select -> RIGHT x 2 (Harkonnen) -> A -> A -> Proceed -> Launch
        lines += ["keydown 113", "run 20", "keyup 113", "run 30",
                  "keydown 133", "run 20", "keyup 133", "run 15",
                  "keydown 133", "run 20", "keyup 133", "run 15",
                  "keydown 113", "run 20", "keyup 113", "run 15",
                  "keydown 113", "run 20", "keyup 113", "run 180",
                  "keydown 113", "run 20", "keyup 113", "run 180",
                  "keydown 113", "run 20", "keyup 113", "run 600",
                  pause, "run 2"]
        peek("hk_ho", sym["FE_HOUSE"])
        peek("hk_mi", sym["FE_MISSION"])
        peek("hk_seed", sym["MIS_HEADER"])
        peek("hk_pl", sym["MIS_HEADER"] + 10)
        peek("hk_nu", sym["MIS_HEADER"] + 12)
        peek("hk_ns", sym["MIS_HEADER"] + 14)
        peek("hk_rs", sym["RESTARTS"])
        for i in range(NU):
            peek(f"hk_ufl{i}", u + i * stride + sym["O_FLAGS"])
            peek(f"hk_uty{i}", u + i * stride + sym["O_TYPE"])

        # ---- C1 regression: muted launch -> Pause -> Music ON -> resume ----
        # Battle song must already be preloaded into the PPU bank (CUR_SONG=2,
        # MUS_ACT=0, cmd=2), so enabling Music in Pause starts it via cmd 1
        # WITHOUT streaming into live UNITS (P0_STAGE).
        peek("c1_mus0", sym["FE_OPT_MUS"])
        peek("c1_song0", sym["CUR_SONG"])
        peek("c1_act0", sym["MUS_ACT"])
        peek("c1_cmd0", sym["PP_MUS_CMD"])
        peek("c1_v10", sym["SND_VOL1"])
        peek("c1_v20", sym["SND_VOL2"])
        lines += [resume, "keydown 153", "run 20", "keyup 153", "run 10"]
        peek("c1_op1", sym["PAUSE_OPEN"])
        # Let the disk-streamed Pause modal finish its text draw before the
        # next key (same settle window the Pause regression test gets from
        # its snapshot run 40 + pokes).
        lines += ["run 100",
                  "keydown 134", "run 15", "keyup 134", "run 10",
                  "keydown 113", "run 15", "keyup 113", "run 10"]
        peek("c1_mus1", sym["FE_OPT_MUS"])
        peek("c1_act1", sym["MUS_ACT"])
        lines += ["keydown 107", "run 6", "keyup 107", pause, "run 80"]
        peek("c1_op0", sym["PAUSE_OPEN"])
        peek("c1_song2", sym["CUR_SONG"])
        peek("c1_act2", sym["MUS_ACT"])
        peek("c1_cmd2", sym["PP_MUS_CMD"])
        peek("c1_v12", sym["SND_VOL1"])
        peek("c1_v22", sym["SND_VOL2"])
        peek("c1_bar2", sym["SND_BAR"])
        peek("c1_step2", sym["SND_STEP"])
        for i in range(NU):
            peek(f"c1_ufl{i}", u + i * stride + sym["O_FLAGS"])
            peek(f"c1_uty{i}", u + i * stride + sym["O_TYPE"])

        # ---- M4b-2: Pause -> QUIT TO TITLE (ENTER) -> Launch Atreides M9 (SCENA009) ----
        # Open Battle Pause (ENTER) -> DOWN x 4 (QUIT TO TITLE) -> ENTER returns to Title!
        lines += [resume, "run 10",
                  "keydown 153", "run 20", "keyup 153", "run 40",
                  "keydown 134", "run 15", "keyup 134", "run 10",
                  "keydown 134", "run 15", "keyup 134", "run 10",
                  "keydown 134", "run 15", "keyup 134", "run 10",
                  "keydown 134", "run 15", "keyup 134", "run 10",
                  "keydown 153", "run 20", "keyup 153", "run 220"]
        peek("ps_q_fe", sym["FE_STATE"])
        peek("ps_q_po", sym["PAUSE_OPEN"])
        peek("ps_q_rs", sym["RESTARTS"])
        # Title -> House Select (Atreides=0) -> A -> A (Briefing) -> poke M9 -> Camp -> Launch
        lines += ["keydown 113", "run 20", "keyup 113", "run 30",
                  "keydown 113", "run 20", "keyup 113", "run 15",
                  "keydown 113", "run 20", "keyup 113", "run 180"]
        poke(sym["FE_HOUSE"], 1)
        poke(sym["FE_MISSION"], 9)
        lines += ["keydown 113", "run 20", "keyup 113", "run 180",
                  "keydown 113", "run 20", "keyup 113", "run 550",
                  pause, "run 10"]
        shotM9 = td / "m9_64.bmp"; lines.append(f"screenshot {shotM9}")
        lines.append(f"dumpcpu {sym['MAP_ICON']:o} 4096 {td / 'm9_map.bin'}")
        peek("m9_mw", sym["MIS_MAP_W"])
        peek("m9_hn", sym["MIS_HAS_NEXT"])
        peek("m9_seed", sym["MIS_HEADER"])
        peek("m9_cx", sym["CUR_X"]); peek("m9_cy", sym["CUR_Y"])
        peek("m9_camx", sym["CAM_X"]); peek("m9_camy", sym["CAM_Y"])
        peek("m9_mm_act", sym["MM_ACTIVE"]); peek("m9_mm_on", sym["MM_ONLINE"])
        peek("m9_rn", sym["REINF_N"])
        peek("m9_rs0", sym["RESTARTS"])
        for i in range(NU):
            peek(f"m9_ufl{i}", u + i * stride + sym["O_FLAGS"])
            peek(f"m9_uty{i}", u + i * stride + sym["O_TYPE"])
            peek(f"m9_uho{i}", u + i * stride + sym["O_HOUSE"])
        for i in range(sym["MAX_STRUCT"]):
            sb = st0 + i * sym["S_STRIDE"]
            peek(f"m9_sfl{i}", sb + sym["O_FLAGS"])
            peek(f"m9_sty{i}", sb + sym["O_TYPE"])
            peek(f"m9_sho{i}", sb + sym["O_HOUSE"])

        # ---- M4b-2: Scrollable ConYard modal (>6 items) + HeavyFactory builds Tank ----
        # ConYard is at (43,43) (slot 32), 14 items -> open modal & press DOWN 7 times
        poke(sym["END_CLK"], 0o140000)
        cx, cy = cursor(43 * 32, 43 * 32)
        lines += [cx, cy, resume, "run 20",
                  "keydown 113", "run 20", "keyup 113", "run 40"]
        for _ in range(7):
            lines += ["keydown 134", "run 15", "keyup 134", "run 10"]
        lines += [pause, "run 2"]
        peek("m9_mo", sym["MENU_OPEN"])
        peek("m9_msel", sym["MENU_SEL"])
        # Close modal with B, place player HeavyFactory (type 4) at (40,44) in slot 33
        lines += [resume, "keydown 107", "run 20", "keyup 107", "run 45", pause, "run 2"]
        b_hf = st0 + 33 * sym["S_STRIDE"]
        poke(b_hf + sym["O_FLAGS"], 7)
        poke(b_hf + sym["O_TYPE"], 4)              # HeavyFactory
        poke(b_hf + sym["O_HOUSE"], 1)             # Atreides
        poke(b_hf + sym["O_POSX"], 40 * 256)
        poke(b_hf + sym["O_POSY"], 44 * 256)
        poke(b_hf + sym["O_HP"], 800)
        poke(b_hf + sym["S_STATE"], 0)
        poke(b_hf + sym["S_OBJTYPE"], 0o177777)
        poke(b_hf + sym["S_FLAGS2"], 0)
        poke(h1 + sym["H_CREDITS"], 1000)
        poke(h1 + sym["H_BUILT"], 0o177777)
        poke(h1 + sym["H_BUILTH"], 0o177777)
        poke(sym["PROD_CLK"], 0)
        # Unit-cap refusal: at H_MAXUNIT (1/1), HeavyFactory must refuse & spend 0 cr!
        poke(h1 + sym["H_MAXUNIT"], 1)
        cx, cy = cursor(40 * 32, 44 * 32)
        lines += [cx, cy, resume, "run 45",
                  "keydown 113", "run 20", "keyup 113", "run 40",
                  "keydown 113", "run 20", "keyup 113", "run 40",
                  pause, "run 2"]
        peek("m9_hf_cap_st", b_hf + sym["S_STATE"])
        peek("m9_hf_cap_cr", h1 + sym["H_CREDITS"])
        poke(h1 + sym["H_MAXUNIT"], 25)
        lines += [resume,
                  "keydown 113", "run 20", "keyup 113", "run 40",
                  "keydown 113", "run 20", "keyup 113", "run 90",
                  pause, "run 2"]
        peek("m9_hf_st", b_hf + sym["S_STATE"])
        peek("m9_hf_fl", b_hf + sym["S_FLAGS2"])
        peek("m9_hf_ty", b_hf + sym["S_OBJTYPE"])
        poke(h1 + sym["H_BUILTH"], 0)               # keep minimap off until M7-1!

        # ---- M4b-2: Rocket Turret auto-fire (TURRET_TICK) ----
        # Place player RTurret (type 16) at (45,43) slot 34, hostile Soldier at (48,43) slot 28
        b_rt = st0 + 34 * sym["S_STRIDE"]
        poke(b_rt + sym["O_FLAGS"], 7)
        poke(b_rt + sym["O_TYPE"], 16)             # RTurret
        poke(b_rt + sym["O_HOUSE"], 1)             # Atreides
        poke(b_rt + sym["O_POSX"], 45 * 256)
        poke(b_rt + sym["O_POSY"], 43 * 256)
        poke(b_rt + sym["O_HP"], 250)
        poke(b_rt + sym["S_COUNTDN"], 0)
        u_rt_e = u + 28 * stride
        poke(u_rt_e + sym["O_FLAGS"], 7)
        poke(u_rt_e + sym["O_TYPE"], 4)            # Soldier
        poke(u_rt_e + sym["O_HOUSE"], 4)           # Sardaukar
        poke(u_rt_e + sym["O_POSX"], 48 * 256)
        poke(u_rt_e + sym["O_POSY"], 43 * 256)
        poke(u_rt_e + sym["O_HP"], 60)
        poke(u_rt_e + ACT, 7)                      # ACT_STOP
        # Park existing nearby Atreides units (slots 22..27) in STOP so only RTurret fires
        for pi in range(22, 28):
            poke(u + pi * stride + ACT, 7)
            poke(u + pi * stride + sym["U_TARGATK"], 0)
        poke(sym["CB_CLK"], 4)
        lines += [resume, "run 220", pause, "run 2"]
        peek("m9_rt_ehp", u_rt_e + sym["O_HP"])
        peek("m9_rt_efl", u_rt_e + sym["O_FLAGS"])
        peek("m9_rt_cd", b_rt + sym["S_COUNTDN"])
        # Clean up test target & turret
        poke(u_rt_e + sym["O_FLAGS"], 0)
        poke(b_rt + sym["O_FLAGS"], 0)

        # ---- M4b-2: Timed REINF reinforcement spawn (REINF_TICK) ----
        # Free slots 0..5 so active units < MAX_UNIT-4; arm REINF_TAB[6] (Atreides SonicTank)
        for fi in range(6):
            poke(u + fi * stride + sym["O_FLAGS"], 0)
        poke(sym["REINF_TAB"] + 6 * 8 + 4, 1)      # timer = 1
        poke(sym["REINF_CLK"], 119)                # fire on next combat tick
        poke(sym["CB_CLK"], 4)
        lines += [resume, "run 110", pause, "run 6"]
        peek("m9_rf_tm", sym["REINF_TAB"] + 6 * 8 + 4)
        for i in range(NU):
            peek(f"m9_rf_fl{i}", u + i * stride + sym["O_FLAGS"])
            peek(f"m9_rf_ty{i}", u + i * stride + sym["O_TYPE"])
            peek(f"m9_rf_ho{i}", u + i * stride + sym["O_HOUSE"])

        # ---- M4b-2: Sandworm predator hunts & swallows ground unit on sand ----
        # Worm slot 21 at (41,32) spice; place victim Soldier at (42,32) thick spice (dist 256).
        # Clear both full records first: slot 29 can retain a freed Harvester's
        # mid-step U_SPEED/U_DESTX/Y, which would otherwise keep walking the victim
        # off the sand when re-activated for this test.
        u_wm = u + 21 * stride
        u_wv = u + 29 * stride
        for off in range(0, stride, 2):
            poke(u_wm + off, 0)
            poke(u_wv + off, 0)
        poke(u_wm + sym["O_FLAGS"], 7)
        poke(u_wm + sym["O_TYPE"], 25)
        poke(u_wm + sym["O_HOUSE"], 3)
        poke(u_wm + sym["O_POSX"], 41 * 256)
        poke(u_wm + sym["O_POSY"], 32 * 256)
        poke(u_wm + sym["U_DELAY"], 0)
        poke(u_wm + sym["U_SPEED"], 0)
        poke(u_wv + sym["O_FLAGS"], 7)
        poke(u_wv + sym["O_TYPE"], 4)
        poke(u_wv + sym["O_HOUSE"], 1)
        poke(u_wv + sym["O_POSX"], 42 * 256)
        poke(u_wv + sym["O_POSY"], 32 * 256)
        poke(u_wv + sym["O_HP"], 100)
        poke(u_wv + ACT, 7)
        poke(sym["CB_CLK"], 4)
        lines += [resume, "run 110", pause, "run 2"]
        peek("m9_wm_vfl", u_wv + sym["O_FLAGS"])
        peek("m9_wm_del", u_wm + sym["U_DELAY"])

        # ---- M4b-2: 64x64 Carryall flies past x=31 without clamping at 31 ----
        u_ca9 = u + 0 * stride
        poke(u_ca9 + sym["O_FLAGS"], 7)
        poke(u_ca9 + sym["O_TYPE"], 0)             # CARRY_TYPE
        poke(u_ca9 + sym["O_HOUSE"], 1)
        poke(u_ca9 + sym["O_HP"], 100)
        poke(u_ca9 + sym["O_POSX"], 42 * 256)
        poke(u_ca9 + sym["O_POSY"], 43 * 256)
        poke(u_ca9 + sym["U_DESTX"], 48 * 256)
        poke(u_ca9 + sym["U_DESTY"], 43 * 256)
        poke(u_ca9 + sym["U_ORIGIN"], 43 * 64 + 48)
        poke(u_ca9 + sym["U_AMOUNT"], 0)           # CA_IDLE flying to dest
        poke(u_ca9 + sym["U_REFINE"], 0)
        lines += [resume, "run 35", pause, "run 2"]
        peek("m9_ca_x", u_ca9 + sym["O_POSX"])
        peek("m9_ca_y", u_ca9 + sym["O_POSY"])

        # ---- M9 Concrete 2x2 (Slab4) + MAX_STRUCT>=39 (2nd Refinery past slot 36) ----
        # All M9 unit/combat/worm/carryall tests are done; clear units & REINF so no
        # timed reinforcement spawns randomly mid-test during M6/M7/Batch checks.
        poke(sym["REINF_N"], 0)
        for fi in range(NU):
            poke(u + fi * stride + sym["O_FLAGS"], 0)
        m9_cy = st0 + 32 * sym["S_STRIDE"]
        poke(m9_cy + sym["S_STATE"], 0)
        poke(m9_cy + sym["S_OBJTYPE"], 0o177777)
        poke(m9_cy + sym["S_FLAGS2"], 0)
        poke(sym["GHOST_ON"], 0)
        poke(sym["GHOST_TYPE"], 0)
        poke(h1 + sym["H_CREDITS"], 2000)
        poke(sym["PROD_CLK"], 0)
        # Stop HeavyFactory slot 33 from building Tank (keep slot occupied for MAX_STRUCT==48!)
        poke(b_hf + sym["S_STATE"], 0)
        poke(b_hf + sym["S_OBJTYPE"], 0o177777)
        poke(b_hf + sym["S_FLAGS2"], 0)
        poke(h1 + sym["H_BUILTH"], 0)                                # keep minimap off until M7-1!
        # Ensure slots 34..38 are clear first so we can verify Slab4 uses 0 slots
        for k in range(34, 39):
            poke(st0 + k * sym["S_STRIDE"] + sym["O_FLAGS"], 0)
        cx, cy = cursor(43 * 32, 43 * 32)
        lines += [resume, cx, cy, "run 45",
                  "keydown 113", "run 20", "keyup 113", "run 40"]   # open ConYard modal
        for _ in range(11):                                          # item 11 = Slab4 (no 1x1 Slab, no direct HF)
            lines += ["keydown 134", "run 15", "keyup 134", "run 10"]
        lines += ["keydown 113", "run 20", "keyup 113", "run 470",   # confirm Slab4 -> READY
                  pause, "run 2"]
        peek("sl4_gty", sym["GHOST_TYPE"])
        peek("sl4_st1", m9_cy + sym["S_STATE"])
        cx, cy = cursor(43 * 32, 41 * 32)                            # empty 2x2 rock north of CY
        lines += [resume, cx, cy, "run 25", pause, "run 2"]
        peek("sl4_m1", sym["PL_MASK"])
        lines += [resume, "keydown 113", "run 20", "keyup 113", "run 55",  # place Slab4
                  pause, "run 2"]
        peek("sl4_ic", sym["MIS_SLAB_IC"])
        peek("sl4_r0a", sym["MAP_ICON"] + 41 * 64 + 42)              # hi byte = (43,41)
        peek("sl4_r0b", sym["MAP_ICON"] + 41 * 64 + 44)              # lo byte = (44,41)
        peek("sl4_r1a", sym["MAP_ICON"] + 42 * 64 + 42)              # hi byte = (43,42)
        peek("sl4_r1b", sym["MAP_ICON"] + 42 * 64 + 44)              # lo byte = (44,42)
        peek("sl4_s34", st0 + 34 * sym["S_STRIDE"] + sym["O_FLAGS"]) # must stay 0!
        # Re-enter Slab4 ghost on the same (43,41) cells -> PL_MASK must be 0 (no stacking!)
        poke(m9_cy + sym["S_STATE"], 2)
        poke(m9_cy + sym["S_OBJTYPE"], 1)
        poke(sym["GHOST_ON"], 1)
        poke(sym["GHOST_TYPE"], 1)
        poke(sym["PC_YD"], m9_cy)
        lines += [resume, "run 15", pause, "run 2"]
        peek("sl4_dup", sym["PL_MASK"])
        poke(sym["GHOST_ON"], 0)
        poke(m9_cy + sym["S_STATE"], 0)
        poke(m9_cy + sym["S_OBJTYPE"], 0o177777)
        # Fill slots 34..37 (total 38 occupied > old MAX_STRUCT=36), build & place Refinery -> slot 38!
        for k in range(34, 38):
            bk = st0 + k * sym["S_STRIDE"]
            poke(bk + sym["O_FLAGS"], 3)
            poke(bk + sym["O_TYPE"], 9)                              # dummy Windtrap at (2,2)
            poke(bk + sym["O_HOUSE"], 1)
            poke(bk + sym["O_POSX"], 2 * 256)
            poke(bk + sym["O_POSY"], 2 * 256)
            poke(bk + sym["O_HP"], 200)
        poke(sym["PROD_CLK"], 0)
        cx, cy = cursor(43 * 32, 43 * 32)
        lines += [resume, cx, cy, "run 25",
                  "keydown 113", "run 20", "keyup 113", "run 40",    # open ConYard modal
                  "keydown 134", "run 12", "keyup 134", "run 8",     # item 1 = Refinery
                  "keydown 113", "run 20", "keyup 113", "run 60",    # confirm Refinery
                  pause, "run 6"]
        poke(m9_cy + sym["S_COUNTDN"], 256)                          # fast-forward last build tick
        lines += [resume, "run 120", pause, "run 6"]
        cx, cy = cursor(45 * 32, 43 * 32)                            # empty 3x2 rock east of CY
        lines += [resume, cx, cy, "run 45",
                  "keydown 113", "run 20", "keyup 113", "run 95",    # place Refinery in slot 38!
                  pause, "run 6"]
        b_s38 = st0 + 38 * sym["S_STRIDE"]
        peek("ms50_fl", b_s38 + sym["O_FLAGS"])
        peek("ms50_ty", b_s38 + sym["O_TYPE"])
        peek("ms50_x", b_s38 + sym["O_POSX"])
        peek("ms50_y", b_s38 + sym["O_POSY"])
        peek("ms50_gh", sym["GHOST_ON"])

        # ---- M6-1: MCV deployment (refuse on sand, deploy on clear 2x2 rock) ----
        # Spawn player MCV (type 17, house 1) in unit slot 31 on Sand (37,48);
        # slot 39 is the next free STRUCTS slot.  A on selected MCV must refuse
        # on sand, then deploy to a ConYard on disconnected 2x2 rock (51,50).
        u_mcv = u + 31 * stride
        b_s39 = st0 + 39 * sym["S_STRIDE"]
        poke(b_s39 + sym["O_FLAGS"], 0)
        poke(b_s39 + sym["S_UPG"], 3)                 # H11: stale enemy S_UPG must be cleared!
        poke(u_mcv + sym["O_FLAGS"], 7)
        poke(u_mcv + sym["O_TYPE"], 17)               # MCV
        poke(u_mcv + sym["O_HOUSE"], 1 | (0xFF << 8)) # Atreides, seen
        poke(u_mcv + sym["O_HP"], 150)
        poke(u_mcv + sym["O_POSX"], 37 * 256)
        poke(u_mcv + sym["O_POSY"], 48 * 256)
        poke(u_mcv + ACT, 7)                          # ACT_STOP
        poke(u_mcv + sym["U_DESTX"], 0); poke(u_mcv + sym["U_SPEED"], 0)
        poke(u_mcv + sym["U_DESTY"], 0)
        poke(sym["SELECTED"], 31)
        cx, cy = cursor(37 * 32, 48 * 32)
        lines += [cx, cy, resume, "run 20",
                  "keydown 113", "run 20", "keyup 113", "run 55",
                  pause, "run 2"]
        peek("mcv_snd_fl", u_mcv + sym["O_FLAGS"])
        peek("mcv_snd_sel", sym["SELECTED"])
        peek("mcv_snd_s39", b_s39 + sym["O_FLAGS"])
        # Move MCV onto clear disconnected 2x2 rock (51,50..52,51) and press A
        poke(u_mcv + sym["O_POSX"], 51 * 256)
        poke(u_mcv + sym["O_POSY"], 50 * 256)
        poke(u_mcv + sym["O_FLAGS"], 7)
        poke(sym["SELECTED"], 31)
        cx, cy = cursor(51 * 32, 50 * 32)
        lines += [cx, cy, resume, "run 20",
                  "keydown 113", "run 20", "keyup 113", "run 55",
                  pause, "run 2"]
        peek("mcv_ok_fl", u_mcv + sym["O_FLAGS"])
        peek("mcv_ok_sel", sym["SELECTED"])
        peek("mcv_cy_fl", b_s39 + sym["O_FLAGS"])
        peek("mcv_cy_ty", b_s39 + sym["O_TYPE"])
        peek("mcv_cy_ho", b_s39 + sym["O_HOUSE"])
        peek("mcv_cy_hp", b_s39 + sym["O_HP"])
        peek("mcv_cy_x", b_s39 + sym["O_POSX"])
        peek("mcv_cy_y", b_s39 + sym["O_POSY"])
        peek("mcv_cy_upg", b_s39 + sym["S_UPG"])      # H11: M9 -> lvl 1 (not stale 3!)
        peek("mcv_cy_ic0", sym["MIS_CY_IC"])
        peek("mcv_cy_ic2", sym["MIS_CY_IC"] + 2)
        peek("mcv_m0", sym["MAP_ICON"] + 50 * 64 + 50)   # hi byte = (51,50)
        peek("mcv_m1", sym["MAP_ICON"] + 50 * 64 + 52)   # lo byte = (52,50)
        peek("mcv_m2", sym["MAP_ICON"] + 51 * 64 + 50)   # hi byte = (51,51)
        peek("mcv_m3", sym["MAP_ICON"] + 51 * 64 + 52)   # lo byte = (52,51)
        # Press A on the newly deployed ConYard -> opens build modal, then B closes
        lines += [resume, "keydown 113", "run 20", "keyup 113", "run 40",
                  pause, "run 2"]
        peek("mcv_cy_mo", sym["MENU_OPEN"])
        lines += [resume, "keydown 107", "run 20", "keyup 107", "run 40",
                  pause, "run 2"]

        # ---- M6-2 (1): In-place structure repair via text modal (NEVER on 1st click!) ----
        # (a) Non-builder Refinery in slot 38 at (45,43): damage 900 -> 860,
        #     1st A opens Mode B REFINERY modal (SF_REPAIR stays 0!); 2nd A
        #     confirms REPAIR -> SF_REPAIR set, HOV_FL=1; next A+A confirms
        #     STOP REPAIR -> SF_REPAIR clears; A+A restarts & heals +14/tick
        #     to 900 in 3 ticks spending 3*3 = 9 credits (500 -> 491).
        b_s38 = st0 + 38 * sym["S_STRIDE"]
        poke(h1 + sym["H_CREDITS"], 500)
        poke(sym["SELECTED"], 0xFFFF)
        poke(b_s38 + sym["O_HP"], 860)
        poke(b_s38 + sym["S_HPMAX"], 900)
        poke(b_s38 + sym["S_FLAGS2"], 0)
        poke(sym["PROD_CLK"], 0)
        cx, cy = cursor(45 * 32 + 16, 43 * 32 + 16)
        lines += [cx, cy, resume, "run 45",
                  "keydown 113", "run 20", "keyup 113", "run 45",
                  pause, "run 2"]
        peek("rep_s1_mo", sym["MENU_OPEN"])         # 1 (modal opened!)
        peek("rep_s1_fl0", b_s38 + sym["S_FLAGS2"]) # 0 (NO single-click repair!)
        lines += [resume, "keydown 113", "run 20", "keyup 113", "run 45",
                  pause, "run 2"]
        peek("rep_s1_fl", b_s38 + sym["S_FLAGS2"])  # 4 (SF_REPAIR enabled via modal)
        peek("rep_s1_hov", sym["HOV_FL"])           # 1 (REPAIR)
        # Re-open modal while repairing -> confirm STOP REPAIR -> SF_REPAIR clears!
        lines += [resume,
                  "keydown 113", "run 20", "keyup 113", "run 45",
                  "keydown 113", "run 20", "keyup 113", "run 45",
                  pause, "run 2"]
        peek("rep_s1_stp", b_s38 + sym["S_FLAGS2"]) # 0 (STOP REPAIR worked!)
        # Re-enable REPAIR via modal & let it heal 860 -> 900 (-9 cr -> 491)
        poke(sym["PROD_CLK"], 0)
        lines += [resume,
                  "keydown 113", "run 20", "keyup 113", "run 45",
                  "keydown 113", "run 20", "keyup 113", "run 360",
                  pause, "run 2"]
        peek("rep_s1_hp", b_s38 + sym["O_HP"])
        peek("rep_s1_fl2", b_s38 + sym["S_FLAGS2"])
        peek("rep_s1_cr", h1 + sym["H_CREDITS"])
        # (b) Damaged builder ConYard in slot 39 at (51,50): damage 800 -> 780,
        #     press A -> modal opens, UP wraps to trailing REPAIR item, A starts
        #     repair -> heals 780 -> 800 in 2 ticks spending 2*3 = 6 credits.
        poke(h1 + sym["H_CREDITS"], 500)
        poke(b_s39 + sym["O_HP"], 780)
        poke(b_s39 + sym["S_HPMAX"], 800)
        poke(b_s39 + sym["S_FLAGS2"], 0)
        poke(sym["PROD_CLK"], 0)
        poke(sym["PWR_CLK"], 0)
        cx, cy = cursor(51 * 32 + 16, 50 * 32 + 16)
        lines += [cx, cy, resume, "run 25",
                  "keydown 113", "run 20", "keyup 113", "run 45",
                  "keydown 154", "run 15", "keyup 154", "run 10",
                  "keydown 113", "run 20", "keyup 113", "run 320",
                  pause, "run 2"]
        peek("rep_cy_hp", b_s39 + sym["O_HP"])
        peek("rep_cy_fl", b_s39 + sym["S_FLAGS2"])
        peek("rep_cy_cr", h1 + sym["H_CREDITS"])

        # ---- M6-2 (2): Repair Facility (type 13) vehicle docking & heal (S6 section D) ----
        # Place Repair Facility in slot 40 at (47,50) (3x2: 47..49, 50..51) and
        # damaged player Tank (type 9, max 200, cost 300 -> 2 cr/tick) in unit
        # slot 30 at (46,50) with 175 HP.  Select Tank, click Repair -> docks on
        # center bay pad (48,51), heals 175 -> 189 -> 200 (4 cr), ejects cleanly.
        b_s40 = st0 + 40 * sym["S_STRIDE"]
        poke(b_s40 + sym["O_FLAGS"], 7)
        poke(b_s40 + sym["O_TYPE"], 13)
        poke(b_s40 + sym["O_HOUSE"], 1)
        poke(b_s40 + sym["O_POSX"], 47 * 256)
        poke(b_s40 + sym["O_POSY"], 50 * 256)
        poke(b_s40 + sym["O_HP"], 1800)
        poke(b_s40 + sym["S_HPMAX"], 1800)
        poke(b_s40 + sym["S_STATE"], 0)
        poke(b_s40 + sym["S_OBJTYPE"], 0xFFFF)
        poke(b_s40 + sym["S_FLAGS2"], 0)
        u_rtk = u + 30 * stride
        poke(u_rtk + sym["O_FLAGS"], 7)
        poke(u_rtk + sym["O_TYPE"], 9)
        poke(u_rtk + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_rtk + sym["O_HP"], 175)
        poke(u_rtk + sym["O_POSX"], 46 * 256)
        poke(u_rtk + sym["O_POSY"], 50 * 256)
        poke(u_rtk + ACT, 7)
        poke(u_rtk + sym["U_REFINE"], 0)
        poke(u_rtk + sym["U_TARGATK"], 0)
        poke(h1 + sym["H_CREDITS"], 500)
        poke(sym["SELECTED"], 30)
        poke(sym["PROD_CLK"], 0)
        # Unveil Repair Facility cells (47..49, 50..51) in MAP_FOG
        poke(sym["MAP_FOG"] + 50 * 8 + 4, 0xFFFF)
        poke(sym["MAP_FOG"] + 50 * 8 + 6, 0xFFFF)
        poke(sym["MAP_FOG"] + 51 * 8 + 4, 0xFFFF)
        poke(sym["MAP_FOG"] + 51 * 8 + 6, 0xFFFF)
        cx, cy = cursor(48 * 32, 50 * 32)
        lines += [cx, cy, resume, "run 30",
                  "keydown 113", "run 20", "keyup 113", "run 10",
                  pause, "run 2"]
        peek("rf_dk_fl", u_rtk + sym["O_FLAGS"])
        peek("rf_dk_x", u_rtk + sym["O_POSX"])
        peek("rf_dk_y", u_rtk + sym["O_POSY"])
        peek("rf_dk_st", b_s40 + sym["S_STATE"])
        peek("rf_dk_lk", b_s40 + sym["O_TYPE"])      # hi byte = S_LINKED
        peek("rf_dk_sel", sym["SELECTED"])
        lines += [resume, "run 150", pause, "run 2"]
        peek("rf_ej_hp", u_rtk + sym["O_HP"])
        peek("rf_ej_fl", u_rtk + sym["O_FLAGS"])
        peek("rf_ej_ref", u_rtk + sym["U_REFINE"])
        peek("rf_ej_x", u_rtk + sym["O_POSX"])
        peek("rf_ej_y", u_rtk + sym["O_POSY"])
        peek("rf_ej_st", b_s40 + sym["S_STATE"])
        peek("rf_ej_lk", b_s40 + sym["O_TYPE"])
        peek("rf_ej_cr", h1 + sym["H_CREDITS"])

        # ---- M6-3: Palace superweapons (Atreides Fremen, Ordos Saboteur, Harkonnen Death Hand) ----
        # Clean up M6-2 test objects and clear unit pool so OBJ_ALLOC starts cleanly at slot 0.
        poke(b_s40 + sym["O_FLAGS"], 0)
        poke(b_s39 + sym["O_FLAGS"], 0)
        for k in range(NU):
            poke(u + k * stride + sym["O_FLAGS"], 0)

        b_s41 = st0 + 41 * sym["S_STRIDE"]
        b_s42 = st0 + 42 * sym["S_STRIDE"]
        # Unveil rows 49..53 cols 32..63 so Palace & targets are visible
        for ry in range(49, 54):
            poke(sym["MAP_FOG"] + ry * 8 + 4, 0xFFFF)
            poke(sym["MAP_FOG"] + ry * 8 + 6, 0xFFFF)
        # 1) Atreides Palace at (47,50): recharge 1 -> 0 (ready), HOV_FL==2 (READY),
        #    A spawns 2 Fremen Troopers (type 3, house 3, HP 220, ACT_HUNT) & deals x4 dmg (32)!
        poke(b_s41 + sym["O_FLAGS"], 3)
        poke(b_s41 + sym["O_TYPE"], 2)              # Palace (type 2)
        poke(b_s41 + sym["O_HOUSE"], 1)             # Atreides
        poke(b_s41 + sym["O_HP"], 1000)
        poke(b_s41 + sym["S_HPMAX"], 1000)
        poke(b_s41 + sym["O_POSX"], 47 * 256)
        poke(b_s41 + sym["O_POSY"], 50 * 256)
        poke(b_s41 + sym["S_OBJTYPE"], 0xFFFF)
        poke(b_s41 + sym["S_FLAGS2"], 0)
        poke(b_s41 + sym["S_STATE"], 0)
        poke(b_s41 + sym["S_COUNTDN"], 1)           # 1 palace tick (60 game ticks) away
        poke(sym["PROD_CLK"], 25)                   # fires 5 ticks later -> PAL_HALF=2 (even) -> ready!
        poke(sym["PAL_HALF"], 1)
        poke(sym["SELECTED"], 0xFFFF)
        poke(sym["HOV_OBJ"], 0xFFFF)
        cx, cy = cursor(48 * 32 + 16, 51 * 32 + 16)
        lines += [cx, cy, resume, "run 45", pause, "run 2"]
        peek("pal_a_st1", b_s41 + sym["S_STATE"])   # 1 = specialReady
        peek("pal_a_hov", sym["HOV_FL"])            # 2 = READY on status bar row 2
        poke(sym["PROD_CLK"], 0)
        # 1st A opens PALACE Mode B modal (LAUNCH / EXIT); 2nd A launches Fremen!
        lines += [resume, "keydown 113", "run 20", "keyup 113", "run 45", pause, "run 2"]
        peek("pal_a_mo1", sym["MENU_OPEN"])         # 1 (modal opened)
        lines += [resume, "keydown 113", "run 20", "keyup 113", "run 50", pause, "run 6"]
        peek("pal_a_st2", b_s41 + sym["S_STATE"])   # 0 (recharging)
        peek("pal_a_cd2", b_s41 + sym["S_COUNTDN"]) # 230 (180+50)
        pu0 = u + 0 * stride
        pu1 = u + 1 * stride
        pu2 = u + 2 * stride
        peek("pal_f1_fl", pu0 + sym["O_FLAGS"])
        peek("pal_f1_ty", pu0 + sym["O_TYPE"])      # 3 (Troopers)
        peek("pal_f1_ho", pu0 + sym["O_HOUSE"])     # 3 (Fremen)
        peek("pal_f1_hp", pu0 + sym["O_HP"])        # 220 (double HP)
        peek("pal_f1_ac", pu0 + ACT)                # ACT_HUNT (11)
        peek("pal_f2_fl", pu1 + sym["O_FLAGS"])
        peek("pal_f2_ho", pu1 + sym["O_HOUSE"])     # 3 (Fremen)
        # Test Fremen x4 damage (32 vs 8): place enemy Tank at (46,51), Fremen pu0 at (46,49) facing South
        poke(pu1 + sym["O_FLAGS"], 0)
        poke(pu0 + sym["O_POSX"], 46 * 256)
        poke(pu0 + sym["O_POSY"], 49 * 256)
        poke(pu0 + FD, 128 << 8)                    # face South, fireDelay=0
        poke(pu0 + sym["U_TARGATK"], 3)             # slot 2 + 1
        poke(pu0 + sym["U_DELAY"], 0)
        poke(pu0 + sym["U_SPEED"], 0)
        poke(pu2 + sym["O_FLAGS"], 7)
        poke(pu2 + sym["O_TYPE"], 9)                # Tank
        poke(pu2 + sym["O_HOUSE"], 4)               # Sardaukar enemy
        poke(pu2 + sym["O_HP"], 200)
        poke(pu2 + sym["O_POSX"], 46 * 256)
        poke(pu2 + sym["O_POSY"], 51 * 256)
        poke(pu2 + ACT, 7)                          # ACT_STOP
        poke(pu2 + sym["U_SPEED"], 0)               # clear any stale SCENA009 mid-step
        poke(pu2 + sym["U_ROUTEI"], 0)
        poke(pu2 + sym["U_TSPD"], 0)
        lines += [resume, "run 55", pause, "run 6"]
        peek("pal_f_ehp", pu2 + sym["O_HP"])        # 200 - 32 = 168 (x4 MD Fremen damage!)

        # 2) Ordos Palace: A spawns Saboteur (type 6, 40 HP); attack enemy ConYard -> 500 dmg blast!
        for k in range(NU):
            poke(u + k * stride + sym["O_FLAGS"], 0)

        poke(sym["MIS_HEADER"] + 10, 2)             # switch player house -> Ordos (2)
        poke(b_s41 + sym["O_HOUSE"], 2)
        poke(b_s41 + sym["S_STATE"], 1)
        poke(b_s41 + sym["S_COUNTDN"], 0)
        poke(sym["PROD_CLK"], 0)
        poke(sym["PAL_HALF"], 0)
        poke(sym["PWR_CLK"], 0)                    # don't trigger 900t Harvester replace during M6-4
        lines += [cx, cy, resume, "run 15",
                  "keydown 113", "run 20", "keyup 113", "run 45",
                  "keydown 113", "run 20", "keyup 113", "run 55", pause, "run 2"]
        peek("pal_o_st2", b_s41 + sym["S_STATE"])   # 0
        peek("pal_o_cd2", b_s41 + sym["S_COUNTDN"]) # 365 (240+125)
        peek("pal_sb_fl", pu0 + sym["O_FLAGS"])
        peek("pal_sb_ty", pu0 + sym["O_TYPE"])      # 6 (Saboteur)
        peek("pal_sb_ho", pu0 + sym["O_HOUSE"])     # 2 (Ordos)
        peek("pal_sb_hp", pu0 + sym["O_HP"])        # 40
        # Place enemy ConYard b_s42 at (45,50), Saboteur at (46,49) -> detonates for 500 dmg!
        poke(b_s42 + sym["O_FLAGS"], 3)
        poke(b_s42 + sym["O_TYPE"], 8)              # ConYard (2x2, 800 HP)
        poke(b_s42 + sym["O_HOUSE"], 4)
        poke(b_s42 + sym["O_HP"], 800)
        poke(b_s42 + sym["S_HPMAX"], 800)
        poke(b_s42 + sym["O_POSX"], 45 * 256)
        poke(b_s42 + sym["O_POSY"], 50 * 256)
        poke(b_s42 + sym["S_OBJTYPE"], 0xFFFF)
        poke(pu0 + sym["O_POSX"], 46 * 256)
        poke(pu0 + sym["O_POSY"], 49 * 256)
        poke(pu0 + sym["U_TARGATK"], 0x8000 | 43)   # struct slot 42 + 1
        poke(pu0 + ACT, 0)                          # ACT_ATTACK
        poke(pu0 + sym["U_DELAY"], 0)
        poke(sym["PROD_CLK"], 0)                    # deterministic: no mid-test AI repair tick
        lines += [resume, "run 60", pause, "run 2"]
        peek("pal_sb_dead", pu0 + sym["O_FLAGS"])   # bit 0 clear (self-destructed)
        peek("pal_sb_shp", b_s42 + sym["O_HP"])     # 800 - 500 = 300!

        # 3) Harkonnen Palace: A enters Death Hand target-pick, B cancels cleanly, A again +
        #    target click launches Death Hand (type 18) -> 17-blast cluster hits b_s42!
        for k in range(NU):
            poke(u + k * stride + sym["O_FLAGS"], 0)

        poke(sym["MIS_HEADER"] + 10, 0)             # switch player house -> Harkonnen (0)
        poke(b_s41 + sym["O_HOUSE"], 0)
        poke(b_s41 + sym["S_STATE"], 1)
        poke(b_s41 + sym["S_COUNTDN"], 0)
        poke(b_s42 + sym["O_FLAGS"], 3)
        poke(b_s42 + sym["O_HP"], 800)
        poke(b_s42 + sym["O_POSX"], 52 * 256)       # 5 cells east of Palace
        poke(b_s42 + sym["O_POSY"], 50 * 256)
        lines += [cx, cy, resume, "run 15",
                  "keydown 113", "run 20", "keyup 113", "run 45",
                  "keydown 113", "run 20", "keyup 113", "run 55", pause, "run 2"]
        peek("pal_h_tgt1", sym["PAL_TGT"])          # == b_s41
        peek("pal_h_cur1", sym["CUR_KIND"])         # 1 (crosshair)
        # B cancels target-pick while keeping Palace ready!
        lines += [resume, "keydown 107", "run 20", "keyup 107", "run 10", pause, "run 2"]
        peek("pal_h_tgt2", sym["PAL_TGT"])          # 0
        peek("pal_h_st2", b_s41 + sym["S_STATE"])   # still 1 (ready)
        # A opens modal -> A confirms LAUNCH (enters target-pick) -> move to (53,51) -> A launches!
        cx2, cy2 = cursor(53 * 32 + 16, 51 * 32 + 16)
        poke(sym["PROD_CLK"], 0)
        lines += [resume, "keydown 113", "run 20", "keyup 113", "run 45",
                  "keydown 113", "run 20", "keyup 113", "run 55",
                  pause, "run 2", cx2, cy2, resume, "run 15",
                  "keydown 113", "run 20", "keyup 113", "run 55", pause, "run 2"]
        peek("pal_h_tgt3", sym["PAL_TGT"])          # 0 (launched)
        peek("pal_h_st3", b_s41 + sym["S_STATE"])   # 0 (recharging)
        peek("pal_h_cd3", b_s41 + sym["S_COUNTDN"]) # 700 (300+400)
        peek("pal_dh_ty", shot0 + sym["O_TYPE"])      # 18 (Death Hand)
        # Let Death Hand fly 5 cells & detonate its 17-blast cluster!
        lines += [resume, "run 110", pause, "run 2"]
        peek("pal_dh_fl2", shot0 + sym["O_FLAGS"])    # bit 0 clear (detonated & freed)
        peek("pal_dh_shp", b_s42 + sym["O_HP"])     # heavily damaged / 0!
        peek("pal_dh_sfl", b_s42 + sym["O_FLAGS"])
        # Restore Atreides player house & clean up test structs before M6-4
        poke(sym["MIS_HEADER"] + 10, 1)
        poke(b_s41 + sym["O_FLAGS"], 0)
        poke(b_s42 + sym["O_FLAGS"], 0)
        # Clear any unit AI_BASE_TICK queued in b_hf while Atreides was temporarily AI
        poke(b_hf + sym["S_STATE"], 0)
        poke(b_hf + sym["S_OBJTYPE"], 0o177777)
        poke(b_hf + sym["S_FLAGS2"], 0)

        # ---- M6-4: Starport CHOAM market & Frigate delivery (S6) ----
        for k in range(NU):
            poke(u + k * stride + sym["O_FLAGS"], 0)

        peek("sp_cn", sym["CHOAM_N"])               # 7 non-Thopter offers on SCENA009
        peek("sp_t0", sym["CHOAM_TAB"])             # lo=type(13 Trike), hi=stock(5)
        peek("sp_p0", sym["CHOAM_TAB"] + 2)         # price in [90..240] (60..160% of 150)
        poke(b_s41 + sym["O_FLAGS"], 3)
        poke(b_s41 + sym["O_TYPE"], 11)             # Starport (type 11, 3x3)
        poke(b_s41 + sym["O_HOUSE"], 1)             # Atreides
        poke(b_s41 + sym["O_HP"], 1000)
        poke(b_s41 + sym["S_HPMAX"], 1000)
        poke(b_s41 + sym["O_POSX"], 47 * 256)
        poke(b_s41 + sym["O_POSY"], 50 * 256)
        poke(b_s41 + sym["S_STATE"], 0)
        poke(b_s41 + sym["S_OBJTYPE"], 0xFFFF)
        poke(b_s41 + sym["S_FLAGS2"], 0)
        poke(h1 + sym["H_CREDITS"], 2000)
        poke(sym["SELECTED"], 0xFFFF)
        poke(sym["FRIG_BUSY"], 0)
        poke(sym["PROD_CLK"], 0)
        poke(sym["PAL_HALF"], 0)
        poke(sym["PWR_CLK"], 0)                    # don't trigger 900t Harvester replace during M6-4
        cx, cy = cursor(48 * 32, 51 * 32)
        # Press A on Starport -> opens CHOAM modal
        lines += [cx, cy, resume, "run 15",
                  "keydown 113", "run 20", "keyup 113", "run 40", pause, "run 2"]
        peek("sp_mo1", sym["MENU_OPEN"])
        # Press A on item 0 (Trike) -> deducts credits & stock, starts 10-step countdown
        lines += [resume, "keydown 113", "run 20", "keyup 113", "run 40", pause, "run 2"]
        peek("sp_mo2", sym["MENU_OPEN"])
        peek("sp_cr2", h1 + sym["H_CREDITS"])
        peek("sp_t0_2", sym["CHOAM_TAB"])           # hi=stock(4)
        peek("sp_st2", b_s41 + sym["S_STATE"])      # 1
        peek("sp_ot2", b_s41 + sym["S_OBJTYPE"])    # 13 (Trike)
        peek("sp_cd2", b_s41 + sym["S_COUNTDN"])    # 10
        # Fast-forward countdown 1 -> 0: Frigate launches from map edge, locks Starport!
        poke(b_s41 + sym["S_COUNTDN"], 1)
        poke(sym["PROD_CLK"], 25)
        poke(sym["PAL_HALF"], 1)
        lines += [resume, "run 65", pause, "run 2"]
        peek("sp_fb1", sym["FRIG_BUSY"])            # nonzero (Frigate record)
        peek("sp_st3", b_s41 + sym["S_STATE"])      # 0 (order dispatched)
        # Clicking A on Starport while Frigate is en route must NOT open modal
        lines += [resume, "keydown 113", "run 20", "keyup 113", "run 12", pause, "run 2"]
        peek("sp_mo3", sym["MENU_OPEN"])            # 0
        # Wait for Frigate to fly in from south edge (14 cells) and drop Trike beside Starport
        lines += [resume, "run 420", pause, "run 2"]
        peek("sp_fb2", sym["FRIG_BUSY"])            # 0 (delivered!)
        peek("sp_f_x", pu1 + sym["O_POSX"])
        peek("sp_f_y", pu1 + sym["O_POSY"])
        peek("sp_f_st", pu1 + sym["U_AMOUNT"])
        peek("sp_f_fl", pu1 + sym["O_FLAGS"])
        peek("sp_u0_fl", pu0 + sym["O_FLAGS"])      # active (bit 0) & visible (bit 3 clear)
        peek("sp_u0_ty", pu0 + sym["O_TYPE"])       # 13 (Trike)
        peek("sp_u0_ho", pu0 + sym["O_HOUSE"])      # 1 (Atreides)
        peek("sp_u0_ac", pu0 + ACT)                 # 1 (ACT_GUARD)
        peek("sp_u0_x", pu0 + sym["O_POSX"])
        peek("sp_u0_y", pu0 + sym["O_POSY"])
        # Clean up M6-4 test objects before M6-5
        poke(b_s41 + sym["O_FLAGS"], 0)
        poke(pu0 + sym["O_FLAGS"], 0)
        poke(pu1 + sym["O_FLAGS"], 0)

        # ---- M6-5: Enemy base AI completion (rebuild, auto-repair <50%, Palace auto-fire) ----
        for k in range(16):
            poke(sym["AI_REB_TAB"] + k * 2, 0)
        for k in range(NU):
            poke(u + k * stride + sym["O_FLAGS"], 0)

        h0 = sym["HOUSES"]                          # Harkonnen (house 0)
        poke(h0 + sym["H_CREDITS"], 2000)
        b_s43 = st0 + 43 * sym["S_STRIDE"]
        # Seed enemy ConYard (slot 41 at 45,50) + enemy Windtrap (slot 42 at 47,50, 10 HP)
        poke(b_s41 + sym["O_FLAGS"], 3)
        poke(b_s41 + sym["O_TYPE"], 8)              # ConYard
        poke(b_s41 + sym["O_HOUSE"], 0)             # Harkonnen
        poke(b_s41 + sym["O_HP"], 800)
        poke(b_s41 + sym["S_HPMAX"], 800)
        poke(b_s41 + sym["O_POSX"], 45 * 256)
        poke(b_s41 + sym["O_POSY"], 50 * 256)
        poke(b_s41 + sym["S_STATE"], 0)
        poke(b_s41 + sym["S_OBJTYPE"], 0xFFFF)
        poke(b_s41 + sym["S_FLAGS2"], 0)
        poke(b_s42 + sym["O_FLAGS"], 3)
        poke(b_s42 + sym["O_TYPE"], 9)              # Windtrap
        poke(b_s42 + sym["O_HOUSE"], 0)             # Harkonnen
        poke(b_s42 + sym["O_HP"], 10)
        poke(b_s42 + sym["S_HPMAX"], 400)
        poke(b_s42 + sym["O_POSX"], 47 * 256)
        poke(b_s42 + sym["O_POSY"], 50 * 256)
        poke(b_s42 + sym["S_STATE"], 0)
        poke(b_s42 + sym["S_OBJTYPE"], 0xFFFF)
        poke(b_s42 + sym["S_FLAGS2"], 0)
        # Player Tank at (46,48) shoots b_s42 -> destroys Windtrap & queues AI_REB_TAB[0]!
        poke(pu0 + sym["O_FLAGS"], 7)
        poke(pu0 + sym["O_TYPE"], 9)                # Tank
        poke(pu0 + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(pu0 + sym["O_HP"], 200)
        poke(pu0 + sym["O_POSX"], 46 * 256)
        poke(pu0 + sym["O_POSY"], 48 * 256)
        poke(pu0 + FD, 128 << 8)
        poke(pu0 + ACT, 0)                          # ACT_ATTACK
        poke(pu0 + sym["U_TARGATK"], 0x8000 | 43)   # struct slot 42 + 1
        poke(pu0 + sym["U_DELAY"], 0)
        # Hold PROD_CLK negative during destruction so PROD_TICK never races AI_REB_TAB[0] peek
        poke(sym["PROD_CLK"], 0xFF80)
        poke(sym["PWR_CLK"], 0)                    # don't trigger 900t Harvester replace during M6-5
        lines += [resume, "run 135", pause, "run 2"]
        peek("m65_dfl", b_s42 + sym["O_FLAGS"])     # 0 (destroyed -> rubble)
        peek("m65_rq0", sym["AI_REB_TAB"])          # 9 | (0<<8) = Windtrap, house 0
        peek("m65_ra0", sym["AI_REB_TAB"] + 2)      # (50<<6) | 47 = 3247
        # Remove player Tank; tick PROD_TICK -> enemy ConYard starts rebuild!
        poke(pu0 + sym["O_FLAGS"], 0)
        poke(sym["PROD_CLK"], 25)
        lines += [resume, "run 25", pause, "run 2"]
        peek("m65_cst", b_s41 + sym["S_STATE"])     # 1 (rebuilding)
        peek("m65_cot", b_s41 + sym["S_OBJTYPE"])   # 9 (Windtrap)
        peek("m65_clk", b_s41 + sym["O_TYPE"])      # hi byte = S_LINKED == 1
        # Fast-forward rebuild completion -> enemy Windtrap placed back at (47,50)!
        poke(b_s41 + sym["S_COUNTDN"], 256)
        poke(sym["PROD_CLK"], 25)
        lines += [resume, "run 85", pause, "run 2"]
        peek("m65_cst2", b_s41 + sym["S_STATE"])    # 0 (idle again)
        peek("m65_rq1", sym["AI_REB_TAB"])          # 0 (dequeued)
        for k in range(33, 44):
            sk = st0 + k * sym["S_STRIDE"]
            peek(f"m65_s{k}_fl", sk + sym["O_FLAGS"])
            peek(f"m65_s{k}_ty", sk + sym["O_TYPE"])
            peek(f"m65_s{k}_ho", sk + sym["O_HOUSE"])
            peek(f"m65_s{k}_x", sk + sym["O_POSX"])
            peek(f"m65_s{k}_y", sk + sym["O_POSY"])
            peek(f"m65_s{k}_hp", sk + sym["O_HP"])
        # 2) AI auto-repair below 50% HP: damage enemy ConYard 800 -> 350, watch it enable SF_REPAIR & heal (+8/tick on M9)
        poke(h0 + sym["H_CREDITS"], 500)
        poke(b_s41 + sym["O_HP"], 350)
        poke(b_s41 + sym["S_FLAGS2"], 0)
        poke(sym["PROD_CLK"], 25)
        lines += [resume, "run 90", pause, "run 2"]
        peek("m65_rp_fl", b_s41 + sym["S_FLAGS2"])  # bit 2 (SF_REPAIR) set
        peek("m65_rp_hp", b_s41 + sym["O_HP"])      # > 350 (healed +8/tick)
        peek("m65_rp_cr", h0 + sym["H_CREDITS"])    # < 500
        # 3) AI Palace auto-fire: Harkonnen Palace hits ready -> auto-launches Death Hand (type 18) at player!
        for k in range(NU):
            poke(u + k * stride + sym["O_FLAGS"], 0)

        poke(b_s43 + sym["O_FLAGS"], 3)
        poke(b_s43 + sym["O_TYPE"], 2)              # Palace
        poke(b_s43 + sym["O_HOUSE"], 0)             # Harkonnen (Death Hand)
        poke(b_s43 + sym["O_HP"], 1000)
        poke(b_s43 + sym["S_HPMAX"], 1000)
        poke(b_s43 + sym["O_POSX"], 45 * 256)
        poke(b_s43 + sym["O_POSY"], 52 * 256)
        poke(b_s43 + sym["S_STATE"], 0)
        poke(b_s43 + sym["S_COUNTDN"], 1)           # ready on next 60-tick cadence
        poke(b_s43 + sym["S_FLAGS2"], 0)
        poke(sym["PROD_CLK"], 25)
        poke(sym["PAL_HALF"], 1)
        poke(sym["PWR_CLK"], 0)                    # don't trigger 900t Harvester replace mid-test
        lines += [resume, "run 20", pause, "run 2"]
        peek("m65_pl_st", b_s43 + sym["S_STATE"])   # 0 (fired & reset!)
        peek("m65_pl_cd", b_s43 + sym["S_COUNTDN"]) # 700 (Harkonnen recharge)
        peek("m65_dh_fl", shot0 + sym["O_FLAGS"])     # active Death Hand missile
        peek("m65_dh_ty", shot0 + sym["O_TYPE"])      # 18 (Death Hand)
        peek("m65_dh_ho", shot0 + sym["O_HOUSE"])     # 0 (Harkonnen)
        # Clean up M6-5 test objects before M7-1 minimap & M9 ST_OT==0 win check
        for k in range(33, 44):
            if k != 38:                             # keep player Refinery in slot 38!
                poke(st0 + k * sym["S_STRIDE"] + sym["O_FLAGS"], 0)
        for k in range(NU):
            poke(u + k * stride + sym["O_FLAGS"], 0)


        # ---- M7-1: Bottom-right battle-edge minimap (Outpost, odd scroll, offline, Pause toggle) ----
        # M9 starts with no Outpost: black minimap + white player structs + yellow viewport + red border
        # (m9_mm_act==1, m9_mm_on==0 on shotM9).  Now activate a player Outpost (type 18) at (45,45)
        # slot 41 + unveiled enemy Tank at (46,44) slot 0.
        b_mm = st0 + 41 * sym["S_STRIDE"]
        poke(b_mm + sym["O_FLAGS"], 7)
        poke(b_mm + sym["O_TYPE"], 18)              # Outpost
        poke(b_mm + sym["O_HOUSE"], 1)              # Atreides
        poke(b_mm + sym["O_POSX"], 45 * 256)
        poke(b_mm + sym["O_POSY"], 45 * 256)
        poke(b_mm + sym["O_HP"], 500)
        poke(b_mm + sym["S_HPMAX"], 500)
        poke(b_mm + sym["S_STATE"], 0)
        poke(b_mm + sym["S_FLAGS2"], 0)
        b_mmw = st0 + 42 * sym["S_STRIDE"]
        poke(b_mmw + sym["O_FLAGS"], 7)
        poke(b_mmw + sym["O_TYPE"], 9)              # Windtrap (+100 power)
        poke(b_mmw + sym["O_HOUSE"], 1)
        poke(b_mmw + sym["O_POSX"], 43 * 256)
        poke(b_mmw + sym["O_POSY"], 45 * 256)
        poke(b_mmw + sym["O_HP"], 400)
        poke(b_mmw + sym["S_HPMAX"], 400)
        poke(b_mmw + sym["S_STATE"], 0)
        poke(b_mmw + sym["S_FLAGS2"], 0)
        poke(h1 + sym["H_BUILTH"], 4)               # bit 2 = Outpost (type 18)
        poke(h1 + sym["H_POWERPROD"], 400)
        poke(h1 + sym["H_POWERUSE"], 100)
        poke(sym["PWR_CLK"], 0)
        u_mme = u + 0 * stride
        poke(u_mme + sym["O_FLAGS"], 7)
        poke(u_mme + sym["O_TYPE"], 9)              # Tank
        poke(u_mme + sym["O_HOUSE"], 4 | (0xFF << 8))  # Sardaukar enemy
        poke(u_mme + sym["O_POSX"], 46 * 256)
        poke(u_mme + sym["O_POSY"], 44 * 256)
        poke(u_mme + sym["O_HP"], 200)
        poke(u_mme + ACT, 7)                        # ACT_STOP
        poke(sym["CUR_X"], 43 * 32)
        poke(sym["CUR_Y"], 43 * 32)
        lines += [resume, "run 105", pause, "run 10"]
        peek("mm_act1", sym["MM_ACTIVE"])
        peek("mm_on1", sym["MM_ONLINE"])
        shotM9Mm = td / "m9_mm.bmp"; lines.append(f"screenshot {shotM9Mm}")
        # Live M9 (64x64) minimap-ON frame-rate check (4 seconds = 200 vsyncs)
        lines += [resume]
        peek("mm_fc0", sym["FRAME_CNT"])
        lines += ["run 200"]
        peek("mm_fc1", sym["FRAME_CNT"])
        # 1) Scroll LEFT 8 px from even CAM_X -> odd SCROLL_XB_V (verifies fixed-HUD radar!)
        poke(sym["CUR_X"], 43 * 32 - 8)
        poke(sym["CUR_Y"], 43 * 32)
        lines += ["run 60", pause, "run 14"]
        peek("mm_odd_xb", sym["SCROLL_XB_V"])
        peek("mm_odd_rs", sym["RESTARTS"])
        shotMmOdd = td / "mm_odd.bmp"; lines.append(f"screenshot {shotMmOdd}")
        # 2) Scroll RIGHT 24 px & DOWN 24 px with dirty rows queued -> verifies both
        #    viewport update (no dirty-row starvation!) and dirty-row draining.
        poke(sym["CUR_X"], 43 * 32 + 16)
        poke(sym["CUR_Y"], 43 * 32 + 24)
        poke(sym["MM_RMASK"], 0xFFFF)
        poke(sym["MM_RMASK"] + 2, 0xFFFF)
        lines += [resume, "run 65", pause, "run 14"]
        peek("mm_scr_rs", sym["RESTARTS"])
        peek("mm_scr_cx", sym["CAM_X"])
        peek("mm_scr_mcx", sym["MM_CAM_X"])
        peek("mm_scr_rm0", sym["MM_RMASK"])
        shotMmScr = td / "mm_scr.bmp"; lines.append(f"screenshot {shotMmScr}")
        # 3) Low-power offline radar: H_POWERPROD=0 (< H_POWERUSE) -> red border, player structs + yellow viewport
        poke(h1 + sym["H_POWERPROD"], 0)
        poke(h1 + sym["H_POWERUSE"], 100)
        lines += [resume, "run 45", pause, "run 10"]
        peek("mm_off_act", sym["MM_ACTIVE"])
        peek("mm_off_on", sym["MM_ONLINE"])
        peek("mm_off_pp", h1 + sym["H_POWERPROD"])
        peek("mm_off_pu", h1 + sym["H_POWERUSE"])
        shotMmOff = td / "mm_off.bmp"; lines.append(f"screenshot {shotMmOff}")
        poke(h1 + sym["H_POWERPROD"], 400)
        lines += [resume, "run 45", pause, "run 10"]
        peek("mm_on2", sym["MM_ONLINE"])
        # 4) Battle Pause modal RADAR: ON -> OFF (row 3) -> repairs bottom-right corner
        lines += [resume,
                  "keydown 153", "run 20", "keyup 153", "run 65",
                  "keydown 134", "run 15", "keyup 134", "run 10",
                  "keydown 134", "run 15", "keyup 134", "run 10",
                  "keydown 134", "run 15", "keyup 134", "run 10",
                  "keydown 113", "run 15", "keyup 113", "run 10",
                  "keydown 107", "run 20", "keyup 107", "run 65",
                  pause, "run 6"]
        peek("mm_opt0", sym["MM_OPT"])
        peek("mm_act0", sym["MM_ACTIVE"])
        shotMmTog = td / "mm_tog.bmp"; lines.append(f"screenshot {shotMmTog}")
        poke(sym["MM_OPT"], 1)
        poke(h1 + sym["H_BUILTH"], 0)
        poke(b_mm + sym["O_FLAGS"], 0)
        poke(b_mmw + sym["O_FLAGS"], 0)
        poke(u_mme + sym["O_FLAGS"], 0)

        # ---- M7-2 (1): Double Fire (firesTwice bit 10, >50% HP vs <=50% HP) ----
        # Full-HP SiegeTank (type 10, max 300 HP, reload 90) at (43,45) facing East
        # shoots enemy Tank at (46,45): shot 1 sets UF_TWICE (040) & fireDelay 5..6;
        # shot 2 clears UF_TWICE & sets full reload ~90; damaged <=150 HP skips double fire.
        for k in range(NU):
            for off in range(0, stride, 2):
                poke(u + k * stride + off, 0)
        u_df0 = u + 0 * stride
        u_df1 = u + 1 * stride
        poke(u_df0 + sym["O_FLAGS"], 7)
        poke(u_df0 + sym["O_TYPE"], 10)            # SiegeTank (firesTwice=1, dmg=45)
        poke(u_df0 + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_df0 + sym["O_POSX"], 43 * 256)
        poke(u_df0 + sym["O_POSY"], 46 * 256)       # row 46 -> muzzle at row 45 (clear of CY/Ref!)
        poke(u_df0 + sym["O_HP"], 300)              # > 150 (full HP)
        poke(u_df0 + FD, 64 << 8)                   # facing East, fireDelay=0
        poke(u_df0 + ACT, 0)                        # ACT_ATTACK
        poke(u_df0 + sym["U_TARGATK"], 2)           # slot 1 + 1
        poke(u_df0 + sym["U_DELAY"], 0)
        poke(u_df1 + sym["O_FLAGS"], 7)
        poke(u_df1 + sym["O_TYPE"], 9)              # enemy Tank (200 HP)
        poke(u_df1 + sym["O_HOUSE"], 4 | (0xFF << 8))
        poke(u_df1 + sym["O_POSX"], 46 * 256)
        poke(u_df1 + sym["O_POSY"], 46 * 256)
        poke(u_df1 + sym["O_HP"], 200)
        poke(u_df1 + ACT, 7)                       # ACT_STOP
        poke(sym["CB_CLK"], 4)
        lines += [resume, "run 12", pause, "run 2"]
        peek("df_fl1", u_df0 + sym["O_FLAGS"])     # bit 5 (UF_TWICE=040) set
        peek("df_fd1", u_df0 + FD)                 # lo byte fireDelay <= 6
        lines += [resume, "run 115", pause, "run 2"]
        peek("df_fl2", u_df0 + sym["O_FLAGS"])     # UF_TWICE cleared after 2nd shot
        peek("df_fd2", u_df0 + FD)                 # lo byte fireDelay >= 50 (full reload)
        peek("df_ehp", u_df1 + sym["O_HP"])        # <= 110 (hit by BOTH 45-dmg shots!)
        # Now damage SiegeTank to 150 HP (== maxhp/2) -> double fire disabled!
        poke(u_df0 + sym["O_HP"], 150)
        poke(u_df0 + FD, 64 << 8)                  # fireDelay=0
        poke(sym["CB_CLK"], 4)
        lines += [resume, "run 12", pause, "run 2"]
        peek("df_fl3", u_df0 + sym["O_FLAGS"])     # UF_TWICE stays 0
        peek("df_fd3", u_df0 + FD)                 # full reload >= 75

        # ---- M7-2 (2): Sonic Tank piercing line blast + sonicProtection ----
        # Player SonicTank (type 12) at (42,46) fires East through:
        #   u_sn1 Tank (44,46, 200 HP) -> damaged
        #   u_sn2 SonicTank (45,46, 110 HP, sonicProtection) -> 110 HP immune!
        #   u_sn3 Tank (46,46, 200 HP) -> pierced & damaged!
        #   b_sn4 Windtrap (47,46, 400 HP) -> pierced & damaged!
        for k in range(NU):
            poke(u + k * stride + sym["O_FLAGS"], 0)

        u_sn0 = u + 0 * stride
        u_sn1 = u + 1 * stride
        u_sn2 = u + 2 * stride
        u_sn3 = u + 3 * stride
        b_sn4 = st0 + 43 * sym["S_STRIDE"]
        poke(u_sn0 + sym["O_FLAGS"], 7)
        poke(u_sn0 + sym["O_TYPE"], 12)            # SonicTank
        poke(u_sn0 + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_sn0 + sym["O_POSX"], 42 * 256)
        poke(u_sn0 + sym["O_POSY"], 46 * 256)
        poke(u_sn0 + sym["O_HP"], 110)
        poke(u_sn0 + FD, 64 << 8)                  # East, fireDelay=0
        poke(u_sn0 + ACT, 0)                       # ACT_ATTACK
        poke(u_sn0 + sym["U_TARGATK"], 2)          # target u_sn1 (slot 1 + 1)
        poke(u_sn0 + sym["U_DELAY"], 0)
        for u_t, tx, ty_u, hp_u in ((u_sn1, 44, 9, 200), (u_sn2, 45, 12, 110), (u_sn3, 46, 9, 200)):
            poke(u_t + sym["O_FLAGS"], 7)
            poke(u_t + sym["O_TYPE"], ty_u)
            poke(u_t + sym["O_HOUSE"], 4 | (0xFF << 8))
            poke(u_t + sym["O_POSX"], tx * 256)
            poke(u_t + sym["O_POSY"], 46 * 256)
            poke(u_t + sym["O_HP"], hp_u)
            poke(u_t + ACT, 7)                     # ACT_STOP
        poke(b_sn4 + sym["O_FLAGS"], 3)
        poke(b_sn4 + sym["O_TYPE"], 9)             # enemy Windtrap at (47,46)
        poke(b_sn4 + sym["O_HOUSE"], 4)
        poke(b_sn4 + sym["O_POSX"], 47 * 256)
        poke(b_sn4 + sym["O_POSY"], 46 * 256)
        poke(b_sn4 + sym["O_HP"], 400)
        poke(b_sn4 + sym["S_HPMAX"], 400)
        poke(sym["CB_CLK"], 4)
        lines += [resume, "run 110", pause, "run 2"]
        peek("sn_hp1", u_sn1 + sym["O_HP"])        # < 200 (front target hit)
        peek("sn_hp2", u_sn2 + sym["O_HP"])        # == 110 (SonicTank immune!)
        peek("sn_hp3", u_sn3 + sym["O_HP"])        # < 200 (pierced behind!)
        peek("sn_hp4", b_sn4 + sym["O_HP"])        # < 400 (structure pierced!)
        poke(b_sn4 + sym["O_FLAGS"], 0)

        # ---- M7-2 (3): Deviator gas mind-control, immunities & wear-off ----
        # Switch player house to Ordos (2) so Harkonnen (0) & Fremen (3) are hostile
        # under unified enemy-alliance HOUSE_SIDE (restored to 1 after test).
        poke(sym["MIS_HEADER"] + 10, 2)
        # (a) Deviator (type 8) ignores enemy structures (U_TARGATK stays 0).
        for k in range(NU):
            for off in range(0, stride, 2):
                poke(u + k * stride + off, 0)
        u_dv0 = u + 0 * stride
        u_dv1 = u + 1 * stride
        u_dv2 = u + 2 * stride
        u_dv3 = u + 3 * stride
        poke(b_sn4 + sym["O_FLAGS"], 3)            # enemy Windtrap at (44,48)
        poke(b_sn4 + sym["O_TYPE"], 9)
        poke(b_sn4 + sym["O_HOUSE"], 0)
        poke(b_sn4 + sym["O_POSX"], 44 * 256)
        poke(b_sn4 + sym["O_POSY"], 48 * 256)
        poke(b_sn4 + sym["O_HP"], 400)
        poke(u_dv0 + sym["O_FLAGS"], 7)
        poke(u_dv0 + sym["O_TYPE"], 8)             # Ordos Deviator
        poke(u_dv0 + sym["O_HOUSE"], 2 | (0xFF << 8))
        poke(u_dv0 + sym["O_POSX"], 43 * 256)
        poke(u_dv0 + sym["O_POSY"], 48 * 256)
        poke(u_dv0 + sym["O_HP"], 120)
        poke(u_dv0 + FD, 64 << 8)
        poke(u_dv0 + ACT, 3)                       # ACT_GUARD
        poke(u_dv0 + sym["U_TARGATK"], 0)
        poke(u_dv0 + sym["U_DELAY"], 0)
        poke(sym["CB_CLK"], 4)
        lines += [resume, "run 18", pause, "run 2"]
        peek("dv_nost", u_dv0 + sym["U_TARGATK"])  # must stay 0 (ignores structure!)
        poke(b_sn4 + sym["O_FLAGS"], 0)
        # (b) Fire GRocket at Harkonnen Tank (45,48) with nearby immune Fremen & Saboteur
        poke(u_dv1 + sym["O_FLAGS"], 7)
        poke(u_dv1 + sym["O_TYPE"], 9)             # Harkonnen Tank (toughness 200)
        poke(u_dv1 + sym["O_HOUSE"], 0 | (0xFF << 8))
        poke(u_dv1 + sym["O_POSX"], 45 * 256)
        poke(u_dv1 + sym["O_POSY"], 48 * 256)
        poke(u_dv1 + sym["O_HP"], 200)
        poke(u_dv1 + ACT, 7)                       # ACT_STOP
        poke(u_dv2 + sym["O_FLAGS"], 7)
        poke(u_dv2 + sym["O_TYPE"], 3)             # Fremen Troopers (immune!)
        poke(u_dv2 + sym["O_HOUSE"], 3 | (0xFF << 8))
        poke(u_dv2 + sym["O_POSX"], 45 * 256)
        poke(u_dv2 + sym["O_POSY"], 49 * 256)
        poke(u_dv2 + sym["O_HP"], 110)
        poke(u_dv2 + ACT, 7)
        poke(u_dv3 + sym["O_FLAGS"], 7)
        poke(u_dv3 + sym["O_TYPE"], 6)             # Harkonnen Saboteur (isNotDeviatable!)
        poke(u_dv3 + sym["O_HOUSE"], 0 | (0xFF << 8))
        poke(u_dv3 + sym["O_POSX"], 44 * 256)
        poke(u_dv3 + sym["O_POSY"], 48 * 256)
        poke(u_dv3 + sym["O_HP"], 40)
        poke(u_dv3 + ACT, 7)
        poke(u_dv1 + sym["U_AMOUNT"], 0)           # clear any stale U_DEV
        poke(u_dv0 + sym["U_TARGATK"], 2)          # aim at u_dv1 (slot 1 + 1)
        poke(u_dv0 + ACT, 0)                       # ACT_ATTACK
        poke(u_dv0 + FD, 64 << 8)
        poke(u_dv0 + sym["U_DELAY"], 0)            # clear AI_GUARD scan delay from (a)
        poke(sym["DEV_CLK"], 0)
        poke(sym["RND_SEED"], 42422)               # next 28 RND bytes all < 175 (< 175 chance!)
        poke(sym["CB_CLK"], 4)
        lines += [resume, "run 70", pause, "run 2"]
        peek("dv_ho1", u_dv1 + sym["O_HOUSE"])     # lo byte == 2 (now Ordos!)
        peek("dv_hp1", u_dv1 + sym["O_HP"])        # == 200 (0 dmg gas!)
        peek("dv_tm1", u_dv1 + sym["U_AMOUNT"])    # hi byte = U_DEV (119..120)
        peek("dv_oh1", u_dv1 + sym["U_SPEED"])     # hi byte = U_OHOUSE (0=Harkonnen)
        peek("dv_fr_h", u_dv2 + sym["O_HOUSE"])    # Fremen stays 3
        peek("dv_sb_h", u_dv3 + sym["O_HOUSE"])    # Saboteur stays 0
        # (c) 60-tick timer wear (-1)
        poke(u_dv0 + sym["O_FLAGS"], 0)
        poke(u_dv2 + sym["O_FLAGS"], 0)
        poke(u_dv3 + sym["O_FLAGS"], 0)
        poke(sym["DEV_CLK"], 11)                   # triggers on next combat tick
        poke(sym["CB_CLK"], 4)
        lines += [resume, "run 12", pause, "run 2"]
        peek("dv_tm2", u_dv1 + sym["U_AMOUNT"])    # hi byte = U_DEV decreased by 1!
        # (d) Damage hit snaps Ordos-deviated unit right back to Harkonnen (MD toughness 128 > 120)
        poke(u_dv1 + ACT, 7)                       # keep deviated Tank still
        poke(u_dv2 + sym["O_FLAGS"], 7)
        poke(u_dv2 + sym["O_TYPE"], 9)             # Harkonnen Tank shoots u_dv1
        poke(u_dv2 + sym["O_HOUSE"], 0 | (0xFF << 8))
        poke(u_dv2 + sym["O_POSX"], 47 * 256)
        poke(u_dv2 + sym["O_POSY"], 48 * 256)
        poke(u_dv2 + sym["O_HP"], 200)
        poke(u_dv2 + FD, 192 << 8)                 # West, fireDelay=0
        poke(u_dv2 + sym["U_TSPD"], 0)
        poke(u_dv2 + sym["U_DESTX"], 0)
        poke(u_dv2 + sym["U_DESTY"], 0)
        poke(u_dv2 + ACT, 0)
        poke(u_dv2 + sym["U_TARGATK"], 2)          # slot 1 + 1
        poke(u_dv2 + sym["U_DELAY"], 0)
        poke(sym["CB_CLK"], 4)
        lines += [resume, "run 90", pause, "run 2"]
        peek("dv_ho2", u_dv1 + sym["O_HOUSE"])     # lo byte == 0 (reverted to Harkonnen!)
        peek("dv_tm3", u_dv1 + sym["U_AMOUNT"])    # hi byte = U_DEV == 0!
        peek("dv_hp2", u_dv1 + sym["O_HP"])        # < 200 (hit landed!)
        poke(sym["MIS_HEADER"] + 10, 1)            # restore Atreides player house
        for k in range(NU):
            poke(u + k * stride + sym["O_FLAGS"], 0)

        # ---- M7-3 (1): Tracked & Harvester infantry crushing (S3) ----
        # (a) Tank (mt=1) drives onto enemy Soldier (mt=0) & crushes it (kills+1)
        # (b) Harvester (mt=2) clicked directly on enemy Soldier drives over & crushes
        # (c) Trike (mt=3, wheeled) blocked by enemy Soldier (survives!)
        # (d) Tank never crushes allied Atreides Soldier (survives!)
        for k in range(NU):
            for off in range(0, stride, 2):
                poke(u + k * stride + off, 0)
        poke(sym["KILLED_ENEMY"], 0)
        poke(sym["PWR_CLK"], 0)                    # keep 900-tick OVC_CHECK_HARV out of M7-3 (1)/(2)/(3)
        poke(sym["REINF_N"], 0)                    # M4b-2 REINF already verified; prevent mid-test OVM_REINF_SPAWN
        # M6-5 Enemy AI already verified; idle enemy factories/rebuild queue so
        # OVC_SPAWN_UNIT_FACT / OVA_AI_REB_PLACE cannot stall M7-3 (1)/(2)/(3).
        for _ri in range(8):
            poke(sym["AI_REB_TAB"] + _ri * 4, 0)
            poke(sym["AI_REB_TAB"] + _ri * 4 + 2, 0)
        for _si in range(32):
            poke(st0 + _si * sym["S_STRIDE"] + sym["S_STATE"], 0)
        for _hi in (0, 2, 4, 5):
            poke(sym["HOUSES"] + _hi * sym["H_STRIDE"] + sym["H_FLAGS"], 0)
        u_cr0 = u + 0 * stride                     # player Tank (42,46)
        u_cr1 = u + 1 * stride                     # enemy Soldier (44,46)
        u_cr2 = u + 2 * stride                     # player Harvester (42,47)
        u_cr3 = u + 3 * stride                     # enemy Soldier (44,47)
        u_cr4 = u + 4 * stride                     # player Trike (42,49)
        u_cr5 = u + 5 * stride                     # enemy Soldier (44,49)
        u_cr6 = u + 6 * stride                     # player Tank (42,50)
        u_cr7 = u + 7 * stride                     # allied Soldier (44,50)
        for uu, ty, ho, x, y, hp in (
            (u_cr0, 9,  1, 42, 46, 200), (u_cr1, 4, 4, 44, 46, 20),
            (u_cr2, 16, 1, 42, 47, 150), (u_cr3, 4, 4, 44, 47, 20),
            (u_cr4, 13, 1, 42, 49, 100), (u_cr5, 4, 4, 44, 49, 20),
            (u_cr6, 9,  1, 42, 50, 200), (u_cr7, 4, 1, 44, 50, 20),
        ):
            poke(uu + sym["O_FLAGS"], 7)
            poke(uu + sym["O_TYPE"], ty)
            poke(uu + sym["O_HOUSE"], ho | (0xFF << 8))
            poke(uu + sym["O_POSX"], x * 256 + 128)
            poke(uu + sym["O_POSY"], y * 256 + 128)
            poke(uu + sym["O_HP"], hp)
            poke(uu + FD, 64 << 8)                 # face East
            poke(uu + ACT, 7)                      # ACT_STOP
        # Order Tank -> (44,46), Trike -> (44,49), Tank -> (44,50) via ACT_MOVE;
        # click Harvester (slot 2) directly onto enemy Soldier (44,47) via FIRE!
        for uu, gx, gy in ((u_cr0, 44, 46), (u_cr4, 44, 49), (u_cr6, 44, 50)):
            poke(uu + sym["U_GOALX"], gx)
            poke(uu + sym["U_GOALY"], gy)
            poke(uu + FD, 250 | (64 << 8))         # delay gun shots so freed crush slots stay empty
            poke(uu + ACT, 1)                      # ACT_MOVE
        poke(sym["SELECTED"], 2)
        poke(sym["HARV_CLK"], 0)                   # keep idle Harvester from auto-harvesting before A
        cx, cy = cursor(44 * 32 + 16, 47 * 32 + 16)
        lines += [cx, cy, resume, "run 40",
                  "keydown 113", "run 20", "keyup 113", "run 210",
                  pause, "run 4"]
        peek("cr_e1_fl", u_cr1 + sym["O_FLAGS"])   # 0 (crushed by Tank!)
        peek("cr_e3_fl", u_cr3 + sym["O_FLAGS"])   # 0 (crushed by Harvester!)
        peek("cr_e5_fl", u_cr5 + sym["O_FLAGS"])   # active (Trike blocked!)
        peek("cr_e5_hp", u_cr5 + sym["O_HP"])      # 20
        peek("cr_t4_ac", u_cr4 + ACT)              # H9: blocked Trike enters ACT_GUARD (3)!
        peek("cr_t6_x", u_cr6 + sym["O_POSX"])     # H1: Tank stopped <=43 (no allied stack!)
        peek("cr_a7_fl", u_cr7 + sym["O_FLAGS"])   # active (allied Soldier safe!)
        peek("cr_kills", sym["KILLED_ENEMY"])      # >= 2
        for k in range(NU):
            for off in range(0, stride, 2):
                poke(u + k * stride + off, 0)

        # ---- M7-3 (2): Partial Slab4 ("what fits") placement (S6) ----
        # (43..44,41..42) already paved with Slab; placing Slab4 at (42,41) covers
        # rock (42,41),(42,42) + existing slab (43,41),(43,42) -> PL_MASK==0x5,
        # places cleanly and stamps ONLY (42,41) and (42,42)!
        poke(sym["PWR_CLK"], 0)                    # keep OVC_CHECK_HARV out of run 25 window
        poke(m9_cy + sym["S_STATE"], 2)
        poke(m9_cy + sym["S_OBJTYPE"], 1)          # Slab4
        poke(sym["GHOST_ON"], 1)
        poke(sym["GHOST_TYPE"], 1)
        poke(sym["PC_YD"], m9_cy)
        poke(sym["SELECTED"], 0xFFFF)
        cx, cy = cursor(42 * 32, 41 * 32)
        lines += [cx, cy, resume, "run 75", pause, "run 4"]
        peek("ps4_mk", sym["PL_MASK"])             # 0x5 (bits 0 and 2 only!)
        lines += [resume, "keydown 113", "run 20", "keyup 113", "run 90", pause, "run 4"]
        peek("ps4_gh", sym["GHOST_ON"])            # 0 (placed!)
        peek("ps4_ic0", sym["MAP_ICON"] + 41 * 64 + 42)  # lo=(42,41) == 37
        peek("ps4_ic2", sym["MAP_ICON"] + 42 * 64 + 42)  # lo=(42,42) == 37

        # ---- M7-3 (3): Slab-based initial building HP (S6) ----
        # Place Windtrap (max 400 HP) on:
        #   (a) 0 slabs (45,45) -> 200/400 HP (slot 33)
        #   (b) 2/4 slabs (41,41) -> 300/400 HP (slot 34)
        #   (c) 4/4 slabs (43,41) -> 400/400 HP (slot 35)
        for slot_i in range(33, 44):
            if slot_i != 38:
                poke(st0 + slot_i * sym["S_STRIDE"] + sym["O_FLAGS"], 0)
        for tag, slot_i, px_s, py_s in (("s0", 33, 45, 45), ("s2", 34, 41, 41), ("s4", 35, 43, 41)):
            bsi = st0 + slot_i * sym["S_STRIDE"]
            poke(bsi + sym["O_FLAGS"], 0)
            poke(m9_cy + sym["S_STATE"], 2)
            poke(m9_cy + sym["S_OBJTYPE"], 9)      # Windtrap (400 max HP)
            poke(sym["GHOST_ON"], 1)
            poke(sym["GHOST_TYPE"], 9)
            poke(sym["PC_YD"], m9_cy)
            cx, cy = cursor(px_s * 32, py_s * 32)
            lines += [cx, cy, resume, "run 35",
                      "keydown 113", "run 20", "keyup 113", "run 90", pause, "run 4"]
            peek(f"shp_{tag}_fl", bsi + sym["O_FLAGS"])
            peek(f"shp_{tag}_hp", bsi + sym["O_HP"])
            peek(f"shp_{tag}_mx", bsi + sym["S_HPMAX"])
        for slot_i in (33, 34, 35):
            poke(st0 + slot_i * sym["S_STRIDE"] + sym["O_FLAGS"], 0)

        # ---- M7-3 (4): Structure upgrades (Outpost-gated, unlock + morph, S6) ----
        # HiTech (slot 39, S_UPG=0) at (47,46): item 1 (Thopter) locked -> UP wraps
        # to UPGRADE row -> 10 ticks charges 50% (250 cr), S_UPG 0->1 -> Thopter unlocked!
        # LightFactory (slot 40, S_UPG=1) at (47,48): upgrade 1->2 morphs -> HeavyFactory (1200 HP)!
        poke(sym["MM_OPT"], 0)                     # keep minimap off during upgrade test
        poke(h1 + sym["H_BUILTH"], 4)              # Outpost built (gates upgrades!)
        poke(h1 + sym["H_CREDITS"], 1000)
        b_ht = st0 + 39 * sym["S_STRIDE"]
        poke(b_ht + sym["S_UPG"], 0)
        poke(b_ht + sym["O_FLAGS"], 7)
        poke(b_ht + sym["O_TYPE"], 5)              # HiTech (cost 500 -> upg 250)
        poke(b_ht + sym["O_HOUSE"], 1)
        poke(b_ht + sym["O_POSX"], 47 * 256)
        poke(b_ht + sym["O_POSY"], 46 * 256)
        poke(b_ht + sym["O_HP"], 1000)
        poke(b_ht + sym["S_HPMAX"], 1000)          # full type_hp -> only UPGRADE trailing row
        poke(b_ht + sym["S_STATE"], 0)
        poke(b_ht + sym["S_OBJTYPE"], 0xFFFF)
        poke(b_ht + sym["S_FLAGS2"], 0)
        cx, cy = cursor(47 * 32, 46 * 32)
        # Try locked item 1 (Thopter) -> rejected (S_STATE stays 0)
        lines += [cx, cy, resume, "run 40",
                  "keydown 113", "run 20", "keyup 113", "run 45",
                  "keydown 134", "run 15", "keyup 134", "run 10",
                  "keydown 113", "run 20", "keyup 113", "run 75", pause, "run 4"]
        peek("upg_lk_st", b_ht + sym["S_STATE"])   # 0 (locked!)
        # Open modal -> UP wraps to UPGRADE row -> A starts 10-tick upgrade
        poke(sym["PROD_CLK"], 0)
        lines += [resume,
                  "keydown 113", "run 20", "keyup 113", "run 45",
                  "keydown 154", "run 15", "keyup 154", "run 10",
                  "keydown 113", "run 20", "keyup 113", "run 75", pause, "run 4"]
        peek("upg_st1", b_ht + sym["S_STATE"])     # 1
        peek("upg_fl1", b_ht + sym["S_FLAGS2"])    # 8 (SF_UPG)
        # Run 10 build ticks (300 game ticks = ~460 vsyncs + OVC_UPGRADE_DONE)
        lines += [resume, "run 580", pause, "run 4"]
        peek("upg_st2", b_ht + sym["S_STATE"])     # 0 (done!)
        peek("upg_lv2", b_ht + sym["S_UPG"])       # 1
        peek("upg_cr2", h1 + sym["H_CREDITS"])     # 750 (1000 - 250)
        # Now item 1 (Thopter) is UNLOCKED!
        lines += [resume,
                  "keydown 113", "run 20", "keyup 113", "run 45",
                  "keydown 134", "run 15", "keyup 134", "run 10",
                  "keydown 113", "run 20", "keyup 113", "run 75", pause, "run 4"]
        peek("upg_th_st", b_ht + sym["S_STATE"])   # 1
        peek("upg_th_ot", b_ht + sym["S_OBJTYPE"]) # 1 (Thopter!)
        # Morph test: LightFactory lvl 1 -> upgrade completes -> HeavyFactory (type 4, 1200 HP)
        b_lf = st0 + 40 * sym["S_STRIDE"]
        poke(b_lf + sym["S_UPG"], 1)
        poke(b_lf + sym["O_FLAGS"], 7)
        poke(b_lf + sym["O_TYPE"], 3)              # LightFactory
        poke(b_lf + sym["O_HOUSE"], 1)
        poke(b_lf + sym["O_POSX"], 47 * 256)
        poke(b_lf + sym["O_POSY"], 48 * 256)
        poke(b_lf + sym["O_HP"], 400)
        poke(b_lf + sym["S_HPMAX"], 400)
        poke(b_lf + sym["S_STATE"], 1)
        poke(b_lf + sym["S_OBJTYPE"], 3)
        poke(b_lf + sym["S_COUNTDN"], 256)         # 1 tick to finish!
        poke(b_lf + sym["S_FLAGS2"], 8)            # SF_UPG
        poke(sym["MAP_ICON"] + 48 * 64 + 46, 0)    # clear (47,48) hi byte to verify H6 restamp
        poke(sym["PWR_CLK"], 0)                    # deterministic: no low-power decay during morph check
        poke(sym["PROD_CLK"], 28)
        lines += [resume, "run 85", pause, "run 4"]
        peek("upg_mf_ty", b_lf + sym["O_TYPE"])    # 4 (HeavyFactory!)
        peek("upg_mf_hp", b_lf + sym["O_HP"])      # 1200
        peek("upg_mf_lv", b_lf + sym["S_UPG"])     # 0
        peek("upg_mf_ic", sym["MAP_ICON"] + 48 * 64 + 46)  # H6: hi byte != 0 (HF restamped!)
        peek("upg_mf_hb", h1 + sym["H_BUILT"])     # H6: bit 4 (HF) set, bit 3 (LF) clear!
        poke(b_ht + sym["O_FLAGS"], 0)
        poke(b_lf + sym["O_FLAGS"], 0)
        poke(h1 + sym["H_BUILTH"], 0)
        poke(sym["MM_OPT"], 1)

        # ---- M7-3 (5): Carryall vehicle-repair ferrying (S5/S6) ----
        # Idle Carryall auto-fetches <50% HP guarding Tank to Repair Facility,
        # docks it on pad (48,51), heals to 200 HP, and ejects it!
        for k in range(NU):
            for off in range(0, stride, 2):
                poke(u + k * stride + off, 0)
        b_crp = st0 + 39 * sym["S_STRIDE"]
        poke(b_crp + sym["O_FLAGS"], 7)
        poke(b_crp + sym["O_TYPE"], 13)            # Repair Facility (3x2 at 47..49, 50..51)
        poke(b_crp + sym["O_HOUSE"], 1)
        poke(b_crp + sym["O_POSX"], 47 * 256)
        poke(b_crp + sym["O_POSY"], 50 * 256)
        poke(b_crp + sym["O_HP"], 1800)
        poke(b_crp + sym["S_HPMAX"], 1800)
        poke(b_crp + sym["S_STATE"], 0)
        poke(b_crp + sym["S_OBJTYPE"], 0xFFFF)
        poke(b_crp + sym["S_FLAGS2"], 0)
        poke(h1 + sym["H_CREDITS"], 500)
        u_ctk = u + 0 * stride                     # damaged player Tank (80/200 HP) at (43,50)
        u_cca = u + 1 * stride                     # owned idle player Carryall at (45,50)
        poke(u_ctk + sym["O_FLAGS"], 7)
        poke(u_ctk + sym["O_TYPE"], 9)
        poke(u_ctk + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_ctk + sym["O_POSX"], 43 * 256)
        poke(u_ctk + sym["O_POSY"], 50 * 256)
        poke(u_ctk + sym["U_ORIGIN"], 50 * 64 + 43)
        poke(u_ctk + sym["O_HP"], 80)              # < 50% of 200 -> auto-summons Carryall!
        poke(u_ctk + ACT, 3)                       # ACT_GUARD
        poke(u_cca + sym["O_FLAGS"], 7)
        poke(u_cca + sym["O_TYPE"], 0)             # Carryall
        poke(u_cca + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_cca + sym["O_POSX"], 45 * 256)
        poke(u_cca + sym["O_POSY"], 50 * 256)
        poke(u_cca + sym["O_HP"], 100)
        poke(u_cca + ACT, 7)
        poke(sym["CB_CLK"], 4)
        poke(sym["PWR_CLK"], 0)                    # don't trigger 900t Harvester replace mid-test
        lines += [resume, "run 260", pause, "run 4"]
        peek("crf_dk_st", b_crp + sym["S_STATE"])  # 2 (docked in Repair!)
        peek("crf_dk_fl", u_ctk + sym["O_FLAGS"])  # bit 3 set (docked)
        # Wait for healing 80 -> 200 HP (9 repair ticks * 30 = 270 game ticks ~ 450 vsyncs)
        lines += [resume, "run 560", pause, "run 4"]
        peek("crf_ej_hp", u_ctk + sym["O_HP"])     # 200 (fully healed!)
        peek("crf_ej_fl", u_ctk + sym["O_FLAGS"])  # bit 3 clear (ejected!)
        poke(b_crp + sym["O_FLAGS"], 0)
        for k in range(NU):
            for off in range(0, stride, 2):
                poke(u + k * stride + off, 0)

        # ---- M7-3 (6): Ornithopters (autonomous strafe, MiniRocket 56 dmg, anti-air) ----
        # Clear all structures (keep END_CLK=0) so Thopter & enemies only see each other!
        for k in range(sym["MAX_STRUCT"]):
            poke(st0 + k * sym["S_STRIDE"] + sym["O_FLAGS"], 0)
        poke(sym["END_CLK"], 0o140000)
        u_th0 = u + 0 * stride                     # player Thopter (type 1)
        u_th1 = u + 1 * stride                     # enemy ground Tank (ignores Thopter!)
        u_th2 = u + 2 * stride                     # enemy anti-air Launcher (targets Thopter!)
        poke(u_th0 + sym["O_FLAGS"], 7)
        poke(u_th0 + sym["O_TYPE"], 1)             # Thopter
        poke(u_th0 + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_th0 + sym["O_POSX"], 40 * 256)
        poke(u_th0 + sym["O_POSY"], 46 * 256)
        poke(u_th0 + sym["O_HP"], 25)              # plenty HP to survive test Launcher shot
        poke(u_th0 + FD, 64 << 8)                  # East, fireDelay=0
        poke(u_th0 + ACT, 7)
        poke(u_th1 + sym["O_FLAGS"], 7)
        poke(u_th1 + sym["O_TYPE"], 9)             # Tank (not anti-air)
        poke(u_th1 + sym["O_HOUSE"], 4 | (0xFF << 8))
        poke(u_th1 + sym["O_POSX"], 45 * 256)
        poke(u_th1 + sym["O_POSY"], 46 * 256)
        poke(u_th1 + sym["O_HP"], 200)
        poke(u_th1 + ACT, 3)                       # ACT_GUARD
        poke(u_th2 + sym["O_FLAGS"], 7)
        poke(u_th2 + sym["O_TYPE"], 7)             # Launcher (anti-air!)
        poke(u_th2 + sym["O_HOUSE"], 4 | (0xFF << 8))
        poke(u_th2 + sym["O_POSX"], 45 * 256)
        poke(u_th2 + sym["O_POSY"], 47 * 256)
        poke(u_th2 + sym["O_HP"], 100)
        poke(u_th2 + FD, 250)                      # delay Launcher firing so Thopter completes run
        poke(u_th2 + ACT, 3)                       # ACT_GUARD
        poke(sym["CB_CLK"], 4)
        lines += [resume, "run 25", pause, "run 4"]
        peek("th_ln_tg", u_th2 + sym["U_TARGATK"]) # 1 (Launcher acquires Thopter slot 0+1!)
        peek("th_brk", u_th0 + sym["U_AMOUNT"])    # lo byte == 1 (MD unit.emc: immediate break-off after shot!)
        lines += [resume, "run 45", pause, "run 4"]
        peek("th_tk_tg", u_th1 + sym["U_TARGATK"]) # 0 (Tank ignores Thopter even after hit!)
        peek("th_ehp", u_th1 + sym["O_HP"])        # <= 144 (hit by 57-dmg MiniRockets!)
        for k in range(NU):
            for off in range(0, stride, 2):
                poke(u + k * stride + off, 0)

        # ---- M7-3 (7): Follow/convoy chained unit movement (A-only attach, deselect on order) ----
        # 3 player Tanks: A (slot 0) at (44,47), B (slot 1) at (43,47), C (slot 2) at (42,47),
        # plus Harvester H (slot 3) at (41,47).
        # Select C -> A on B (attaches C->B, deselects!) -> A on B (selects B) -> A on A (attaches B->A, deselects!)
        # -> attach H->C (A-only) -> select A -> move A to (48,47) (deselects!): all march East as convoy;
        # Harvester keeps U_TARGMOV across >25 ticks; killing A clears B's U_TARGMOV!
        poke(sym["END_CLK"], 0o140000)
        u_fa = u + 0 * stride
        u_fb = u + 1 * stride
        u_fc = u + 2 * stride
        u_fh = u + 3 * stride
        for uu, x, ty in ((u_fa, 44, 9), (u_fb, 43, 9), (u_fc, 42, 9), (u_fh, 41, 16)):
            poke(uu + sym["O_FLAGS"], 7)
            poke(uu + sym["O_TYPE"], ty)
            poke(uu + sym["O_HOUSE"], 1 | (0xFF << 8))
            poke(uu + sym["O_POSX"], x * 256 + 128)
            poke(uu + sym["O_POSY"], 47 * 256 + 128)
            poke(uu + sym["O_HP"], 200)
            poke(uu + FD, 64 << 8)
            poke(uu + ACT, 7)
        poke(sym["SELECTED"], 2)                   # select C
        # Press A only (113) on B at (43,47) -> C follows B, SELECTED becomes -1!
        cx, cy = cursor(43 * 32 + 16, 47 * 32 + 16)
        lines += [cx, cy, resume, "run 30",
                  "keydown 113", "run 20", "keyup 113", "run 12",
                  pause, "run 4"]
        peek("flw_cb", u_fc + sym["U_TARGMOV"])    # 2 (B = slot 1 + 1)
        peek("flw_sel1", sym["SELECTED"])          # 65535 (-1, NOT autoselected!)
        # Press A on B (selects B), then move cursor to A and press A only -> B follows A, SELECTED = -1!
        lines += [resume, "keydown 113", "run 20", "keyup 113", "run 12"]
        cx, cy = cursor(44 * 32 + 16, 47 * 32 + 16)
        lines += [cx, cy, "run 30",
                  "keydown 113", "run 20", "keyup 113", "run 12",
                  pause, "run 4"]
        peek("flw_ba", u_fb + sym["U_TARGMOV"])    # 1 (A = slot 0 + 1)
        peek("flw_sel2", sym["SELECTED"])          # 65535 (-1, NOT autoselected!)
        # Attach Harvester H (slot 3) to C (slot 2) using A-only
        poke(sym["SELECTED"], 3)
        cx, cy = cursor(42 * 32 + 16, 47 * 32 + 16)
        lines += [cx, cy, resume, "run 30",
                  "keydown 113", "run 20", "keyup 113", "run 12",
                  pause, "run 4"]
        peek("flw_hc", u_fh + sym["U_TARGMOV"])    # 3 (C = slot 2 + 1)
        # Select A with A, move leader A to (48,47) -> SELECTED = -1 & convoy marches East!
        poke(sym["END_CLK"], 0o140000)
        cx, cy = cursor(44 * 32 + 16, 47 * 32 + 16)
        lines += [cx, cy, resume, "run 30",
                  "keydown 113", "run 20", "keyup 113", "run 12"]
        cx, cy = cursor(48 * 32 + 16, 47 * 32 + 16)
        lines += [cx, cy, "run 30",
                  "keydown 113", "run 20", "keyup 113", "run 12",
                  pause, "run 4"]
        peek("flw_sel3", sym["SELECTED"])          # 65535 (-1, deselected after move order!)
        lines += [resume, "run 260", pause, "run 4"]
        peek("flw_ax", u_fa + sym["O_POSX"])       # >= 47*256
        peek("flw_bx", u_fb + sym["O_POSX"])       # >= 45*256 (followed A!)
        peek("flw_cx", u_fc + sym["O_POSX"])       # >= 44*256 (followed B!)
        peek("flw_ht", u_fh + sym["U_TARGMOV"])    # still 3 (Harvester stayed in caravan!)
        # Leader A dies -> B drops follow cleanly (U_TARGMOV == 0; allow U_DELAY=3 guard cooldown)
        poke(sym["END_CLK"], 0o140000)
        poke(u_fa + sym["O_FLAGS"], 0)
        poke(sym["CB_CLK"], 4)
        lines += [resume, "run 50", pause, "run 4"]
        peek("flw_b_clr", u_fb + sym["U_TARGMOV"]) # 0!

        # ---- M7-3 (8): 900-tick free Harvester replacement (S6 house_ensure_harvester) ----
        # Player owns a Refinery with 0 Harvesters (e.g. Sandworm ate all of them).
        # When PWR_CLK hits 900, Carryall launches a free replacement Harvester;
        # a second 900-tick pass while in flight must NOT spawn a duplicate!
        for k in range(NU):
            for off in range(0, stride, 2):
                poke(u + k * stride + off, 0)
        b_hr = st0 + 39 * sym["S_STRIDE"]
        poke(b_hr + sym["O_FLAGS"], 7)
        poke(b_hr + sym["O_TYPE"], 12)             # Refinery (3x2 at 45..47, 45..46)
        poke(b_hr + sym["O_HOUSE"], 1)             # Atreides
        poke(b_hr + sym["O_POSX"], 45 * 256)
        poke(b_hr + sym["O_POSY"], 45 * 256)
        poke(b_hr + sym["O_HP"], 900)
        poke(b_hr + sym["S_HPMAX"], 900)
        poke(b_hr + sym["S_STATE"], 0)
        poke(b_hr + sym["S_FLAGS2"], 0)
        poke(sym["END_CLK"], 0o140000)
        poke(sym["PWR_CLK"], 899)                  # trigger 900-tick check on next tick!
        lines += [resume, "run 90", pause, "run 4"]
        u_hr0 = u + 0 * stride                     # replacement Harvester (carried)
        u_hr1 = u + 1 * stride                     # temporary delivery Carryall
        u_hr2 = u + 2 * stride                     # must stay empty (no dup!)
        peek("hr_hv_fl", u_hr0 + sym["O_FLAGS"])   # bits 0+1+3 set (carried Harvester)
        peek("hr_hv_ty", u_hr0 + sym["O_TYPE"])    # 16 (Harvester)
        peek("hr_hv_ho", u_hr0 + sym["O_HOUSE"])   # lo == 1 (Atreides)
        peek("hr_ca_fl", u_hr1 + sym["O_FLAGS"])   # active + UF_SCEN (0o1000)
        peek("hr_ca_ty", u_hr1 + sym["O_TYPE"])    # 0 (Carryall)
        peek("hr_ca_ld", u_hr1 + sym["U_REFINE"])  # == u_hr0 (carrying Harvester!)
        # Re-trigger 900-tick pass while replacement is in flight -> no duplicate!
        poke(sym["PWR_CLK"], 899)
        lines += [resume, "run 20", pause, "run 4"]
        peek("hr_dup_fl", u_hr2 + sym["O_FLAGS"])  # 0 (no duplicate!)
        poke(b_hr + sym["O_FLAGS"], 0)

        # ---- Batch 1 regressions: C1 (Harv->Tank click), H7 (Sonic skips Thopter), H4 (32k cap) ----
        for k in range(NU):
            for off in range(0, stride, 2):
                poke(u + k * stride + off, 0)
        u_b1h = u + 0 * stride                     # player Harvester at (42,46)
        u_b1e = u + 1 * stride                     # enemy Tank at (45,46) (slot 1 -> old R1=66)
        poke(u_b1h + sym["O_FLAGS"], 7)
        poke(u_b1h + sym["O_TYPE"], 16)            # Harvester
        poke(u_b1h + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_b1h + sym["O_POSX"], 42 * 256)
        poke(u_b1h + sym["O_POSY"], 46 * 256)
        poke(u_b1h + sym["O_HP"], 150)
        poke(u_b1h + ACT, 1)                       # ACT_MOVE (must become ACT_STOP=7 on click)
        poke(u_b1e + sym["O_FLAGS"], 7)
        poke(u_b1e + sym["O_TYPE"], 9)             # enemy Tank (non-foot!)
        poke(u_b1e + sym["O_HOUSE"], 4 | (0xFF << 8))
        poke(u_b1e + sym["O_POSX"], 45 * 256)
        poke(u_b1e + sym["O_POSY"], 46 * 256)
        poke(u_b1e + sym["O_HP"], 200)
        poke(u_b1e + ACT, 7)
        poke(sym["SELECTED"], 0)
        poke(sym["END_CLK"], 0o140000)
        poke(sym["HARV_CLK"], 0xFF80)              # don't re-task stopped Harvester during click window
        peek("b1_vec0", 66 + 40)                   # low memory word old C1 corrupted!
        cx, cy = cursor(45 * 32, 46 * 32)
        lines += [cx, cy, resume, "run 45",
                  "keydown 113", "run 15", "keyup 113", "run 6",
                  pause, "run 4"]
        peek("b1_vec1", 66 + 40)                   # must equal b1_vec0 (uncorrupted!)
        peek("b1_hact", u_b1h + ACT)               # lo == 7 (ACT_STOP)
        # H7: SonicTank shoots East through airborne Thopter & Tank at (44,46) -> Thopter unscathed!
        for k in range(NU):
            for off in range(0, stride, 2):
                poke(u + k * stride + off, 0)
        u_s0 = u + 0 * stride                      # player SonicTank at (42,46)
        u_s1 = u + 1 * stride                      # enemy Thopter hovering over (44,46)
        u_s2 = u + 2 * stride                      # enemy Tank on ground at (44,46)
        poke(u_s0 + sym["O_FLAGS"], 7); poke(u_s0 + sym["O_TYPE"], 12)
        poke(u_s0 + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_s0 + sym["O_POSX"], 42 * 256); poke(u_s0 + sym["O_POSY"], 46 * 256)
        poke(u_s0 + sym["O_HP"], 110); poke(u_s0 + FD, 64 << 8)
        poke(u_s0 + ACT, 0); poke(u_s0 + sym["U_TARGATK"], 3)
        poke(u_s1 + sym["O_FLAGS"], 7); poke(u_s1 + sym["O_TYPE"], 1)
        poke(u_s1 + sym["O_HOUSE"], 4 | (0xFF << 8))
        poke(u_s1 + sym["O_POSX"], 44 * 256); poke(u_s1 + sym["O_POSY"], 46 * 256)
        poke(u_s1 + sym["O_HP"], 25); poke(u_s1 + FD, 250 | (64 << 8)); poke(u_s1 + ACT, 7)
        poke(u_s2 + sym["O_FLAGS"], 7); poke(u_s2 + sym["O_TYPE"], 9)
        poke(u_s2 + sym["O_HOUSE"], 4 | (0xFF << 8))
        poke(u_s2 + sym["O_POSX"], 44 * 256); poke(u_s2 + sym["O_POSY"], 46 * 256)
        poke(u_s2 + sym["O_HP"], 200); poke(u_s2 + ACT, 7)
        poke(sym["CB_CLK"], 4)
        lines += [resume, "run 115", pause, "run 4"]
        peek("b1_th_hp", u_s1 + sym["O_HP"])       # == 25 (airborne Thopter ignored!)
        peek("b1_tk_hp", u_s2 + sym["O_HP"])       # < 200 (ground Tank hit!)

        # ---- Batch 2 regressions: M2 (Thopter->Troopers split), M3 (Trike FX X/Y), M4 (Sonic 8 sq), M5 (2-CY PC_YD) ----
        for k in range(NU):
            for off in range(0, stride, 2):
                poke(u + k * stride + off, 0)
        for k in range(4):
            for off in range(0, sym["FX_STRIDE"], 2):
                poke(sym["FX_POOL"] + k * sym["FX_STRIDE"] + off, 0)
        poke(sym["FX_N"], 0)
        # M2: enemy Thopter hits player Troopers (type 3, 110 HP -> 53 < 55) -> splits to Trooper (type 5)!
        u_m2t = u + 0 * stride                     # enemy Thopter at (43,46)
        u_m2i = u + 1 * stride                     # player Troopers at (44,46)
        poke(u_m2t + sym["O_FLAGS"], 7); poke(u_m2t + sym["O_TYPE"], 1)
        poke(u_m2t + sym["O_HOUSE"], 4 | (0xFF << 8))
        poke(u_m2t + sym["O_POSX"], 43 * 256); poke(u_m2t + sym["O_POSY"], 46 * 256)
        poke(u_m2t + sym["O_HP"], 25); poke(u_m2t + FD, 64 << 8)
        poke(u_m2t + ACT, 0); poke(u_m2t + sym["U_TARGATK"], 2)
        poke(u_m2i + sym["O_FLAGS"], 7); poke(u_m2i + sym["O_TYPE"], 3)
        poke(u_m2i + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_m2i + sym["O_POSX"], 44 * 256); poke(u_m2i + sym["O_POSY"], 46 * 256)
        poke(u_m2i + sym["O_HP"], 110); poke(u_m2i + FD, 250 | (0 << 8)); poke(u_m2i + ACT, 7)
        # M3: player Tank at (43,42) kills enemy Trike (10 HP) at (45,42) -> FX at X=45*256, Y=42*256!
        u_m3a = u + 2 * stride
        u_m3v = u + 3 * stride
        poke(u_m3a + sym["O_FLAGS"], 7); poke(u_m3a + sym["O_TYPE"], 9)
        poke(u_m3a + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_m3a + sym["O_POSX"], 43 * 256); poke(u_m3a + sym["O_POSY"], 42 * 256)
        poke(u_m3a + sym["O_HP"], 200); poke(u_m3a + FD, 64 << 8)
        poke(u_m3a + ACT, 0); poke(u_m3a + sym["U_TARGATK"], 4)
        poke(u_m3v + sym["O_FLAGS"], 7); poke(u_m3v + sym["O_TYPE"], 13)
        poke(u_m3v + sym["O_HOUSE"], 4 | (0xFF << 8))
        poke(u_m3v + sym["O_POSX"], 45 * 256); poke(u_m3v + sym["O_POSY"], 42 * 256)
        poke(u_m3v + sym["O_HP"], 10); poke(u_m3v + FD, 250 | (0 << 8)); poke(u_m3v + ACT, 7)
        # M4: player SonicTank at (40,48) shoots East 8 full squares to enemy Tank at (48,48)!
        u_m4s = u + 4 * stride
        u_m4t = u + 5 * stride
        poke(u_m4s + sym["O_FLAGS"], 7); poke(u_m4s + sym["O_TYPE"], 12)
        poke(u_m4s + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_m4s + sym["O_POSX"], 40 * 256); poke(u_m4s + sym["O_POSY"], 48 * 256)
        poke(u_m4s + sym["O_HP"], 110); poke(u_m4s + FD, 64 << 8)
        poke(u_m4s + ACT, 0); poke(u_m4s + sym["U_TARGATK"], 6)
        poke(u_m4t + sym["O_FLAGS"], 7); poke(u_m4t + sym["O_TYPE"], 9)
        poke(u_m4t + sym["O_HOUSE"], 4 | (0xFF << 8))
        poke(u_m4t + sym["O_POSX"], 48 * 256); poke(u_m4t + sym["O_POSY"], 48 * 256)
        poke(u_m4t + sym["O_HP"], 200); poke(u_m4t + FD, 250 | (0 << 8)); poke(u_m4t + ACT, 7)
        poke(sym["CB_CLK"], 4)
        poke(sym["END_CLK"], 0o140000)
        lines += [resume, "run 18", pause, "run 2"]
        # Capture Trike death FX while still active (~18 frames after shot!)
        for k in range(4):
            fb = sym["FX_POOL"] + k * sym["FX_STRIDE"]
            peek(f"m3_fxfl{k}", fb + 10)
            peek(f"m3_fxx{k}", fb + 0)
            peek(f"m3_fxy{k}", fb + 2)
        lines += [resume, "run 110", pause, "run 4"]
        peek("m2_ty", u_m2i + sym["O_TYPE"])       # lo == 5 (Trooper split!)
        peek("m2_hp", u_m2i + sym["O_HP"])         # == 55 (full single-Trooper HP)
        peek("m4_hp", u_m4t + sym["O_HP"])         # < 200 (8-sq SonicBlast hit!)
        # M5: 2 ConYards ready (CY#1=slot 32 Windtrap, CY#2=slot 39 Slab, PC_YD=CY#2) -> A places CY#2!
        m5_cy2 = st0 + 39 * sym["S_STRIDE"]
        poke(m9_cy + sym["O_FLAGS"], 3); poke(m9_cy + sym["S_STATE"], 2)
        poke(m9_cy + sym["S_OBJTYPE"], 11)         # CY#1 waiting Windtrap
        for off in range(0, sym["S_STRIDE"], 2):
            poke(m5_cy2 + off, 0)
        poke(m5_cy2 + sym["O_FLAGS"], 3); poke(m5_cy2 + sym["O_TYPE"], 8)
        poke(m5_cy2 + sym["O_HOUSE"], 1); poke(m5_cy2 + sym["O_POSX"], 43 * 256)
        poke(m5_cy2 + sym["O_POSY"], 46 * 256); poke(m5_cy2 + sym["O_HP"], 800)
        poke(m5_cy2 + sym["S_HPMAX"], 800); poke(m5_cy2 + sym["S_STATE"], 2)
        poke(m5_cy2 + sym["S_OBJTYPE"], 0)         # CY#2 ready Slab
        poke(sym["MAP_ICON"] + 46 * 64 + 42, 54 | (54 << 8))  # clean rock at (42,46)
        poke(sym["SELECTED"], 0xFFFF); poke(sym["PWR_CLK"], 0)
        poke(sym["PC_YD"], m5_cy2); poke(sym["GHOST_TYPE"], 0); poke(sym["GHOST_ON"], 1)
        # Clear any units so cursor click at clean rock (42,46) beside CY#2 is unobstructed
        for k in range(NU):
            poke(u + k * stride + sym["O_FLAGS"], 0)
        cx, cy = cursor(42 * 32, 46 * 32)
        lines += [cx, cy, resume, "run 35",
                  "keydown 113", "run 15", "keyup 113", "run 100",
                  pause, "run 4"]
        peek("m5_cy1_st", m9_cy + sym["S_STATE"])  # == 2 (CY#1 untouched!)
        peek("m5_cy2_st", m5_cy2 + sym["S_STATE"]) # == 0 (CY#2 placed!)
        peek("m5_gh", sym["GHOST_ON"])             # == 0
        poke(m9_cy + sym["S_STATE"], 0); poke(m5_cy2 + sym["O_FLAGS"], 0)

        # ---- Batch 3 regressions: B3-1 (Rocket over wall), B3-2 (click & destroy wall),
        #      B3-3/12 (Sandworm silent Saboteur swallow + 3-meal vanish + <500 HP retreat),
        #      B3-10 (Trooper >2 sq MiniRocket 6 dmg) ----
        for k in range(NU):
            for off in range(0, stride, 2):
                poke(u + k * stride + off, 0)
        poke(sym["END_CLK"], 0o140000); poke(sym["PWR_CLK"], 0)
        # B3-1: Wall at (44,46) (tile 1, land 11); player Launcher at (42,46) fires Rocket OVER wall -> enemy Tank at (46,46)!
        poke(sym["MAP_ICON"] + 46 * 64 + 44, 1 | (54 << 8))    # (44,46)=Wall(1), (45,46)=rock(54)
        u_b3l = u + 0 * stride
        u_b3t = u + 1 * stride
        poke(u_b3l + sym["O_FLAGS"], 7); poke(u_b3l + sym["O_TYPE"], 7)   # Launcher
        poke(u_b3l + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_b3l + sym["O_POSX"], 42 * 256); poke(u_b3l + sym["O_POSY"], 46 * 256)
        poke(u_b3l + sym["O_HP"], 100); poke(u_b3l + FD, 64 << 8)
        poke(u_b3l + ACT, 0); poke(u_b3l + sym["U_TARGATK"], 2)
        poke(u_b3t + sym["O_FLAGS"], 7); poke(u_b3t + sym["O_TYPE"], 9)   # enemy Tank
        poke(u_b3t + sym["O_HOUSE"], 4 | (0xFF << 8))
        poke(u_b3t + sym["O_POSX"], 46 * 256); poke(u_b3t + sym["O_POSY"], 46 * 256)
        poke(u_b3t + sym["O_HP"], 200); poke(u_b3t + FD, 250 | (0 << 8)); poke(u_b3t + ACT, 7)
        # B3-3/12 (a): Sandworm (U_AMOUNT=1 -> last meal) swallows Saboteur at (42,50) silently (Tank at (43,50) unscathed!) & vanishes
        poke(sym["MAP_ICON"] + 50 * 64 + 42, 38 | (38 << 8))   # sand (38) at (42,50) & (43,50)
        u_b3w1 = u + 2 * stride
        u_b3sb = u + 3 * stride
        u_b3by = u + 4 * stride
        poke(u_b3w1 + sym["O_FLAGS"], 7); poke(u_b3w1 + sym["O_TYPE"], 25)
        poke(u_b3w1 + sym["O_HOUSE"], 3 | (0xFF << 8))
        poke(u_b3w1 + sym["O_POSX"], 42 * 256); poke(u_b3w1 + sym["O_POSY"], 50 * 256)
        poke(u_b3w1 + sym["O_HP"], 1000); poke(u_b3w1 + sym["U_AMOUNT"], 1)  # 1 meal left
        poke(u_b3sb + sym["O_FLAGS"], 7); poke(u_b3sb + sym["O_TYPE"], 6)    # Saboteur!
        poke(u_b3sb + sym["O_HOUSE"], 2 | (0xFF << 8))
        poke(u_b3sb + sym["O_POSX"], 42 * 256); poke(u_b3sb + sym["O_POSY"], 50 * 256)
        poke(u_b3sb + sym["O_HP"], 40); poke(u_b3sb + ACT, 7)
        poke(u_b3by + sym["O_FLAGS"], 7); poke(u_b3by + sym["O_TYPE"], 9)    # bystander Tank
        poke(u_b3by + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_b3by + sym["O_POSX"], 43 * 256); poke(u_b3by + sym["O_POSY"], 50 * 256)
        poke(u_b3by + sym["O_HP"], 200); poke(u_b3by + FD, 250 | (0 << 8)); poke(u_b3by + ACT, 7)
        # B3-3 (b): Sandworm (510 HP) at (46,50) shot by player Tank at (44,50) -> drops <500 & retreats!
        u_b3tk = u + 5 * stride
        u_b3w2 = u + 6 * stride
        poke(u_b3tk + sym["O_FLAGS"], 7); poke(u_b3tk + sym["O_TYPE"], 9)
        poke(u_b3tk + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_b3tk + sym["O_POSX"], 44 * 256); poke(u_b3tk + sym["O_POSY"], 50 * 256)
        poke(u_b3tk + sym["O_HP"], 200); poke(u_b3tk + FD, 64 << 8)
        poke(u_b3tk + ACT, 0); poke(u_b3tk + sym["U_TARGATK"], 7)            # slot 6 + 1
        poke(u_b3w2 + sym["O_FLAGS"], 7); poke(u_b3w2 + sym["O_TYPE"], 25)
        poke(u_b3w2 + sym["O_HOUSE"], 0 | (0xFF << 8))
        poke(u_b3w2 + sym["O_POSX"], 46 * 256); poke(u_b3w2 + sym["O_POSY"], 50 * 256)
        poke(u_b3w2 + sym["O_HP"], 510); poke(u_b3w2 + sym["U_DELAY"], 99)   # stay put while shot
        # B3-10: Player Trooper (type 5) at (49,52) shoots >2 sq (dx=3) -> MiniRocket (6 dmg) at (52,52)!
        # Placed >9 sq from B3-1/B3-2 Launchers at (42,46)/(42,48) so they cannot splash u_b3e2.
        u_b3tr = u + 7 * stride
        u_b3e2 = u + 8 * stride
        poke(u_b3tr + sym["O_FLAGS"], 7); poke(u_b3tr + sym["O_TYPE"], 5)
        poke(u_b3tr + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_b3tr + sym["O_POSX"], 49 * 256); poke(u_b3tr + sym["O_POSY"], 52 * 256)
        poke(u_b3tr + sym["O_HP"], 45); poke(u_b3tr + FD, 64 << 8)
        poke(u_b3tr + ACT, 0); poke(u_b3tr + sym["U_TARGATK"], 9)            # slot 8 + 1
        poke(u_b3e2 + sym["O_FLAGS"], 7); poke(u_b3e2 + sym["O_TYPE"], 9)
        poke(u_b3e2 + sym["O_HOUSE"], 4 | (0xFF << 8))
        poke(u_b3e2 + sym["O_POSX"], 52 * 256); poke(u_b3e2 + sym["O_POSY"], 52 * 256)
        poke(u_b3e2 + sym["O_HP"], 200); poke(u_b3e2 + FD, 250 | (0 << 8)); poke(u_b3e2 + ACT, 7)
        # B3-2: Selected Launcher (slot 9, 112 dmg x firesTwice) at (42,48) clicks unveiled Wall at (44,48) -> targets & destroys it!
        poke(sym["MAP_FOG"] + 48 * 8 + 4, 0xFFFF)              # unveil (40..47, 48) so click targets Wall
        poke(sym["MAP_ICON"] + 48 * 64 + 44, 1 | (54 << 8))    # (44,48)=Wall(1)
        u_b3sg = u + 9 * stride
        poke(u_b3sg + sym["O_FLAGS"], 7); poke(u_b3sg + sym["O_TYPE"], 7)    # Launcher (112 dmg)
        poke(u_b3sg + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_b3sg + sym["O_POSX"], 42 * 256 + 128); poke(u_b3sg + sym["O_POSY"], 48 * 256 + 128)
        poke(u_b3sg + sym["O_HP"], 100); poke(u_b3sg + FD, 12 | (64 << 8)); poke(u_b3sg + ACT, 7)
        poke(sym["SELECTED"], 9)
        poke(sym["CB_CLK"], 4)
        cx, cy = cursor(44 * 32 + 16, 48 * 32 + 16)
        lines += [cx, cy, resume, "run 45",
                  "keydown 113", "run 15", "keyup 113", "run 10", pause, "run 2"]
        peek("b3_wl_tg", u_b3sg + sym["U_TARGATK"])          # 0xC000 | (48*64 + 44)
        # Launcher reload is 120*3=360 ticks (~500 vsyncs), so 1 salvo is only 2 rockets
        # (each 112 dmg vs Wall HP 140 -> 20% survive, 4% 2-shot RNG flake).  Resetting
        # u_b3sg's reload twice inside the 320-vsync window gives up to 6 shots (0.006%
        # flake) while AI_UNIT automatically stops firing as soon as the wall collapses.
        lines += [resume, "run 120", pause, "run 2"]
        poke(u_b3sg + FD, 0 | (64 << 8))
        lines += [resume, "run 100", pause, "run 2"]
        poke(u_b3sg + FD, 0 | (64 << 8))
        lines += [resume, "run 100", pause, "run 4"]
        peek("b3_rk_hp", u_b3t + sym["O_HP"])              # < 200 (Rocket flew over wall!)
        peek("b3_w1_fl", u_b3w1 + sym["O_FLAGS"])          # 0 (3rd meal -> worm vanished!)
        peek("b3_sb_fl", u_b3sb + sym["O_FLAGS"])          # 0 (swallowed silently!)
        peek("b3_by_hp", u_b3by + sym["O_HP"])             # 200 (no Saboteur blast!)
        peek("b3_w2_fl", u_b3w2 + sym["O_FLAGS"])          # 0 (<500 HP -> worm retreated!)
        peek("b3_tr_hp", u_b3e2 + sym["O_HP"])             # < 200 and (200-hp)%6==0 (MiniRocket!)
        peek("b3_wl_ic", sym["MAP_ICON"] + 48 * 64 + 44)   # lo == 192 (rubble, wall destroyed!)
        poke(sym["MAP_ICON"] + 46 * 64 + 44, 54 | (54 << 8))
        poke(sym["MAP_ICON"] + 48 * 64 + 44, 54 | (54 << 8))
        # ---- Batch 4 review-round regressions: C1 Y=0 hover, H12 Turret rubble, H20 Worm vs Death Hand ----
        for k in range(NU):
            poke(u + k * stride + sym["O_FLAGS"], 0)
        # C1: Active player unit at row Y=0 must NOT crash HU_HOVER (R2 clobber -> Trap 4)
        u_b4y0 = u + 0 * stride
        poke(u_b4y0 + sym["O_FLAGS"], 7); poke(u_b4y0 + sym["O_TYPE"], 4)
        poke(u_b4y0 + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_b4y0 + sym["O_POSX"], 45 * 256); poke(u_b4y0 + sym["O_POSY"], 0)
        poke(u_b4y0 + sym["O_HP"], 20); poke(u_b4y0 + ACT, 7); poke(u_b4y0 + sym["U_SPEED"], 0)
        # H12: Enemy Rocket Turret (type 16, layout 0) at (44,48) killed by Tank at (42,48) -> rubble tile 192
        st_b4t = st0 + 30 * sym["S_STRIDE"]
        poke(st_b4t + sym["O_FLAGS"], 3); poke(st_b4t + sym["O_TYPE"], 16)
        poke(st_b4t + sym["O_HOUSE"], 4); poke(st_b4t + sym["O_HP"], 10)
        poke(st_b4t + sym["O_POSX"], 44 * 256); poke(st_b4t + sym["O_POSY"], 48 * 256)
        u_b4tk = u + 1 * stride
        poke(u_b4tk + sym["O_FLAGS"], 7); poke(u_b4tk + sym["O_TYPE"], 9)
        poke(u_b4tk + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_b4tk + sym["O_POSX"], 42 * 256); poke(u_b4tk + sym["O_POSY"], 48 * 256)
        poke(u_b4tk + sym["O_HP"], 200); poke(u_b4tk + FD, 64 << 8); poke(u_b4tk + sym["U_SPEED"], 0)
        poke(u_b4tk + ACT, 0); poke(u_b4tk + sym["U_TARGATK"], 0x8000 | 31)
        # H20: Sandworm on sand at (46,50) must NOT swallow flying Death Hand (type 18) at (46,50)
        poke(sym["MAP_ICON"] + 50 * 64 + 46, 38 | (38 << 8))   # sand
        u_b4wm = u + 2 * stride
        u_b4dh = u + 3 * stride
        poke(u_b4wm + sym["O_FLAGS"], 7); poke(u_b4wm + sym["O_TYPE"], 25)
        poke(u_b4wm + sym["O_HOUSE"], 0 | (0xFF << 8))
        poke(u_b4wm + sym["O_POSX"], 46 * 256); poke(u_b4wm + sym["O_POSY"], 50 * 256)
        poke(u_b4wm + sym["O_HP"], 1000); poke(u_b4wm + sym["U_DELAY"], 0); poke(u_b4wm + sym["U_SPEED"], 0)
        poke(u_b4dh + sym["O_FLAGS"], 7); poke(u_b4dh + sym["O_TYPE"], 18)
        poke(u_b4dh + sym["O_HOUSE"], 0 | (0xFF << 8))
        poke(u_b4dh + sym["O_POSX"], 46 * 256); poke(u_b4dh + sym["O_POSY"], 50 * 256)
        poke(u_b4dh + sym["O_HP"], 200); poke(u_b4dh + sym["U_DESTX"], 60 * 256); poke(u_b4dh + sym["U_DESTY"], 50 * 256)
        poke(u_b4dh + sym["U_DIST"], 0x7FFF); poke(u_b4dh + FD, 64 << 8)
        poke(u_b4dh + sym["U_SPEED"], 0); poke(u_b4dh + sym["U_SPDPT"], 0)
        poke(sym["CB_CLK"], 4)
        cx, cy = cursor(44 * 32, 48 * 32)
        lines += [cx, cy, resume, "run 110", pause, "run 2"]
        peek("b4_rs", sym["RESTARTS"])
        peek("b4_tr_fl", st_b4t + sym["O_FLAGS"])
        peek("b4_tr_ic", sym["MAP_ICON"] + 48 * 64 + 44)
        peek("b4_dh_fl", u_b4dh + sym["O_FLAGS"])
        poke(sym["MAP_ICON"] + 48 * 64 + 44, 54 | (54 << 8))
        # Restore player ConYard in slot 32 for M9 ST_OT==0 victory check below!
        poke(m9_cy + sym["O_FLAGS"], 3)
        for k in range(NU):
            poke(u + k * stride + sym["O_FLAGS"], 0)

        # ---- Batch 5 regressions: Worm fog/hostility, mid-move target replacement ----
        # (a) Fremen Sandworm (type 25, house 3) in fogged cell (46,48) on Atreides M9:
        #     must stay hidden (0 non-black px in cell, HOV_OBJ==0), and once unveiled
        #     must be targetable by Atreides Tank with A click (deselecting after order).
        poke(sym["END_CLK"], 0o140000)
        poke(sym["MM_OPT"], 0)
        poke(sym["MAP_FOG"] + 48 * 8 + 4, 0)       # cells (32..47, 48) fogged
        poke(sym["MAP_FOG"] + 47 * 8 + 4, 0)       # cells (32..47, 47) fogged
        u_b5w = u + 0 * stride
        for off in range(0, stride, 2):
            poke(u_b5w + off, 0)
        poke(u_b5w + sym["O_FLAGS"], 7); poke(u_b5w + sym["O_TYPE"], 25)
        poke(u_b5w + sym["O_HOUSE"], 3)            # Fremen (house 3)!
        poke(u_b5w + sym["O_POSX"], 46 * 256); poke(u_b5w + sym["O_POSY"], 48 * 256)
        poke(u_b5w + sym["O_HP"], 1000)
        poke(sym["SELECTED"], 0xFFFF)
        poke(sym["DL"], 1); poke(sym["DR"], 0); poke(sym["DT"], 1); poke(sym["DB"], 0)
        cx, cy = cursor(43 * 32, 50 * 32)
        lines += [cx, cy, resume, "run 40", pause, "run 4"]
        shotWormFog = td / "worm_fog.bmp"; lines.append(f"screenshot {shotWormFog}")
        peek("b5_wcx", sym["CAM_X"]); peek("b5_wcy", sym["CAM_Y"])
        cx, cy = cursor(46 * 32, 48 * 32)
        lines += [cx, cy, resume, "run 20", pause, "run 4"]
        peek("b5_whov0", sym["HOV_OBJ"])           # 0 (fogged worm not hovered!)
        # Unveil (32..47, 47..48) and click worm with Atreides Tank at (43,48) -> targets worm & deselects!
        poke(sym["MAP_FOG"] + 48 * 8 + 4, 0xFFFF)
        poke(sym["MAP_FOG"] + 47 * 8 + 4, 0xFFFF)
        u_b5t = u + 1 * stride
        for off in range(0, stride, 2):
            poke(u_b5t + off, 0)
        poke(u_b5t + sym["O_FLAGS"], 7); poke(u_b5t + sym["O_TYPE"], 9)
        poke(u_b5t + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_b5t + sym["O_POSX"], 43 * 256); poke(u_b5t + sym["O_POSY"], 48 * 256)
        poke(u_b5t + sym["O_HP"], 200); poke(u_b5t + FD, 64 << 8); poke(u_b5t + ACT, 3)
        poke(sym["SELECTED"], 1)
        lines += [resume, "run 12", "keydown 113", "run 20", "keyup 113", "run 12", pause, "run 4"]
        peek("b5_watk", u_b5t + sym["U_TARGATK"])  # 1 (worm slot 0 + 1!)
        peek("b5_wsel", sym["SELECTED"])           # 65535 (-1!)
        # (b) Mid-movement order replacement:
        #     1) Move->Move: Tank moving East to (48,47) redirected mid-step West to (41,47)
        #     2) Move->Attack: Tank moving East to (48,47) ordered mid-step to attack enemy at (43,49)
        poke(sym["END_CLK"], 0o140000)
        poke(u_b5w + sym["O_FLAGS"], 0)
        for off in range(0, stride, 2):
            poke(u_b5t + off, 0)
        poke(u_b5t + sym["O_FLAGS"], 7); poke(u_b5t + sym["O_TYPE"], 9)
        poke(u_b5t + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_b5t + sym["O_POSX"], 43 * 256 + 128); poke(u_b5t + sym["O_POSY"], 47 * 256 + 128)
        poke(u_b5t + sym["O_HP"], 200); poke(u_b5t + FD, 64 << 8); poke(u_b5t + ACT, 3)
        poke(sym["SELECTED"], 1)
        cx, cy = cursor(48 * 32 + 16, 47 * 32 + 16)
        lines += [cx, cy, resume, "run 30", "keydown 113", "run 20", "keyup 113", "run 10", pause, "run 4"]
        peek("b5_mspd", u_b5t + sym["U_SPEED"])    # non-zero (mid-step East!)
        poke(sym["SELECTED"], 1)
        cx, cy = cursor(41 * 32 + 16, 47 * 32 + 16)
        lines += [cx, cy, resume, "run 30", "keydown 113", "run 20", "keyup 113", "run 320", pause, "run 4"]
        peek("b5_mx", u_b5t + sym["O_POSX"])       # 41*256+128 (reversed to 41, never went to 48!)
        #     2) Move->Attack: Tank at (42,47) moving East to (48,47) ordered mid-step to attack enemy at (43,48)
        for off in range(0, stride, 2):
            poke(u_b5t + off, 0)
        poke(u_b5t + sym["O_FLAGS"], 7); poke(u_b5t + sym["O_TYPE"], 9)
        poke(u_b5t + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_b5t + sym["O_POSX"], 42 * 256 + 128); poke(u_b5t + sym["O_POSY"], 47 * 256 + 128)
        poke(u_b5t + sym["O_HP"], 200); poke(u_b5t + FD, 64 << 8); poke(u_b5t + ACT, 7)
        u_b5e = u + 2 * stride
        for off in range(0, stride, 2):
            poke(u_b5e + off, 0)
        poke(u_b5e + sym["O_FLAGS"], 7); poke(u_b5e + sym["O_TYPE"], 9)
        poke(u_b5e + sym["O_HOUSE"], 0 | (0xFF << 8))
        poke(u_b5e + sym["O_POSX"], 43 * 256 + 128); poke(u_b5e + sym["O_POSY"], 48 * 256 + 128)
        poke(u_b5e + sym["O_HP"], 200); poke(u_b5e + ACT, 7)
        poke(sym["SELECTED"], 1)
        cx, cy = cursor(48 * 32 + 16, 47 * 32 + 16)
        lines += [cx, cy, resume, "run 30", "keydown 113", "run 20", "keyup 113", "run 18", pause, "run 4"]
        poke(sym["SELECTED"], 1)
        cx, cy = cursor(43 * 32 + 16, 48 * 32 + 16)
        lines += [cx, cy, resume, "run 30", "keydown 113", "run 20", "keyup 113", "run 6", pause, "run 4"]
        peek("b5_atg", u_b5t + sym["U_TARGATK"])   # 3 (enemy slot 2 + 1)
        peek("b5_ari", u_b5t + sym["U_ROUTEI"])    # 0 (low=ROUTEI=0, high=ROUTEN=0)
        peek("b5_asel", sym["SELECTED"])           # 65535 (-1)
        lines += [resume, "run 180", pause, "run 4"]
        peek("b5_atx", u_b5t + sym["O_POSX"])      # == 43*256 (aligned, did NOT freeze mid-tile or walk to 48!)
        peek("b5_ehp", u_b5e + sym["O_HP"])        # < 200 (fired at enemy!)
        # ---- Batch 6 regressions: collision (mid-step AI_FIRE_NOW align + W/N source-tile occupancy) ----
        # 1) Enemy Tank u_b6e at (44,47) stepping West -> (43,47) at carry #1 (O_POSX = 43.88,
        #    O_POSX+1 == 43, U_DESTX == 43, U_STEPX == -31, U_TFACE == 192, U_SPEED == 1).
        #    Player Tank u_b6p at (45,47) ordered West to (44,47) MUST be blocked by u_b6e's source cell (44,47)!
        poke(sym["END_CLK"], 0o140000)
        for k in range(NU):
            poke(u + k * stride + sym["O_FLAGS"], 0)
        u_b6e = u + 0 * stride
        u_b6p = u + 1 * stride
        for off in range(0, stride, 2):
            poke(u_b6e + off, 0); poke(u_b6p + off, 0)
        poke(u_b6e + sym["O_FLAGS"], 7); poke(u_b6e + sym["O_TYPE"], 9)
        poke(u_b6e + sym["O_HOUSE"], 0 | (0xFF << 8))
        poke(u_b6e + sym["O_POSX"], 43 * 256 + 225); poke(u_b6e + sym["O_POSY"], 47 * 256)
        poke(u_b6e + sym["O_HP"], 200); poke(u_b6e + FD, 192 << 8); poke(u_b6e + ACT, 7)
        poke(u_b6e + sym["U_DESTX"], 43 * 256); poke(u_b6e + sym["U_DESTY"], 47 * 256)
        poke(u_b6e + sym["U_STEPX"], (-31) & 0xFFFF); poke(u_b6e + sym["U_DIST"], 0x7FFF)
        poke(u_b6e + sym["U_TSPD"], 192 << 8)      # low=TSPD=0, high=TFACE=192 (West)
        poke(u_b6e + sym["U_SPDPT"], 1)            # very slow so it stays mid-step during check
        poke(u_b6e + sym["U_SPEED"], 1)
        poke(u_b6p + sym["O_FLAGS"], 7); poke(u_b6p + sym["O_TYPE"], 9)
        poke(u_b6p + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_b6p + sym["O_POSX"], 45 * 256); poke(u_b6p + sym["O_POSY"], 47 * 256)
        poke(u_b6p + sym["O_HP"], 200); poke(u_b6p + FD, 192 << 8); poke(u_b6p + ACT, 1)
        poke(u_b6p + sym["U_GOALX"], 44); poke(u_b6p + sym["U_GOALY"], 47)
        poke(u_b6p + sym["U_ROUTE"], 6)            # West (6) directly into (44,47)
        poke(u_b6p + sym["U_ROUTEI"], 1 << 8)      # ROUTEI=0, ROUTEN=1
        lines += [resume, "run 12", pause, "run 4"]
        peek("b6_px", u_b6p + sym["O_POSX"])       # still 45*256 (blocked by enemy source cell 44!)
        peek("b6_pspd", u_b6p + sym["U_SPEED"])    # 0 (did NOT start stepping into 44!)

        # ---- Batch 7 regressions: (0,0) unit visibility + 4-edge viewport clipping ----
        # (a) Unit at map corner (0,0) center (128,128) renders visibly with CAM=(0,0)
        # (b) Unit at (1,1) center (384,384) with CAM=(40,40) has draw_x<CAM_X and
        #     draw_y<CAM_Y (partially off left & top edges) -> renders into canvas & clips cleanly!
        for k in range(NU):
            poke(u + k * stride + sym["O_FLAGS"], 0)
        for fy in range(4):
            poke(sym["MAP_FOG"] + fy * 8, 0xFFFF)
        u_ed = u + 0 * stride
        for off in range(0, stride, 2):
            poke(u_ed + off, 0)
        poke(u_ed + sym["O_FLAGS"], 7); poke(u_ed + sym["O_TYPE"], 9)  # Tank
        poke(u_ed + sym["O_HOUSE"], 1 | (0xFF << 8))
        poke(u_ed + sym["O_POSX"], 128); poke(u_ed + sym["O_POSY"], 128)
        poke(u_ed + sym["O_HP"], 200); poke(u_ed + FD, 64 << 8); poke(u_ed + ACT, 7)
        poke(sym["SELECTED"], 0xFFFF)
        poke(sym["DL"], 1); poke(sym["DR"], 0)
        cx, cy = cursor(160, 112)                  # CAM=(0,0), cursor far from (0,0)
        lines += [cx, cy, resume, "run 45", pause, "run 4"]
        peek("ed0_fl", u_ed + sym["O_FLAGS"])      # bit 2 == 0 (drawn!)
        peek("ed0_cx", sym["CAM_X"]); peek("ed0_cy", sym["CAM_Y"])
        shotEdge0 = td / "edge0.bmp"; lines.append(f"screenshot {shotEdge0}")
        # Partial left+top clip: Tank at (1,1) center=(48,48) -> draw=(36,36), snap=(32,36)
        # with CAM=(40,40): draw_x=32 < 40 & draw_y=36 < 40, inside CANV_C0=1 (32) & DT=1 (32)!
        poke(u_ed + sym["O_POSX"], 256 + 128); poke(u_ed + sym["O_POSY"], 256 + 128)
        poke(u_ed + sym["O_FLAGS"], 7)
        poke(sym["DL"], 1); poke(sym["DR"], 0)
        cx, cy = cursor(200, 152)                  # CAM_X=40, CAM_Y=40
        lines += [cx, cy, resume, "run 45", pause, "run 4"]
        peek("ed1_fl", u_ed + sym["O_FLAGS"])      # bit 2 == 0 (drawn & clipped!)
        peek("ed1_cx", sym["CAM_X"]); peek("ed1_cy", sym["CAM_Y"])
        peek("ed1_rs", sym["RESTARTS"])
        shotEdge1 = td / "edge1.bmp"; lines.append(f"screenshot {shotEdge1}")

        poke(sym["MM_OPT"], 1)
        for k in range(NU):
            poke(u + k * stride + sym["O_FLAGS"], 0)

        # ---- Batch 8 review regressions (v0.7.16):
        #   (a) North Bullet (23) vs 2x2 building deals damage (no +32/scatter 0-dmg miss!)
        #   (b) FIRE_CLICK ignores active friendly projectile (never selects bullet!)
        #   (c) Thopter breaking off near North map edge turns back in (no edge softlock!)
        #   (d) ConYard READY badge draws even when bottom orb is scrolled off-screen!
        #   (e) Repair Bay Mode B modal EJECT UNIT ejects docked Tank cleanly!
        #   (f) Busy Factory Mode B modal CANCEL refunds 100% and idles Barracks!
        for fy in range(64):
            for fx in range(4):
                poke(sym["MAP_FOG"] + fy * 8 + fx * 2, 0xFFFF)
        import json as _json
        _idx_b8 = {int(k): v for k, v in _json.loads((REPO_ROOT / "build/idx_of.json").read_text()).items()}
        sand_ic = _idx_b8[127]
        cy_ic = _idx_b8[215]
        for ty_ in range(41, 49):
            for tx_ in range(42, 48, 2):
                poke(sym["MAP_ICON"] + ty_ * 64 + tx_, sand_ic | (sand_ic << 8))
        # Use free structure slot 40 (leaves player's M9 base in slots 32..39 intact!)
        b8_cy = st0 + 40 * sym["S_STRIDE"]
        for off in range(0, sym["S_STRIDE"], 2):
            poke(b8_cy + off, 0)
        poke(b8_cy + sym["O_FLAGS"], 3); poke(b8_cy + sym["O_TYPE"], 8)
        poke(b8_cy + sym["O_HOUSE"], 0); poke(b8_cy + sym["O_HP"], 800)
        poke(b8_cy + sym["S_HPMAX"], 800)
        poke(b8_cy + sym["O_POSX"], 44 * 256); poke(b8_cy + sym["O_POSY"], 45 * 256)
        poke(b8_cy + sym["S_OBJTYPE"], 0xFFFF)
        poke(sym["MAP_ICON"] + 45 * 64 + 44, cy_ic | (cy_ic << 8))
        poke(sym["MAP_ICON"] + 46 * 64 + 44, cy_ic | (cy_ic << 8))
        u8a = u + 0 * stride
        for off in range(0, stride, 2):
            poke(u8a + off, 0)
        poke(u8a + sym["O_FLAGS"], 7); poke(u8a + sym["O_TYPE"], 9)
        poke(u8a + sym["O_HOUSE"], 1 | (0xFF << 8)); poke(u8a + sym["O_HP"], 200)
        poke(u8a + sym["O_POSX"], 44 * 256 + 128); poke(u8a + sym["O_POSY"], 42 * 256 + 128)
        poke(u8a + FD, 128 << 8); poke(u8a + ACT, 0)
        poke(u8a + sym["U_TARGATK"], 0x8000 | 41)  # struct slot 40 + 1
        poke(sym["CB_CLK"], 4)
        lines += [resume, "run 95", pause, "run 4"]
        peek("b8_nhp", b8_cy + sym["O_HP"])        # < 800 (North bullet hits!)
        poke(b8_cy + sym["O_FLAGS"], 0); poke(u8a + sym["O_FLAGS"], 0)
        poke(sym["MAP_ICON"] + 45 * 64 + 44, sand_ic | (sand_ic << 8))
        poke(sym["MAP_ICON"] + 46 * 64 + 44, sand_ic | (sand_ic << 8))
        # (b) FIRE_CLICK ignores active friendly Bullet (type 23) at (43, 45)
        for k in range(NU):
            poke(u + k * stride + sym["O_FLAGS"], 0)
        u8b = u + 0 * stride
        for off in range(0, stride, 2):
            poke(u8b + off, 0)
        poke(u8b + sym["O_FLAGS"], 7); poke(u8b + sym["O_TYPE"], 23)
        poke(u8b + sym["O_HOUSE"], 1 | (0xFF << 8)); poke(u8b + sym["O_HP"], 20)
        poke(u8b + sym["O_POSX"], 43 * 256 + 128); poke(u8b + sym["O_POSY"], 45 * 256 + 128)
        poke(u8b + sym["U_DIST"], 2000)
        poke(sym["SELECTED"], 0xFFFF)
        cx, cy = cursor(43 * 32 + 16, 45 * 32 + 16)
        lines += [cx, cy, resume, "run 12",
                  "keydown 113", "run 12", "keyup 113", "run 10", pause, "run 2"]
        peek("b8_bsel", sym["SELECTED"])           # 65535 (must NOT select Bullet!)
        poke(u8b + sym["O_FLAGS"], 0)
        # (c) Thopter breaking off near North edge (y=1) clears U_AMOUNT to turn back in
        u8c = u + 0 * stride; u8t = u + 1 * stride
        for off in range(0, stride, 2):
            poke(u8c + off, 0); poke(u8t + off, 0)
        poke(u8c + sym["O_FLAGS"], 7); poke(u8c + sym["O_TYPE"], 1)   # Thopter
        poke(u8c + sym["O_HOUSE"], 1 | (0xFF << 8)); poke(u8c + sym["O_HP"], 25)
        poke(u8c + sym["O_POSX"], 44 * 256 + 128); poke(u8c + sym["O_POSY"], 256 + 128)
        poke(u8c + sym["U_AMOUNT"], 1)             # breaking off (U_AMOUNT = 1)
        poke(u8c + sym["U_TARGATK"], 2)            # slot 1 + 1
        poke(u8t + sym["O_FLAGS"], 7); poke(u8t + sym["O_TYPE"], 9)   # enemy Tank at y=4
        poke(u8t + sym["O_HOUSE"], 0 | (0xFF << 8)); poke(u8t + sym["O_HP"], 200)
        poke(u8t + sym["O_POSX"], 44 * 256 + 128); poke(u8t + sym["O_POSY"], 4 * 256 + 128)
        poke(u8t + ACT, 7)
        lines += [resume, "run 20", pause, "run 2"]
        peek("b8_th_amt", u8c + sym["U_AMOUNT"])   # lo byte == 0 (turned back in at edge!)
        poke(u8c + sym["O_FLAGS"], 0); poke(u8t + sym["O_FLAGS"], 0)
        # (d) ConYard READY badge visible even when bottom orb is scrolled off-screen
        poke(b8_cy + sym["O_FLAGS"], 7); poke(b8_cy + sym["O_TYPE"], 8)
        poke(b8_cy + sym["O_HOUSE"], 1); poke(b8_cy + sym["O_HP"], 800)
        poke(b8_cy + sym["S_HPMAX"], 800)
        poke(b8_cy + sym["O_POSX"], 45 * 256); poke(b8_cy + sym["O_POSY"], 48 * 256)
        poke(b8_cy + sym["S_STATE"], 2); poke(b8_cy + sym["S_OBJTYPE"], 9)
        poke(sym["DL"], 1); poke(sym["DR"], 0)
        cx, cy = cursor(45 * 32, 48 * 32 - 80)     # CAM_Y = 1344 -> top y=192, orb y=241 off-screen!
        lines += [cx, cy, resume, "run 45", pause, "run 4"]
        peek("b8_rc_cx", sym["CAM_X"]); peek("b8_rc_cy", sym["CAM_Y"])
        shotRdyClip = td / "rdy_clip.bmp"; lines.append(f"screenshot {shotRdyClip}")
        poke(b8_cy + sym["O_FLAGS"], 0)
        # (e) Repair Bay Mode B modal EJECT UNIT ejects docked Tank cleanly
        b8_rp = st0 + 40 * sym["S_STRIDE"]
        for off in range(0, sym["S_STRIDE"], 2):
            poke(b8_rp + off, 0)
        poke(b8_rp + sym["O_FLAGS"], 3); poke(b8_rp + sym["O_TYPE"], 13 | (1 << 8))  # Repair + S_LINKED=1
        poke(b8_rp + sym["O_HOUSE"], 1); poke(b8_rp + sym["O_HP"], 600)
        poke(b8_rp + sym["S_HPMAX"], 600)
        poke(b8_rp + sym["O_POSX"], 44 * 256); poke(b8_rp + sym["O_POSY"], 45 * 256)
        poke(b8_rp + sym["S_STATE"], 2); poke(b8_rp + sym["S_OBJTYPE"], 0xFFFF)
        u8e = u + 0 * stride
        for off in range(0, stride, 2):
            poke(u8e + off, 0)
        poke(u8e + sym["O_FLAGS"], 11); poke(u8e + sym["O_TYPE"], 9)  # docked damaged Tank
        poke(u8e + sym["O_HOUSE"], 1 | (0xFF << 8)); poke(u8e + sym["O_HP"], 100)
        poke(u8e + sym["O_POSX"], 45 * 256 + 128); poke(u8e + sym["O_POSY"], 46 * 256 + 128)
        poke(u8e + sym["U_REFINE"], b8_rp); poke(u8e + ACT, 7)
        poke(sym["SELECTED"], 0xFFFF); poke(sym["MENU_OPEN"], 0); poke(sym["GHOST_ON"], 0)
        poke(sym["PROD_CLK"], 0)                   # keep Tank mid-repair so Mode B modal opens!
        poke(sym["RR_BLK"], 0xBEEF)                # sentinel: RAM0 ov_menu swap must do 0 .READW!
        cx, cy = cursor(45 * 32 + 16, 46 * 32 + 16)
        lines += [cx, cy, resume, "run 20",
                  "keydown 113", "run 15", "keyup 113", "run 40", pause, "run 2"]
        peek("b8_rmo", sym["MENU_OPEN"])           # 1 (Repair Bay Mode B modal open!)
        peek("b8_rmus", sym["PP_MUS_CMD"])         # 0 (music stays running - zero pause!)
        lines += [resume, "keydown 113", "run 15", "keyup 113", "run 45", pause, "run 2"]
        peek("b8_rst", b8_rp + sym["S_STATE"])     # 0 (idle after eject!)
        peek("b8_rfl", u8e + sym["O_FLAGS"])       # bit 3 == 0 (Tank ejected on map!)
        poke(b8_rp + sym["O_FLAGS"], 0); poke(u8e + sym["O_FLAGS"], 0)
        # (f) Busy Barracks (S_STATE==1) Mode B modal CANCEL refunds 100% & idles
        for off in range(0, sym["S_STRIDE"], 2):
            poke(b8_rp + off, 0)
        poke(b8_rp + sym["O_FLAGS"], 3); poke(b8_rp + sym["O_TYPE"], 10)  # Barracks (2x2)
        poke(b8_rp + sym["O_HOUSE"], 1); poke(b8_rp + sym["O_HP"], 300)
        poke(b8_rp + sym["S_HPMAX"], 300)
        poke(b8_rp + sym["O_POSX"], 44 * 256); poke(b8_rp + sym["O_POSY"], 45 * 256)
        poke(b8_rp + sym["S_STATE"], 1); poke(b8_rp + sym["S_OBJTYPE"], 4)  # Soldier
        poke(b8_rp + sym["S_FLAGS2"], 2); poke(b8_rp + sym["S_PAID"], 60)
        poke(b8_rp + sym["S_COUNTDN"], 10 << 8)
        poke(h1 + sym["H_CREDITS"], 500); poke(sym["PROD_CLK"], 0)
        cx, cy = cursor(44 * 32 + 16, 45 * 32 + 16)
        lines += [cx, cy, resume, "run 20",
                  "keydown 113", "run 15", "keyup 113", "run 40", pause, "run 2"]
        peek("b8_fmo", sym["MENU_OPEN"])           # 1 (Busy Barracks Mode B modal open!)
        lines += [resume, "keydown 113", "run 15", "keyup 113", "run 45", pause, "run 2"]
        peek("b8_fst", b8_rp + sym["S_STATE"])     # 0 (cancelled!)
        peek("b8_fcr", h1 + sym["H_CREDITS"])      # 560 (100% refunded!)
        peek("b8_rrblk", sym["RR_BLK"])            # 0xBEEF (0 disk reads across both modals!)
        poke(b8_rp + sym["O_FLAGS"], 0)

        # ---- Batch 9 regressions: bloom R3 clobber, Sonic vs Sandworm,
        #      ConYard ready vs PAL_TGT, range-2 Soldier vs 3x3 Palace corner ----
        for k in range(NU):
            poke(u + k * stride + sym["O_FLAGS"], 0)
        bloom_ic = _idx_b8[208]
        # (a) Player Tank at (42,46) shoots enemy Tank at (46,46) over unveiled bloom at (44,46):
        #     pops (44,46) & spares row-0 decoy Soldier at (4,0) (old bug: 44&7==4 -> (4,0)!)
        poke(sym["MAP_FOG"] + 46 * 8 + 4, 0xFFFF)
        poke(sym["MAP_ICON"] + 46 * 64 + 44, bloom_ic | (sand_ic << 8))
        u9d = u + 0 * stride                       # decoy Soldier at (4,0)
        u9t = u + 1 * stride                       # player Tank shooting East over (44,46)
        u9e = u + 2 * stride                       # enemy Tank target at (46,46)
        for off in range(0, stride, 2):
            poke(u9d + off, 0); poke(u9t + off, 0); poke(u9e + off, 0)
        poke(u9d + sym["O_FLAGS"], 7); poke(u9d + sym["O_TYPE"], 4)
        poke(u9d + sym["O_HOUSE"], 1 | (0xFF << 8)); poke(u9d + sym["O_HP"], 20)
        poke(u9d + sym["O_POSX"], 4 * 256 + 128); poke(u9d + sym["O_POSY"], 128)
        poke(u9d + ACT, 7)
        poke(u9t + sym["O_FLAGS"], 7); poke(u9t + sym["O_TYPE"], 9)
        poke(u9t + sym["O_HOUSE"], 1 | (0xFF << 8)); poke(u9t + sym["O_HP"], 200)
        poke(u9t + sym["O_POSX"], 42 * 256 + 128); poke(u9t + sym["O_POSY"], 46 * 256 + 128)
        poke(u9t + FD, 64 << 8); poke(u9t + ACT, 0); poke(u9t + sym["U_TARGATK"], 3)
        poke(u9e + sym["O_FLAGS"], 7); poke(u9e + sym["O_TYPE"], 9)
        poke(u9e + sym["O_HOUSE"], 4 | (0xFF << 8)); poke(u9e + sym["O_HP"], 200)
        poke(u9e + sym["O_POSX"], 46 * 256 + 128); poke(u9e + sym["O_POSY"], 46 * 256 + 128)
        poke(u9e + FD, 250 | (0 << 8)); poke(u9e + ACT, 7)
        # (b) Player SonicTank (type 12) at (42,42) shoots Sandworm (type 25) at (44,42)
        u9s = u + 3 * stride
        u9w = u + 4 * stride
        for off in range(0, stride, 2):
            poke(u9s + off, 0); poke(u9w + off, 0)
        poke(u9s + sym["O_FLAGS"], 7); poke(u9s + sym["O_TYPE"], 12)  # SonicTank
        poke(u9s + sym["O_HOUSE"], 1 | (0xFF << 8)); poke(u9s + sym["O_HP"], 110)
        poke(u9s + sym["O_POSX"], 42 * 256 + 128); poke(u9s + sym["O_POSY"], 42 * 256 + 128)
        poke(u9s + FD, 64 << 8); poke(u9s + ACT, 0); poke(u9s + sym["U_TARGATK"], 5)
        poke(u9w + sym["O_FLAGS"], 7); poke(u9w + sym["O_TYPE"], 25)  # Sandworm (isNormalUnit=0)
        poke(u9w + sym["O_HOUSE"], 3 | (0xFF << 8)); poke(u9w + sym["O_HP"], 1000)
        poke(u9w + sym["O_POSX"], 44 * 256 + 128); poke(u9w + sym["O_POSY"], 42 * 256 + 128)
        poke(u9w + sym["U_DELAY"], 99)
        # (c) ConYard completes building while PAL_TGT != 0 -> S_STATE=2, GHOST_ON=0, PAL_TGT preserved
        for off in range(0, sym["S_STRIDE"], 2):
            poke(b8_rp + off, 0)
        poke(b8_rp + sym["O_FLAGS"], 3); poke(b8_rp + sym["O_TYPE"], 8)  # ConYard
        poke(b8_rp + sym["O_HOUSE"], 1); poke(b8_rp + sym["O_HP"], 800)
        poke(b8_rp + sym["S_HPMAX"], 800)
        poke(b8_rp + sym["O_POSX"], 48 * 256); poke(b8_rp + sym["O_POSY"], 44 * 256)
        poke(b8_rp + sym["S_STATE"], 1); poke(b8_rp + sym["S_OBJTYPE"], 9)
        poke(b8_rp + sym["S_COUNTDN"], 1 << 8); poke(b8_rp + sym["S_BCREM"], 0)
        poke(sym["PAL_TGT"], b8_rp); poke(sym["GHOST_ON"], 0); poke(sym["PROD_CLK"], 28)
        # (d) Range-2 Soldier at corner (43,49) attacks 3x3 Palace at (44,50) (dist 768) without deadlock
        b9_pl = st0 + 41 * sym["S_STRIDE"]
        for off in range(0, sym["S_STRIDE"], 2):
            poke(b9_pl + off, 0)
        poke(b9_pl + sym["O_FLAGS"], 3); poke(b9_pl + sym["O_TYPE"], 2)  # Palace (3x3, layout 6)
        poke(b9_pl + sym["O_HOUSE"], 0); poke(b9_pl + sym["O_HP"], 1000)
        poke(b9_pl + sym["S_HPMAX"], 1000); poke(b9_pl + sym["S_COUNTDN"], 500)
        poke(b9_pl + sym["O_POSX"], 44 * 256); poke(b9_pl + sym["O_POSY"], 50 * 256)
        u9sg = u + 5 * stride
        for off in range(0, stride, 2):
            poke(u9sg + off, 0)
        poke(u9sg + sym["O_FLAGS"], 7); poke(u9sg + sym["O_TYPE"], 4)  # Soldier (fireDistance=2)
        poke(u9sg + sym["O_HOUSE"], 1 | (0xFF << 8)); poke(u9sg + sym["O_HP"], 20)
        poke(u9sg + sym["O_POSX"], 43 * 256 + 128); poke(u9sg + sym["O_POSY"], 49 * 256 + 128)
        poke(u9sg + FD, 96 << 8); poke(u9sg + ACT, 0)
        poke(u9sg + sym["U_TARGATK"], 0x8000 | 42)  # struct slot 41 + 1
        poke(sym["CB_CLK"], 4)
        peek("b9_ptgt0", sym["PAL_TGT"])
        lines += [resume, "run 95", pause, "run 4"]
        peek("b9_bl_ic", sym["MAP_ICON"] + 46 * 64 + 44)  # != bloom_ic (popped!)
        peek("b9_d_fl", u9d + sym["O_FLAGS"])             # bit 0 == 1 (row-0 decoy alive!)
        peek("b9_w_hp", u9w + sym["O_HP"])                # < 1000 (Sonic hit Sandworm!)
        peek("b9_cy_st", b8_rp + sym["S_STATE"])          # 2 (READY)
        peek("b9_gh", sym["GHOST_ON"])                    # 0 (did not hijack PAL_TGT!)
        peek("b9_ptgt", sym["PAL_TGT"])                   # still nonzero!
        peek("b9_pl_hp", b9_pl + sym["O_HP"])             # < 1000 (range-2 Soldier hit 3x3 Palace!)
        poke(sym["PAL_TGT"], 0); poke(b8_rp + sym["O_FLAGS"], 0); poke(b9_pl + sym["O_FLAGS"], 0)
        for k in range(NU):
            poke(u + k * stride + sym["O_FLAGS"], 0)
        poke(sym["MAP_ICON"] + 46 * 64 + 44, sand_ic | (sand_ic << 8))

        # ---- Batch 10 review-round regressions:
        #      (a) M4/M8 multi-enemy alliance (HOUSE_SIDE: Ordos + Harkonnen peaceful on Atreides map)
        #      (b) Windtrap low-power repair deadlock (O_HP=300 >= S_HPMAX=200 still repairs to 400!)
        #      (c) Edge-clamped cardinal projectile bursts cleanly (BT_ARR BGE)
        #      (d) Carryall close-range tangential delivery converges (CA_SPD=32, no infinite orbit)
        #      (e) Boxed-in Repair Facility stays docked (REP_RELEASE) & stale U_REFINE clears (EH_ONE)
        #      (f) EVAL_PLACE rejects enemy concrete slab (GEN_ICONS_ENEMY["Slab"]) & accepts player slab
        for ry in range(42, 56):
            poke(sym["MAP_FOG"] + ry * 8 + 4, 0xFFFF)
            poke(sym["MAP_FOG"] + ry * 8 + 6, 0xFFFF)
        for k in range(NU):
            for off in range(0, stride, 2):
                poke(u + k * stride + off, 0)
        poke(sym["PWR_CLK"], 0)                    # prevent low-power HP decay during test
        poke(h1 + sym["H_CREDITS"], 500)
        # (a) Ordos Tank at (4,4) vs Harkonnen Tank at (6,4) — far from Atreides base (SE):
        #     both non-player houses map to side 7 -> must NOT acquire or shoot each other!
        u10_o = u + 0 * stride
        u10_h = u + 1 * stride
        poke(u10_o + sym["O_FLAGS"], 7); poke(u10_o + sym["O_TYPE"], 9)
        poke(u10_o + sym["O_HOUSE"], 2 | (0xFF << 8)); poke(u10_o + sym["O_HP"], 200)
        poke(u10_o + sym["O_POSX"], 4 * 256 + 128); poke(u10_o + sym["O_POSY"], 4 * 256 + 128)
        poke(u10_o + FD, 64 << 8); poke(u10_o + ACT, 3)
        poke(u10_h + sym["O_FLAGS"], 7); poke(u10_h + sym["O_TYPE"], 9)
        poke(u10_h + sym["O_HOUSE"], 0 | (0xFF << 8)); poke(u10_h + sym["O_HP"], 200)
        poke(u10_h + sym["O_POSX"], 6 * 256 + 128); poke(u10_h + sym["O_POSY"], 4 * 256 + 128)
        poke(u10_h + FD, 192 << 8); poke(u10_h + ACT, 3)
        # (c) Westbound Rocket at x=0 heading West (face=192) with U_DIST=256 (edge-clamped):
        #     old BGT hung forever; new BGE snaps & frees slot immediately!
        u10_rk = u + 2 * stride
        poke(u10_rk + sym["O_FLAGS"], 7); poke(u10_rk + sym["O_TYPE"], 20)
        poke(u10_rk + sym["O_HOUSE"], 1 | (0xFF << 8)); poke(u10_rk + sym["O_HP"], 30)
        poke(u10_rk + sym["O_POSX"], 0); poke(u10_rk + sym["O_POSY"], 50 * 256 + 128)
        poke(u10_rk + sym["U_DESTX"], 0); poke(u10_rk + sym["U_DESTY"], 51 * 256 + 128)
        poke(u10_rk + sym["U_DIST"], 256); poke(u10_rk + FD, 10 | (192 << 8))
        poke(u10_rk + sym["U_SPEED"], 10); poke(u10_rk + sym["U_SPDPT"], 255)
        # (d) Carryall at dist=200 East of (48,52) facing North (90 deg tangent):
        #     CA_SPD=32 (R~109 < 160) spirals in & drops Tank instead of orbiting!
        poke(sym["MAP_ICON"] + 52 * 64 + 48, sand_ic | (sand_ic << 8))
        u10_ca = u + 3 * stride
        u10_hv = u + 4 * stride
        poke(u10_hv + sym["O_FLAGS"], 15); poke(u10_hv + sym["O_TYPE"], 9)
        poke(u10_hv + sym["O_HOUSE"], 1 | (0xFF << 8)); poke(u10_hv + sym["O_HP"], 200)
        poke(u10_hv + sym["O_POSX"], 48 * 256 + 128); poke(u10_hv + sym["O_POSY"], 52 * 256 + 128)
        poke(u10_ca + sym["O_FLAGS"], 7); poke(u10_ca + sym["O_TYPE"], 0)
        poke(u10_ca + sym["O_HOUSE"], 1 | (0xFF << 8)); poke(u10_ca + sym["O_HP"], 100)
        poke(u10_ca + sym["O_POSX"], 48 * 256 + 128 + 200); poke(u10_ca + sym["O_POSY"], 52 * 256 + 128)
        poke(u10_ca + sym["U_DESTX"], 48 * 256 + 128); poke(u10_ca + sym["U_DESTY"], 52 * 256 + 128)
        poke(u10_ca + sym["U_GOALX"], 48); poke(u10_ca + sym["U_GOALY"], 52)
        poke(u10_ca + sym["U_AMOUNT"], 5)          # CA_DELIV_SPICE
        poke(u10_ca + sym["U_REFINE"], u10_hv)
        poke(u10_ca + FD, 0)                       # face North (0)
        # (b) Damaged Windtrap (300/400 HP) with low-power S_HPMAX=200 at (44,48):
        #     modal must offer REPAIR and heal all the way to full type_hp=400!
        b10_wt = st0 + 40 * sym["S_STRIDE"]
        for off in range(0, sym["S_STRIDE"], 2):
            poke(b10_wt + off, 0)
        poke(b10_wt + sym["O_FLAGS"], 3); poke(b10_wt + sym["O_TYPE"], 9)
        poke(b10_wt + sym["O_HOUSE"], 1); poke(b10_wt + sym["O_HP"], 300)
        poke(b10_wt + sym["S_HPMAX"], 200)         # O_HP > S_HPMAX (low-power deadlock trigger!)
        poke(b10_wt + sym["O_POSX"], 44 * 256); poke(b10_wt + sym["O_POSY"], 48 * 256)
        poke(b10_wt + sym["S_OBJTYPE"], 0xFFFF)
        poke(sym["SELECTED"], 0xFFFF)
        poke(sym["CB_CLK"], 4)
        cx, cy = cursor(44 * 32 + 16, 48 * 32 + 16)
        lines += [cx, cy, resume, "run 45",
                  "keydown 113", "run 18", "keyup 113", "run 20",  # A: open Windtrap modal
                  pause, "run 2"]
        peek("b10_wmo", sym["MENU_OPEN"])          # 1 (REPAIR offered despite O_HP > S_HPMAX!)
        peek("b10_otg", u10_o + sym["U_TARGATK"])  # 0 (Ordos & Harkonnen allied!)
        peek("b10_htg", u10_h + sym["U_TARGATK"])  # 0
        peek("b10_ohp", u10_o + sym["O_HP"])       # 200
        peek("b10_rkf", u10_rk + sym["O_FLAGS"])   # 0 (edge-clamped Rocket burst!)
        lines += [resume, "keydown 113", "run 18", "keyup 113",    # A: confirm REPAIR
                  "run 520", pause, "run 4"]
        peek("b10_whp", b10_wt + sym["O_HP"])      # 400 (healed to full type_hp!)
        peek("b10_wfl", b10_wt + sym["S_FLAGS2"])  # 0 (SF_REPAIR cleared at 400!)
        peek("b10_hvf", u10_hv + sym["O_FLAGS"])   # bit 3 == 0 (Carryall dropped Harvester!)
        peek("b10_cam", u10_ca + sym["U_AMOUNT"])  # lo == 0 (Carryall idle!)
        # (e) Boxed-in Repair Facility stays docked + stopped Harvester clears stale U_REFINE
        for k in range(NU):
            for off in range(0, stride, 2):
                poke(u + k * stride + off, 0)
        b10_rp = st0 + 41 * sym["S_STRIDE"]
        for off in range(0, sym["S_STRIDE"], 2):
            poke(b10_rp + off, 0)
        poke(b10_rp + sym["O_FLAGS"], 3)
        poke(b10_rp + sym["O_TYPE"], 13 | (6 << 8))  # Repair Facility, S_LINKED = slot 5 + 1
        poke(b10_rp + sym["O_HOUSE"], 1); poke(b10_rp + sym["O_HP"], 500)
        poke(b10_rp + sym["S_HPMAX"], 500); poke(b10_rp + sym["S_STATE"], 2)
        poke(b10_rp + sym["O_POSX"], 41 * 256); poke(b10_rp + sym["O_POSY"], 52 * 256)
        wall_ic = _idx_b8[34]
        for wx in range(40, 45, 2):
            poke(sym["MAP_ICON"] + 51 * 64 + wx, wall_ic | (wall_ic << 8))
            poke(sym["MAP_ICON"] + 54 * 64 + wx, wall_ic | (wall_ic << 8))
        poke(sym["MAP_ICON"] + 51 * 64 + 44, wall_ic | (wall_ic << 8))
        poke(sym["MAP_ICON"] + 54 * 64 + 44, wall_ic | (wall_ic << 8))
        for wy in (52, 53):
            poke(sym["MAP_ICON"] + wy * 64 + 40, wall_ic | (wall_ic << 8))
            poke(sym["MAP_ICON"] + wy * 64 + 44, wall_ic | (wall_ic << 8))
        u10_rt = u + 5 * stride                    # healed Tank docked in boxed-in Repair bay
        poke(u10_rt + sym["O_FLAGS"], 15); poke(u10_rt + sym["O_TYPE"], 9)
        poke(u10_rt + sym["O_HOUSE"], 1 | (0xFF << 8)); poke(u10_rt + sym["O_HP"], 200)
        poke(u10_rt + sym["O_POSX"], 42 * 256 + 128); poke(u10_rt + sym["O_POSY"], 52 * 256 + 128)
        poke(u10_rt + sym["U_REFINE"], b10_rp)
        u10_sh = u + 6 * stride                    # un-docked stopped Harvester with stale U_REFINE
        poke(u10_sh + sym["O_FLAGS"], 7); poke(u10_sh + sym["O_TYPE"], 16)
        poke(u10_sh + sym["O_HOUSE"], 1 | (0xFF << 8)); poke(u10_sh + sym["O_HP"], 150)
        poke(u10_sh + sym["O_POSX"], 48 * 256 + 128); poke(u10_sh + sym["O_POSY"], 50 * 256 + 128)
        poke(u10_sh + ACT, 7); poke(u10_sh + sym["U_REFINE"], b10_rp)
        poke(sym["PROD_CLK"], 28); poke(sym["HARV_CLK"], 23)
        peek("b10_rpcr0", h1 + sym["H_CREDITS"])
        lines += [resume, "run 65", pause, "run 4"]
        peek("b10_rpcr1", h1 + sym["H_CREDITS"])   # must equal b10_rpcr0 (no 100%-HP credit drain!)
        peek("b10_rpst", b10_rp + sym["S_STATE"])  # 2 (stayed docked!)
        peek("b10_rtfl", u10_rt + sym["O_FLAGS"])  # bit 3 == 8 (still hidden/docked!)
        peek("b10_shrf", u10_sh + sym["U_REFINE"]) # 0 (stale U_REFINE cleared!)
        # (f) EVAL_PLACE rejects enemy GEN concrete slab at (46,48) next to player Windtrap (44..45,48..49)
        en_slab_ic = _idx_b8[1126]
        pl_slab_ic = _idx_b8[126]
        poke(sym["MAP_ICON"] + 48 * 64 + 46, en_slab_ic | (en_slab_ic << 8))
        poke(sym["GHOST_ON"], 1); poke(sym["GHOST_TYPE"], 15)  # 1x1 Gun Turret
        cx, cy = cursor(46 * 32 + 16, 48 * 32 + 16)
        lines += [cx, cy, resume, "run 20", pause, "run 2"]
        peek("b10_ensl", sym["PL_MASK"])           # 0 (enemy concrete rejected!)
        poke(sym["MAP_ICON"] + 48 * 64 + 46, pl_slab_ic | (pl_slab_ic << 8))
        lines += [resume, "run 16", pause, "run 2"]
        peek("b10_plsl", sym["PL_MASK"])           # 1 (player concrete accepted!)
        poke(sym["GHOST_ON"], 0); poke(b10_wt + sym["O_FLAGS"], 0); poke(b10_rp + sym["O_FLAGS"], 0)
        for k in range(NU):
            poke(u + k * stride + sym["O_FLAGS"], 0)
        # (g) Deferred HS_YPART unaligned horizontal TRY_HSHIFT + 8-px vertical flush:
        #     panning C+RIGHT at unaligned CAM_Y=624 sets HS_YPART==16 without repainting
        #     WT/WB; stepping DOWN 8 px (624->632, same WT/WB) clears HS_YPART==0 and
        #     produces 100.00% pixel-exact output vs a cold VIEW_RESET full repaint!
        for k in range(32):
            poke(st0 + k * sym["S_STRIDE"] + sym["O_FLAGS"], 0)
        for row in range(18, 28):
            for wc in range(4):
                poke(sym["MAP_FOG"] + row * 8 + wc * 2, 0xFFFF)
        cx, cy = cursor(240, 624 + 112)
        lines += [cx, cy, resume, "run 40",
                  "keydown 105", "keydown 133", "run 120", "keyup 133", "keyup 105", "run 15",
                  pause, "run 2"]
        peek("b10_yp1", sym["HS_YPART"])           # 16 (deferred!)
        peek("b10_cx1", sym["CAM_X"])              # > 200 (shifted multiple cols!)
        peek("b10_cy1", sym["CAM_Y"])              # 624
        lines += [resume, "keydown 134", "run 6", "keyup 134", "run 35", pause, "run 2"]
        peek("b10_yp2", sym["HS_YPART"])           # 0 (flushed on 8-px Y move!)
        peek("b10_cy2", sym["CAM_Y"])              # 632 (same WT/WB!)
        shotHsY = td / "b10_hsy.bmp"; lines.append(f"screenshot {shotHsY}")
        poke(sym["DL"], 1); poke(sym["DR"], 0); poke(sym["DT"], 1); poke(sym["DB"], 0)
        lines += [resume, "run 35", pause, "run 2"]
        shotHsYRef = td / "b10_hsy_ref.bmp"; lines.append(f"screenshot {shotHsYRef}")

        # M5 mute-silence verification DURING live unpaused battle (Music OFF + Sounds OFF):
        # open WAV BEFORE pressing key so the muted SFX attempt falls inside the capture!
        wav_mut = td / "mute.wav"
        poke(sym["FE_OPT_MUS"], 0)
        poke(sym["FE_OPT_SND"], 0)
        lines += [resume, "run 15", f"wav {wav_mut}", "keydown 113", "run 10",
                  "keyup 113", "run 40", "wavclose", pause, "run 2"]
        peek("snd_zv1", sym["SND_VOL1"]); peek("snd_zv2", sym["SND_VOL2"]); peek("snd_zv3", sym["SND_VOL3"])
        poke(sym["FE_OPT_MUS"], 1)
        poke(sym["FE_OPT_SND"], 1)

        # ---- MAX_STRUCT == 73 cap: place 73rd structure in slot 72 & cleanly refuse 74th ----
        for k in range(sym["MAX_STRUCT"] - 1):
            if k == 32:
                continue
            bk = st0 + k * sym["S_STRIDE"]
            poke(bk + sym["O_FLAGS"], 3)
            poke(bk + sym["O_TYPE"], 9)
            poke(bk + sym["O_HOUSE"], 1)
            poke(bk + sym["O_POSX"], 2 * 256)
            poke(bk + sym["O_POSY"], 2 * 256)
            poke(bk + sym["O_HP"], 200)
        b_s72 = st0 + (sym["MAX_STRUCT"] - 1) * sym["S_STRIDE"]
        poke(b_s72 + sym["O_FLAGS"], 0)
        poke(m9_cy + sym["O_FLAGS"], 3); poke(m9_cy + sym["O_TYPE"], 8)
        poke(m9_cy + sym["O_HOUSE"], 1); poke(m9_cy + sym["O_POSX"], 43 * 256)
        poke(m9_cy + sym["O_POSY"], 43 * 256); poke(m9_cy + sym["O_HP"], 800)
        poke(m9_cy + sym["S_STATE"], 2); poke(m9_cy + sym["S_OBJTYPE"], 15)  # 1x1 Gun Turret
        v_sl = _idx_b8[126]
        lines += [f"ms cpu {sym['MAP_ICON'] + 43 * 64 + 45:o}={v_sl:o} bytes",
                  f"ms cpu {sym['MAP_ICON'] + 44 * 64 + 45:o}={v_sl:o} bytes"]
        poke(sym["GHOST_ON"], 1); poke(sym["GHOST_TYPE"], 15); poke(sym["PC_YD"], m9_cy)
        cx, cy = cursor(45 * 32 + 16, 43 * 32 + 16)
        lines += [cx, cy, resume, "run 35",
                  "keydown 113", "run 20", "keyup 113", "run 60", pause, "run 4"]
        peek("ms73_fl", b_s72 + sym["O_FLAGS"])
        peek("ms73_ty", b_s72 + sym["O_TYPE"])
        peek("ms73_x", b_s72 + sym["O_POSX"])
        peek("ms73_y", b_s72 + sym["O_POSY"])
        peek("ms73_gh", sym["GHOST_ON"])
        # All 73 slots occupied -> 74th placement cleanly refused (GHOST_ON & S_STATE stay active)
        poke(m9_cy + sym["S_STATE"], 2); poke(m9_cy + sym["S_OBJTYPE"], 15)
        poke(sym["GHOST_ON"], 1); poke(sym["GHOST_TYPE"], 15); poke(sym["PC_YD"], m9_cy)
        cx, cy = cursor(45 * 32 + 16, 44 * 32 + 16)
        lines += [cx, cy, resume, "run 35",
                  "keydown 113", "run 20", "keyup 113", "run 40", pause, "run 4"]
        peek("ms73_fgh", sym["GHOST_ON"])
        peek("ms73_fst", m9_cy + sym["S_STATE"])
        peek("ms73_h0c", sym["HOUSES"] + sym["H_CREDITS"])
        poke(sym["GHOST_ON"], 0); poke(m9_cy + sym["S_STATE"], 0)
        for k in range(sym["MAX_STRUCT"]):
            if k != 32:
                poke(st0 + k * sym["S_STRIDE"] + sym["O_FLAGS"], 0)

        # ---- M4b-2: Mission 9 ST_OT==0 Campaign Complete victory + Rank 8 ----
        poke(sym["SCORE"], 450)                    # Rank 8: RULER OF ARRAKIS
        poke(sym["LEVEL_OVER"], 0)
        poke(sym["END_WAS"], 0)
        poke(sym["END_CLK"], 298)
        lines += [resume, "run 120", pause, "run 10"]
        shotM9Win = td / "m9_win.bmp"; lines.append(f"screenshot {shotM9Win}")
        peek("m9_wlo", sym["LEVEL_OVER"])
        peek("m9_whn", sym["MIS_HAS_NEXT"])
        peek("m9_wcol0", sym["MD_COL0"])
        peek("m9_rs1", sym["RESTARTS"])

        sc = td / "v.script"; sc.write_text("\n".join(lines) + "\nrealhw\nquit\n")
        assert len(set(peeks)) == len(peeks), f"duplicate peek labels: {[k for k, c in Counter(peeks).items() if c > 1]}"
        r = subprocess.run([str(EMU), "--rom", str(ROM), "--disk", str(DISK),
                            "--strict-hw", "--script", str(sc)],
                           capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            print(r.stdout + r.stderr); sys.exit("error: emulator run failed")
        rh_lines = [l for l in r.stdout.splitlines() if l.startswith("realhw:")]
        def _parse_rh(line):
            out = {}
            for tok in line.split():
                if "=" in tok:
                    k, val = tok.split("=", 1)
                    if val.isdigit():
                        out[k] = int(val)
            return out
        boot_rh_kv = _parse_rh(rh_lines[0]) if len(rh_lines) >= 2 else {}
        rh_kv = _parse_rh(rh_lines[-1]) if rh_lines else {}
        vals = [int(l.split("(")[1].split(")")[0])
                for l in (r.stdout + r.stderr).splitlines()
                if l.startswith("peekcpu")]
        if len(vals) != len(peeks):
            print(r.stdout + r.stderr)
            sys.exit(f"error: {len(vals)} peeks for {len(peeks)} requests")
        v = {}
        for label, raw, (bk, odd) in zip(peeks, vals, peek_meta):
            if bk is None:
                v[label] = raw
            else:
                b = (raw >> 8) if odd else (raw & 0xFF)
                v[label] = 0xFFFF if bk == "s8" and b == 0xFF else b
        import os
        if os.environ.get("VERIFY_DEBUG"):
            for l in (r.stdout + r.stderr).splitlines():
                if l.startswith(("CPU ", "PPU ", "peekw")):
                    print("REGS", l)
            for k2, v2 in v.items():
                print(f"DBG {k2} = {v2} ({v2:o})")
        peak = wav_peak(wav)
        load_peak = wav_peak(wav_load)
        mute_peak = wav_peak(wav_mut)

        # Compare the dumped gap2 window against tiles_win.bin while td is
        # still alive; the check() call is grouped with the others below.
        win_ok, win_detail = True, "no window-resident tiles"
        if win_cells:
            p1 = (td / "win_p1.bin").read_bytes()
            p2 = (td / "win_p2.bin").read_bytes()
            bad = sum(1 for k in range(win_cells)
                      if p1[k] != wb[2 * k] or p2[k] != wb[2 * k + 1])
            win_ok = len(p1) == win_cells and len(p2) == win_cells and bad == 0
            win_detail = f"{win_cells} cells, {bad} mismatched"

        def crop32_map(raw):
            return b"".join(raw[y * 64:y * 64 + 32] for y in range(32)) if len(raw) == 4096 else raw
        def crop32_fog(raw):
            return b"".join(raw[y * 8:y * 8 + 4] for y in range(32)) if len(raw) == 512 else raw

        # the S6 MAP_ICON dumps (the model's input + the stamped result) -
        # read while td is alive; the cross-check is grouped below
        s6_pre = crop32_map((td / "s6_pre.bin").read_bytes())
        s6_post = crop32_map((td / "s6_post.bin").read_bytes())
        m2_map = crop32_map((td / "m2_map.bin").read_bytes())
        m2_land = (td / "m2_land.bin").read_bytes()
        m2_map2 = crop32_map((td / "m2_map2.bin").read_bytes())
        m9_map = (td / "m9_map.bin").read_bytes()

        # the HUD bar-field dumps (plane 1 + plane 2 of the 6x8 credits field,
        # 286 bytes covering rows 0..7 at BAR_STRIDE=40) - read while td lives
        hud_a1 = (td / "hud_a1.bin").read_bytes()
        hud_a2 = (td / "hud_a2.bin").read_bytes()
        hud_b1 = (td / "hud_b1.bin").read_bytes()
        hud_b2 = (td / "hud_b2.bin").read_bytes()

        # placement area cursor pixel checks (red on invalid, yellow/olive on valid)
        def box_colors(bmp_path, cell_x, cell_y, w_cells, h_cells, cam_x, cam_y):
            im_p = shot_small(bmp_path)
            p_px = im_p.load()
            x0, y0 = cell_x * 32 - cam_x, cell_y * 32 - cam_y
            cnt = Counter()
            for yy in range(max(0, y0), min(224, y0 + h_cells * 32)):
                for xx in range(max(0, x0), min(320, x0 + w_cells * 32)):
                    cnt[p_px[xx, yy]] += 1
            return cnt

        pl_bad_c = box_colors(shotP_bad, 13, 21, 2, 2, v["pl_disc_cx"], v["pl_disc_cy"])
        pl_ok_c = box_colors(shotP_ok, 10, 19, 2, 2, v["pl_ok_cx"], v["pl_ok_cy"])

        fogA = crop32_fog((td / "fogA.bin").read_bytes())
        fogB = crop32_fog((td / "fogB.bin").read_bytes())
        fogSW = crop32_fog((td / "fogSW.bin").read_bytes())
        fogC = crop32_fog((td / "fogC.bin").read_bytes())
        mapC = crop32_map((td / "mapC.bin").read_bytes())
        fogRef = crop32_fog((td / "fogRef.bin").read_bytes())
        fogHS = crop32_fog((td / "fogHS.bin").read_bytes())
        mapHS = crop32_map((td / "mapHS.bin").read_bytes())
        import numpy as _np
        hs_coms = []
        hs_arrs = []
        for sp in hs_shots:
            arr = _np.asarray(shot_small(sp))
            hs_arrs.append(arr)
            lit = arr.any(axis=2)
            cnt = int(lit.sum())
            hs_coms.append(float((lit * _np.arange(320)).sum()) / cnt if cnt else -1.0)
        # Per-band wrong-position flash check across every consecutive pair:
        # during off-screen double-buffered TRY_HSHIFT, no 32-line band may
        # ever jump by >= 24 px horizontally relative to the previous frame.
        hs_band_flashes = 0
        for k in range(1, HS_N):
            a0, a1 = hs_arrs[k - 1], hs_arrs[k]
            for b in range(7):
                y0 = b * 32
                sub0 = a0[y0:y0 + 32:2]
                sub1 = a1[y0:y0 + 32:2, 32:288:2]
                if int(sub0[:, 32:288:2].any(axis=2).sum()) < 40:
                    continue
                def band_err(dx):
                    return int((sub0[:, 32 - dx:288 - dx:2] != sub1).any(axis=2).sum())
                e_ok = min(band_err(dx) for dx in (0, -8, -16, 8))
                e_bad = min(band_err(dx) for dx in (-32, -24, 24, 32))
                if e_bad + 16 < e_ok:
                    hs_band_flashes += 1

        full, tile_rgb, idx_of = build_map_full()
        fullC = map_from_dump(mapC, tile_rgb)
        sprites = build_unit_sprites()
        cursors = build_cursors()
        knobs = build_knobs()
        harv_dust = build_harv_dust()
        fx = build_fx_sprites()
        cmb = (REPO_ROOT / "build/cmb.bin").read_bytes()
        # structure type -> layout height (cells) from CMB_STRUCT + combat_gen.LAY_DIM
        from combat_gen import LAY_DIM
        _csoff = sym["CMB_STRUCT"] - sym["CMB_UNIT"]
        struct_h = [LAY_DIM[cmb[_csoff + t * 14 + 8]][1]
                    for t in range(19)]
        # FX_SEQ's offset in the flat file: the cmb.mac .BLKB reservations are
        # contiguous and mirror cmb.bin, so FX_SEQ - CMB_UNIT is its offset.
        # (It moved 610 -> 648 when S6 grew CMB_STRUCT to hold buildTime.)
        _fxoff = sym["FX_SEQ"] - sym["CMB_UNIT"]
        fxseq = list(struct.unpack(f"<{len(cmb[_fxoff:]) // 2}H", cmb[_fxoff:]))
        matches = []
        for tag, path, fg, use_fx in (("A", shotA, fogA, False),
                                      ("B", shotB, fogB, True)):
            pct, diff = match_pct(shot_small(path),
                                  composite(full, sprites, cursors, v, tag,
                                            fx if use_fx else None,
                                            fxseq if use_fx else None,
                                            knobs=knobs, struct_h=struct_h,
                                            fog=fg))
            matches.append((tag, pct, diff))
        compC = composite(fullC, sprites, cursors, v, "C", fx, fxseq,
                          knobs=knobs, struct_h=struct_h, fog=fogC)
        pctC, diffC = match_pct(shot_small(shotC), compC)
        matches.append(("C", pctC, diffC))
        fullHS = map_from_dump(mapHS, tile_rgb)
        compHS = composite(fullHS, sprites, cursors, v, "HS",
                           knobs=knobs, struct_h=struct_h, fog=fogHS)
        pctHS, diffHS = match_pct(shot_small(shotHShift), compHS)
        # Owner knob verification on the placed 3x2 Refinery (8,21) -> bottom-
        # left quarter of (8,22) must match the round Atreides orb pixel-for-
        # pixel on all opaque pixels and keep the building intact on transparent
        # corners; the dummy Slab (type 0) at (6,21) must draw no blue knob.
        kn_im = shot_small(shotKnob); kn_px = kn_im.load()
        kspr0, kdx0, kdy0 = knobs[0]
        kpx0 = kspr0.load()
        kx0 = 8 * 32 + kdx0 - v["kn_cx"]
        ky0 = 22 * 32 + 16 + kdy0 - v["kn_cy"]
        ref_orb_bad = 0
        ref_orb_op = 0
        for yy in range(kspr0.height):
            for xx in range(kspr0.width):
                r, g, b, a = kpx0[xx, yy]
                if a >= 128:
                    ref_orb_op += 1
                    if kn_px[kx0 + xx, ky0 + yy] != (r, g, b):
                        ref_orb_bad += 1
        # transparent corners of the 16x14 orb box must NOT be solid blue
        ref_corner_blue = sum(
            1 for (cx_, cy_) in ((0, 0), (1, 0), (14, 0), (15, 0),
                                 (0, 13), (1, 13), (14, 13), (15, 13))
            if kn_px[kx0 + cx_, ky0 + cy_] == (0, 0, 255))
        # old wrong location on Refinery top-left (8,21) + (8,8) has no blue orb
        sx_sl = 6 * 32 - v["kn_cx"]; sy_sl = 21 * 32 + 16 - v["kn_cy"]
        slab_blue = sum(
            1 for yy in range(16) for xx in range(16)
            if kn_px[sx_sl + xx, sy_sl + yy] == (0, 0, 255))
        import os
        if os.environ.get("VERIFY_DEBUG"):
            dbg_dir = Path(tempfile.gettempdir())
            compC.save(dbg_dir / "compC.png")
            shot_small(shotC).save(dbg_dir / "shotC.png")
            for tag, path in (("A", shotA), ("B", shotB)):
                composite(full, sprites, cursors, v, tag,
                          knobs=knobs, struct_h=struct_h).save(dbg_dir / f"comp{tag}.png")
                shot_small(path).save(dbg_dir / f"shot{tag}.png")
        # Playfield text-modal build menu + intact status bar pixel checks
        md_im_full = Image.open(shotModal).convert("RGB")
        md_px_full = md_im_full.load()
        mc0 = v["md_col0"] * 8
        md_border_yel = sum(1 for x in range(mc0, mc0 + 192)
                            if md_px_full[2 * x, 64] == (255, 255, 0)
                            and md_px_full[2 * x, 159] == (255, 255, 0))
        md_div_yel = sum(1 for x in range(mc0, mc0 + 192)
                         if md_px_full[2 * x, 82] == (255, 255, 0))
        md_inner_c = Counter(md_px_full[2 * x, y]
                             for y in range(65, 159)
                             for x in range(mc0 + 1, mc0 + 191))
        # No plane-0 bleed inside modal (only even palette slots 0/2/4/6!)
        md_p0_bleed = sum(cnt for rgb, cnt in md_inner_c.items()
                          if rgb not in ((0, 0, 0), (255, 255, 0),
                                         (255, 0, 0), (255, 255, 255)))
        # Bottom status bar credits still visible while modal is open (rows 236..243)
        md_bar_white = sum(1 for y in range(224 + 12, 224 + 20)
                           for x in range(8, 56)
                           if md_px_full[2 * x, y] == (255, 255, 255))
        # H5: Build modal right-side price column (cols +17..+21) renders white/yellow price digits
        md_price_ink = sum(1 for y in range(84, 144)
                           for x in range(mc0 + 17 * 8, mc0 + 22 * 8)
                           if md_px_full[2 * x, y] in ((255, 255, 255), (255, 255, 0)))

        # Multi-builder status bar pixel check: both slot 0 (row 22) & slot 1 (row 34) yellow text
        mu_im = Image.open(shotMulti).convert("RGB"); mu_px = mu_im.load()
        mu_s0_yel = sum(1 for y in range(224 + 22, 224 + 30)
                        for x in range(8, 152)
                        if mu_px[2 * x, y] == (255, 255, 0))
        mu_s1_yel = sum(1 for y in range(224 + 34, 224 + 42)
                        for x in range(8, 152)
                        if mu_px[2 * x, y] == (255, 255, 0))
        mu_cr_wht = sum(1 for y in range(224 + 12, 224 + 20)
                        for x in range(8, 56)
                        if mu_px[2 * x, y] == (255, 255, 255))

        # Harvester harvesting dust pixel check on shotHarv
        ha_im = shot_small(shotHarv); ha_px = ha_im.load()
        ha_f1 = v["ha_f1"] >> 8
        ha_dust_bad = ha_dust_op = 0
        if 1 <= ha_f1 <= 3:
            dspr, ddx, ddy = harv_dust[ha_f1 - 1]
            dpx = dspr.load()
            dx0 = ((sp_x * 32 - 8 + ddx) & ~7) - v["ha_cx"]
            dy0 = sp_y * 32 + 8 + ddy - v["ha_cy"]
            for yy in range(dspr.height):
                for xx in range(dspr.width):
                    r_, g_, b_, a_ = dpx[xx, yy]
                    if a_ >= 128:
                        ha_dust_op += 1
                        if ha_px[dx0 + xx, dy0 + yy] != (r_, g_, b_):
                            ha_dust_bad += 1

        samples = REPO_ROOT / "samples"; samples.mkdir(exist_ok=True)
        if show_splash:
            Image.open(shotSplash1).save(samples / "fe-00-splash.png")
        Image.open(shotVirgin).save(samples / "fe-00-virgin.png")
        Image.open(shotTitle).save(samples / "fe-01-title.png")
        Image.open(shotHouse).save(samples / "fe-02-house.png")
        Image.open(shotBrief).save(samples / "fe-03-brief.png")
        Image.open(shotCamp).save(samples / "fe-04-camp.png")
        Image.open(shotA).save(samples / "battle-01.png")
        Image.open(shotB).save(samples / "battle-02-move.png")
        Image.open(shotC).save(samples / "battle-03-combat.png")
        md_im_full.save(samples / "battle-04-modal.png")

        # Boot Intro + M4 Front End pixel ink checks (C-level PIL crop/getcolors)
        def img_ink(path, y0=0, y1=224, x0=0, x1=320):
            im_ = Image.open(path).convert("RGB").crop((x0 * 2, y0, x1 * 2, y1)).resize(
                (x1 - x0, y1 - y0), Image.NEAREST)
            return Counter({rgb: cnt for cnt, rgb in im_.getcolors(256)})

        if show_splash:
            fe_sp_c = img_ink(shotSplash1)
            _, fe_sp_snow_diff = match_pct(shot_small(shotSplash1), shot_small(shotSplash2))
        else:
            fe_sp_c = Counter()
            fe_sp_snow_diff = 0
        fe_vi_c = img_ink(shotVirgin)
        fe_ti_c = img_ink(shotTitle)
        fe_tut_c = img_ink(shotTut1)
        fe_tut_bar_c = img_ink(shotTut1, y0=224, y1=288)
        _, fe_tut_diff = match_pct(shot_small(shotTut1), shot_small(shotTut2))
        fe_hs_c = img_ink(shotHouse)
        fe_br_c = img_ink(shotBrief)
        fe_br_port_c = img_ink(shotBrief, y0=100, y1=220, x0=16, x1=144)
        fe_cp_c = img_ink(shotCamp)
        fe_cp_map_c = img_ink(shotCamp, y0=20, y1=128, x0=32, x1=288)

        # Power bar + warning blink + Victory/Defeat modal pixel checks
        def bar_box_cnt(path, x0, x1, rgb):
            im_ = Image.open(path).convert("RGB"); px_ = im_.load()
            return sum(1 for y in range(224 + 12, 224 + 20)
                       for x in range(x0, x1) if px_[2 * x, y] == rgb)

        pwr_ok_yel = bar_box_cnt(shotPwrOk, 72, 160, (255, 255, 0))
        pwr_ok_red = bar_box_cnt(shotPwrOk, 72, 160, (255, 0, 0))
        pwr_lo_red = bar_box_cnt(shotPwrLow, 72, 160, (255, 0, 0))
        wb_on_red = bar_box_cnt(shotWarnOn, 56, 64, (255, 0, 0))
        wb_off_red = bar_box_cnt(shotWarnOff, 56, 64, (255, 0, 0))
        def bar_row2_cnt(path, rgb):
            im_ = Image.open(path).convert("RGB"); px_ = im_.load()
            return sum(1 for y in range(224 + 2, 224 + 10)
                       for x in range(8, 200) if px_[2 * x, y] == rgb)
        hov_ok_wht = bar_row2_cnt(shotHovOk, (255, 255, 255))
        hov_ok_yel = bar_row2_cnt(shotHovOk, (255, 255, 0))
        hov_ok_red = bar_row2_cnt(shotHovOk, (255, 0, 0))
        hov_dg_wht = bar_row2_cnt(shotHovDmg, (255, 255, 255))
        hov_dg_yel = bar_row2_cnt(shotHovDmg, (255, 255, 0))
        hov_dg_red = bar_row2_cnt(shotHovDmg, (255, 0, 0))

        def check_end_modal(path, col0):
            im_ = Image.open(path).convert("RGB"); px_ = im_.load()
            x0 = col0 * 8
            b_yel = sum(1 for x in range(x0, x0 + 192)
                        if px_[2 * x, 64] == (255, 255, 0)
                        and px_[2 * x, 159] == (255, 255, 0))
            d_yel = sum(1 for x in range(x0, x0 + 192)
                        if px_[2 * x, 82] == (255, 255, 0))
            ic = Counter(px_[2 * x, y]
                         for y in range(65, 159)
                         for x in range(x0 + 1, x0 + 191))
            bleed = sum(cnt for rgb, cnt in ic.items()
                        if rgb not in ((0, 0, 0), (255, 255, 0),
                                       (255, 0, 0), (255, 255, 255)))
            hdr_c = Counter(px_[2 * x, y]
                            for y in range(70, 78)
                            for x in range(x0 + 8, x0 + 184))
            bar_w = sum(1 for y in range(224 + 12, 224 + 20)
                        for x in range(8, 56) if px_[2 * x, y] == (255, 255, 255))
            return b_yel, d_yel, bleed, hdr_c, bar_w

        win_m = check_end_modal(shotWin, v["win_col0"])
        lose_m = check_end_modal(shotLose, v["lose_col0"])
        m9_win_m = check_end_modal(shotM9Win, v["m9_wcol0"])
        pause_m = check_end_modal(shotPause, v["ps_col0"])
        # Title screen bottom-right VERSION ink check (status bar y=268..276, x=260..315)
        ti_im_ = Image.open(shotTitle).convert("RGB"); ti_px_ = ti_im_.load()
        ver_yel = sum(1 for y in range(268, 276) for x in range(260, 316)
                      if ti_px_[2 * x, y] == (255, 255, 0))
        rd_im_ = Image.open(shotRedef).convert("RGB"); rd_px_ = rd_im_.load()
        rd_wht = sum(1 for y in range(24, 218) for x in range(40, 280)
                     if rd_px_[2 * x, y] == (255, 255, 255))
        rd_ghost = sum(1 for y in range(40, 50) for x in range(176, 264)
                       if rd_px_[2 * x, y] != (0, 0, 0))
        om_im_ = Image.open(shotOptMou).convert("RGB"); om_px_ = om_im_.load()
        om_red = sum(1 for y in range(112, 120) for x in range(64, 176)
                     if om_px_[2 * x, y] == (255, 0, 0))
        om_yel = sum(1 for y in range(112, 120) for x in range(64, 176)
                     if om_px_[2 * x, y] in ((255, 255, 0), (255, 255, 255)))
        pw_im_ = Image.open(shotPw).convert("RGB"); pw_px_ = pw_im_.load()
        pw_rbrd = sum(1 for y in range(80, 196)
                      if pw_px_[2 * 271, y] == (255, 255, 0))
        rc_im = shot_small(shotRdyClip); rc_px = rc_im.load()
        rcx0 = 45 * 32 + 8 - v["b8_rc_cx"]; rcy0 = 48 * 32 + 6 - v["b8_rc_cy"]
        b8_rc_c = Counter(rc_px[xx, yy]
                          for yy in range(max(0, rcy0), min(224, rcy0 + 11))
                          for xx in range(max(0, rcx0), min(320, rcx0 + 48)))
        hsy_im = shot_small(shotHsY); hsy_ref = shot_small(shotHsYRef)
        hsy_px = hsy_im.load(); hsy_rpx = hsy_ref.load()
        b10_hsy_bad = sum(1 for yy in range(224) for xx in range(320)
                          if hsy_px[xx, yy] != hsy_rpx[xx, yy])
        Image.open(shotM9).save(samples / "battle-05-m9-64x64.png")
        Image.open(shotM9Win).save(samples / "battle-06-m9-victory.png")
        Image.open(shotM9Mm).save(samples / "battle-07-m9-minimap.png")
        Image.open(shotReady).save(samples / "battle-08-ready.png")
        Image.open(shotReadyMod).save(samples / "battle-09-ready-modal.png")

        # Destroyed ConYard rubble art check on shotC: rock/concrete rubble, ZERO olive sand!
        sc_im = shot_small(shotC); sc_px = sc_im.load()
        rx0 = 8 * 32 - v["C_camx"]; ry0 = 19 * 32 - v["C_camy"]
        rub_c = Counter(sc_px[xx, yy]
                        for yy in range(max(0, ry0), min(224, ry0 + 64))
                        for xx in range(max(0, rx0), min(320, rx0 + 64)))

        # ConYard READY badge pixel checks (48x11 at (8*32+8, 19*32+6)) + Mode B modal
        rdy_im = shot_small(shotReady); rdy_px = rdy_im.load()
        rdx0 = 8 * 32 + 8 - v["pc_rcx"]; rdy0 = 19 * 32 + 6 - v["pc_rcy"]
        rdy_c = Counter(rdy_px[xx, yy]
                        for yy in range(rdy0, rdy0 + 11)
                        for xx in range(rdx0, rdx0 + 48))
        rclr_im = shot_small(shotReadyClr); rclr_px = rclr_im.load()
        rcx0 = 8 * 32 + 8 - v["pc_ccx"]; rcy0 = 19 * 32 + 6 - v["pc_ccy"]
        rclr_yel = sum(1 for yy in range(rcy0, rcy0 + 11)
                       for xx in range(rcx0, rcx0 + 48)
                       if rclr_px[xx, yy] == (255, 255, 0))
        rdy_mod_m = check_end_modal(shotReadyMod, v["pc_mcol0"])

        # Batch 7 edge-clipping pixel checks: (0,0) unit & partial left+top edge unit
        ed0_im = shot_small(shotEdge0); ed0_px = ed0_im.load()
        ed0_blu = sum(1 for yy in range(32) for xx in range(32)
                      if ed0_px[xx, yy] == (0, 0, 255))
        ed1_im = shot_small(shotEdge1); ed1_px = ed1_im.load()
        ed1_blu = sum(1 for yy in range(28) for xx in range(28)
                      if ed1_px[xx, yy] == (0, 0, 255))

        # M7-1 fixed-HUD bottom-right minimap pixel checks (x=256..319, y=224..287)
        EVEN_COLS = {(0, 0, 0), (255, 255, 0), (255, 0, 0), (255, 255, 255)}
        SOLID_TER = {(128, 128, 128), (128, 128, 0), (128, 0, 0)}
        def check_mm(path, border_col, online=True):
            im_ = Image.open(path).convert("RGB"); px_ = im_.load()
            brd = 0
            for x in range(256, 320):
                if px_[2 * x, 224] == border_col: brd += 1
                if px_[2 * x, 287] == border_col: brd += 1
            for y in range(225, 287):
                if px_[2 * 256, y] == border_col: brd += 1
                if px_[2 * 319, y] == border_col: brd += 1
            # online: 7-colour solid radar (no stray blue (0,0,255) bleed);
            # offline: pure even palette (no Plane-0 pixels at all)
            bleed = sum(1 for y in range(224, 288) for x in range(256, 320)
                        if (px_[2 * x, y] == (0, 0, 255) if online
                            else px_[2 * x, y] not in EVEN_COLS))
            wht = sum(1 for y in range(225, 287) for x in range(257, 319)
                      if px_[2 * x, y] == (255, 255, 255))
            yel = sum(1 for y in range(225, 287) for x in range(257, 319)
                      if px_[2 * x, y] == (255, 255, 0))
            red = sum(1 for y in range(225, 287) for x in range(257, 319)
                      if px_[2 * x, y] == (255, 0, 0))
            ter = sum(1 for y in range(225, 287) for x in range(257, 319)
                      if px_[2 * x, y] in SOLID_TER)
            return brd, bleed, wht, yel, red, ter

        mm_init = check_mm(shotM9, (255, 0, 0), False)
        mm_m9 = check_mm(shotM9Mm, (255, 255, 0), True)
        mm_odd = check_mm(shotMmOdd, (255, 255, 0), True)
        mm_scr = check_mm(shotMmScr, (255, 255, 0), True)
        mm_off = check_mm(shotMmOff, (255, 0, 0), False)
        mm_tog = check_mm(shotMmTog, (255, 255, 0), True)

        # Visible docked Harvester pixel check on shotDock (pad centre (13.5,22.375), face 0)
        dk_im = shot_small(shotDock); dk_px = dk_im.load()
        # Batch 5 worm-in-fog pixel check: 32x32 cell at (46,48) must be pure black!
        wf_im = shot_small(shotWormFog); wf_px = wf_im.load()
        wf_x0 = 46 * 32 - v["b5_wcx"]; wf_y0 = 48 * 32 - v["b5_wcy"]
        wf_lit = sum(1 for yy in range(max(0, wf_y0), min(224, wf_y0 + 32))
                     for xx in range(max(0, wf_x0), min(320, wf_x0 + 32))
                     if wf_px[xx, yy] != (0, 0, 0))
        dk_spr, dk_dx, dk_dy = sprites[(16, 1, 0)]
        dk_spx = dk_spr.load()
        dk_x0 = ((13 * 32 + 16 + dk_dx) & ~7) - v["r2_cx"]
        dk_y0 = 22 * 32 + 12 + dk_dy - v["r2_cy"]
        dk_op = dk_bad = 0
        for yy in range(dk_spr.height):
            for xx in range(dk_spr.width):
                r_, g_, b_, a_ = dk_spx[xx, yy]
                if a_ >= 128:
                    dk_op += 1
                    if dk_px[dk_x0 + xx, dk_y0 + yy] != (r_, g_, b_):
                        dk_bad += 1

        im = Image.open(shotA).convert("RGB").crop((0, 0, 640, 224))
        c = Counter({rgb: cnt for cnt, rgb in im.getcolors(256)})

    # S3 host-model cross-check
    import s3_model
    map_icon = list((REPO_ROOT / "build/map01.bin").read_bytes()[:1024])
    land_of = list((REPO_ROOT / "build/land.bin").read_bytes())
    mvb = (REPO_ROOT / "build/move.bin").read_bytes()
    mov_unit = mvb[:27 * 8]; mov_land = list(mvb[27 * 8:])
    tb = (v["B_ty8"] & 0xFF) * 8
    factor = int.from_bytes(mov_unit[tb + 2:tb + 4], "little")
    maxhp = int.from_bytes(mov_unit[tb + 4:tb + 6], "little")
    mu = s3_model.Unit(v["u8_ix"], v["u8_iy"], v["u8_w86"] >> 8,
                       mov_unit[tb], factor, mov_unit[tb + 1],
                       v["u8_ihp"], maxhp)
    mu.destx, mu.desty = v["u8_idestx"], v["u8_idesty"]
    mu.dist = v["u8_idist"]
    mu.goalx, mu.goaly = v["u8_igoalx"], v["u8_igoaly"]
    mu.tface, mu.tspd = v["u8_w104"] >> 8, v["u8_w104"] & 0xFF
    mu.spdpt, mu.spdrem = v["u8_w110"] & 0xFF, v["u8_w110"] >> 8
    mu.speed, mu.action = v["u8_w112"] & 0xFF, v["u8_w84"] & 0xFF
    traj = s3_model.predict(mu, 150, map_icon, land_of, mov_land)
    mx, my, mf = traj[59]
    px, py, pf = traj[-1]
    path_xs = {t[0] for t in traj}
    mid_ok = v["u8_mx"] in path_xs and my == v["u8_my"]
    end_ok = (px == v["B_px8"] and py == v["B_py8"] and pf == (v["B_fa8"] >> 8))
    s3_ok = mid_ok and end_ok
    s3_detail = (f"mid machine x{v['u8_mx']} on model path; "
                 f"end ({px},{py},f{pf})/({v['B_px8']},{v['B_py8']},f{v['B_fa8'] >> 8})")

    # detour cross-check
    import struct as _st
    mi = list(map_icon)
    blob = (REPO_ROOT / "build/mission01.bin").read_bytes()
    nobj = _st.unpack("<2H", blob[12:16]); pos = 64 + sum(nobj) * 12
    nst = _st.unpack("<H", blob[pos:pos + 2])[0]; pos += 2
    for _ in range(nst):
        x, y, k = _st.unpack("<3H", blob[pos:pos + 6]); pos += 6
        for _ in range(k):
            off, tic = _st.unpack("<2H", blob[pos:pos + 4]); pos += 4
            mi[(y + off // 32) * 32 + (x + off % 32)] = tic
    du = s3_model.Unit(v["u8_dx"], v["u8_dy"], v["u8_dw86"] >> 8,
                       mov_unit[tb], factor, mov_unit[tb + 1],
                       v["u8_dhp"], maxhp)
    du.order(12, 20)
    dpx, dpy, dpf = s3_model.predict(du, 1500, mi, land_of, mov_land)[-1]
    det_ok = (v["u8_detx"] == 12 * 256 + 128 and v["u8_dety"] == 20 * 256 + 128
              and dpx == v["u8_detx"] and dpy == v["u8_dety"])
    det_detail = (f"machine ({v['u8_detx']},{v['u8_dety']}) "
                  f"model ({dpx},{dpy}) goal ({12*256+128},{20*256+128})")

    # S4 host-model cross-check
    import s4_model
    hp_pairs, dead_max, u8_end = s4_model.first_exchange()
    c_ok = ((v["c_u8hp"], v["c_u7hp"]) in hp_pairs
            and v["c_u7act"] == 0 and v["c_u7targ"] == 9)
    c_detail = (f"hp ({v['c_u8hp']},{v['c_u7hp']}) in model window; "
                f"victim action {v['c_u7act']} target {v['c_u7targ']}")
    bullet_ok = any(v[f"cb_t{k}_{s}"] & 0xFF == 23 and v[f"cb_h{k}_{s}"] == 4
                    and v[f"cb_o{k}_{s}"] in (8, 9)
                    for k in range(10) for s in (18, 19))
    kill_ok = (v["c2_u7fl"] & 1 == 0 and v["c2_ke"] == 1
               and v["c2_ka"] in (0, 1)
               and v["c2_score"] == 1 - v["c2_ka"]
               and (v["c2_u8hp"] if v["c2_u8fl"] & 1 else 0) in u8_end)
    kill_detail = (f"u7 flags {v['c2_u7fl']}, killedEnemy {v['c2_ke']}, "
                   f"killedAllied {v['c2_ka']}, score {v['c2_score']}, "
                   f"u8 hp {v['c2_u8hp']} (model {sorted(u8_end)})")
    # score order varies: the Soldier's stray burst can destroy the
    # ConstYard before/after the attacker dies; floor-at-zero gives 0..2
    st_ok = (v["st_fl"] & 1 == 0 and v["st_da"] == 1 and v["st_ke"] == 2
             and v["st_score"] in (0, 1, 2) and v["s14_fl"] & 1 == 0
             and v["st_ka"] in (0, 1))
    st_detail = (f"ConstYard flags {v['st_fl']}, destroyedAllied {v['st_da']}, "
                 f"killedEnemy {v['st_ke']}, score {v['st_score']}, "
                 f"attacker flags {v['s14_fl']}")

    rate = (v["frame_b"] - v["frame_a"]) / 20.0
    spawned = sum(1 for i in range(NU) if v[f"A_fl{i}"] & 1)
    types = Counter(v[f"A_ty{i}"] & 0xFF for i in range(NU) if v[f"A_fl{i}"] & 1)
    worst = min(matches, key=lambda m: m[1])
    print("verify build/dune.dsk (Boot Intro + M4 front end + Mission 1 battle slice)")
    if show_splash:
        intro_ok = (v["fe_sp_st"] == 0o177776 and v["fe_sp_rs"] == 0
                    and fe_sp_c[(255, 255, 255)] > 2500 and fe_sp_c[(255, 255, 0)] > 1000
                    and fe_sp_snow_diff >= 40
                    and v["fe_vi_st"] == 0o177777 and v["fe_vi_rs"] == 0
                    and fe_vi_c[(255, 0, 0)] > 2000 and fe_vi_c[(0, 0, 255)] > 1500
                    and fe_vi_c[(255, 255, 255)] > 3000)
        check(intro_ok, "Boot Intro overlay (Russian credits + snowfall, 8-col Virgin & Westwood)",
              f"splash(st={v['fe_sp_st']:o},w={fe_sp_c[(255,255,255)]},y={fe_sp_c[(255,255,0)]},snow_diff={fe_sp_snow_diff}) "
              f"virgin(st={v['fe_vi_st']:o},r={fe_vi_c[(255,0,0)]},b={fe_vi_c[(0,0,255)]},w={fe_vi_c[(255,255,255)]})")
    else:
        intro_ok = (v["fe_vi_st"] == 0o177777 and v["fe_vi_rs"] == 0
                    and fe_vi_c[(255, 0, 0)] > 2000 and fe_vi_c[(0, 0, 255)] > 1500
                    and fe_vi_c[(255, 255, 255)] > 3000)
        check(intro_ok, "Boot Intro overlay (greetings splash skipped via OI_SPL=0, 8-col Virgin & Westwood)",
              f"virgin(st={v['fe_vi_st']:o},rs={v['fe_vi_rs']},r={fe_vi_c[(255,0,0)]},b={fe_vi_c[(0,0,255)]},w={fe_vi_c[(255,255,255)]})")
    fe_ok = (v["fe_st0"] == 0 and v["fe_rs0"] == 0
             and v["fe_opt_st"] == 4 and v["fe_opt_mus"] == 0
             and v["fe_hs_st"] == 1 and v["fe_hs_sel"] == 0
             and v["fe_br_st"] == 2 and v["fe_br_ho"] == 1
             and v["fe_cp_st"] == 3 and v["fe_ln_st"] == 6
             and v["fe_back_st"] == 0 and v["fe_back_rs"] == 0)
    check(fe_ok, "M4 Front End overlay flow (Title/Options/House/Brief/Camp/Launch/Return)",
          f"st={v['fe_st0']}->{v['fe_opt_st']}(mus={v['fe_opt_mus']})->"
          f"{v['fe_hs_st']}(sel={v['fe_hs_sel']})->{v['fe_br_st']}(ho={v['fe_br_ho']})->"
          f"{v['fe_cp_st']}->{v['fe_ln_st']} back={v['fe_back_st']}(rs={v['fe_back_rs']})")
    fe_px_ok = (fe_ti_c[(255, 255, 0)] > 1500 and fe_ti_c[(255, 0, 0)] > 400
                and fe_ti_c[(255, 255, 255)] > 400
                and fe_hs_c[(255, 255, 0)] > 1500 and fe_hs_c[(255, 0, 0)] > 50
                and fe_br_c[(255, 255, 255)] > 1000
                and fe_br_port_c[(0, 0, 255)] > 50 and fe_br_port_c[(128, 128, 0)] > 500
                and fe_cp_map_c[(0, 0, 255)] > 400 and fe_cp_map_c[(0, 255, 0)] > 1000
                and fe_cp_map_c[(255, 0, 0)] > 1500 and fe_cp_map_c[(255, 255, 0)] > 4000)
    check(fe_px_ok and ver_yel >= 40,
          "M4 Front End renders logo/planet/house/8-col Mentat/Arrakis map & VERSION",
          f"title(y={fe_ti_c[(255,255,0)]},r={fe_ti_c[(255,0,0)]},ver_y={ver_yel}) "
          f"mentat(b={fe_br_port_c[(0,0,255)]},o={fe_br_port_c[(128,128,0)]}) "
          f"camp(b={fe_cp_map_c[(0,0,255)]},g={fe_cp_map_c[(0,255,0)]},r={fe_cp_map_c[(255,0,0)]},y={fe_cp_map_c[(255,255,0)]})")
    tut_ok = (v["tut_st1"] == 7 and v["tut_rs1"] == 0
              and v["tut_st0"] == 0 and v["tut_rs0"] == 0
              and fe_tut_c[(128, 128, 0)] > 10000 and fe_tut_c[(255, 255, 0)] > 1000
              and fe_tut_c[(128, 0, 0)] > 1000 and fe_tut_c[(255, 255, 255)] > 150
              and fe_tut_bar_c[(255, 255, 0)] > 200 and fe_tut_diff > 500)
    check(tut_ok, "Title TUTORIAL overlay (ov_tut.bin) renders 8-col MD demo, SPACE skips & FIKS returns",
          f"st={v['tut_st1']}->{v['tut_st0']} rs={v['tut_rs1']}/{v['tut_rs0']} "
          f"oli={fe_tut_c[(128,128,0)]} yel={fe_tut_c[(255,255,0)]} mar={fe_tut_c[(128,0,0)]} "
          f"wht={fe_tut_c[(255,255,255)]} bar_y={fe_tut_bar_c[(255,255,0)]} skip_diff={fe_tut_diff}")
    rgb_ok = (v["opt_rgb0"] == 0 and v["opt_c2_0"] == 0o027572 and v["opt_c4_0"] == 0o027572
              and v["opt_rgb1"] == 1 and v["opt_c2_1"] == 0o047574 and v["opt_c4_1"] == 0o047574
              and v["opt_rgb2"] == 0 and v["opt_c2_2"] == 0o027572)
    check(rgb_ok, "Options COLOR switch toggles GRB <-> RGB palette live",
          f"grb=({v['opt_rgb0']},{v['opt_c2_0']:06o},{v['opt_c4_0']:06o}) "
          f"rgb=({v['opt_rgb1']},{v['opt_c2_1']:06o},{v['opt_c4_1']:06o}) "
          f"back=({v['opt_rgb2']},{v['opt_c2_2']:06o})")
    mou_opt_ok = (v["opt_mou0"] == 0 and v["opt_mou1"] == 1
                  and v["opt_mou_dn"] == 4
                  and v["opt_mou_ex"] == 0 and v["opt_mou_re"] == 4
                  and v["opt_mou2"] == 0 and v["opt_mou_rs"] == 0
                  and om_red == 0 and om_yel >= 100)
    check(mou_opt_ok, "Options MOUSE default OFF, ON keeps REDEFINE KEYS & keyboard A/B/ENTER active + Trap-4 safe",
          f"mou={v['opt_mou0']}->{v['opt_mou1']}->{v['opt_mou2']} "
          f"dn={v['opt_mou_dn']} b_ex={v['opt_mou_ex']}->{v['opt_mou_re']} red={om_red} yel={om_yel} rs={v['opt_mou_rs']}")
    rk_ok = (v["rk_up1"] == 0o71 and v["rk_sel1"] == 1 and v["rk_sel0"] == 0
             and v["rk_up0"] == 0o154 and v["rk_a0"] == 0o113 and v["rk_b0"] == 0o107
             and v["rk_c0"] == 0o105 and v["rk_p0"] == 0o153
             and rd_wht >= 200 and rd_ghost == 0
             and v["opt_snd0"] == 0 and v["opt_sv0"] == 0
             and v["opt_snd1"] == 1 and v["opt_sv1"] > 0
             and v["fe_pw_st"] == 5 and pw_rbrd == 116
             and v["pw_cht_cr"] == 1 and v["pw_cht_ok"] == 3 and v["pw_cht_st"] == 5)
    check(rk_ok, "Options SOUNDS post-toggle SFX, Redefine Keys, Password border & SPLURGEOLA stay-on-screen",
          f"snd=({v['opt_snd0']}:v{v['opt_sv0']}->{v['opt_snd1']}:v{v['opt_sv1']}) "
          f"up={v['rk_up1']:o}(exp 71) w_nav={v['rk_sel1']}->{v['rk_sel0']} "
          f"reset=({v['rk_up0']:o},{v['rk_a0']:o},{v['rk_b0']:o},{v['rk_c0']:o},{v['rk_p0']:o}) wht={rd_wht} ghost={rd_ghost} "
          f"pw(st={v['fe_pw_st']},rbrd={pw_rbrd}/116,cht=({v['pw_cht_cr']},{v['pw_cht_ok']},{v['pw_cht_st']}))")
    ps_ok = (v["ps_op1"] == 1 and v["ps_gt1"] == v["ps_gt0"]
             and v["ps_mus0"] == 0 and v["ps_mus1"] == 1
             and v["ps_op0"] == 0 and v["ps_gt2"] != v["ps_gt1"]
             and v["ps_q_fe"] == 0 and v["ps_q_po"] == 0 and v["ps_q_rs"] == 0
             and pause_m[0] == 192 and pause_m[1] == 192 and pause_m[2] == 0
             and pause_m[3][(255, 255, 255)] >= 80 and pause_m[4] >= 10)
    check(ps_ok, "Battle Pause modal freezes sim, toggles Music, resumes (B) & Quits to Title (ENTER)",
          f"open={v['ps_op1']}->{v['ps_op0']} gt={v['ps_gt0']}->{v['ps_gt1']}->{v['ps_gt2']} "
          f"mus={v['ps_mus0']}->{v['ps_mus1']} quit(fe={v['ps_q_fe']},po={v['ps_q_po']},rs={v['ps_q_rs']}) "
          f"modal(b={pause_m[0]}/192,d={pause_m[1]}/192,p0={pause_m[2]},wht={pause_m[3][(255,255,255)]},bar={pause_m[4]})")
    # Phase 0: PPU music resume (cmd 3) continues at paused bar/step across overlay swaps
    mpos0 = v["ps_mbar0"] * 32 + v["ps_mstp0"]
    mpos1 = v["ps_mbar1"] * 32 + v["ps_mstp1"]
    mpos2 = v["ps_mbar2"] * 32 + v["ps_mstp2"]
    md01 = (mpos1 - mpos0) % 1024
    md12 = (mpos2 - mpos1) % 1024
    mres_ok = (mpos0 >= 32 and 0 <= md01 < 120 and 0 < md12 < 160)
    check(mres_ok, "Phase 0 PPU music resume keeps battle song position across overlay swaps",
          f"pos={v['ps_mbar0']}:{v['ps_mstp0']}->{v['ps_mbar1']}:{v['ps_mstp1']}->"
          f"{v['ps_mbar2']}:{v['ps_mstp2']} (d01={md01}, d12={md12})")
    check(spawned == 18 and types[4] == 15 and types[13] == 2 and types[2] == 1,
          "mission 1 spawned (15 Soldier, 2 Trike, 1 Infantry)",
          f"{spawned} units, types {dict(types)}")
    check(v["restarts"] == 0, "no bus errors", f"RESTARTS={v['restarts']}")
    check(v["ay_found"] == 3, "Aberrant 3xAY probe succeeded",
          f"AY_FOUND={v['ay_found']}")
    check(win_ok, "gap2 window tiles match tiles_win.bin (boot upload)",
          win_detail)
    check(rate >= 20.0, "loop keeps up (>= 20 Hz)", f"{rate:.1f} ticks/s")
    check(v["curx_tap"] == v["curx0"] + 8 and v["curx1"] > v["curx_tap"],
          "cursor short tap steps +8 px (no unit overshoot) & hold repeats",
          f"{v['curx0']} -> tap {v['curx_tap']} (+{v['curx_tap']-v['curx0']}) -> hold {v['curx1']}")
    check(v["selected"] == 8, "FIRE selects the player unit under the cursor",
          f"SELECTED={v['selected']}")
    check(v["u8x_b"] > v["u8x_a"], "move order walks the unit",
          f"posx {v['u8x_a']} -> {v['u8x_b']} (target {7 * 256 + 128})")
    check(s3_ok, "S3 walk matches the host model (speed/turn/step)", s3_detail)
    check(det_ok, "path finder rounds the ConstYard (detour arrives)", det_detail)
    check(c_ok, "S4 firefight matches the host model (hp/reaction)", c_detail)
    check(bullet_ok, "S4 bullet in flight carries the shooter's damage",
          "type 23, hp 4, origin = shooter slot+1")
    check(kill_ok, "S4 death: slot freed, score/killed counters (model)",
          kill_detail)
    check(st_ok, "S4 structure ranked, destroyed, counters move", st_detail)
    import s5_model
    seq = s5_model.refine_sequence(100, 1005)
    fa, fc = seq[-1]
    # amount==0 is transient (the freed Harvester re-harvests at once), so a
    # single late peek can miss it; read the FIRST polled zero sample - there
    # the load has just emptied, so credits must be the model's fc and the
    # Refinery released (state 0).  Later zero samples (a second refine cycle)
    # would carry more credits, so only the first is the fixed point.
    zero_ks = [k for k in range(EC_N) if (v[f"ec_a{k}"] & 0xFF) == fa]
    if zero_ks:
        k0 = zero_ks[0]
        ec_ok = (v[f"ec_c{k0}"] == fc and v[f"ec_s{k0}"] == 0)
        ec_detail = (f"load emptied at poll {k0}: credits {v[f'ec_c{k0}']} "
                     f"state {v[f'ec_s{k0}']}; model credits {fc} "
                     f"({len(seq) - 1} refine calls)")
    else:
        ec_ok = False
        ec_detail = f"amount never reached {fa} in {EC_N} polls (never emptied)"
    check(ec_ok, "S5 refine unloads a full load into credits (model)", ec_detail)
    amts = [v[f"hv2_a{k}"] & 0xFF for k in range(8)]
    final_amt = v["hv2_amt"] & 0xFF
    dep = _lo[v["hv2_tile"] & 0xFF]
    hv_ok = (s5_model.harvest_invariants(amts)
             and final_amt > 0 and dep in (0, 8))
    hv_detail = (f"loads {amts} -> {final_amt}; thick square now landscape "
                 f"{dep} (was 9)")
    check(hv_ok, "S5 harvest gains 0/1 a call and depletes spice", hv_detail)

    # S6 production cross-check (s6_model): the three builds the scenario
    # ran, predicted from the machine's OWN MAP_ICON dump (the ring scan is
    # checked against the real terrain, not a reconstruction).
    import s6_model
    blob6 = (REPO_ROOT / "build/mission01.bin").read_bytes()
    nobj6 = _st.unpack("<2H", blob6[12:16]); p6 = 64 + sum(nobj6) * 12
    nst6 = _st.unpack("<H", blob6[p6:p6 + 2])[0]; p6 += 2
    for _ in range(nst6):                        # skip the mission stamps
        _x, _y, k6 = _st.unpack("<3H", blob6[p6:p6 + 6]); p6 += 6 + 4 * k6
    ny6 = _st.unpack("<H", blob6[p6:p6 + 2])[0]; p6 += 2
    yard6 = [_st.unpack("<3H", blob6[p6 + 6 * j:p6 + 6 * j + 6])
             for j in range(ny6)]
    p6 += 6 * ny6
    nb6 = _st.unpack("<H", blob6[p6:p6 + 2])[0]; p6 += 2
    bstamp6 = {}
    for _ in range(nb6):
        t6, n6, _pd = _st.unpack("<HBB", blob6[p6:p6 + 4]); p6 += 4
        bstamp6[t6] = [_st.unpack("<2H", blob6[p6 + 4 * j:p6 + 4 * j + 4])
                       for j in range(n6)]
        p6 += 4 * n6
    cmb6 = (REPO_ROOT / "build/cmb.bin").read_bytes()
    cs6 = sym["CMB_STRUCT"] - sym["CMB_UNIT"]
    ax6, ay6 = 8, 19
    # the manual-placement anchors (packed squares) the scenario's cursor is
    # moved to: Windtrap (10,19), Refinery (8,21), dup Windtrap (6,21) - all
    # connected to the player's base.
    AN1, AN2, AN3 = 19 * 32 + 10, 21 * 32 + 8, 21 * 32 + 6
    base_structs = [(8, 19, 2, 2, 1)]
    b1m = s6_model.predict_build(s6_pre, land_of, yard6, bstamp6, cmb6, cs6,
                                 0o400, 1000, ax6, ay6, anchor=AN1,
                                 structs=base_structs)
    structs1 = base_structs + [(10, 19, 2, 2, 1)]
    b2m = s6_model.predict_build(b1m["grid"], land_of, yard6, bstamp6, cmb6,
                                 cs6, b1m["h_built"], b1m["credits"], ax6, ay6,
                                 anchor=AN2, structs=structs1)
    structs2 = structs1 + [(8, 21, 3, 2, 1)]
    b3m = s6_model.predict_build(b2m["grid"], land_of, yard6, bstamp6, cmb6,
                                 cs6, b2m["h_built"], 25, ax6, ay6, refill=300,
                                 anchor=AN3, structs=structs2, item=0)
    # The delivered Harvester may harvest a nearby spice square during the
    # Carryall's exit flight (1-in-32 random depletion); allow only spice->sand
    # / thick->spice on spice cells while requiring every other cell (including
    # all 14 stamped building cells) to match b3m["grid"] byte-for-byte.
    grid_diffs = [i for i in range(1024)
                  if s6_post[i] != b3m["grid"][i]
                  and not (land_of[b3m["grid"][i]] in (8, 9)
                           and land_of[s6_post[i]] in (0, 8))]
    grid_ok = not grid_diffs
    s6_ok = (b1m and b2m and b3m and grid_ok
             and v["s6_1fl"] & 1 and v["s6_1ty"] & 0xFF == b1m["type"]
             and v["s6_1ho"] & 0xFF == 1 and v["s6_1x"] == b1m["posx"]
             and v["s6_1y"] == b1m["posy"] and v["s6_1hp"] == b1m["hp"]
             and v["s6_1st"] == 0 and v["s6_yst"] == 0
             and v["s6_hb1"] == b1m["h_built"] and v["s6_cr1"] == b1m["credits"]
             and v["s6_2fl"] & 1 and v["s6_2ty"] & 0xFF == b2m["type"]
             and v["s6_2x"] == b2m["posx"] and v["s6_2y"] == b2m["posy"]
             and v["s6_2hp"] == b2m["hp"]
             and v["s6_hb2"] == b2m["h_built"] and v["s6_cr2"] == b2m["credits"]
             and v["s6_3hold"] & 1 and v["s6_3cd"] == 2816
             and v["s6_3fl"] & 1 and v["s6_3ty"] & 0xFF == b3m["type"]
             and v["s6_3x"] == b3m["posx"] and v["s6_3y"] == b3m["posy"]
             and v["s6_3hp"] == b3m["hp"] and v["s6_cr3"] == b3m["credits"])
    grid_diff = ""
    if not grid_ok:
        cells = [(i, s6_post[i], b3m["grid"][i]) for i in range(len(s6_post))
                 if s6_post[i] != b3m["grid"][i]]
        grid_diff = " (" + ", ".join(
            f"({i % 32},{i // 32}) m{m:o} mod{d:o}" for i, m, d in cells[:10]) \
            + f"; {len(cells)} cells)"
    s6_detail = (f"Windtrap@({b1m['anchor'] % 32},{b1m['anchor'] // 32}) "
                 f"Refinery@({b2m['anchor'] % 32},{b2m['anchor'] // 32}) "
                 f"dup@({b3m['anchor'] % 32},{b3m['anchor'] // 32}); credits "
                 f"{v['s6_cr1']}/{v['s6_cr2']}/{v['s6_cr3']}, H_BUILT "
                 f"{v['s6_hb2']:o}, stamped grid "
                 f"{'match' if grid_ok else 'DIFF' + grid_diff}")
    check(s6_ok, "S6 ConYard builds Windtrap+Refinery (model: pick/pay/"
          "connected-place/stamp/onHold)", s6_detail)

    # S5 live refine after Refinery placement (STORAGE_RECOUNT without poking H_STORAGE)
    live_ref_ok = (v["s6_2stor"] == 1005 and v["s5_live_cr"] == 370
                   and (v["s5_live_amt"] & 0xFF) == 0)
    check(live_ref_ok, "S5 Refinery placement recounts H_STORAGE and refines credits",
          f"H_STORAGE={v['s6_2stor']} (exp 1005), credits 300->{v['s5_live_cr']} "
          f"(exp 370), load {v['s5_live_amt'] & 0xFF}")

    # S6 strict placement rejections + valid/invalid area cursor pixels
    pl_rej_ok = (v["pl_disc_kind"] == 2 and v["pl_disc_mask"] == 0
                 and v["pl_disc_st"] == 2 and v["pl_disc_go"] == 1
                 and v["pl_ovl_mask"] == 0b1010 and v["pl_ovl_st"] == 2
                 and v["pl_unit_mask"] == 0b1110 and v["pl_unit_st"] == 2
                 and v["pl_ok_mask"] == 0b1111)
    check(pl_rej_ok, "S6 placement rejects disconnected / building-overlap / unit-overlap",
          f"masks disc={v['pl_disc_mask']} ovl={v['pl_ovl_mask']} "
          f"unit={v['pl_unit_mask']} ok={v['pl_ok_mask']}; "
          f"states {v['pl_disc_st']}/{v['pl_ovl_st']}/{v['pl_unit_st']}")
    pl_pix_ok = (pl_bad_c[(255, 0, 0)] >= 400 and pl_bad_c[(255, 255, 0)] == 0
                 and pl_ok_c[(255, 255, 0)] >= 400 and pl_ok_c[(255, 0, 0)] == 0)
    check(pl_pix_ok, "S6 placement area cursor renders red on invalid, yellow/olive on valid",
          f"invalid(red={pl_bad_c[(255,0,0)]},yel={pl_bad_c[(255,255,0)]}) "
          f"valid(yel={pl_ok_c[(255,255,0)]},oli={pl_ok_c[(128,128,0)]},red={pl_ok_c[(255,0,0)]})")

    # HUD credits counter cross-check (hud_model): the fixed points of the
    # roll up (0->25, 25->3000) and down (100->0, the negative-step path), a
    # mid-motion window over the FRAME_CNT delta, and the bar-field bytes for
    # "25" and "3000" in BOTH planes.  peekcpu reports unsigned words, so the
    # model's signed step is masked to 16 bits for the window comparison.
    import hud_model
    hud_fix_ok = (v["hud_v1"] == 25 and v["hud_s1"] == 0
                  and v["hud_v2"] == 0 and v["hud_s2"] == 0
                  and v["hud_v3"] == 3000 and v["hud_s3"] == 0)

    def hud_field_bad(p1, p2, value):
        exp = hud_model.field_bytes(value)
        return sum(1 for r in range(8) for c in range(6)
                   if p1[r * 40 + c] != exp[r][c] or p2[r * 40 + c] != exp[r][c])

    bad25 = hud_field_bad(hud_a1, hud_a2, 25)
    bad3000 = hud_field_bad(hud_b1, hud_b2, 3000)
    hud_pix_ok = bad25 == 0 and bad3000 == 0

    P = v["hud_mb"] - v["hud_ma"]
    window = {(val & 0xFFFF, step & 0xFFFF)
              for val, step in (hud_model.run_roll(25, 0, 3000, p)
                                for p in range(max(0, P - 3), P + 4))}
    hud_motion_ok = (25 < v["hud_mv"] < 3000
                     and (v["hud_mv"], v["hud_ms"]) in window)

    hud_detail = (f"0->25 ({v['hud_v1']},{v['hud_s1']}), 100->0 "
                  f"({v['hud_v2']},{v['hud_s2']}), 25->3000 mid "
                  f"({v['hud_mv']},{v['hud_ms']}) P={P}, settle "
                  f"({v['hud_v3']},{v['hud_s3']})")
    check(hud_fix_ok, "HUD credits roll settles at the balance (up+down)",
          hud_detail)
    check(hud_pix_ok, "HUD bar field paints the digits (byte-exact, both planes)",
          f"'25' {bad25}/48 bad, '3000' {bad3000}/48 bad")
    check(hud_motion_ok, "HUD credits roll mid-motion (window model, no overshoot)",
          f"val {v['hud_mv']} in (25,3000), P={P}, window {sorted(window)}")
    b_ok = v["b_sel"] == 65535
    check(b_ok, "B (ФИКС) cancels the selection", f"SELECTED={v['b_sel']}")
    dn = v["c_norm"] - 16
    df = v["c_fast"] - 16
    c_ok = dn > 0 and df > 2 * dn
    check(c_ok, "C (SHIFT) held speeds the cursor scroll",
          f"normal +{dn}px, fast +{df}px (ratio {df/dn:.1f})" if dn else "no movement")
    sw_ok = v["sw_x"] == 4 * 256 + 128 and v["sw_y"] == 20 * 256 + 128
    check(sw_ok, "S3 south-west order arrives down-left (heading sign-ext)",
          f"Trike ({v['sw_x']},{v['sw_y']}) goal ({4*256+128},{20*256+128})")
    beh_ok = v["beh_x"] == 10 * 256 + 128 and v["beh_y"] == 19 * 256 + 128
    check(beh_ok, "S3 path finder reaches goal directly behind obstacle",
          f"Trike ({v['beh_x']},{v['beh_y']}) goal ({10*256+128},{19*256+128})")
    lr_ok = v["lr_x"] == 25 * 256 + 128 and v["lr_y"] == 17 * 256 + 128
    check(lr_ok, "S3 long-range (>16 squares) order re-plans and arrives",
          f"Trike ({v['lr_x']},{v['lr_y']}) goal ({25*256+128},{17*256+128})")
    uc_cells = [(v[f"uc_x{k}"] >> 8, v[f"uc_y{k}"] >> 8) for k in range(UC_POLLS)]
    uc_hit = any(c == (7, 17) for c in uc_cells)
    uc_detour = any(c[1] != 17 for c in uc_cells)
    uc_ox, uc_oy = v["uc_occ_x"] >> 8, v["uc_occ_y"] >> 8
    uc_bx, uc_by = v["uc_blk_x"] >> 8, v["uc_blk_y"] >> 8
    uc_adj = (uc_ox, uc_oy) != (uc_bx, uc_by) and max(abs(uc_ox - uc_bx), abs(uc_oy - uc_by)) == 1
    uc_ok = (not uc_hit and uc_detour
             and v["uc_arr_x"] == 9 * 256 + 128 and v["uc_arr_y"] == 17 * 256 + 128
             and uc_adj)
    check(uc_ok, "S3 unit collision routes around blocking unit & stops beside occupied goal",
          f"detour={uc_detour} hit={uc_hit} arrived=({v['uc_arr_x']>>8},{v['uc_arr_y']>>8}) "
          f"occ_stop=({uc_ox},{uc_oy}) blk=({uc_bx},{uc_by})")
    h0p = (v["hs_x0"] >> 8, v["hs_y0"] >> 8)
    h1p = (v["hs_x1"] >> 8, v["hs_y1"] >> 8)
    h0g = (v["hs_gx0"], v["hs_gy0"])
    h1g = (v["hs_gx1"], v["hs_gy1"])
    hs_ok = (h0p != h1p and h0g != h1g and (h0p != (5, 18) or h1p != (6, 18)))
    check(hs_ok, "S5 multiple Harvesters spread across distinct spice squares (no stacking)",
          f"H0 pos={h0p} goal={h0g}; H1 pos={h1p} goal={h1g}")
    sc_align = all(v[f"sc_cx{k}"] % 8 == 0 and v[f"sc_cy{k}"] % 8 == 0 for k in range(HS_N))
    sc_c0s = [v[f"sc_c0_{k}"] for k in range(HS_N + 1)]
    sc_dcoms = [hs_coms[k] - hs_coms[k - 1] for k in range(1, HS_N)]
    sc_max_back = max(sc_dcoms) if sc_dcoms else 0.0
    sc_ok = (sc_align and sc_c0s[-1] > sc_c0s[0] and v["sc_ro_end"] != 0
             and sc_max_back <= 3.5 and hs_band_flashes == 0 and pctHS >= 99.9)
    check(sc_ok, "8-px scroll + off-screen TRY_HSHIFT: zero back-kick, zero band flash & pixel-exact",
          f"align8={sc_align} C0={sc_c0s[0]}->{sc_c0s[-1]} ring_off={v['sc_ro_end']} "
          f"band_flashes={hs_band_flashes} max_back_px={sc_max_back:+.2f} "
          f"match={pctHS:.2f}% ({diffHS} diff)")
    md_ok = (v["md_kn_fl"] & 1 == 0 and v["md_no_fl"] & 1 == 0)
    check(md_ok, "S4 multi-direction fire hits knight-move (2,1) and adjacent N (0,-1)",
          f"knight(fl={v['md_kn_fl']},hp={v['md_kn_hp']}) "
          f"north(fl={v['md_no_fl']},hp={v['md_no_hp']})")
    # M3 / S7 compiled native AI checks (s7_model cross-check)
    import s7_model
    hunt_ok = ((v["hu0_act0"] & 0xFF) == s7_model.ACT_HUNT
               and (v["hu0_act1"] & 0xFF) == s7_model.ACT_HUNT
               and v["hu0_t1"] != 0
               and v["hu0_y1"] > v["hu0_y0"])
    check(hunt_ok, "S7 Mission 1 Hunt Soldier acquires target across map and pursues",
          f"u0 act {v['hu0_act0'] & 0xFF}->{v['hu0_act1'] & 0xFF}, "
          f"targ {v['hu0_t1']}, y {v['hu0_y0']}->{v['hu0_y1']}")
    exp_a1, exp_sn, _ = s7_model.ambush_wake_on_sight(s7_model.ACT_AMBUSH, 4, 1)
    amb_ok = ((v["s7_amb_a0"] & 0xFF) == s7_model.ACT_AMBUSH
              and 1 <= v["s7_amb_d0"] <= 23 and v["s7_amb_t0"] == 0
              and (v["s7_amb_a1"] & 0xFF) == exp_a1
              and (v["s7_amb_sn"] >> 8) == exp_sn
              and (v["s7_amb_h1"] & s7_model.HF_ACTIVE) != 0
              and (v["s7_amb_h2"] & s7_model.HF_ACTIVE) != 0
              and v["s7_amb_t1"] == 2)
    check(amb_ok, "S7 Ambush waits in fog and wakes to Hunt on sight (HF_ACTIVE)",
          f"fog(act={v['s7_amb_a0'] & 0xFF},del={v['s7_amb_d0']},t={v['s7_amb_t0']}) "
          f"seen(act={v['s7_amb_a1'] & 0xFF},seen={v['s7_amb_sn'] >> 8},"
          f"h1={v['s7_amb_h1']},h2={v['s7_amb_h2']},t={v['s7_amb_t1']})")
    ag_ok = (v["s7_ag_t0"] == 2 and v["s7_ag_x0"] > 20 * 256
             and not s7_model.areaguard_in_leash(25 * 256, 10 * 256, 10 * 64 + 20, 2)
             and (v["s7_ag_a1"] & 0xFF) == s7_model.ACT_AREAGUARD
             and v["s7_ag_t1"] == 0 and v["s7_ag_x1"] < 25 * 256)
    check(ag_ok, "S7 AreaGuard chases in 2*range, drops beyond leash & walks home",
          f"chase(t={v['s7_ag_t0']},x={v['s7_ag_x0']}) "
          f"leash(act={v['s7_ag_a1'] & 0xFF},t={v['s7_ag_t1']},x={v['s7_ag_x1']})")
    exp_ga, _ = s7_model.retaliation(s7_model.ACT_GUARD, True, 0, 0, 2)
    exp_ha, exp_ht = s7_model.retaliation(s7_model.ACT_HUNT, True, 5, 20 * 256, 2)
    ret_ok = ((v["s7_ret_ga"] & 0xFF) == exp_ga and v["s7_ret_gt"] == 2
              and (v["s7_ret_ha"] & 0xFF) == exp_ha and exp_ht
              and v["s7_ret_ht"] == 4)
    check(ret_ok, "S7 retaliation: byScenario Guard->Hunt & out-of-range Hunt retargets",
          f"guard(act={v['s7_ret_ga'] & 0xFF},t={v['s7_ret_gt']}) "
          f"hunt(act={v['s7_ret_ha'] & 0xFF},t={v['s7_ret_ht']})")
    # S8 fog-of-war & rubble checks (s8_model cross-check)
    import s8_model
    exp_fogA = s8_model.initial_fog_mission()
    fog_init_ok = fogA == exp_fogA
    check(fog_init_ok, "S8 initial fog matches cartridge sight model (1024 bits exact)",
          f"unveiled {s8_model.count_unveiled(fogA)} (exp {s8_model.count_unveiled(exp_fogA)})")
    # Movement permanently unveils cells and fog blocks player auto-targeting
    fog_perm = all((fogA[i] & fogSW[i]) == fogA[i] for i in range(128))
    fog_mv_ok = (fog_perm and s8_model.count_unveiled(fogSW) > s8_model.count_unveiled(fogA)
                 and s8_model.fog_get(fogSW, 4, 20)
                 and v["fog_blk_targ"] == 0)
    check(fog_mv_ok, "S8 movement unveils fog permanently and fog blocks player auto-target",
          f"unveiled {s8_model.count_unveiled(fogA)}->{s8_model.count_unveiled(fogSW)}, "
          f"perm={fog_perm}, blocked_targ={v['fog_blk_targ']}")
    # Destroyed ConstYard stamps 2x2 rubble icons (353..356, landscape 13)
    exp_rub = [idx_of[353], idx_of[354], idx_of[355], idx_of[356]]
    got_rub = [v["rub_r0"] & 0xFF, v["rub_r0"] >> 8,
               v["rub_r1"] & 0xFF, v["rub_r1"] >> 8]
    rub_ok = (got_rub == exp_rub and all(_lo[t] == 13 for t in got_rub)
              and rub_c[(128, 128, 0)] == 0
              and rub_c[(128, 128, 128)] >= 1500
              and rub_c[(255, 255, 255)] >= 200)
    check(rub_ok, "S8 destroyed ConstYard stamps 2x2 concrete/rock rubble (0 sand px, land 13)",
          f"tiles {got_rub} (exp {exp_rub}), land {[_lo[t] for t in got_rub]}, "
          f"px(sand={rub_c[(128,128,0)]},rock={rub_c[(128,128,128)]},conc={rub_c[(255,255,255)]})")
    # Placed Refinery at (8,21) unveils radius-4 sight circle around centre (9,22)
    ref_exp = bytearray(128)
    s8_model.unfog_radius(ref_exp, 9, 22, 4)
    ref_fog_ok = all((fogRef[i] & ref_exp[i]) == ref_exp[i] for i in range(128))
    check(ref_fog_ok, "S8 placed Refinery unveils radius-4 sight circle",
          f"unveiled {s8_model.count_unveiled(fogRef)} cells (Refinery r=4 covered={ref_fog_ok})")
    # Terrain ink check on shotA: ~50% of Viewport A is veiled in black fog, so
    # odd-slot maroon/yellow counts are roughly half the unveiled scene (~2.2k / ~350).
    check(c[(128, 0, 0)] > 1000 and c[(255, 255, 0)] > 150,
          "terrain in full palette (plane 0 alive)",
          f"maroon {c[(128,0,0)]}, yellow {c[(255,255,0)]}")
    knob_ok = (ref_orb_op == 152 and ref_orb_bad == 0
               and ref_corner_blue == 0 and slab_blue == 0)
    check(knob_ok, "owner knob is round cartridge orb at bottom-left (skipped on Slabs)",
          f"Refinery@(8,22) orb {ref_orb_op - ref_orb_bad}/{ref_orb_op} exact, "
          f"corners blue {ref_corner_blue}, Slab@(6,21) blue {slab_blue}")
    check(worst[1] >= 99.9, "pixels match the host composite (no ghosts)",
          ", ".join(f"{t} {p:.2f}% ({d} px)" for t, p, d in matches))
    # Playfield build modal + multi-builder status bar + Harvest dust + Carryall
    modal_ok = (v["md_open"] == 1 and md_border_yel == 192 and md_div_yel == 192
                and md_p0_bleed == 0
                and md_inner_c[(255, 255, 255)] >= 100
                and md_inner_c[(255, 0, 0)] >= 40
                and md_bar_white >= 20)
    check(modal_ok, "build menu is a playfield text modal leaving status bar intact",
          f"border={md_border_yel}/192 div={md_div_yel}/192 p0_bleed={md_p0_bleed} "
          f"wht={md_inner_c[(255,255,255)]} red={md_inner_c[(255,0,0)]} bar_cr={md_bar_white}")
    multi_ok = (mu_s0_yel >= 80 and mu_s1_yel >= 80 and mu_cr_wht >= 20)
    check(multi_ok, "status bar displays multiple simultaneous builders side-by-side",
          f"slot0_yel={mu_s0_yel} slot1_yel={mu_s1_yel} cr_wht={mu_cr_wht}")
    ha_f2 = v["ha_f2"] >> 8
    ha_f3 = v["ha_f3"] >> 8
    harv_anim_ok = (1 <= ha_f1 <= 3 and 1 <= ha_f2 <= 3 and ha_f2 != ha_f1
                    and ha_f3 == 0 and ha_dust_op > 40 and ha_dust_bad == 0)
    check(harv_anim_ok, "Harvester harvesting dust animates on spice and clears when full",
          f"frames {ha_f1}->{ha_f2}->off({ha_f3}), dust px {ha_dust_op - ha_dust_bad}/{ha_dust_op} exact")
    cd_ok = ((v["cd_hv_ty0"] & 0xFF) == 16 and (v["cd_hv_fl0"] & 0o10) != 0
             and (v["cd_ca_ty0"] & 0xFF) == 0 and (v["cd_ca_fl0"] & 0o1000) != 0
             and v["cd_ca_ld0"] != 0 and (v["cd_ca_st0"] & 0xFF) == 1
             and v["cd_ca_x0"] <= 4 * 256
             and (v["cd_hv_fl2"] & 1) != 0 and (v["cd_hv_fl2"] & 0o10) == 0
             and (v["cd_ca_fl2"] & 1) == 0)
    check(cd_ok, "Refinery delivery Carryall flies in loaded, drops Harvester, leaves map",
          f"spawn(ca_fl={v['cd_ca_fl0']:o},ld={v['cd_ca_ld0']},x={v['cd_ca_x0']}) "
          f"mid(ld={v['cd_ca_ld1']},st={v['cd_ca_st1'] & 0xFF}) "
          f"end(hv_fl={v['cd_hv_fl2']:o},ca_fl={v['cd_ca_fl2']:o})")
    cf_ok = (v["cf_st1"] == 2 and (v["cf_hfl1"] & 0o10) != 0
             and (v["cf_ca_fl1"] & 1) != 0
             and v["cf_cr2"] >= 700
             and (v["cf_hfl2"] & 1) != 0 and (v["cf_hfl2"] & 0o10) == 0
             and abs((v["cf_hx2"] >> 8) - sp_x) <= 2
             and abs((v["cf_hy2"] >> 8) - sp_y) <= 2
             and (v["cf_ca_fl2"] & 1) != 0)
    check(cf_ok, "owned Carryall ferries full Harvester to Refinery and airlifts back to spice",
          f"dock(st={v['cf_st1']},hfl={v['cf_hfl1']:o}) "
          f"ret(cr={v['cf_cr2']},hfl={v['cf_hfl2']:o},"
          f"pos=({v['cf_hx2']>>8},{v['cf_hy2']>>8}) vs ({sp_x},{sp_y}),"
          f"ca_fl={v['cf_ca_fl2']:o})")
    r2_ok = (v["r2_st"] == 2 and (v["r2_hfl"] & 0o10) != 0
             and v["r2_href"] == st1
             and v["r2_hx"] == 13 * 256 + 128 and v["r2_hy"] == 22 * 256 + 96
             and (v["r2_hfa"] >> 8) == 0 and dk_op > 100 and dk_bad == 0
             and v["r2_gx"] == 14 and v["r2_gy"] == 23)
    check(r2_ok, "2nd Refinery parks Harvester visibly on bottom-right pad (pixel exact) from nearest corner",
          f"st={v['r2_st']} pos=({v['r2_hx']>>8},{v['r2_hy']>>8}) "
          f"pad_px={dk_op - dk_bad}/{dk_op} exact se_goal=({v['r2_gx']},{v['r2_gy']})")
    r2_busy_ok = (v["r2_bref"] == st0 and (v["r2_bact"] & 0xFF) == 1
                  and v["r2_bst"] == 2 and (v["r2_bfl"] & 8) == 8
                  and (v["r2_h0fl"] & 8) == 0)
    check(r2_busy_ok, "S5 2nd full Harvester queues at busy Refinery & docks once 1st leaves",
          f"enroute(ref={v['r2_bref']:o}/{st0:o},act={v['r2_bact']&0xFF}) "
          f"dock(st={v['r2_bst']},h2fl={v['r2_bfl']:o},h0fl={v['r2_h0fl']:o})")
    # S5 power balance, power-to-health decay & status bar readout (s5_model)
    ep1, eu1 = s5_model.house_power([(30, 900, 900), (-100, 200, 400)])
    em1 = s5_model.power_hp_max(ep1, eu1, 900)
    ep2, eu2 = s5_model.house_power([(30, 900, 900)])
    em2 = s5_model.power_hp_max(ep2, eu2, 900)
    eh2 = 900 - s5_model.power_decay_damage(900, em2)
    pwr_ok = (v["pw_p1"] == ep1 and v["pw_u1"] == eu1 and v["pw_m1"] == em1
              and v["pw_h1"] == 900 and pwr_ok_yel >= 40 and pwr_ok_red == 0
              and v["pw_p2"] == ep2 and v["pw_u2"] == eu2 and v["pw_m2"] == em2
              and v["pw_h2"] == eh2 and pwr_lo_red >= 40)
    check(pwr_ok, "S5 power balance, power-to-health decay & bar readout (model)",
          f"dmgWT({v['pw_p1']}/{v['pw_u1']},max={v['pw_m1']},hp={v['pw_h1']},yel={pwr_ok_yel}) "
          f"lowPwr({v['pw_p2']}/{v['pw_u2']},max={v['pw_m2']},hp={v['pw_h2']} exp {eh2},red={pwr_lo_red})")
    # S10 low-credits warning blink (hud_model)
    st_w = (1, 0, 0, 0)
    for _ in range(10):
        st_w = hud_model.warning_blink_step(*st_w, 20)
    st_w2 = st_w
    for _ in range(95):
        st_w2 = hud_model.warning_blink_step(*st_w2, 20)
    wb_ok = (v["wb_on"] == st_w[3] == 1 and wb_on_red >= 4
             and v["wb_off"] == st_w2[3] == 0 and wb_off_red == 0
             and v["wb_clr"] == 0 and v["wb_cnt"] == 0)
    check(wb_ok, "S10 low-credits warning blinks red '!' below 50 and clears >=50",
          f"on={v['wb_on']}(red={wb_on_red}) off={v['wb_off']}(red={wb_off_red}) "
          f"clr=({v['wb_clr']},{v['wb_cnt']})")
    # S9 Mission 1 quota victory, modal pixels & FIRE advance -> Mission 2 Briefing
    win_ok = (v["win_lo"] == 1 and v["win_sc"] == 42
              and win_m[0] == 192 and win_m[1] == 192 and win_m[2] == 0
              and win_m[3][(255, 255, 255)] >= 100 and win_m[4] >= 20
              and v["m2_fe_st"] == 2 and v["m2_fe_mi"] == 2
              and v["m2_fe_rs"] == 0)
    check(win_ok, "S9 Mission 1 quota victory modal & FIRE advance -> M2 Briefing",
          f"lo={v['win_lo']} sc={v['win_sc']} modal(b={win_m[0]}/192,d={win_m[1]}/192,"
          f"p0={win_m[2]},wht={win_m[3][(255,255,255)]},bar={win_m[4]}) "
          f"next(st={v['m2_fe_st']},mi={v['m2_fe_mi']},rs={v['m2_fe_rs']})")
    # S9 Mission 1 defeat (0 structures), score/10, modal pixels & FIRE replay
    lose_ok = (v["lose_lo"] == 2 and v["lose_sc"] == 5
               and lose_m[0] == 192 and lose_m[1] == 192 and lose_m[2] == 0
               and lose_m[3][(255, 0, 0)] >= 80 and lose_m[4] >= 20
               and v["rep2_lo"] == 0 and v["rep2_cr"] == 990
               and v["rep2_sel"] == 65535 and (v["rep2_st"] & 1) != 0)
    check(lose_ok, "S9 Mission 1 defeat (0 structs, score/10) modal & FIRE replay",
          f"lo={v['lose_lo']} sc={v['lose_sc']}(exp 5) modal(b={lose_m[0]}/192,"
          f"d={lose_m[1]}/192,p0={lose_m[2]},red={lose_m[3][(255,0,0)]},bar={lose_m[4]}) "
          f"replay(lo={v['rep2_lo']},cr={v['rep2_cr']},sel={v['rep2_sel']},st={v['rep2_st']})")
    # ---- M4b-1 checks: Atreides M2 (SCENA002), unit factory, AI base, bloom,
    #      ST_OT==0 victory, and Harkonnen M1 (SCENH001) streaming load ----
    m2_u_cnt = sum(1 for i in range(NU) if v[f"m2_ufl{i}"] & 1)
    m2_s_cnt = sum(1 for i in range(sym["MAX_STRUCT"]) if v[f"m2_sfl{i}"] & 1)
    m2_slabs = sum(1 for b in m2_map if b < len(m2_land) and m2_land[b] == 10)
    m2_blooms = sum(1 for b in m2_map if b < len(m2_land) and m2_land[b] == 14)
    m2_load_ok = (v["m2_seed"] == 2 and v["m2_pl"] == 1 and v["m2_rs0"] == 0
                  and m2_u_cnt == 17 and m2_s_cnt == 7
                  and m2_slabs == 9 and m2_blooms == 3)
    check(m2_load_ok, "M4b Atreides M2 (SCENA002) stream load + GEN slabs + Spice Blooms",
          f"seed={v['m2_seed']} pl={v['m2_pl']} u={m2_u_cnt} s={m2_s_cnt} "
          f"slabs={m2_slabs} blooms={m2_blooms} rs={v['m2_rs0']}")

    m2_p_soldiers = sum(1 for i in range(NU)
                        if (v[f"m2_p_ufl{i}"] & 1)
                        and (v[f"m2_p_uty{i}"] & 0xFF) == 4
                        and (v[f"m2_p_uho{i}"] & 0xFF) == 1)
    # Initial SCENA002 has 1 player Soldier; building 1 more at Barracks -> >= 2
    m2_bk_ok = (v["m2_bk_mo"] == 1 and v["m2_bk_st1"] == 1
                and (v["m2_bk_fl1"] & 2) != 0 and v["m2_bk_ty1"] == 4
                and v["m2_bk_st2"] == 0 and v["m2_bk_cr2"] == 440
                and m2_p_soldiers >= 2)
    check(m2_bk_ok, "M4b M2 Barracks modal builds & spawns Soldier (multi-factory S6)",
          f"mo={v['m2_bk_mo']} start(st={v['m2_bk_st1']},fl={v['m2_bk_fl1']},ty={v['m2_bk_ty1']}) "
          f"done(st={v['m2_bk_st2']},cr={v['m2_bk_cr2']},pl_soldiers={m2_p_soldiers})")

    m2_ai_ok = (v["m2_ai_st"] == 1 and (v["m2_ai_fl"] & 2) != 0)
    check(m2_ai_ok, "M4b M2 Enemy Base AI activates Ordos Barracks production",
          f"ordos_barracks(st={v['m2_ai_st']},fl={v['m2_ai_fl']})")

    bl_sq = (578 % 64) + (578 // 64) * 32
    bl_pre = m2_land[m2_map[bl_sq]] if m2_map[bl_sq] < len(m2_land) else -1
    bl_post = m2_land[m2_map2[bl_sq]] if m2_map2[bl_sq] < len(m2_land) else -1
    bl_nb = m2_land[m2_map2[bl_sq + 1]] if m2_map2[bl_sq + 1] < len(m2_land) else -1
    m2_bv_ok = (bl_pre == 14 and bl_post == 9 and bl_nb == 8 and v["m2_win_lo"] == 1)
    check(m2_bv_ok, "M4b M2 Spice Bloom pops radius-5 (center thick, ring spice) & ST_OT==0 wins (S9)",
          f"bloom_land={bl_pre}->{bl_post}(nb={bl_nb}) m2_win_lo={v['m2_win_lo']}")

    hk_types = Counter(v[f"hk_uty{i}"] & 0xFF for i in range(NU)
                       if v[f"hk_ufl{i}"] & 1)
    hk_ok = (v["hk_ho"] == 0 and v["hk_mi"] == 1 and v["hk_seed"] == 19
             and v["hk_pl"] == 0 and v["hk_nu"] == 18 and v["hk_ns"] == 1
             and v["hk_rs"] == 0 and sum(hk_types.values()) == 18
             and hk_types.get(15, 0) >= 1 and hk_types.get(5, 0) >= 1)
    check(hk_ok, "M4b Harkonnen House Select -> M1 (SCENH001) stream load + Quad/Trooper",
          f"ho={v['hk_ho']} mi={v['hk_mi']} seed={v['hk_seed']} u={sum(hk_types.values())} "
          f"types={dict(hk_types)} rs={v['hk_rs']}")

    c1_units_ok = all(
        ((v[f"hk_ufl{i}"] & 1) == (v[f"c1_ufl{i}"] & 1)
         and (v[f"hk_uty{i}"] & 0xFF) == (v[f"c1_uty{i}"] & 0xFF))
        for i in range(NU))
    c1_pos = v["c1_bar2"] * 32 + v["c1_step2"]
    c1_ok = (v["c1_mus0"] == 0 and v["c1_song0"] == 2 and v["c1_act0"] == 0
             and v["c1_cmd0"] == 2 and v["c1_v10"] == 0 and v["c1_v20"] == 0
             and v["c1_op1"] == 1 and v["c1_mus1"] == 1 and v["c1_act1"] == 1
             and v["c1_op0"] == 0 and v["c1_song2"] == 2 and v["c1_act2"] == 1
             and v["c1_cmd2"] == 0 and (v["c1_v12"] + v["c1_v22"]) > 0
             and c1_pos > 0 and c1_units_ok)
    check(c1_ok, "C1 muted battle launch -> Pause Music ON -> resume keeps UNITS & plays battle song",
          f"pre(mus={v['c1_mus0']},song={v['c1_song0']},act={v['c1_act0']},cmd={v['c1_cmd0']},v={v['c1_v10']}+{v['c1_v20']}) "
          f"pause(op={v['c1_op1']}->{v['c1_op0']},mus={v['c1_mus1']},act={v['c1_act1']}->{v['c1_act2']}) "
          f"post(song={v['c1_song2']},cmd={v['c1_cmd2']},v={v['c1_v12']}+{v['c1_v22']},pos={c1_pos}) units={c1_units_ok}")

    # ---- M4b-2 checks: 64x64 SCENA009, scrollable modal + HeavyFactory,
    #      RTurret auto-fire, REINF spawn, Sandworm swallow, M9 Campaign Complete ----
    m9_u_types = Counter(v[f"m9_uty{i}"] & 0xFF for i in range(NU)
                         if v[f"m9_ufl{i}"] & 1)
    m9_s_types = Counter(v[f"m9_sty{i}"] & 0xFF for i in range(sym["MAX_STRUCT"])
                         if v[f"m9_sfl{i}"] & 1)
    m9_q4_nz = sum(1 for y in range(32, 64) for x in range(32, 64)
                   if m9_map[y * 64 + x] != 0)
    m9_load_ok = (v["m9_mw"] == 64 and v["m9_hn"] == 0 and v["m9_seed"] == 27
                  and v["m9_rs0"] == 0 and v["m9_cx"] == 43 * 32 + 16
                  and v["m9_camx"] > 704 and v["m9_camy"] > 768
                  and sum(m9_u_types.values()) == 28
                  and sum(m9_s_types.values()) == 33
                  and m9_u_types[12] >= 2 and m9_u_types[25] == 2
                  and m9_s_types[4] >= 3 and m9_s_types[16] >= 10
                  and v["m9_rn"] == 11 and m9_q4_nz >= 900)
    check(m9_load_ok, "M4b-2 Atreides M9 (SCENA009) 64x64 stream load, lower-right quadrant & heavy roster",
          f"w={v['m9_mw']} seed={v['m9_seed']} cur=({v['m9_cx']},{v['m9_cy']}) "
          f"cam=({v['m9_camx']},{v['m9_camy']}) u={sum(m9_u_types.values())} "
          f"s={sum(m9_s_types.values())} reinf={v['m9_rn']} q4={m9_q4_nz}/1024 rs={v['m9_rs0']}")

    m9_prod_ok = (v["m9_mo"] == 1 and v["m9_msel"] == 7
                  and v["m9_hf_cap_st"] == 0 and v["m9_hf_cap_cr"] == 1000
                  and v["m9_hf_st"] == 1 and (v["m9_hf_fl"] & 2) != 0
                  and v["m9_hf_ty"] == 9)
    check(m9_prod_ok, "M4b-2 ConYard scrollable modal, factory unit-cap refusal & HeavyFactory Tank",
          f"modal(open={v['m9_mo']},sel={v['m9_msel']}) cap(st={v['m9_hf_cap_st']},cr={v['m9_hf_cap_cr']}) "
          f"hfact(st={v['m9_hf_st']},fl={v['m9_hf_fl']},ty={v['m9_hf_ty']})")

    m9_rt_ok = ((v["m9_rt_efl"] & 1) == 0 or v["m9_rt_ehp"] < 60)
    check(m9_rt_ok, "M4b-2 Rocket Turret auto-fire spawns Rocket and damages hostile unit",
          f"enemy(fl={v['m9_rt_efl']},hp={v['m9_rt_ehp']}/60) cd={v['m9_rt_cd']}")

    m9_rf_sonics = sum(1 for i in range(NU)
                       if (v[f"m9_rf_fl{i}"] & 1)
                       and (v[f"m9_rf_ty{i}"] & 0xFF) == 12
                       and (v[f"m9_rf_ho{i}"] & 0xFF) == 1)
    m9_rf_ok = (v["m9_rf_tm"] == 0 and m9_rf_sonics >= 3)
    check(m9_rf_ok, "M4b-2 Timed REINF spawns reinforcement unit when timer fires",
          f"timer={v['m9_rf_tm']} pl_sonics={m9_rf_sonics} (was 2)")

    m9_wm_ok = ((v["m9_wm_vfl"] & 1) == 0 and v["m9_wm_del"] > 0)
    check(m9_wm_ok, "M4b-2 Sandworm predator hunts and swallows ground unit on sand",
          f"victim_fl={v['m9_wm_vfl']} worm_digest_delay={v['m9_wm_del']}")

    sl_t1 = (v["sl_w1"] >> 8) & 0xFF
    sl_t2 = (v["sl_w2"] >> 8) & 0xFF
    sl_ok = (v["sl_gty"] == 1 and v["sl_st1"] == 2
             and sl_t1 == v["sl_ic"] and v["sl_dup_m"] == 0
             and v["sl_fog_m"] == 0xF and (v["sl_bfog_m"] & 8) == 0
             and v["sl_con_m"] == 0xF and sl_t2 == v["sl_ic"])
    check(sl_ok, "Mission 1 Concrete 2x2 (Slab4) builds, rejects Slab-on-Slab, ignores fog (buildings reject fog) & extends connectivity",
          f"gty={v['sl_gty']} st={v['sl_st1']} s1={sl_t1}/{v['sl_ic']} "
          f"dup_mask={v['sl_dup_m']} fog_mask={v['sl_fog_m']} bldg_fog={v['sl_bfog_m']:#x} conn_mask={v['sl_con_m']} s2={sl_t2}/{v['sl_ic']}")

    pc_ok = (v["pc_g1"] == 1 and v["pc_s1"] == 2 and v["pc_cr1"] == 200
             and v["pc_g2"] == 0 and v["pc_s2"] == 2 and v["pc_cr2"] == 200
             and v["pc_hov_fl"] == 2
             and rdy_c[(255, 255, 0)] >= 100 and rdy_c[(255, 255, 255)] >= 40
             and v["pc_g3"] == 0 and v["pc_s3"] == 2 and v["pc_m3"] == 1
             and rdy_mod_m[0] == 192 and rdy_mod_m[2] == 0
             and v["pc_g3b"] == 1 and v["pc_s3b"] == 2 and v["pc_m3b"] == 0
             and v["pc_g4"] == 0 and v["pc_s4"] == 0 and v["pc_m4"] == 0
             and v["pc_cr4"] == 500 and rclr_yel < 10)
    check(pc_ok, "Ready ConYard shows READY badge/HUD, Mode B modal PLACE resumes & CANCEL refunds",
          f"ready(g={v['pc_g1']},s={v['pc_s1']},cr={v['pc_cr1']}) "
          f"badge(yel={rdy_c[(255,255,0)]},wht={rdy_c[(255,255,255)]},hov={v['pc_hov_fl']}) "
          f"modal(m={v['pc_m3']},b={rdy_mod_m[0]}/192,p0={rdy_mod_m[2]}) "
          f"place(g={v['pc_g3b']},m={v['pc_m3b']}) "
          f"cancel(g={v['pc_g4']},s={v['pc_s4']},cr={v['pc_cr4']},clr_yel={rclr_yel})")

    hov_ok = (v["hv_s_obj"] == st0 and v["hv_s_hp"] == 800 and v["hv_s_max"] == 800
              and hov_ok_wht >= 40 and hov_ok_yel >= 40 and hov_ok_red == 0
              and v["hv_d_hp"] == 200
              and hov_dg_wht >= 40 and hov_dg_red >= 40 and hov_dg_yel == 0
              and v["hv_u_obj"] == u and v["hv_u_hp"] == 20 and v["hv_u_max"] == 20
              and v["hv_um8"] == u and v["hv_up16"] == 0 and v["hv_up24"] == 0
              and v["hv_h_fl"] == (0o1000 | 42)
              and v["hv_f_obj"] == 0)
    check(hov_ok, "Status bar row 2 hover (HP, centered +/-15px hitbox, Harvester %, fog)",
          f"struct({v['hv_s_hp']}/{v['hv_s_max']} w={hov_ok_wht},y={hov_ok_yel},r={hov_ok_red}) "
          f"dmg({v['hv_d_hp']} w={hov_dg_wht},r={hov_dg_red}) "
          f"unit({v['hv_u_hp']}/{v['hv_u_max']},m8={v['hv_um8']==u},p16={v['hv_up16']},p24={v['hv_up24']}) "
          f"harv_fl={v['hv_h_fl']:o} fog={v['hv_f_obj']}")

    cl_ok = ((v["cl_u0fl"] & 1) == 0 and v["cl_sel"] == 65535
             and (v["cl_b2fl"] & 1) == 0 and v["cl_gh"] == 0
             and (v["cl_hvfl"] & 1) == 1 and (v["cl_hvfl"] & 0o10) == 0
             and v["cl_hvrf"] == 0 and (v["cl_hb"] & (1 << 12)) == 0)
    check(cl_ok, "Dead SELECTED clears & destroyed Refinery ejects Harvester/ghost/H_BUILT",
          f"sel={v['cl_sel']} b2_fl={v['cl_b2fl']} ghost={v['cl_gh']} "
          f"hv_fl={v['cl_hvfl']:o} hv_ref={v['cl_hvrf']} hb={v['cl_hb']:o}")

    m9_ca_ok = (v["m9_ca_x"] > 42 * 256 and v["m9_ca_y"] >= 42 * 256)
    check(m9_ca_ok, "64x64 Carryall flies past x=31 without clamping to 32x32 edge",
          f"pos=({v['m9_ca_x'] >> 8},{v['m9_ca_y'] >> 8}) raw=({v['m9_ca_x']},{v['m9_ca_y']})")

    sl4_t = ((v["sl4_r0a"] >> 8) & 0xFF, v["sl4_r0b"] & 0xFF,
             (v["sl4_r1a"] >> 8) & 0xFF, v["sl4_r1b"] & 0xFF)
    sl4_ok = (v["sl4_gty"] == 1 and v["sl4_st1"] == 2 and v["sl4_m1"] == 0xF
              and all(t == v["sl4_ic"] for t in sl4_t)
              and v["sl4_s34"] == 0 and v["sl4_dup"] == 0)
    check(sl4_ok, "M9 Concrete 2x2 (Slab4) stamps 4 tiles, uses 0 STRUCTS slots & rejects overlap",
          f"gty={v['sl4_gty']} st={v['sl4_st1']} m1={v['sl4_m1']:#x} "
          f"tiles={sl4_t}/{v['sl4_ic']} s34={v['sl4_s34']} dup_mask={v['sl4_dup']}")

    ms50_ok = ((v["ms50_fl"] & 1) == 1 and (v["ms50_ty"] & 0xFF) == 12
               and v["ms50_x"] == 45 * 256 and v["ms50_y"] == 43 * 256
               and v["ms50_gh"] == 0)
    check(ms50_ok, "MAX_STRUCT>=39 places Refinery in slot 38 (>36) on crowded M9 base",
          f"slot38(fl={v['ms50_fl']},ty={v['ms50_ty'] & 0xFF},pos=({v['ms50_x']>>8},{v['ms50_y']>>8})) gh={v['ms50_gh']}")

    ms73_ok = (sym["MAX_STRUCT"] == 73
               and (v["ms73_fl"] & 1) == 1 and (v["ms73_ty"] & 0xFF) == 15
               and v["ms73_x"] == 45 * 256 and v["ms73_y"] == 43 * 256
               and v["ms73_gh"] == 0
               and v["ms73_fgh"] == 1 and v["ms73_fst"] == 2)
    check(ms73_ok, "MAX_STRUCT==73 places 73rd structure in slot 72 & cleanly refuses 74th",
          f"cap={sym['MAX_STRUCT']} s72(fl={v['ms73_fl']},ty={v['ms73_ty']&0xFF},pos=({v['ms73_x']>>8},{v['ms73_y']>>8})) "
          f"gh={v['ms73_gh']} full(gh={v['ms73_fgh']},st={v['ms73_fst']})")

    cy_exp = (v["mcv_cy_ic0"] & 0xFF, v["mcv_cy_ic0"] >> 8,
              v["mcv_cy_ic2"] & 0xFF, v["mcv_cy_ic2"] >> 8)
    cy_got = (v["mcv_m0"] >> 8, v["mcv_m1"] & 0xFF,
              v["mcv_m2"] >> 8, v["mcv_m3"] & 0xFF)
    mcv_ok = ((v["mcv_snd_fl"] & 1) == 1 and v["mcv_snd_sel"] == 31
              and v["mcv_snd_s39"] == 0
              and (v["mcv_ok_fl"] & 1) == 0 and v["mcv_ok_sel"] == 0xFFFF
              and (v["mcv_cy_fl"] & 1) == 1
              and (v["mcv_cy_ty"] & 0xFF) == 8 and (v["mcv_cy_ho"] & 0xFF) == 1
              and v["mcv_cy_hp"] == 800 and v["mcv_cy_upg"] == 1
              and v["mcv_cy_x"] == 51 * 256 and v["mcv_cy_y"] == 50 * 256
              and cy_got == cy_exp and v["mcv_cy_mo"] == 1)
    check(mcv_ok, "M6-1 MCV deploy refuses on sand, deploys ConYard on 2x2 rock & opens modal",
          f"sand(fl={v['mcv_snd_fl']},sel={v['mcv_snd_sel']},s39={v['mcv_snd_s39']}) "
          f"rock(mcv={v['mcv_ok_fl']},sel={v['mcv_ok_sel']},cy=({v['mcv_cy_ty']&0xFF},"
          f"hp={v['mcv_cy_hp']},pos=({v['mcv_cy_x']>>8},{v['mcv_cy_y']>>8})),"
          f"tiles={cy_got}/{cy_exp},mo={v['mcv_cy_mo']})")

    rep_st_ok = (v["rep_s1_mo"] == 1 and (v["rep_s1_fl0"] & 4) == 0
                 and (v["rep_s1_fl"] & 4) == 4 and v["rep_s1_hov"] == 1
                 and (v["rep_s1_stp"] & 4) == 0
                 and v["rep_s1_hp"] == 900 and (v["rep_s1_fl2"] & 4) == 0
                 and v["rep_s1_cr"] == 491
                 and v["rep_cy_hp"] == 800 and (v["rep_cy_fl"] & 4) == 0
                 and v["rep_cy_cr"] == 494)
    check(rep_st_ok, "M6-2 Modal-only structure repair (no 1-click repair, STOP REPAIR & builder modal)",
          f"ref(mo={v['rep_s1_mo']},fl0={v['rep_s1_fl0']},fl={v['rep_s1_fl']},hov={v['rep_s1_hov']},"
          f"stp={v['rep_s1_stp']},hp={v['rep_s1_hp']},fl2={v['rep_s1_fl2']},cr={v['rep_s1_cr']}) "
          f"cy(hp={v['rep_cy_hp']},fl={v['rep_cy_fl']},cr={v['rep_cy_cr']})")

    rf_ej_cx, rf_ej_cy = v["rf_ej_x"] >> 8, v["rf_ej_y"] >> 8
    rf_adj = (46 <= rf_ej_cx <= 50 and 49 <= rf_ej_cy <= 52
              and not (47 <= rf_ej_cx <= 49 and 50 <= rf_ej_cy <= 51))
    rep_fac_ok = ((v["rf_dk_fl"] & 8) == 8
                  and v["rf_dk_x"] == 48 * 256 + 128 and v["rf_dk_y"] == 51 * 256 + 128
                  and v["rf_dk_st"] == 2 and (v["rf_dk_lk"] >> 8) == 31
                  and v["rf_dk_sel"] == 65535
                  and v["rf_ej_hp"] == 200 and (v["rf_ej_fl"] & 8) == 0
                  and v["rf_ej_ref"] == 0 and v["rf_ej_st"] == 0
                  and (v["rf_ej_lk"] >> 8) == 0 and v["rf_ej_cr"] == 496
                  and rf_adj)
    check(rep_fac_ok, "M6-2 Repair Facility docks damaged Tank, heals to 200 HP (-4 cr) & ejects cleanly",
          f"dock(fl={v['rf_dk_fl']},pad=({v['rf_dk_x']>>8},{v['rf_dk_y']>>8}),st={v['rf_dk_st']},lk={v['rf_dk_lk']>>8},sel={v['rf_dk_sel']}) "
          f"eject(hp={v['rf_ej_hp']},fl={v['rf_ej_fl']},pos=({rf_ej_cx},{rf_ej_cy}),st={v['rf_ej_st']},cr={v['rf_ej_cr']})")

    pal_f_ok = (v["pal_a_st1"] == 1 and v["pal_a_hov"] == 2 and v["pal_a_mo1"] == 1
                and v["pal_a_st2"] == 0 and 228 <= v["pal_a_cd2"] <= 230
                and (v["pal_f1_fl"] & 1) == 1 and (v["pal_f1_ty"] & 0xFF) == 3
                and (v["pal_f1_ho"] & 0xFF) == 3 and v["pal_f1_hp"] == 220
                and (v["pal_f1_ac"] & 0xFF) == 11
                and (v["pal_f2_fl"] & 1) == 1 and (v["pal_f2_ho"] & 0xFF) == 3
                and v["pal_f_ehp"] <= 168 and (200 - v["pal_f_ehp"]) % 32 == 0)
    check(pal_f_ok, "M6-3 Atreides Palace recharges, shows READY, spawns 2 Fremen (220 HP, x4 dmg)",
          f"rdy(st={v['pal_a_st1']},hov={v['pal_a_hov']}) rst(st={v['pal_a_st2']},cd={v['pal_a_cd2']}) "
          f"f1(ty={v['pal_f1_ty']&0xFF},ho={v['pal_f1_ho']&0xFF},hp={v['pal_f1_hp']},ac={v['pal_f1_ac']&0xFF}) "
          f"ehp={v['pal_f_ehp']}/200")

    pal_o_ok = (v["pal_o_st2"] == 0 and 363 <= v["pal_o_cd2"] <= 365
                and (v["pal_sb_fl"] & 1) == 1 and (v["pal_sb_ty"] & 0xFF) == 6
                and (v["pal_sb_ho"] & 0xFF) == 2 and v["pal_sb_hp"] == 40
                and (v["pal_sb_dead"] & 1) == 0 and v["pal_sb_shp"] == 300)
    check(pal_o_ok, "M6-3 Ordos Palace spawns Saboteur (40 HP) & demolishes enemy structure (-500 HP)",
          f"rst(st={v['pal_o_st2']},cd={v['pal_o_cd2']}) "
          f"sab(ty={v['pal_sb_ty']&0xFF},ho={v['pal_sb_ho']&0xFF},hp={v['pal_sb_hp']}) "
          f"det(fl={v['pal_sb_dead']},shp={v['pal_sb_shp']}/800)")

    pal_h_ok = (v["pal_h_tgt1"] == b_s41 and v["pal_h_cur1"] == 1
                and v["pal_h_tgt2"] == 0 and v["pal_h_st2"] == 1
                and v["pal_h_tgt3"] == 0 and v["pal_h_st3"] == 0 and 698 <= v["pal_h_cd3"] <= 700
                and (v["pal_dh_ty"] & 0xFF) == 18
                and (v["pal_dh_fl2"] & 1) == 0
                and (v["pal_dh_shp"] < 800 or (v["pal_dh_sfl"] & 1) == 0))
    check(pal_h_ok, "M6-3 Harkonnen Palace target-pick/B-cancel & Death Hand 17-blast cluster",
          f"tgt({v['pal_h_tgt1']:o}->{v['pal_h_tgt2']},cur={v['pal_h_cur1']},st={v['pal_h_st2']}) "
          f"launch(cd={v['pal_h_cd3']},ty={v['pal_dh_ty']&0xFF}) "
          f"hit(fl={v['pal_dh_fl2']},shp={v['pal_dh_shp']}/800,sfl={v['pal_dh_sfl']})")

    sp_ux, sp_uy = v["sp_u0_x"] >> 8, v["sp_u0_y"] >> 8
    sp_adj = (46 <= sp_ux <= 50 and 49 <= sp_uy <= 53
              and not (47 <= sp_ux <= 49 and 50 <= sp_uy <= 52))
    sp_stk0, sp_stk1 = v["sp_t0"] >> 8, v["sp_t0_2"] >> 8
    sp_ok = (v["sp_cn"] == 8 and (v["sp_t0"] & 0xFF) == 13 and sp_stk0 >= 1
             and 90 <= v["sp_p0"] <= 240
             and v["sp_mo1"] == 1 and v["sp_mo2"] == 0
             and v["sp_cr2"] == 2000 - v["sp_p0"]
             and sp_stk1 == sp_stk0 - 1
             and v["sp_st2"] == 1 and v["sp_ot2"] == 13 and v["sp_cd2"] == 10
             and v["sp_fb1"] != 0 and v["sp_st3"] == 0 and v["sp_mo3"] == 0
             and v["sp_fb2"] == 0
             and (v["sp_u0_fl"] & 1) == 1 and (v["sp_u0_fl"] & 8) == 0
             and (v["sp_u0_ty"] & 0xFF) == 13 and (v["sp_u0_ho"] & 0xFF) == 1
             and (v["sp_u0_ac"] & 0xFF) == 3 and sp_adj)
    check(sp_ok, "M6-4 Starport CHOAM market orders unit & Frigate delivers beside pad",
          f"choam(n={v['sp_cn']},ty={v['sp_t0']&0xFF},stk={v['sp_t0']>>8}->{v['sp_t0_2']>>8},"
          f"p={v['sp_p0']},cr={v['sp_cr2']}) ord(mo={v['sp_mo1']}->{v['sp_mo2']},st={v['sp_st2']},"
          f"cd={v['sp_cd2']}) frig(fb={v['sp_fb1']:o}->{v['sp_fb2']},mo3={v['sp_mo3']},"
          f"fpos=({v['sp_f_x']>>8},{v['sp_f_y']>>8}),fst={v['sp_f_st']&0xFF},ffl={v['sp_f_fl']:o}) "
          f"u0(fl={v['sp_u0_fl']},ty={v['sp_u0_ty']&0xFF},ac={v['sp_u0_ac']&0xFF},pos=({sp_ux},{sp_uy}))")

    m65_rebuilt = [
        k for k in range(33, 44)
        if (v[f"m65_s{k}_fl"] & 1) == 1
        and (v[f"m65_s{k}_ty"] & 0xFF) == 9
        and (v[f"m65_s{k}_ho"] & 0xFF) == 0
        and v[f"m65_s{k}_x"] == 47 * 256 and v[f"m65_s{k}_y"] == 50 * 256
        and v[f"m65_s{k}_hp"] == 200
    ]
    m65_ok = ((v["m65_dfl"] & 1) == 0 and v["m65_rq0"] == 9 and v["m65_ra0"] == (50 * 64 + 47)
              and v["m65_cst"] == 1 and v["m65_cot"] == 9 and (v["m65_clk"] >> 8) == 1
              and v["m65_cst2"] == 0 and v["m65_rq1"] == 0 and len(m65_rebuilt) == 1
              and (v["m65_rp_fl"] & 4) == 4 and v["m65_rp_hp"] > 350 and v["m65_rp_cr"] < 500
              and v["m65_pl_st"] == 0 and 698 <= v["m65_pl_cd"] <= 700
              and (v["m65_dh_fl"] & 1) == 1 and (v["m65_dh_ty"] & 0xFF) == 18
              and (v["m65_dh_ho"] & 0xFF) == 0)
    check(m65_ok, "M6-5 Enemy AI rebuilds lost building, auto-repairs <50% & auto-fires Palace",
          f"reb(q={v['m65_rq0']}@{v['m65_ra0']}->{v['m65_rq1']},cy={v['m65_cst']}->{v['m65_cst2']},"
          f"slots={m65_rebuilt}) rep(fl={v['m65_rp_fl']},hp={v['m65_rp_hp']},cr={v['m65_rp_cr']}) "
          f"pal(st={v['m65_pl_st']},cd={v['m65_pl_cd']},dh=(fl={v['m65_dh_fl']},ty={v['m65_dh_ty']&0xFF}))")

    mm_hz = ((v["mm_fc1"] - v["mm_fc0"]) & 0xFFFF) / 4.0
    mm_ok = (v["m9_mm_act"] == 1 and v["m9_mm_on"] == 0
             and mm_init[0] == 252 and mm_init[1] == 0 and mm_init[2] >= 4
             and mm_init[3] >= 14 and mm_init[4] == 0 and mm_init[5] == 0
             and v["mm_act1"] == 1 and v["mm_on1"] == 1
             and mm_hz >= 14.0
             and mm_m9[0] == 252 and mm_m9[1] == 0 and mm_m9[2] >= 10
             and mm_m9[3] >= 20 and mm_m9[4] >= 1 and mm_m9[5] >= 150
             and (v["mm_odd_xb"] & 1) == 1 and v["mm_odd_rs"] == 0
             and mm_odd[0] == 252 and mm_odd[1] == 0 and mm_odd[5] >= 150
             and v["mm_scr_rs"] == 0 and mm_scr[0] == 252 and mm_scr[1] == 0
             and v["mm_scr_mcx"] == v["mm_scr_cx"] and v["mm_scr_rm0"] != 0xFFFF
             and v["mm_off_act"] == 1 and v["mm_off_on"] == 0
             and mm_off[0] == 252 and mm_off[1] == 0 and mm_off[2] >= 10
             and mm_off[3] >= 14 and mm_off[4] == 0 and mm_off[5] == 0
             and v["mm_on2"] == 1 and v["mm_opt0"] == 0 and v["mm_act0"] == 0
             and mm_tog[0] == 0)
    check(mm_ok, "M7-1 Fixed-HUD bottom-right radar (player structs+viewport no-Outpost/low-pwr, 7-col online, odd scroll, Pause toggle, FPS)",
          f"init(act={v['m9_mm_act']},on={v['m9_mm_on']},rbrd={mm_init[0]}/252,p0={mm_init[1]},w={mm_init[2]},y={mm_init[3]}) fps={mm_hz:.1f}Hz "
          f"m9(act={v['mm_act1']},on={v['mm_on1']},brd={mm_m9[0]}/252,bl={mm_m9[1]},w={mm_m9[2]},y={mm_m9[3]},r={mm_m9[4]},ter={mm_m9[5]}) "
          f"odd(xb={v['mm_odd_xb']},rs={v['mm_odd_rs']},brd={mm_odd[0]}/252,bl={mm_odd[1]},ter={mm_odd[5]}) "
          f"scr(brd={mm_scr[0]}/252,bl={mm_scr[1]}) "
          f"off(on={v['mm_off_on']}->{v['mm_on2']},pp={v['mm_off_pp']},pu={v['mm_off_pu']},rbrd={mm_off[0]}/252,p0={mm_off[1]},w={mm_off[2]},y={mm_off[3]}) "
          f"tog(opt={v['mm_opt0']},act={v['mm_act0']},brd={mm_tog[0]}/252)")

    df_fd1, df_fd2, df_fd3 = v["df_fd1"] & 0xFF, v["df_fd2"] & 0xFF, v["df_fd3"] & 0xFF
    df_ok = ((v["df_fl1"] & 0o40) == 0o40 and 1 <= df_fd1 <= 6
             and (v["df_fl2"] & 0o40) == 0 and df_fd2 >= 50 and v["df_ehp"] <= 110
             and (v["df_fl3"] & 0o40) == 0 and df_fd3 >= 75)
    check(df_ok, "M7-2 Double Fire (firesTwice): quick 2nd shot >50% HP, single shot <=50% HP",
          f"s1(tw={bool(v['df_fl1']&0o40)},fd={df_fd1}) s2(tw={bool(v['df_fl2']&0o40)},fd={df_fd2},ehp={v['df_ehp']}) "
          f"dmg50(tw={bool(v['df_fl3']&0o40)},fd={df_fd3})")

    sn_ok = (v["sn_hp1"] < 200 and v["sn_hp2"] == 110
             and v["sn_hp3"] < 200 and v["sn_hp4"] < 400)
    check(sn_ok, "M7-2 Sonic Tank piercing line blast damages line & respects sonicProtection",
          f"front={v['sn_hp1']}/200 sonicImm={v['sn_hp2']}/110 behind={v['sn_hp3']}/200 struct={v['sn_hp4']}/400")

    dv_t1, dv_t2, dv_t3 = v["dv_tm1"] >> 8, v["dv_tm2"] >> 8, v["dv_tm3"] >> 8
    dv_ok = (v["dv_nost"] == 0
             and (v["dv_ho1"] & 0xFF) == 2 and v["dv_hp1"] == 200
             and dv_t1 >= 118 and (v["dv_oh1"] >> 8) == 0
             and (v["dv_fr_h"] & 0xFF) == 3 and (v["dv_sb_h"] & 0xFF) == 0
             and dv_t2 == dv_t1 - 1
             and (v["dv_ho2"] & 0xFF) == 0 and dv_t3 == 0)
    check(dv_ok, "M7-2 Deviator gas deviates enemy (Fremen/Saboteur immune), wears & reverts on hit",
          f"nost={v['dv_nost']} dev(ho={v['dv_ho1']&0xFF},orig={v['dv_oh1']>>8},hp={v['dv_hp1']},tm={dv_t1}->{dv_t2}) "
          f"imm(fr={v['dv_fr_h']&0xFF},sb={v['dv_sb_h']&0xFF}) hit(ho={v['dv_ho2']&0xFF},tm={dv_t3},hp={v['dv_hp2']})")

    cr_ok = ((v["cr_e1_fl"] & 1) == 0 and (v["cr_e3_fl"] & 1) == 0
             and (v["cr_e5_fl"] & 1) == 1 and v["cr_e5_hp"] == 20
             and (v["cr_t4_ac"] & 0xFF) == 3 and (v["cr_t6_x"] >> 8) <= 43
             and (v["cr_a7_fl"] & 1) == 1 and v["cr_kills"] >= 2)
    check(cr_ok, "M7-3 Tracked & Harvester crush enemy infantry (Trike/allied blocked)",
          f"tank={v['cr_e1_fl']} harv={v['cr_e3_fl']} trike(fl={v['cr_e5_fl']},hp={v['cr_e5_hp']},act={v['cr_t4_ac']&0xFF}) "
          f"allied(fl={v['cr_a7_fl']},tkx={v['cr_t6_x']>>8}) kills={v['cr_kills']}")

    ps4_ok = (v["ps4_mk"] == 0x5 and v["ps4_gh"] == 0
              and (v["ps4_ic0"] & 0xFF) == v["sl4_ic"]
              and (v["ps4_ic2"] & 0xFF) == v["sl4_ic"])
    check(ps4_ok, "M7-3 Partial Slab4 ('what fits') paves only valid cells in 2x2 mask",
          f"mask=0x{v['ps4_mk']:x} gh={v['ps4_gh']} paved=({v['ps4_ic0']&0xFF},{v['ps4_ic2']&0xFF})/{v['sl4_ic']}")

    shp_ok = ((v["shp_s0_fl"] & 1) == 1 and v["shp_s0_hp"] == 200 and v["shp_s0_mx"] == 400
              and (v["shp_s2_fl"] & 1) == 1 and v["shp_s2_hp"] == 300 and v["shp_s2_mx"] == 400
              and (v["shp_s4_fl"] & 1) == 1 and v["shp_s4_hp"] == 400 and v["shp_s4_mx"] == 400)
    check(shp_ok, "M7-3 Building initial HP scales with slabs underneath (0->200, 2/4->300, 4/4->400)",
          f"0sl={v['shp_s0_hp']}/{v['shp_s0_mx']} 2sl={v['shp_s2_hp']}/{v['shp_s2_mx']} "
          f"4sl={v['shp_s4_hp']}/{v['shp_s4_mx']}")

    upg_ok = (v["upg_lk_st"] == 0 and v["upg_st1"] == 1 and v["upg_fl1"] == 8
              and v["upg_st2"] == 0 and v["upg_lv2"] == 1 and v["upg_cr2"] == 750
              and v["upg_th_st"] == 1 and v["upg_th_ot"] == 1
              and (v["upg_mf_ty"] & 0xFF) == 4 and v["upg_mf_hp"] == 1200 and v["upg_mf_lv"] == 0
              and (v["upg_mf_ic"] >> 8) != 0 and (v["upg_mf_hb"] & 0o30) == 0o20)
    check(upg_ok, "M7-3 Structure upgrades (Outpost-gated, 50% cost, unlock Thopter & LF->HF morph)",
          f"lock={v['upg_lk_st']} upg(st={v['upg_st1']}->{v['upg_st2']},fl={v['upg_fl1']},lv={v['upg_lv2']},cr={v['upg_cr2']}) "
          f"thopter(st={v['upg_th_st']},ot={v['upg_th_ot']}) morph(ty={v['upg_mf_ty']&0xFF},hp={v['upg_mf_hp']},lv={v['upg_mf_lv']},ic={v['upg_mf_ic']>>8},hb={v['upg_mf_hb']:o})")

    crf_ok = (v["crf_dk_st"] == 2 and (v["crf_dk_fl"] & 8) == 8
              and v["crf_ej_hp"] == 200 and (v["crf_ej_fl"] & 8) == 0)
    check(crf_ok, "M7-3 Carryall ferries <50% HP guarding vehicle to Repair Facility & heals to full",
          f"dock(st={v['crf_dk_st']},fl={v['crf_dk_fl']}) eject(hp={v['crf_ej_hp']},fl={v['crf_ej_fl']})")

    th_ok = (v["th_tk_tg"] == 0 and v["th_ln_tg"] == 1
             and v["th_ehp"] <= 144 and (v["th_brk"] & 0xFF) == 1)
    check(th_ok, "M7-3 Ornithopter strafes with MiniRocket (56 dmg), breaks off & anti-air only",
          f"tank_tg={v['th_tk_tg']} launcher_tg={v['th_ln_tg']} ehp={v['th_ehp']}/200 brk={v['th_brk']&0xFF}")

    flw_ok = (v["flw_cb"] == 2 and v["flw_sel1"] == 65535
              and v["flw_ba"] == 1 and v["flw_sel2"] == 65535
              and v["flw_hc"] == 3 and v["flw_sel3"] == 65535
              and (v["flw_ax"] >> 8) >= 47 and (v["flw_bx"] >> 8) >= 45 and (v["flw_cx"] >> 8) >= 44
              and v["flw_ht"] == 3
              and v["flw_b_clr"] == 0)
    check(flw_ok, "M7-3 Follow/convoy chained unit movement (A-only chain A<-B<-C<-H, no autoselect & leader-death clear)",
          f"chain(C->B={v['flw_cb']},sel1={v['flw_sel1']},B->A={v['flw_ba']},sel2={v['flw_sel2']},"
          f"H->C={v['flw_hc']}->{v['flw_ht']},sel3={v['flw_sel3']}) "
          f"x=({v['flw_ax']>>8},{v['flw_bx']>>8},{v['flw_cx']>>8}) clr={v['flw_b_clr']}")

    u_hr0_a = sym["UNITS"]
    hr_ok = ((v["hr_hv_fl"] & 9) == 9 and (v["hr_hv_ty"] & 0xFF) == 16
             and (v["hr_hv_ho"] & 0xFF) == 1
             and (v["hr_ca_fl"] & 0o1001) == 0o1001
             and (v["hr_ca_ty"] & 0xFF) == 0 and v["hr_ca_ld"] == u_hr0_a
             and v["hr_dup_fl"] == 0)
    check(hr_ok, "M7-3 900-tick Harvester replacement delivers via Carryall with no duplicate",
          f"harv(fl={v['hr_hv_fl']},ty={v['hr_hv_ty']&0xFF},ho={v['hr_hv_ho']&0xFF}) "
          f"ca(fl={v['hr_ca_fl']:o},ty={v['hr_ca_ty']&0xFF},ld={v['hr_ca_ld']:o}/{u_hr0_a:o}) "
          f"dup={v['hr_dup_fl']}")

    b1_ok = (v["b1_vec0"] == v["b1_vec1"] and (v["b1_hact"] & 0xFF) == 7
             and v["b1_th_hp"] == 25 and v["b1_tk_hp"] < 200)
    check(b1_ok, "Batch 1 regressions (C1 Harv->Tank click, H7 Sonic skips Thopter)",
          f"vec({v['b1_vec0']:o}=={v['b1_vec1']:o}) hact={v['b1_hact']&0xFF} "
          f"sonic(th={v['b1_th_hp']}/25,tk={v['b1_tk_hp']}/200)")

    m3_hits = [(v[f"m3_fxx{k}"] >> 8, v[f"m3_fxy{k}"] >> 8)
               for k in range(4) if v[f"m3_fxfl{k}"] & 1]
    b2_ok = (v["sw_br_v1"] == 0 and v["sw_br_v2"] == 0 and v["sw_br_v3"] == 0
             and v["sw_cp_v1"] == 0 and v["sw_cp_v2"] == 0 and v["sw_cp_v3"] == 0
             and v["sw_bt_v1"] == 0 and v["sw_bt_v2"] == 0 and v["sw_bt_v3"] == 0
             and load_peak == 0
             and (v["m2_ty"] & 0xFF) == 5 and v["m2_hp"] == 45
             and (44, 41) in m3_hits and (41, 44) not in m3_hits
             and v["m4_hp"] < 200
             and v["m5_cy1_st"] == 2 and v["m5_cy2_st"] == 0 and v["m5_gh"] == 0)
    check(b2_ok, "Batch 2 regressions (all-AY load mute, M2 split, M3 FX XY, M4 8-sq Sonic, M5 PC_YD)",
          f"sw_mut=(br:{v['sw_br_v1']}+{v['sw_br_v2']}+{v['sw_br_v3']},"
          f"cp:{v['sw_cp_v1']}+{v['sw_cp_v2']}+{v['sw_cp_v3']},"
          f"bt:{v['sw_bt_v1']}+{v['sw_bt_v2']}+{v['sw_bt_v3']},wav={load_peak}) "
          f"m2=(ty={v['m2_ty']&0xFF},hp={v['m2_hp']}) m3_fx={m3_hits} "
          f"m4_hp={v['m4_hp']}/200 m5=(cy1={v['m5_cy1_st']},cy2={v['m5_cy2_st']},gh={v['m5_gh']})")

    rubble_wall = idx_of[353]
    b3_ok = (v["b3_rk_hp"] < 200
             and (v["b3_w1_fl"] & 1) == 0 and (v["b3_sb_fl"] & 1) == 0 and v["b3_by_hp"] == 200
             and (v["b3_w2_fl"] & 1) == 0
             and v["b3_tr_hp"] < 200 and (200 - v["b3_tr_hp"]) % 6 == 0
             and v["b3_wl_tg"] == (0xC000 | (48 * 64 + 44))
             and (v["b3_wl_ic"] & 0xFF) == rubble_wall)
    check(b3_ok, "Batch 3 regressions (Rocket over wall, Wall target/destroy, Sandworm 3-meal/retreat/silent, Trooper MiniRocket)",
          f"rk_hp={v['b3_rk_hp']}/200 w1={v['b3_w1_fl']} sb={v['b3_sb_fl']} by={v['b3_by_hp']} "
          f"w2={v['b3_w2_fl']} tr_hp={v['b3_tr_hp']}/200 wall=(tg={v['b3_wl_tg']:#x},ic={v['b3_wl_ic']&0xFF}/{rubble_wall})")

    b4_ok = (v["b4_rs"] == 0 and md_price_ink >= 20
             and (v["b4_tr_fl"] & 1) == 0 and (v["b4_tr_ic"] & 0xFF) == rubble_wall
             and (v["b4_dh_fl"] & 1) == 1)
    check(b4_ok, "Batch 4 review regressions (C1 Y=0 hover, H5 modal prices, H12 Turret rubble, H20 Worm vs Death Hand)",
          f"rs={v['b4_rs']} price_px={md_price_ink} turret(fl={v['b4_tr_fl']},ic={v['b4_tr_ic']&0xFF}/{rubble_wall}) dh_fl={v['b4_dh_fl']}")

    b5_ok = (wf_lit == 0 and v["b5_whov0"] == 0
             and v["b5_watk"] == 1 and v["b5_wsel"] == 65535
             and (v["b5_mspd"] & 0xFF) != 0 and v["b5_mx"] == 41 * 256 + 128
             and v["b5_atg"] == 3 and v["b5_ari"] == 0 and v["b5_asel"] == 65535
             and (v["b5_atx"] >> 8) <= 45 and (v["b5_atx"] & 0xFF) == 128 and v["b5_ehp"] < 200)
    check(b5_ok, "Batch 5 regressions (Worm hidden under fog & targetable by Atreides, mid-move Move/Attack replace)",
          f"worm(lit={wf_lit},hov0={v['b5_whov0']},atk={v['b5_watk']},sel={v['b5_wsel']}) "
          f"mv2mv(spd={v['b5_mspd']&0xFF},x={v['b5_mx']}/{41*256+128}) "
          f"mv2atk(tg={v['b5_atg']},ri={v['b5_ari']},sel={v['b5_asel']},x={v['b5_atx']>>8}.{v['b5_atx']&0xFF},ehp={v['b5_ehp']}/200)")

    b6_ok = (v["b6_px"] == 45 * 256 and (v["b6_pspd"] & 0xFF) == 0)
    check(b6_ok, "Batch 6 regressions (mid-step AI_FIRE_NOW tile align + West/North source-tile UNIT_OCC)",
          f"wsrc_blk(px={v['b6_px']}/{45*256},spd={v['b6_pspd']&0xFF}) align_frac={v['b5_atx']&0xFF}")

    b7_ok = ((v["ed0_fl"] & 4) == 0 and v["ed0_cx"] == 0 and v["ed0_cy"] == 0 and ed0_blu >= 20
             and (v["ed1_fl"] & 4) == 0 and v["ed1_cx"] == 40 and v["ed1_cy"] == 40
             and v["ed1_rs"] == 0 and ed1_blu >= 10)
    check(b7_ok, "Batch 7 regressions ((0,0) unit visible + 4-edge partial left/top viewport clip)",
          f"corner(fl={v['ed0_fl']},cam=({v['ed0_cx']},{v['ed0_cy']}),blu={ed0_blu}) "
          f"clip(fl={v['ed1_fl']},cam=({v['ed1_cx']},{v['ed1_cy']}),blu={ed1_blu},rs={v['ed1_rs']})")

    b8_ok = (v["b8_nhp"] < 800
             and v["b8_bsel"] == 65535
             and (v["b8_th_amt"] & 0xFF) == 0
             and b8_rc_c[(255, 255, 0)] >= 80 and b8_rc_c[(255, 255, 255)] >= 40
             and v["b8_rmo"] == 1 and v["b8_rmus"] == 0 and v["b8_rst"] == 0 and (v["b8_rfl"] & 8) == 0
             and v["b8_fmo"] == 1 and v["b8_fst"] == 0 and v["b8_fcr"] == 560
             and v["b8_rrblk"] == 0xBEEF)
    check(b8_ok, "Batch 8 regressions (North Bullet, bullet click, Thopter edge, READY, RAM0 ov_menu 0-disk Eject/Cancel)",
          f"nhp={v['b8_nhp']}/800 bsel={v['b8_bsel']} th_amt={v['b8_th_amt']&0xFF} "
          f"rdy_clip=(y={b8_rc_c[(255,255,0)]},w={b8_rc_c[(255,255,255)]}) "
          f"rep(mo={v['b8_rmo']},mus={v['b8_rmus']},st={v['b8_rst']},fl={v['b8_rfl']}) "
          f"fac(mo={v['b8_fmo']},st={v['b8_fst']},cr={v['b8_fcr']},rr={v['b8_rrblk']:#x})")

    b9_ok = ((v["b9_bl_ic"] & 0xFF) != idx_of[208]
             and (v["b9_d_fl"] & 1) == 1
             and v["b9_w_hp"] < 1000
             and v["b9_cy_st"] == 2 and v["b9_gh"] == 0 and v["b9_ptgt"] != 0
             and v["b9_pl_hp"] < 1000)
    check(b9_ok, "Batch 9 regressions (bloom R3, Sonic vs Worm, ConYard vs PAL_TGT, range-2 vs 3x3 Palace)",
          f"bloom(ic={v['b9_bl_ic']&0xFF}!={idx_of[208]},decoy_fl={v['b9_d_fl']}) "
          f"worm_hp={v['b9_w_hp']}/1000 cy(st={v['b9_cy_st']},gh={v['b9_gh']},ptgt={v['b9_ptgt0']:o}->{v['b9_ptgt']:o}) "
          f"pal_hp={v['b9_pl_hp']}/1000")

    b10_ok = (v["b10_otg"] == 0 and v["b10_htg"] == 0 and v["b10_ohp"] == 200
              and v["b10_wmo"] == 1 and v["b10_whp"] == 400 and (v["b10_wfl"] & 4) == 0
              and (v["b10_rkf"] & 1) == 0
              and (v["b10_hvf"] & 8) == 0 and (v["b10_cam"] & 0xFF) == 0
              and v["b10_rpcr1"] == v["b10_rpcr0"]
              and v["b10_rpst"] == 2 and (v["b10_rtfl"] & 8) == 8 and v["b10_shrf"] == 0
              and v["b10_ensl"] == 0 and v["b10_plsl"] == 1
              and v["b10_yp1"] == 16 and v["b10_cx1"] > 200 and v["b10_cy1"] == 624
              and v["b10_yp2"] == 0 and v["b10_cy2"] == 632 and b10_hsy_bad == 0)
    check(b10_ok, "Batch 10 review regressions (enemy alliance, Windtrap low-pwr repair, edge Rocket, Carryall orbit, boxed Repair/0-drain/stale U_REFINE, enemy slab, deferred HS_YPART)",
          f"ally=({v['b10_otg']},{v['b10_htg']},hp={v['b10_ohp']}) "
          f"wt=(mo={v['b10_wmo']},hp={v['b10_whp']},fl={v['b10_wfl']}) "
          f"rk_fl={v['b10_rkf']} ca=(hvf={v['b10_hvf']},amt={v['b10_cam']&0xFF}) "
          f"rep=(cr={v['b10_rpcr0']}->{v['b10_rpcr1']},st={v['b10_rpst']},fl={v['b10_rtfl']},shrf={v['b10_shrf']}) "
          f"slab=(en={v['b10_ensl']},pl={v['b10_plsl']}) "
          f"hs_ypart=({v['b10_yp1']}->{v['b10_yp2']},cx={v['b10_cx1']},cy={v['b10_cy1']}->{v['b10_cy2']},bad={b10_hsy_bad})")

    m9_win_ok = (v["m9_wlo"] == 1 and v["m9_whn"] == 0 and v["m9_rs1"] == 0
                 and m9_win_m[0] == 192 and m9_win_m[1] == 192
                 and m9_win_m[2] == 0 and m9_win_m[3][(255, 255, 255)] >= 150
                 and m9_win_m[4] >= 20)
    check(m9_win_ok, "M4b-2 Mission 9 ST_OT==0 Campaign Complete victory modal + Rank 8",
          f"lo={v['m9_wlo']} next={v['m9_whn']} rs={v['m9_rs1']} "
          f"modal(b={m9_win_m[0]}/192,d={m9_win_m[1]}/192,p0={m9_win_m[2]},"
          f"wht={m9_win_m[3][(255,255,255)]},bar={m9_win_m[4]})")

    snd_ok = (peak >= 2000
              and v["snd_v_song"] == 3 and v["snd_v_tmp"] == 204
              and (v["snd_v_v1"] + v["snd_v_v2"]) > 0
              and v["snd_t_song"] == 0 and v["snd_t_tmp"] == 143 and v["snd_t_v1"] > 0
              and v["snd_b_song"] == 1 and v["snd_b_tmp"] == 187
              and (v["snd_b_v1"] + v["snd_b_v2"]) > 0
              and v["snd_m_song"] == 2 and v["snd_m_tmp"] == 204
              and (v["snd_m_v1"] + v["snd_m_v2"]) > 0
              and v["snd_sfx_v3"] > 0
              and v["snd_mut1"] == 0 and v["snd_mut2"] == 0)
    check(snd_ok, "M5 PPU 3xAY 4 streamed songs (Virgin/Title/Brief/Battle) + AY3 SFX & mute",
          f"WAV peak={peak} virgin(s={v['snd_v_song']},t={v['snd_v_tmp']},v={v['snd_v_v1']}+{v['snd_v_v2']}) "
          f"title(s={v['snd_t_song']},t={v['snd_t_tmp']},v={v['snd_t_v1']}+{v['snd_t_v2']}) "
          f"brief(s={v['snd_b_song']},t={v['snd_b_tmp']},v={v['snd_b_v1']}+{v['snd_b_v2']}) "
          f"battle(s={v['snd_m_song']},t={v['snd_m_tmp']},v={v['snd_m_v1']}+{v['snd_m_v2']}) "
          f"sfx_v3={v['snd_sfx_v3']} mut=({v['snd_mut1']},{v['snd_mut2']})")
    mut_ok = (mute_peak < 200 and v["snd_zv1"] == 0 and v["snd_zv2"] == 0
              and v["snd_zv3"] == 0)
    check(mut_ok, "M5 muted (Music OFF + Sounds OFF) produces true silence",
          f"mute WAV peak={mute_peak} vols=({v['snd_zv1']},{v['snd_zv2']},{v['snd_zv3']})")
    boot_rh_ok = (bool(boot_rh_kv) and boot_rh_kv.get("ram0_rom") == 0
                  and boot_rh_kv.get("double_bto") == 0
                  and boot_rh_kv.get("cart_contention") == 0)
    rh_ok = (boot_rh_ok and bool(rh_kv) and rh_kv.get("ram0_rom") == 0
             and rh_kv.get("double_bto") == 0 and rh_kv.get("odd") == 0
             and rh_kv.get("cart_contention") == 0)
    check(rh_ok, "Real MS-0511 --strict-hw invariants across boot + full run (0 RAM0>=120000, 0 double-BTO, 0 odd, 0 cart)",
          f"boot(ram0={boot_rh_kv.get('ram0_rom')},bto={boot_rh_kv.get('double_bto')},cart={boot_rh_kv.get('cart_contention')}) "
          f"run(ram0={rh_kv.get('ram0_rom')},bto={rh_kv.get('double_bto')},"
          f"odd={rh_kv.get('odd')},cart={rh_kv.get('cart_contention')})")
    if failures:
        print(f"FAILED: {len(failures)}: {', '.join(failures)}"); return 1
    print("all checks passed"); return 0


if __name__ == "__main__":
    raise SystemExit(main())
