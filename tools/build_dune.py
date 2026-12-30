#!/usr/bin/env python3
"""build_dune.py - build the Dune II MC0511 RT-11 disk from src/.

Pipeline (standard RT-11 files/procedures, darkroom pattern):
  1. compile the text font and the UTF-8 strings into MACRO-11 source;
  2. compile the type tables, mission image and tile/sprite art;
  3. concatenate src/dune.list and assemble with bin/macro11/macro11
     against orig/SYSMAC.SML (RT-11 system macros);
  4. link build/DUNE.SAV (tools/savlink.py), extract PP_START..PP_END
     into ppu.bin, and truncate DUNE.SAV at RT_BOOT_END (leaving all
     uninitialized arena/table BSS out of the .SAV for HDD compatibility);
  5. pack the streamed art into build/DUNE.DAT (read at run time with
     .LOOKU/.READW, never physical LBAs): plane-0 halves plus the
     window-resident tile halves for the gap2 video region;
  6. put DUNE.SAV/DUNE.DAT into a copy of orig/RT11BASE.DSK, append
     `R DUNE` to STARTS.COM and save build/dune.dsk.

Usage:
    python3 tools/build_dune.py [OUTPUT.dsk] [--build-dir build] [--force]
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import re
import struct
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

PROG_SIZE = 0o136000         # exact 94-block ceiling (matches src/defs.mac PROG_TOP)
# DUNE.DAT layout (computed in build()): the expanded plane-0 blob
# (art_bake's TILE_P0B, padded to 2048 B chunks - uploaded straight into
# the bank), sprite P0, then the window-resident tile halves
# (tiles_win.bin) that WINDOW_TILES_INIT streams into the gap2 video region
# at boot.  rt11.mac checks the file size against its own DAT_BLOCKS - the
# build asserts the two agree.


def assemble(src, obj, lst):
    macro11 = REPO_ROOT / "bin/macro11/macro11"
    r = subprocess.run([str(macro11), "-m", str(REPO_ROOT / "orig/SYSMAC.SML"),
                        "-yus", "-ysl", "64",
                        "-o", str(obj), "-l", str(lst), str(src)],
                       capture_output=True, text=True, cwd=REPO_ROOT)
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode != 0 or "***ERROR" in out or \
            "Error" in out.replace("0 Errors", ""):
        print(out)
        sys.exit("error: assembly failed - see the messages above "
                 f"(full listing: {lst})")


# Fixed-offset BATTLE_ARENA layout (single source of truth for arena.mac and
# per-mission cpu_blob packing; frontend.bin overlays BATTLE_ARENA + TILES_UNI
# when idle, and MAIN_LOAD_MIS restores both).
# Phase 3: SPR_POOL..HARV_DESC (exact 1,536 B = 3-block overlay slot) sit
# FIRST at offset 0 so all 3 non-mid-battle overlays (ov_mis/ov_end/ov_menu)
# load at BATTLE_ARENA+0 without touching MIS_SPN_BLK..MIS_BSTAMP or MAP_ICON,
# and RESTORE_ARENA_3 restores exact 3 blocks (768 words) with zero P0_STAGE use.
ARENA_FIELDS = [
    ("SPR_POOL",   826),    # up to 82 5-dir descriptors x 10 B (max 81 packed)
    # Constant tables read only by the live battle/renderer (never while an
    # overlay owns this slot): each mission blob carries a copy, so they cost
    # no resident RAM and come back with every slot restore.
    ("TILE_P0_IDX", 194),   # universal tile -> plane-0 art index
    ("SIN_Q",       66),    # quarter-wave sin(0..64) in 0..127
    ("PAL_CD",      12),    # Palace recharge by house, 60-tick steps (words)
    ("PAL_WPN",      6),    # Palace weapon by house
    ("DH_OFFS",     34),    # Death Hand blast pattern: 17 x (dx, dy) sixteenths
    ("REV4",        16),    # nibble bit-reversal, low / pre-shifted high
    ("REV4_HI",     16),
    ("SPR_IDX",    200),    # up to 20 sprite types x 2 slots x 5 dirs (max 200)
    ("TYPE_IDX",    28),    # 27 unit types + pad
    ("HOUSE_SLOT",   8),    # 6 houses + pad
    ("CUR_DESC",    20),    # 2 x 10 B
    ("FX_DESC",     30),    # 3 x 10 B
    ("KNOB_DESC",   20),    # 2 x 10 B
    ("PLACE_DESC",  20),    # 2 x 10 B
    ("HARV_DESC",   30),    # 3 x 10 B
    ("READY_DESC",  10),    # 1 x 10 B ConYard READY badge (cumulative exact 1,536 B!)
    ("MIS_SPN_BLK",  2),    # DUNE.DAT block of streamed spawn records
    ("MIS_MAP_W",    2),    # active map width/height in cells (32 or 64)
    ("MIS_MAP_M1",   2),    # MIS_MAP_W - 1 (31 or 63)
    ("MIS_MAX_PX",   2),    # MIS_MAP_W*32 - 1 (1023 or 2047)
    ("MIS_CAM_MX",   2),    # MIS_MAP_W*32 - 320 (704 or 1728)
    ("MIS_CAM_MY",   2),    # MIS_MAP_W*32 - 224 (800 or 1824)
    ("MIS_CANV_MX",  2),    # MIS_MAP_W - CANV_TW (21 or 53 at PF_STRIDE=44)
    ("MIS_HAS_NEXT", 2),    # 1 if next mission of this house is packed
    ("MIS_HEADER",  16),
    ("MIS_YARD",    58),    # count(w) + up to 14 items x 4 B (no 1x1 Slab, no direct HF, no Atr WOR)
    ("MIS_FACT",    70),    # count(w) + up to 17 items x 4 B (morphed HF/WOR retain LF/Bks units)
    ("MIS_BSTAMP", 166),    # compact built stamps: 2 B type headers + 2 B entries
    ("MAP_ICON",  4096),    # 64x64 map icons (LAST so 32x32 missions trim tail!)
]
ARENA_SIZE = sum(sz for _, sz in ARENA_FIELDS)
OVL_SLOT = 1536             # 3-block overlay slot = SPR_POOL..READY_DESC
if sum(sz for _, sz in ARENA_FIELDS[:[n for n, _ in ARENA_FIELDS].index("MIS_SPN_BLK")]) != OVL_SLOT:
    sys.exit("error: SPR_POOL..READY_DESC must be the exact 1536 B overlay slot")


def battle_tables():
    """Constant tables of the overlay slot (see ARENA_FIELDS)."""
    rev = [int(f"{i:04b}"[::-1], 2) for i in range(16)]
    dh = [(0, 0)]
    for r, d in ((32, 25), (64, 50)):
        dh += [(0, -r), (d, -d), (r, 0), (d, d), (0, r), (-d, d), (-r, 0), (-d, -d)]
    return {
        "SIN_Q":   bytes([
            0, 3, 6, 9, 12, 16, 19, 22, 25, 28, 31, 34, 37, 40, 43, 46,
            49, 51, 54, 57, 60, 63, 65, 68, 71, 73, 76, 78, 81, 83, 85, 88,
            90, 92, 94, 96, 98, 100, 102, 104, 106, 107, 109, 111, 112, 113, 115, 116,
            117, 118, 120, 121, 122, 122, 123, 124, 125, 125, 126, 126, 126, 127, 127, 127,
            127]),
        "PAL_CD":  struct.pack("<6H", 700, 230, 365, 480, 900, 540),
        "PAL_WPN": bytes([1, 2, 3, 2, 1, 3]),
        "DH_OFFS": b"".join(struct.pack("<2b", dx, dy) for dx, dy in dh),
        "REV4":    bytes(rev),
        "REV4_HI": bytes(v << 4 for v in rev),
    }
if ARENA_SIZE % 2 != 0:
    sys.exit(f"error: ARENA_SIZE {ARENA_SIZE} must be even")

# Match an undefined global reloc marker strictly in the machine-code columns
# (at most 3 octal words/bytes after the address, never scanning into source
# or comment text) on both normal and continuation listing lines.
UNDEF_GLOBAL_RE = re.compile(
    r"^\s*(?:\d+\s+)?[0-7]{6}\s+(?:(?:[0-7]{6}'?|[0-7]{3})\s+){0,2}(?:[0-7]{6}|[0-7]{3})G(?![0-9A-Za-z_])",
    re.M)


def check_no_undef_globals(lst_path):
    txt = Path(lst_path).read_text()
    m = UNDEF_GLOBAL_RE.search(txt)
    if m:
        sys.exit(f"error: undefined global symbol in {lst_path}: "
                 f"{m.group(0).strip()}")

# All 27 campaign missions: 3 Houses (0=Hark, 1=Atr, 2=Ord) x Missions 1..9
M4B_MISSIONS = [
    (h_id, m_num, f"SCEN{'HAO'[h_id]}00{m_num}")
    for h_id in range(3)
    for m_num in range(1, 10)
]


def pack_arena_blob(parts):
    """Pack a mission's named byte slices into a fixed-layout ARENA_SIZE blob."""
    buf = bytearray(ARENA_SIZE)
    off = 0
    for name, cap in ARENA_FIELDS:
        data = parts[name]
        if len(data) > cap:
            sys.exit(f"error: arena field {name} is {len(data)} B, exceeds cap {cap} B")
        buf[off:off + len(data)] = data
        off += cap
    return bytes(buf)


def build(output, build_dir, force):
    build_dir = Path(build_dir)
    if not build_dir.is_absolute():
        build_dir = REPO_ROOT / build_dir
    build_dir.mkdir(parents=True, exist_ok=True)
    output = Path(output)
    if not output.is_absolute():
        output = REPO_ROOT / output
    if output.exists() and not force:
        sys.exit(f"error: {output} exists (use --force to overwrite)")

    sys.path.insert(0, str(REPO_ROOT / "tools"))
    import json
    from collections import defaultdict
    import mission_gen
    import art_bake
    import sprite_gen
    import move_gen
    import combat_gen
    import sound_gen
    import font_gen
    import text_gen
    import fe_gen
    import tut_gen

    # 1. generated static tables + font + strings + front-end assets/briefings (in-process)
    move_gen.main(["--out-dir", str(build_dir)])
    combat_gen.main(["--out-dir", str(build_dir)])
    sound_gen.main(["--out-dir", str(build_dir)])
    font_gen.main([str(REPO_ROOT / "src/res/font/font8.txt"), "--ascii",
                   "--out", str(build_dir / "font8.mac"), "--force"])
    text_gen.main([str(REPO_ROOT / "src/res/text/strings.txt"), "--max-code", "90",
                   "--out", str(build_dir / "strings.mac"), "--force"])
    fe_gen.main(["--out-dir", str(build_dir)])
    tut_gen.main(["--out-dir", str(build_dir)])

    # 2. Universal 194-tile atlas (shared across ALL 27 missions; mtime-cached)
    uni = art_bake.bake_universal_tiles(cache_dir=build_dir)
    if uni["rle_blob"]:
        sys.exit(f"error: unexpected non-empty rle_blob ({len(uni['rle_blob'])} B) with TILE_SPLIT=0")
    if uni["tile_p0b"] > 128 * 128:
        sys.exit(f"error: universal tile P0 {uni['tile_p0b']} B > 16384 B RAM0 cap (before P0_OVU_BASE)")
    if len(uni["tiles_win"]) > (0o162400 - 0o133040) * 2:
        sys.exit(f"error: universal tiles_win {len(uni['tiles_win'])} B > "
                 f"{(0o162400 - 0o133040) * 2} B gap2 cap")
    cy_icons = [uni["idx_of"][ic] for ic in mission_gen.struct_art()[8][1]]
    uni_icons_bin = (struct.pack("<4H", uni["ntiles"], uni["slab_tile"],
                                 uni["wall_tile"], uni["bloom_tile"])
                     + struct.pack("<7H", *uni["rubble_base"]) + bytes(cy_icons))
    uni_cpu_bin = (uni["rle_blob"] + uni["res_off_bin"]
                   + uni_icons_bin + uni["land_bin"]
                   + (build_dir / "move.bin").read_bytes()
                   + (build_dir / "cmb.bin").read_bytes())
    print(f"universal tiles: {uni['ntiles']} tiles (split {uni['tile_split']}), "
          f"RAM0 P0 {uni['tile_p0b']}/16384B, gap2 win {len(uni['tiles_win'])}/"
          f"{(0o162400-0o133040)*2}B, CPU tabs {len(uni_cpu_bin)}B")

    # 2b. Compile all 27 missions and group into 6 shared sprite packs!
    ov_bank_w = int(re.search(r"OV_BANK_W\s*=\s*(\d+)\.?",
                              (REPO_ROOT / "src/ppucomm.mac")
                              .read_text(), re.M).group(1))
    spr_bank_w = int(re.search(r"SND_STAT_DST\s*=\s*(\d+)\.?",
                               (build_dir / "music.mac")
                               .read_text(), re.M).group(1))
    if spr_bank_w > ov_bank_w:
        sys.exit(f"error: spr_bank_w {spr_bank_w} > ov_bank_w {ov_bank_w}")
    win_spr_cap = (0o177000 - 0o162400) * 2     # 12,800 B in Planes 1+2 gap2 (177000..177777 = WIN_MM_BASE)
    m_data = {}
    sp_groups = defaultdict(lambda: [set(), set(), False, False])
    for h_id, m_num, mname in M4B_MISSIONS:
        mres = mission_gen.compile_mission(mname, m_num)
        rres = art_bake.remap_mission(mres["seed"], mres, uni)
        pl, en = mres["player"], mres["enemy"]
        pl_ln = sprite_gen.HOUSE_LINE[pl]
        en_ln = sprite_gen.HOUSE_LINE[en]
        if en_ln == pl_ln:
            en_ln = 1 if pl_ln == 0 else 0
        skey = (pl, en_ln)
        sp_groups[skey][0].update(mres["pl_units"])
        sp_groups[skey][1].update(mres["en_units"])
        if m_num >= 3:
            sp_groups[skey][2] = True
        if 12 in mres["pl_units"] or 12 in mres["en_units"]:
            sp_groups[skey][3] = True
        m_data[(h_id, m_num)] = (mname, mres, rres, skey)

    spr_packs = {}
    en_line_to_house = {0: 0, 1: 1, 3: 2}
    for skey, (pu, eu, rk, sn) in sorted(sp_groups.items()):
        pl, en_ln = skey
        sres = sprite_gen.build_sprites(
            0, pl, en_line_to_house[en_ln], sorted(pu), sorted(eu),
            need_rockets=rk, need_sonic=sn)
        p0w = len(sres["p0"]) // 2
        if p0w > spr_bank_w:
            sys.exit(f"error: sprite pack {skey} P0 {p0w}w > {spr_bank_w}w")
        if len(sres["cpu"]) > win_spr_cap:
            sys.exit(f"error: sprite pack {skey} CPU {len(sres['cpu'])}B > {win_spr_cap}B")
        spr_packs[skey] = sres
        print(f"  sprite pack {skey}: PPU sP0 {p0w}/{spr_bank_w}w, "
              f"gap2_spr {len(sres['cpu'])}/{win_spr_cap}B, "
              f"pool {sres['n_pool']} ({len(sres['pool_bin'])}B), idx {len(sres['idx_bin'])}B")

    # Pack per-mission tail cpu_blob (MIS_SPN_BLK..MAP_ICON, trimming MAP_ICON
    # tail for 32x32 missions) and deduplicated 3-block OVL_SLOT per sprite pack!
    compiled = {}
    ovl_slots = {}
    map_off = sum(sz for nm, sz in ARENA_FIELDS[:-1])
    for (h_id, m_num), (mname, mres, rres, skey) in sorted(m_data.items()):
        sres = spr_packs[skey]
        mw = rres["map_w"]
        parts = {
            "MIS_SPN_BLK":  struct.pack("<H", 0),
            "MIS_MAP_W":    struct.pack("<H", mw),
            "MIS_MAP_M1":   struct.pack("<H", mw - 1),
            "MIS_MAX_PX":   struct.pack("<H", mw * 32 - 1),
            "MIS_CAM_MX":   struct.pack("<H", mw * 32 - 320),
            "MIS_CAM_MY":   struct.pack("<H", mw * 32 - 224),
            "MIS_CANV_MX":  struct.pack("<H", mw - 11),
            "MIS_HAS_NEXT": struct.pack("<H", 1 if m_num < 9 else 0),
            "MIS_HEADER":   mres["header_bin"],
            "MIS_YARD":     mres["yard_bin"],
            "MIS_FACT":     mres["fact_bin"],
            "MIS_BSTAMP":   rres["bstamp_bin"],
            "SPR_POOL":     sres["pool_bin"],
            "TILE_P0_IDX":  uni["p0_idx_bin"],
            **battle_tables(),
            "SPR_IDX":      sres["idx_bin"],
            "TYPE_IDX":     sres["type_bin"],
            "HOUSE_SLOT":   sres["house_bin"],
            "CUR_DESC":     sres["cur_bin"],
            "FX_DESC":      sres["fx_bin"],
            "KNOB_DESC":    sres["knob_bin"],
            "PLACE_DESC":   sres["place_bin"],
            "HARV_DESC":    sres["harv_fx_bin"],
            "READY_DESC":   sres["ready_bin"],
            "MAP_ICON":     rres["map_icon"],
        }
        full_blob = pack_arena_blob(parts)
        ovl_part = full_blob[:OVL_SLOT]
        if skey in ovl_slots:
            if ovl_slots[skey] != ovl_part:
                sys.exit(f"error: OVL_SLOT mismatch within sprite pack {skey} ({mname})")
        else:
            ovl_slots[skey] = ovl_part
        # Store only MIS_SPN_BLK..MAP_ICON per mission (32x32 missions trim MAP_ICON tail!)
        cblob = full_blob[OVL_SLOT:map_off + (2048 if mw == 32 else 4096)]
        # houses head the spawn stream (OVM_ENTRY reads them via SP_GETW;
        # no resident MIS_HOUSES buffer)
        spawn_bin = (mres["houses_bin"] + struct.pack("<H", mres["nobj"])
                     + mres["objs_bin"]
                     + rres["stamps_bin"] + rres["gens_bin"]
                     + mres["blooms_bin"] + mres["reinf_bin"]
                     + mres["choam_bin"])
        compiled[(h_id, m_num)] = (mname, cblob, spawn_bin, skey)

        if mname == "SCENA001":
            # Keep legacy build/ files (32-stride) for verify_build.py + host models
            (build_dir / "idx_of.json").write_text(json.dumps(uni["idx_of"]))
            (build_dir / "structicons.txt").write_text(
                "\n".join(str(i) for i in mres["icons_needed"]) + "\n")
            (build_dir / "map01.bin").write_bytes(rres["map_icon_raw"] + bytes([1] * 1024))
            (build_dir / "land.bin").write_bytes(uni["land_bin"])
            (build_dir / "tiles_win.bin").write_bytes(uni["tiles_win"])
            def conv_stamps_32(sb):
                out = bytearray(sb)
                pos = 0
                nst = struct.unpack_from("<H", out, pos)[0]; pos += 2
                for _ in range(nst):
                    k = struct.unpack_from("<H", out, pos + 4)[0]; pos += 6
                    for _j in range(k):
                        off = struct.unpack_from("<H", out, pos)[0]
                        struct.pack_into("<H", out, pos, (off % 64) + (off // 64) * 32)
                        pos += 4
                return bytes(out)
            def conv_bstamp_32(bb):
                # compact runtime format -> legacy mission01.bin format:
                # type(w), n(b), pad(b), n x (offset32(w), icon(w))
                out = bytearray(bb[:2])
                pos = 2
                nb = struct.unpack_from("<H", bb, 0)[0]
                for _ in range(nb):
                    t = bb[pos]; k = bb[pos + 1]; pos += 2
                    out += struct.pack("<HBB", t, k, 0)
                    for _j in range(k):
                        off = bb[pos]; ic = bb[pos + 1]; pos += 2
                        out += struct.pack("<2H",
                                           (off % 64) + (off // 64) * 32, ic)
                return bytes(out)
            ny = struct.unpack_from("<H", mres["yard_bin"], 0)[0]
            leg_yard = bytearray(struct.pack("<H", ny))
            for k in range(ny):
                rlo, b2, b3 = struct.unpack_from("<HBB", mres["yard_bin"], 2 + k * 4)
                t = b2 & 0x1F
                tm = (b3 & 0x3F) | (((b3 >> 6) & 1) << 8)
                leg_yard += struct.pack("<3H", t, rlo, tm)
            (build_dir / "mission01.bin").write_bytes(
                mres["header_bin"] + mres["houses_bin"] + mres["objs_bin"]
                + conv_stamps_32(rres["stamps_bin"]) + bytes(leg_yard)
                + conv_bstamp_32(rres["bstamp_bin"]))

    # 2c. Phase-clustered DUNE.DAT block layout (~96% less cold-boot head seek!):
    #   Phase 1 (Boot + Intro, strictly monotonic forward):
    #     ppu(15) -> ov_boot(1) -> uni_tp0(32) -> uni_win(47) -> snd_static(1)
    #     -> ov_menu(3, cached in RAM0!) -> ov_intro(5) -> song_virgin(3) -> virgin_img(14)
    #   Phase 2 (Front End, contiguous right after Intro):
    #     frontend(13) -> fe_data(5) -> song_title(2) -> song_brief(2)
    #     -> briefings(27) -> mentat_0..2(26) -> camp_map(8)
    #   Phase 3 (Battle: load -> sprites+ovl_slot -> missions with centered modals):
    #     mis_dir(1) -> uni_cpu(4) -> song_battle(3) -> spr_packs(6)
    #     -> missions[0..12] -> ov_mis(3)/ov_end(2) -> missions[13..26]
    #   Phase 4 (Tutorial):
    #     ov_tut(3) -> tut_data(99)
    def pad512(b):
        rem = len(b) % 512
        return b if rem == 0 else b + b"\0" * (512 - rem)

    ppu_blocks = 15                                 # 15 blk (7680 B cap, staged in BATTLE_ARENA)
    ovb_blocks = 1                                  # boot & mission asset loader (512 B cap)
    ovi_blocks = 5                                  # boot intro overlay (2560 B cap)
    fe_blocks = 13                                  # frontend overlay (13 blk = 6656 B cap)
    dir_blocks = 1
    ovm_blocks = 3                                  # mission-init overlay (1536 B cap)
    ove_blocks = 2                                  # end/pause overlay (1024 B cap)
    ovu_blocks = 3                                  # structure/build/CHOAM modal overlay (1536 B cap)
    ovt_blocks = 3                                  # tutorial demo overlay (1536 B cap; OVT_SBUF above)
    fe_ram_cap = ARENA_SIZE + len(uni_cpu_bin)      # exact available overlay span (7546 B)
    fe_cap = min(fe_blocks * 512, fe_ram_cap)
    if fe_ram_cap % 2 != 0 or fe_cap > fe_ram_cap:
        sys.exit(f"error: invalid fe_ram_cap {fe_ram_cap} B (disk cap {fe_blocks * 512} B)")
    if ovt_blocks * 512 + tut_gen.MAX_SEG_BYTES > fe_ram_cap:
        sys.exit(f"error: ov_tut ({ovt_blocks*512} B) + MAX_SEG_BYTES "
                 f"({tut_gen.MAX_SEG_BYTES} B) exceeds fe_ram_cap ({fe_ram_cap} B)")
    ppu_cap = min(ppu_blocks * 512, fe_ram_cap)     # staged in BATTLE_ARENA by RT_LOAD_RAW (exact words)
    fe_data_bin = (build_dir / "fe_data.bin").read_bytes()
    if len(fe_data_bin) % 2 != 0:
        sys.exit(f"error: fe_data.bin has odd size {len(fe_data_bin)} B")
    fe_data_blocks = (len(fe_data_bin) + 511) // 512
    brief_bin = (build_dir / "briefings.bin").read_bytes()
    brief_blocks = len(brief_bin) // 512
    if brief_blocks != 27:
        sys.exit(f"error: briefings.bin has {brief_blocks} blocks, expected 27")

    snd_stat_bin = (build_dir / "snd_static.bin").read_bytes()
    snd_stat_pad = pad512(snd_stat_bin)
    ppuc_txt = (REPO_ROOT / "src/ppucomm.mac").read_text()
    pf_scr_m = re.search(r"PF_SCR_DST\s*=\s*(\d+)\.?", ppuc_txt, re.M)
    tc_dst_m = re.search(r"TC_DST\s*=\s*(\d+)\.?", ppuc_txt, re.M)
    song_dst_w = int(re.search(r"SND_SONG_DST\s*=\s*(\d+)\.?",
                               (build_dir / "music.mac").read_text(), re.M).group(1))
    if len(snd_stat_bin) > sound_gen.SS_SH_RAM:
        sys.exit(f"error: snd_static.bin is {len(snd_stat_bin)} B, "
                 f"exceeds {sound_gen.SS_SH_RAM} B PPU static cap")
    if (song_dst_w - spr_bank_w) * 2 < sound_gen.SS_SFXCH_RAM + 30:
        sys.exit("error: PPU static sound + PP_AY_SH + PP_SFX_CH overlaps SND_SONG_DST")
    song_top_w = int(pf_scr_m.group(1)) if pf_scr_m else (int(tc_dst_m.group(1)) if tc_dst_m else ov_bank_w)
    song_cap_w = song_top_w - song_dst_w
    song_pads = {}
    song_ws_map = {}
    for slug in ("title", "brief", "battle", "virgin"):
        sb = (build_dir / f"song_{slug}.bin").read_bytes()
        if len(sb) % 2 != 0 or len(sb) > song_cap_w * 2:
            sys.exit(f"error: song_{slug}.bin is {len(sb)} B, exceeds {song_cap_w * 2} B PPU song slot")
        song_pads[slug] = pad512(sb)
        song_ws_map[slug] = len(sb) // 2

    uni_tp0_pad = pad512(uni["tiles_p0"])
    uni_win_pad = pad512(uni["tiles_win"])
    uni_cpu_pad = pad512(uni_cpu_bin)
    virgin_img_pad = pad512((build_dir / "virgin_img.bin").read_bytes())
    mentat_pads = [pad512((build_dir / f"mentat_{hid}.bin").read_bytes()) for hid in range(3)]
    camp_map_pad = pad512((build_dir / "camp_map.bin").read_bytes())
    tut_data_pad = pad512((build_dir / "tut_data.bin").read_bytes())

    # ---- Assign block offsets in chronological phase order ----
    cur_blk = 0
    # Phase 1: Boot + Intro (strictly monotonic forward!)
    ppu_blk = cur_blk; cur_blk += ppu_blocks
    ovb_blk = cur_blk; cur_blk += ovb_blocks
    uni_tp0_blk = cur_blk; cur_blk += len(uni_tp0_pad) // 512
    uni_win_blk = cur_blk; cur_blk += len(uni_win_pad) // 512
    snd_stat_blk = cur_blk; cur_blk += len(snd_stat_pad) // 512
    ovu_blk = cur_blk; cur_blk += ovu_blocks        # preloaded once into RAM0 at boot!
    ovi_blk = cur_blk; cur_blk += ovi_blocks
    song_virgin_blk = cur_blk; cur_blk += len(song_pads["virgin"]) // 512
    virgin_img_blk = cur_blk; cur_blk += len(virgin_img_pad) // 512
    # Phase 2: Front End (contiguous right after Intro!)
    fe_blk = cur_blk; cur_blk += fe_blocks
    fe_data_blk = cur_blk; cur_blk += fe_data_blocks
    song_title_blk = cur_blk; cur_blk += len(song_pads["title"]) // 512
    song_brief_blk = cur_blk; cur_blk += len(song_pads["brief"]) // 512
    brief_blk = cur_blk; cur_blk += brief_blocks
    mentat_blks = []
    for mp in mentat_pads:
        mentat_blks.append(cur_blk)
        cur_blk += len(mp) // 512
    camp_map_blk = cur_blk; cur_blk += len(camp_map_pad) // 512
    # Phase 3: Battle (dir -> uni_cpu -> battle song -> sprites -> missions w/ centered modals)
    dir_blk = cur_blk; cur_blk += dir_blocks
    uni_cpu_blk = cur_blk; cur_blk += len(uni_cpu_pad) // 512
    song_battle_blk = cur_blk; cur_blk += len(song_pads["battle"]) // 512
    song_blks = [song_title_blk, song_brief_blk, song_battle_blk, song_virgin_blk]
    song_ws = [song_ws_map[s] for s in ("title", "brief", "battle", "virgin")]

    spr_blks = {}
    spr_payload = bytearray()
    for skey, sres in sorted(spr_packs.items()):
        s_blk = cur_blk; s_pad = pad512(sres["p0"]); cur_blk += len(s_pad) // 512
        sc_blk = cur_blk; sc_pad = pad512(sres["cpu"]); cur_blk += len(sc_pad) // 512
        ovl_blk = cur_blk; ovl_pad = ovl_slots[skey]; cur_blk += OVL_SLOT // 512
        spr_blks[skey] = (s_blk, sc_blk, ovl_blk)
        spr_payload += s_pad + sc_pad + ovl_pad

    spn_off = sum(sz for nm, sz in ARENA_FIELDS[:[n for n, _ in ARENA_FIELDS].index("MIS_SPN_BLK")])
    if spn_off != 3 * 512 or ovm_blocks * 512 > spn_off or ove_blocks * 512 > spn_off or ovu_blocks * 512 > spn_off:
        sys.exit(f"error: 3-blk overlay slot mismatch: spn_off={spn_off}, "
                 f"ovm={ovm_blocks * 512}, ove={ove_blocks * 512}")
    mis_dir_bin = bytearray(512)
    mis_payload_lo = bytearray()
    mis_payload_hi = bytearray()
    for slot_idx, (h_id, m_num, _mn_name) in enumerate(M4B_MISSIONS):
        if slot_idx == 13:
            # Place battle overlays right in the middle of the 27 missions (~5x shorter modal seek!)
            ovm_blk = cur_blk; cur_blk += ovm_blocks
            ove_blk = cur_blk; cur_blk += ove_blocks
        _mn, cblob, spnbin, skey = compiled[(h_id, m_num)]
        c_blk = cur_blk; c_pad = bytearray(pad512(cblob)); cur_blk += len(c_pad) // 512
        spn_blk = cur_blk; spn_pad = pad512(spnbin); cur_blk += len(spn_pad) // 512
        struct.pack_into("<H", c_pad, 0, spn_blk)       # MIS_SPN_BLK sits at +0 of mission tail!
        s_blk, sc_blk, ovl_blk = spr_blks[skey]
        sres_d = spr_packs[skey]
        struct.pack_into("<7H", mis_dir_bin, slot_idx * 14,
                         c_blk, len(cblob) // 2, ovl_blk, s_blk, sc_blk,
                         len(sres_d["p0"]) // 2, len(sres_d["cpu"]) // 2)
        if slot_idx < 13:
            mis_payload_lo += bytes(c_pad) + spn_pad
        else:
            mis_payload_hi += bytes(c_pad) + spn_pad
    # Phase 4: Tutorial overlay & 8-colour tileset/script stream (at tail so Phase 1-3 seeks untouched)
    ovt_blk = cur_blk; cur_blk += ovt_blocks
    tut_data_blk = cur_blk; cur_blk += len(tut_data_pad) // 512
    dat_blocks = cur_blk

    # Emit build/arena.mac (BATTLE_ARENA + TILES_UNI immediately after, so
    # frontend.bin <= fe_cap safely overlays BATTLE_ARENA into start of TILES_UNI!)
    song_blk_words = ",".join(f"{b}." for b in song_blks)
    song_w_words = ",".join(f"{w}." for w in song_ws)
    amac = ["; Generated by tools/build_dune.py - BATTLE_ARENA, TILES_UNI & DUNE.DAT.",
            f"PPU_DAT_BLK = {ppu_blk}.",
            f"PPU_DAT_W = {ppu_cap // 2}.",
            f"DIR_DAT_BLK = {dir_blk}.",
            f"FE_DAT_BLK = {fe_blk}.",
            f"FE_DAT_W = {fe_cap // 2}.",
            f"FE_DATA_BLK = {fe_data_blk}.",
            f"FE_DATA_W = {len(fe_data_bin) // 2}.",
            f"OVB_DAT_BLK = {ovb_blk}.",
            f"OVB_DAT_W = {ovb_blocks * 256}.",
            f"OVM_DAT_BLK = {ovm_blk}.",
            f"OVM_DAT_W = {ovm_blocks * 256}.",
            f"OVE_DAT_BLK = {ove_blk}.",
            f"OVE_DAT_W = {ove_blocks * 256}.",
            f"OVU_DAT_BLK = {ovu_blk}.",
            f"OVU_DAT_W = {ovu_blocks * 256}.",
            f"OVI_DAT_BLK = {ovi_blk}.",
            f"OVI_DAT_W = {ovi_blocks * 256}.",
            f"OVT_DAT_BLK = {ovt_blk}.",
            f"OVT_DAT_W = {ovt_blocks * 256}.",
            f"TUT_DATA_BLK = {tut_data_blk}.",
            f"VIRGIN_IMG_BLK = {virgin_img_blk}.",
            f"MENTAT0_BLK = {mentat_blks[0]}.",
            f"MENTAT1_BLK = {mentat_blks[1]}.",
            f"MENTAT2_BLK = {mentat_blks[2]}.",
            f"CAMP_MAP_BLK = {camp_map_blk}.",
            f"BRIEF_DAT_BLK = {brief_blk}.",
            f"SND_STAT_BLK = {snd_stat_blk}.",
            f"UNI_TP0_BLK = {uni_tp0_blk}.",
            f"UNI_TP0_W = {uni['tile_p0w']}.",
            f"UNI_WIN_BLK = {uni_win_blk}.",
            f"UNI_WIN_W = {uni['tile_win_w']}.",
            f"UNI_CPU_BLK = {uni_cpu_blk}.",
            f"UNI_CPU_W = {len(uni_cpu_bin) // 2}.",
            f"TILE_SPLIT = {uni['tile_split']}.",
            f"DAT_BLOCKS_GEN = {dat_blocks}.",
            "\t.EVEN",
            f"SONG_BLKS:\t.WORD\t{song_blk_words}",
            f"SONG_WS:\t.WORD\t{song_w_words}"]
    for name, cap in ARENA_FIELDS:
        if name == "SPR_POOL":          # one-shot startup code ships over it
            amac += ["SPR_POOL:\t.BLKB\t0.",
                     (REPO_ROOT / "src/rt11boot.mac").read_text().rstrip("\n"),
                     "RT_BOOT_END:\t.BLKB\t0.",
                     f"\t.=SPR_POOL+{cap}."]
        else:
            amac.append(f"{name}:\t.BLKB\t{cap}.")
    amac.append("BATTLE_ARENA = SPR_POOL")
    amac.append(f"BATTLE_ARENA_END = BATTLE_ARENA+{ARENA_SIZE}.")
    amac.append("\t.EVEN")
    amac.append(f"RES_OFF:\t.BLKB\t{len(uni['res_off_bin'])}.")
    for name, size in (("MIS_NTILES", 2), ("MIS_SLAB_IC", 2), ("MIS_WALL_IC", 2),
                       ("MIS_BLOOM_IC", 2), ("RUBBLE_BASE", 14), ("MIS_CY_IC", 4)):
        amac.append(f"{name}:\t.BLKB\t{size}.")
    amac.append(f"LAND_OF:\t.BLKB\t{len(uni['land_bin'])}.")
    amac.append("TILES_UNI = RES_OFF")
    amac.append("\t.EVEN")
    (build_dir / "arena.mac").write_text("\n".join(amac) + "\n")
    fe_pad_lines = [
        "; Generated by tools/build_dune.py - FE_OVL_END marker after cmb.mac.",
        "FE_OVL_END:",
        "\t.EVEN",
    ]
    (build_dir / "fe_pad.mac").write_text("\n".join(fe_pad_lines) + "\n")

    # Sync check against src/rt11.mac DAT_BLOCKS
    rt11_txt = (REPO_ROOT / "src/rt11.mac").read_text()
    m = re.search(r"^DAT_BLOCKS = (\d+)\.", rt11_txt, re.M)
    if not m or int(m.group(1)) != dat_blocks:
        sys.exit(f"error: rt11.mac DAT_BLOCKS = "
                 f"{m.group(1) if m else '?'}, computed {dat_blocks} - "
                 f"update src/rt11.mac to match")

    # 3. concatenate + assemble
    modules = []
    for line in (REPO_ROOT / "src/dune.list").read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("build/"):
            modules.append(build_dir / line[len("build/"):])
        else:
            modules.append(REPO_ROOT / line)
    cat = []
    for m in modules:
        if not m.exists():
            sys.exit(f"error: module {m} is missing")
        rel = m.relative_to(REPO_ROOT) if m.is_relative_to(REPO_ROOT) else m
        cat.append(f"; ------- {rel} -------\n")
        cat.append(m.read_text())
    src = build_dir / "dune.mac"
    src.write_text("".join(cat))
    obj = build_dir / "dune.obj"
    assemble(src, obj, build_dir / "dune.lst")
    check_no_undef_globals(build_dir / "dune.lst")

    # 4. RT-11 SAV image
    from savlink import link
    from symaddr import symbols
    sav_path = build_dir / "DUNE.SAV"
    link(str(obj), str(sav_path), stack=0o1000)
    sav = bytearray(sav_path.read_bytes())

    # 4b. extract PPU program (PP_START..PP_END) into DUNE.DAT & truncate SAV
    sym = symbols(build_dir / "dune.lst")
    ppu_start = sym["PP_START"]
    ppu_end = sym["PP_END"]
    ppu_bin = bytes(sav[ppu_start:ppu_end])
    if len(ppu_bin) > ppu_cap:
        sys.exit(f"error: PPU program is {len(ppu_bin)} B, exceeds {ppu_cap} B staging cap")
    if sym["TILES_UNI"] != sym["BATTLE_ARENA"] + ARENA_SIZE:
        sys.exit(f"error: TILES_UNI ({sym['TILES_UNI']:o}) != BATTLE_ARENA+ARENA_SIZE")
    if sym["FE_OVL_END"] != sym["BATTLE_ARENA"] + fe_ram_cap:
        sys.exit(f"error: FE_OVL_END ({sym['FE_OVL_END']:o}) != BATTLE_ARENA+fe_ram_cap "
                 f"({sym['BATTLE_ARENA'] + fe_ram_cap:o})")
    if sym["PROG_TOP"] != PROG_SIZE:
        sys.exit(f"error: PROG_TOP ({sym['PROG_TOP']:o}) != PROG_SIZE ({PROG_SIZE:o})")
    sav_cap = sym["PROG_TOP"]
    battle_arena = sym["BATTLE_ARENA"]
    if ppu_start > sav_cap:
        sys.exit(f"error: engine runtime end {ppu_start:o} exceeds PROG_TOP {sav_cap:o}")
    # Truncate DUNE.SAV after the startup code at BATTLE_ARENA: the rest up to
    # FE_OVL_END (overlays + universal tables) is uninitialized BSS loaded from
    # DUNE.DAT at runtime.  Keeping DUNE.SAV <= ~80 blocks (HI ~116xxx) lets
    # RT-11 KMON load it even on HDDs with default SET USR NOSWAP + SET SL ON
    # (~131704), so RT_ENTRY can run and unlock/swap USR automatically.
    sav_end = sym["RT_BOOT_END"]
    if sav_end > battle_arena + ARENA_FIELDS[0][1]:
        sys.exit(f"error: startup code ends at {sav_end:o}, past SPR_POOL")
    sav_len = ((sav_end + 511) // 512) * 512
    print(f"engine end: SAV={sav_end:o} ({sav_len // 512} blk), "
          f"PP_START={ppu_start:o} ({ppu_start} B, "
          f"{sav_cap - ppu_start} B under {sav_cap // 512}-blk cap {sav_cap:o}); "
          f"PPU={len(ppu_bin)}/{ppu_cap} B")
    sav = sav[:sav_len]
    sav[sav_end:sav_len] = b"\0" * (sav_len - sav_end)
    import struct as _st
    _st.pack_into("<H", sav, 0o50, (sav_end - 1) | 1)
    sav[0o360:0o400] = b"\0" * 16
    for blk in range(0, (sav_end - 1) // 512 + 1):
        sav[0o360 + blk // 8] |= 0x80 >> (blk % 8)

    # 4c. verify P0_STAGE & runtime table adjacency (tables stream from DUNE.DAT)
    p0_need = max(sym["OBJ_END"] + 570 - sym["OBJ_POOL"], 4096)
    if sym["P0_STAGE_SZ"] < p0_need:
        sys.exit(f"error: P0_STAGE is {sym['P0_STAGE_SZ']} B, needs {p0_need} B")
    mvb = (build_dir / "move.bin").read_bytes()
    uni_tile_len = len(uni["res_off_bin"]) + len(uni_icons_bin) + len(uni["land_bin"])
    if sym["MOV_UNIT"] != sym["TILES_UNI"] + uni_tile_len:
        sys.exit("error: MOV_UNIT must follow TILES_UNI")
    if sym["CMB_UNIT"] != sym["MOV_UNIT"] + len(mvb):
        sys.exit("error: CMB_UNIT must follow MOV_LAND")
    sav_path.write_bytes(sav)

    # 4d-4e. Assemble all 7 independent overlays in parallel
    def build_overlay(tag, base_sym, base_name, end_sym, src_text, imports, cap_bytes):
        base_addr = sym[base_sym]
        lines = [f"{base_name} = {base_addr:o}"]
        for nm in imports:
            lines.append(f"{nm} = {sym[nm]:o}")
        ov_src = build_dir / f"{tag}.mac"
        ov_src.write_text("\n".join(lines) + "\n" + src_text)
        ov_obj = build_dir / f"{tag}.obj"
        ov_lst = build_dir / f"{tag}.lst"
        assemble(ov_src, ov_obj, ov_lst)
        check_no_undef_globals(ov_lst)
        ov_sav_path = build_dir / f"{tag}.sav"
        link_msg = link(str(ov_obj), str(ov_sav_path), stack=0o1000, quiet=True)
        ov_sav = ov_sav_path.read_bytes()
        xfer = struct.unpack_from("<H", ov_sav, 0o40)[0]
        if xfer != base_addr:
            sys.exit(f"error: {tag} overlay .END entry {xfer:o} != {base_name} {base_addr:o}")
        if any(ov_sav[0o1000:base_addr]):
            sys.exit(f"error: {tag} overlay emits non-zero bytes below {base_name} ({base_addr:o})")
        ov_sym = symbols(ov_lst)
        ov_end = ov_sym[end_sym]
        ov_bin = ov_sav[base_addr:ov_end]
        if len(ov_bin) != ov_end - base_addr:
            sys.exit(f"error: {tag} overlay truncated ({len(ov_bin)} != {ov_end - base_addr})")
        if len(ov_bin) > cap_bytes:
            sys.exit(f"error: {tag} overlay is {len(ov_bin)} B, exceeds {cap_bytes} B cap")
        return ov_bin, ov_sym, link_msg, (
            f"{tag:8s} overlay: {len(ov_bin):4d} B / {cap_bytes} B cap "
            f"({cap_bytes - len(ov_bin)} B free)")

    fe_imports = [
        "PF_BASE", "PF_STRIDE", "BAR_BASE", "BAR_STRIDE",
        "TILE_SCRATCH", "SPR_MSCRATCH",
        "TXT_SAND", "TXT_RED", "TXT_WHITE",
        "KEY_UP", "KEY_RIGHT", "KEY_DOWN", "KEY_LEFT",
        "KEY_ENTER", "KEY_FIRE", "KEY_AP2", "KEY_STOP",
        "CLS_320", "SET_COLORS", "VSYNC", "KEY_READ", "KEY_EDGE", "KEY_FLUSH",
        "SCROLL_SET", "PP_WAIT", "RT_EXIT", "RT_READ_TO", "TB_K1_SYNC",
        "TEXT_ON_MAP", "TEXT_ON_BAR", "TEXT_AT", "TEXT_ERASE", "NUM_STR",
        "AY_FOUND", "FE_STATE", "FE_SEL", "FE_HOUSE", "FE_MISSION",
        "FE_OPT_SND", "FE_OPT_MUS", "FE_OPT_RGB", "FE_OPT_MOU", "FE_CHEAT_CR", "FE_PW_OK",
        "PALWORD1", "PALWORD2", "PALWORD2_RGB", "COLORWORD1", "COLORWORD2", "COLORWORD4",
        "FE_NEXT", "NEXT_PW", "BRIEF_DAT_BLK",
        "MENTAT0_BLK", "MENTAT1_BLK", "MENTAT2_BLK", "CAMP_MAP_BLK",
        "TILESET_SRC", "TILESET_DST", "TILESET_WORDS", "SEND_TILESET",
        "KEY_BIND", "KEY_BIND_V", "PP_KEYCODE", "PP_KEYS_EDGE", "P0_STAGE",
        "CUR_SONG", "SONG_PRELOAD", "SONG_BRIEF", "MUSIC_PAUSE", "MUSIC_RESUME",
        "SFX_PLAY", "SFX_SEL", "SFX_CLICK", "SFX_SELECT", "SFX_ERROR",
    ]
    fe_src_text = (
        (REPO_ROOT / "src/frontend.mac").read_text()
        + (build_dir / "fe_data.mac").read_text()
        + "\n\t.EVEN\nFE_END:\t.WORD\t0\n\t.END FE_ENTRY\n"
    )
    ovb_imports = [
        "P0_STAGE", "TILESET_SRC", "TILESET_DST", "TILESET_WORDS",
        "UNI_TP0_BLK", "UNI_TP0_W", "P0_TILE_BASE", "P0_OVU_BASE",
        "OVU_DAT_BLK", "OVU_DAT_W", "MENU_WAS", "MENU_OPEN",
        "WIN_TILE_BASE", "UNI_WIN_W", "UNI_WIN_BLK",
        "WIN_SPR_BASE", "UNI_CPU_W", "UNI_CPU_BLK", "TILES_UNI", "TCACHE",
        "SND_STAT_DST", "SND_STAT_W", "SND_STAT_BLK", "AY_FOUND",
        "DIR_DAT_BLK", "FE_HOUSE", "FE_MISSION",
        "MIS_CPU_BLK", "MIS_CPU_W", "MIS_OVL_BLK", "LAST_SPR_PACK",
        "RT_READ_RETRY", "RT_LOAD_RAW", "TB_K1_SYNC",
        "SEND_TILESET", "PP_WAIT", "BANK_STREAM",
        "SONG_BATTLE", "SONG_PRELOAD",
        "INTERR_MAIN", "TRAP4_ERROR",
    ]
    ovm_imports = [
        "FX_POOL", "FX_N", "FX_STRIDE",
        "SCORE", "KILLED_ALLIED", "KILLED_ENEMY",
        "DESTROYED_ALLIED", "DESTROYED_ENEMY",
        "MENU_OPEN", "MENU_WAS", "MENU_ACT", "PAUSE_OPEN", "PAUSE_WAS", "MENU_SEL",
        "END_WAS",
        "HUD_VAL", "HUD_STEP", "HUD_DVAL",
        "HUD_WARMED", "HUD_W1ST", "HUD_WCNT", "HUD_WON", "HUD_WLAST",
        "PWR_LP", "PWR_LU", "MD_LAST_SEL", "MD_TOP",
        "HP_LAST_ST", "HOV_OBJ", "HOV_CX", "HOV_OWN",
        "CLS_320", "SET_COLORS",
        "OBJ_POOL", "POOL_WORDS", "HOUSES",
        "H_CREDITS", "H_QUOTA", "H_MAXUNIT", "H_FLAGS", "HF_HUMAN", "H_STRIDE",
        "FE_CHEAT_CR", "MIS_HEADER", "HOUSE_OF", "MIS_SPN_BLK",
        "OBJ_ALLOC", "STRUCT_ALLOC",
        "O_FLAGS", "O_TYPE", "O_HOUSE", "O_HP", "O_POSX", "O_POSY",
        "MOV_UNIT", "UF_SCEN", "U_ORIGIN", "U_DELAY", "U_SEEN", "U_FACE", "U_ACTION", "U_AMOUNT",
        "FOG_BIT",
        "CMB_STRUCT_SZ", "CMB_STRUCT", "S_UPG",
        "CONYARD_TYPE", "FE_MISSION",
        "MAP_ICON", "MIS_BLOOM_IC",
        "REINF_N", "REINF_CLK", "MAX_REINF", "REINF_TAB",
        "CUR_X", "CUR_Y", "CUR_DX", "CUR_DY", "CUR_KIND",
        "PP_MOU_X", "PP_MOU_Y", "MOU_X", "MOU_Y", "HCUR_X",
        "FOR_UNITS", "FOR_STRUCTS", "UNFOG_UNIT", "UNFOG_STRUCT",
        "DIRTY_N", "LEVEL_OVER", "END_CLK",
        "LAND_OF", "MIS_NTILES", "SPICE_SAND", "SPICE_SPICE", "SPICE_THICK",
        "HARV_CLK", "HARV_ACLK", "REF_CLK", "PWR_CLK", "NO_SILO", "MUL_SHR8",
        "STORAGE_RECOUNT", "PROD_INIT", "MAP_FOG", "RT_READ_TO",
        "PAL_TGT", "PAL_HALF", "PALACE_TYPE", "S_COUNTDN", "S_STATE",
        "GHOST_ON", "PC_YD", "MV_CLK", "CB_CLK", "PROD_CLK", "DEV_CLK", "CUR_REP",
        "MM_ACTIVE", "MM_ONLINE", "MM_FORCE", "MM_NEED_DRW", "MM_CAM_X",
        "CHOAM_N", "CHOAM_TAB", "CHOAM_PCLK", "CHOAM_RCLK", "FRIG_BUSY",
        "AI_REB_TAB", "CHOAM_ROLL",
    ]
    ove_imports = [
        "MD_COL0", "MD_Y0", "MD_ROW", "MD_SY",
        "MD_I", "MD_COL", "MD_MARKB", "MD_BOX_DRAW", "MD_OPEN_HDR", "MD_SCR_C2",
        "SCR_XY", "TEXT_ON_MAP",
        "LEVEL_OVER", "MIS_HAS_NEXT", "TXT_WHITE", "TXT_RED", "TXT_SAND",
        "TEXT_AT", "HUD_VAL", "NUM_STR", "SCORE", "NEXT_PW",
        "PAUSE_OPEN", "MENU_SEL", "MD_LAST_SEL",
        "FE_OPT_MUS", "FE_OPT_SND", "FE_NEXT", "MM_OPT",
        "KEY_EDGE", "KEY_AP2", "KEY_UP", "KEY_DOWN", "KEY_FIRE",
        "KEY_ENTER", "KEY_LEFT", "KEY_RIGHT",
        "SFX_I", "SFX_CLICK", "SFX_VICTORY", "SFX_DEFEAT",
        "MUSIC_RESUME",
    ]
    ovu_imports = [
        "SPR_MSCRATCH", "MENU_YARD", "MENU_SEL", "MENU_OPEN", "MENU_ACT",
        "MD_LAST_SEL", "MD_TOP", "MD_I", "MD_END", "MD_SY", "MD_PITCH",
        "MD_COL", "MD_MARKB", "MD_ROW", "MD_FTY", "MD_FREM",
        "MD_COSTV", "MD_W", "MD_Y0",
        "STRUCTS", "MAX_STRUCT", "S_STRIDE", "O_FLAGS", "O_HOUSE",
        "O_TYPE", "S_OBJTYPE", "S_FLAGS2", "S_UPG", "SF_UNIT", "SF_UPG",
        "CONYARD_TYPE", "STARPORT_TYPE", "REPAIR_TYPE",
        "NAME_TAB", "UNAME_TAB", "S_UPGRADE", "S_REPAIR",
        "TXT_SAND", "TXT_RED",
        "MD_OPEN_HDR", "MD_SCR_C2", "TEXT_ON_MAP", "TEXT_ERASE", "TEXT_AT", "NUM_STR",
        "PROGBUF", "HP_DST", "HP_APP",
        "MIS_YARD", "MIS_FACT", "CHOAM_N", "CHOAM_TAB",
        "H_CREDITS", "H_BUILT", "H_BUILTH", "OBJ_HOUSE_OF", "CMB_ST_TY", "PROD_START",
        "UNIT_CAP_OK",
        "YARD_CAN_UPG", "YARD_CAN_REP", "MENU_IS_BLD", "FACT_COUNT",
        "MENU_BUILD_ACTS",
        "KEY_EDGE", "KEY_UP", "KEY_DOWN", "KEY_FIRE", "KEY_AP2",
        "SFX_CLK", "SFX_SEL", "SFX_ERR",
    ]
    ovi_imports = [
        "PF_BASE", "PF_STRIDE", "BAR_BASE", "BAR_STRIDE",
        "TILE_SCRATCH", "SPR_MSCRATCH",
        "TXT_SAND", "TXT_RED", "TXT_WHITE", "FONT8",
        "KEY_STOP", "CLS_320", "SET_COLORS", "VSYNC",
        "KEY_READ", "KEY_EDGE", "KEY_FLUSH", "PP_KEYCODE",
        "SCROLL_SET", "PP_WAIT", "RT_EXIT", "RT_READ_TO", "TB_K1_SYNC",
        "TEXT_ON_MAP", "TEXT_ON_BAR", "TEXT_AT",
        "FE_STATE", "P0_STAGE",
        "TILESET_SRC", "TILESET_DST", "TILESET_WORDS", "SEND_TILESET",
        "SONG_PRELOAD", "SONG_VIRGIN", "MUSIC_PAUSE", "MUSIC_RESUME",
        "VIRGIN_IMG_BLK",
    ]
    ovi_src_text = (
        (REPO_ROOT / "src/ov_intro.mac").read_text()
        + (build_dir / "intro_data.mac").read_text()
        + "\n\t.EVEN\nOVI_END:\t.WORD\t0\n\t.END OVI_ENTRY\n"
    )
    ovt_imports = [
        "PF_BASE", "PF_STRIDE", "BAR_BASE", "BAR_STRIDE",
        "TILE_SCRATCH",
        "TXT_SAND", "TXT_WHITE",
        "KEY_AP2", "KEY_ENTER", "KEY_FIRE", "KEY_RIGHT",
        "FE_STATE", "LAST_SPR_PACK", "SONG_BRIEF", "SFX_CLICK",
        "P0_STAGE", "WIN_SPR_BASE", "TQ_MAX", "TQ_N", "TQ_PTR", "TUT_DATA_BLK",
        "TILESET_SRC", "TILESET_DST", "TILESET_WORDS",
        "SONG_PRELOAD", "CLS_320",
        "PP_WAIT", "TB_K1_SYNC", "KEY_FLUSH", "MUSIC_PAUSE", "MUSIC_RESUME",
        "RT_READ_TO", "RT_EXIT",
        "TEXT_ON_BAR", "TEXT_ON_MAP", "TEXT_AT", "TEXT_ERASE",
        "SEND_TILESET", "SEND_TILES", "TQ_BEGIN", "TQ_END",
        "VSYNC", "KEY_READ", "KEY_EDGE", "SFX_PLAY",
    ]
    ovt_src_text = (
        (REPO_ROOT / "src/ov_tut.mac").read_text()
        + (build_dir / "tut_dir.mac").read_text()
        + "\n\t.EVEN\nOVT_END:\t.WORD\t0\n\t.END OVT_ENTRY\n"
    )
    ov_specs = [
        ("fe",       "BATTLE_ARENA", "FE_BASE",  "FE_END",  fe_src_text,                                fe_imports,  fe_cap),
        ("ov_boot",  "BATTLE_ARENA", "OVB_BASE", "OVB_END", (REPO_ROOT / "src/ov_boot.mac").read_text(), ovb_imports, ovb_blocks * 512),
        ("ov_mis",   "BATTLE_ARENA", "OVM_BASE", "OVM_END", (REPO_ROOT / "src/ov_mis.mac").read_text(),  ovm_imports, ovm_blocks * 512),
        ("ov_end",   "BATTLE_ARENA", "OVE_BASE", "OVE_END", (REPO_ROOT / "src/ov_end.mac").read_text(),  ove_imports, ove_blocks * 512),
        ("ov_menu",  "BATTLE_ARENA", "OVU_BASE", "OVU_END", (REPO_ROOT / "src/ov_menu.mac").read_text(), ovu_imports, ovu_blocks * 512),
        ("ov_intro", "BATTLE_ARENA", "OVI_BASE", "OVI_END", ovi_src_text,                               ovi_imports, ovi_blocks * 512),
        ("ov_tut",   "BATTLE_ARENA", "OVT_BASE", "OVT_END", ovt_src_text,                               ovt_imports, ovt_blocks * 512),
    ]
    with ThreadPoolExecutor(max_workers=len(ov_specs)) as ex:
        futs = [(sp[0], ex.submit(build_overlay, *sp)) for sp in ov_specs]
        ov_res = {tag: fut.result() for tag, fut in futs}

    for sp in ov_specs:
        print(ov_res[sp[0]][2])
    fe_bin,  fe_sym,  _, fe_msg  = ov_res["fe"]
    ovb_bin, ovb_sym, _, ovb_msg = ov_res["ov_boot"]
    ovm_bin, ovm_sym, _, ovm_msg = ov_res["ov_mis"]
    ove_bin, ove_sym, _, ove_msg = ov_res["ov_end"]
    ovu_bin, ovu_sym, _, ovu_msg = ov_res["ov_menu"]
    ovi_bin, ovi_sym, _, ovi_msg = ov_res["ov_intro"]
    ovt_bin, ovt_sym, _, ovt_msg = ov_res["ov_tut"]

    fe_data_base = sym["P0_STAGE"] + 1536
    fe_data_cap = sym["P0_STAGE_SZ"] - 1536
    if fe_sym["FE_LOGO_RLE"] != fe_data_base:
        sys.exit(f"error: FE_LOGO_RLE ({fe_sym['FE_LOGO_RLE']:o}) != P0_STAGE+1536 ({fe_data_base:o})")
    if len(fe_data_bin) > fe_data_cap or fe_data_base + len(fe_data_bin) > sym["P0_STAGE"] + sym["P0_STAGE_SZ"]:
        sys.exit(f"error: fe_data.bin overflows P0_STAGE ({fe_data_base:o} + {len(fe_data_bin)})")
    print(f"frontend overlay: {len(fe_bin)} B / {fe_cap} B cap "
          f"({fe_cap - len(fe_bin)} B free); fe_data {len(fe_data_bin)} B "
          f"@{fe_data_base:o} ({fe_data_cap - len(fe_data_bin)} B free)")
    for msg in (ovb_msg, ovm_msg, ove_msg, ovu_msg, ovi_msg, ovt_msg):
        print(msg)

    if ovb_sym["OVB_MIS_VEC"] != sym["BATTLE_ARENA"] + 4:
        sys.exit("error: OVB_MIS_VEC must land at BATTLE_ARENA+4")
    if (ove_sym["OVE_POPEN_VEC"] != sym["BATTLE_ARENA"] + 4
            or ove_sym["OVE_PDRAW_VEC"] != sym["BATTLE_ARENA"] + 8
            or ove_sym["OVE_PKEY_VEC"] != sym["BATTLE_ARENA"] + 12):
        sys.exit("error: ov_end entry vectors misaligned")
    if (ovu_sym["OVU_DRAW_VEC"] != sym["BATTLE_ARENA"] + 4
            or ovu_sym["OVU_KEY_VEC"] != sym["BATTLE_ARENA"] + 8):
        sys.exit("error: ov_menu entry vectors misaligned")

    # Assemble DUNE.DAT in chronological phase order (matches block offsets above)
    if (sym["P0_TILE_BASE"] + uni["tile_p0b"] > sym["P0_OVU_BASE"]
            or sym["P0_OVU_BASE"] + ovu_blocks * 512 > 0o177000):
        sys.exit(f"error: RAM0 P0_OVU_BASE layout overflow: P0_TILE={sym['P0_TILE_BASE']:o}+"
                 f"{uni['tile_p0b']} P0_OVU={sym['P0_OVU_BASE']:o}+{ovu_blocks*512}")
    dat = (pad512(ppu_bin).ljust(ppu_blocks * 512, b"\0")
           + ovb_bin.ljust(ovb_blocks * 512, b"\0")
           + uni_tp0_pad
           + uni_win_pad
           + snd_stat_pad
           + ovu_bin.ljust(ovu_blocks * 512, b"\0")
           + ovi_bin.ljust(ovi_blocks * 512, b"\0")
           + song_pads["virgin"]
           + virgin_img_pad
           + fe_bin.ljust(fe_blocks * 512, b"\0")
           + fe_data_bin.ljust(fe_data_blocks * 512, b"\0")
           + song_pads["title"]
           + song_pads["brief"]
           + brief_bin
           + b"".join(mentat_pads)
           + camp_map_pad
           + bytes(mis_dir_bin)
           + uni_cpu_pad
           + song_pads["battle"]
           + bytes(spr_payload)
           + bytes(mis_payload_lo)
           + ovm_bin.ljust(ovm_blocks * 512, b"\0")
           + ove_bin.ljust(ove_blocks * 512, b"\0")
           + bytes(mis_payload_hi)
           + ovt_bin.ljust(ovt_blocks * 512, b"\0")
           + tut_data_pad)
    if len(dat) != dat_blocks * 512:
        sys.exit(f"error: DUNE.DAT size {len(dat)} != {dat_blocks * 512}")
    dat_path = build_dir / "DUNE.DAT"
    dat_path.write_bytes(dat)

    # 6. RT-11 volume
    from rt11fs import Volume
    vol = Volume(REPO_ROOT / "orig/RT11BASE.DSK")
    vol.put("DUNE.SAV", sav_path)
    vol.put("DUNE.DAT", dat_path)
    e = vol.find("STARTS.COM")
    startup = bytes(vol.img[e.block*512:(e.block+e.length)*512])
    startup = startup.split(b"\0")[0].rstrip(b"\r\n")
    startup = startup.replace(b"SET TT NOSCOPE", b"SET TT SCOPE")
    startup = startup.replace(b"SET USR NOSWAP", b"SET USR SWAP")
    startup = startup.replace(b"SET EXIT NOSWAP", b"SET EXIT SWAP")
    startup += b"\r\nR DUNE\r\n"
    starts_path = build_dir / "STARTS.COM"
    starts_path.write_bytes(startup)
    vol.put("STARTS.COM", starts_path)
    vol.save(str(output))
    print(f"built {output} (RT-11: DUNE.SAV {len(sav)//512} blocks, "
          f"DUNE.DAT {dat_blocks} blocks, {len(compiled)} missions + 27 briefings)")


def main(argv=None):
    ap = argparse.ArgumentParser(
        description=__doc__.split("\n", 1)[0],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("output", nargs="?", default="build/dune.dsk")
    ap.add_argument("--build-dir", default="build")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    build(args.output, args.build_dir, args.force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
