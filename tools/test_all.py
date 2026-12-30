#!/usr/bin/env python3
"""test_all.py - complete port self-test suite (`make test`).

Checks static build invariants across ALL 27 campaign missions, all 27
Mentat briefings, all 29 cartridge passwords, the universal 194-tile tiny-LZ
atlas, all 6 shared sprite packs, the 3xAY Lego Tune + SFX compiler, RT-11
image/reloc caps, and then executes tools/verify_live.py (live headless
emulator checks).
"""

import re
import struct
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BUILD_DIR = REPO_ROOT / "build"
sys.path.insert(0, str(REPO_ROOT / "tools"))

import art_bake
import artlib
import build_dune
import fe_gen
import mission_gen
import sound_gen
import sprite_gen
import symaddr
import text_gen
import tut_gen


def main():
    failures = []

    def check(ok, title, detail=""):
        mark = "ok  " if ok else "FAIL"
        tail = f"  - {detail}" if detail else ""
        print(f"  {mark}  {title}{tail}")
        if not ok:
            failures.append(title)

    print("test_all: static campaign/asset/budget invariants + live suites")

    # 1. Disk & SAV/FE/PPU/reloc caps
    dsk = BUILD_DIR / "dune.dsk"
    lst = (BUILD_DIR / "dune.lst").read_text()
    fe_lst = (BUILD_DIR / "fe.lst").read_text()
    sym = symaddr.symbols(BUILD_DIR / "dune.lst")
    uni = art_bake.bake_universal_tiles(cache_dir=BUILD_DIR)
    pp_start, pp_end = sym["PP_START"], sym["PP_END"]
    ppu_sz = pp_end - pp_start
    ppu_cap = min(15 * 512, sym["FE_OVL_END"] - sym["BATTLE_ARENA"])
    sav_sz = (BUILD_DIR / "DUNE.SAV").stat().st_size
    sav_exp = ((sym["RT_BOOT_END"] + 511) // 512) * 512
    prog_top = sym["PROG_TOP"]
    no_relocs = all(not build_dune.UNDEF_GLOBAL_RE.search((BUILD_DIR / f).read_text())
                    for f in ("dune.lst", "fe.lst", "ov_boot.lst",
                              "ov_mis.lst", "ov_end.lst", "ov_menu.lst",
                              "ov_intro.lst", "ov_tut.lst"))
    check(dsk.stat().st_size == 819200 and sav_sz == sav_exp
          and sav_sz <= 0o130000 and pp_start <= prog_top
          and ppu_sz <= ppu_cap and no_relocs,
          "RT-11 image size, HDD-safe SAV ceiling, PPU <= overlay span, zero undefined global relocs",
          f"dsk={dsk.stat().st_size}B SAV={sav_sz//512}blk({sym['RT_BOOT_END']:o}) "
          f"PP_START={pp_start:o}/{prog_top:o} PPU={ppu_sz}/{ppu_cap}B relocs={'NONE' if no_relocs else 'FOUND'}")

    # 1b. Overlay / staging / PPU bank layout guards
    ov_cap = sym["PP_START"] - sym["BATTLE_ARENA"]     # overlays end where the PPU image begins
    ov_syms = {tag: symaddr.symbols(BUILD_DIR / f"{tag}.lst")
               for tag in ("fe", "ov_boot", "ov_mis", "ov_end", "ov_menu", "ov_intro", "ov_tut")}
    fe_sz = ov_syms["fe"]["FE_END"] - sym["BATTLE_ARENA"]
    ovb_sz = ov_syms["ov_boot"]["OVB_END"] - sym["BATTLE_ARENA"]
    ovm_sz = ov_syms["ov_mis"]["OVM_END"] - sym["BATTLE_ARENA"]
    ove_sz = ov_syms["ov_end"]["OVE_END"] - sym["BATTLE_ARENA"]
    ovu_sz = ov_syms["ov_menu"]["OVU_END"] - sym["BATTLE_ARENA"]
    ovi_sz = ov_syms["ov_intro"]["OVI_END"] - sym["BATTLE_ARENA"]
    ovt_sz = ov_syms["ov_tut"]["OVT_END"] - sym["BATTLE_ARENA"]
    ppuc = (REPO_ROOT / "src/ppucomm.mac").read_text()
    ov_bank_w = int(re.search(r"OV_BANK_W\s*=\s*(\d+)\.?", ppuc, re.M).group(1))
    pf_scr_w = int(re.search(r"PF_SCR_DST\s*=\s*(\d+)\.?", ppuc, re.M).group(1))
    tc_dst_w = int(re.search(r"TC_DST\s*=\s*(\d+)\.?", ppuc, re.M).group(1))
    music_txt = (BUILD_DIR / "music.mac").read_text()
    spr_bank_cap = int(re.search(r"SND_STAT_DST\s*=\s*(\d+)\.?", music_txt, re.M).group(1))
    song_dst_w = int(re.search(r"SND_SONG_DST\s*=\s*(\d+)\.?", music_txt, re.M).group(1))
    fe_cap = min(13 * 512, ov_cap)
    ov_ok = (sym["FE_OVL_END"] == sym["BATTLE_ARENA"] + ov_cap
             and sym["TILES_UNI"] == sym["BATTLE_ARENA"] + build_dune.ARENA_SIZE
             and ppu_cap <= ov_cap and fe_sz <= fe_cap
             and 1536 + tut_gen.MAX_SEG_BYTES <= ov_cap
             and ovb_sz <= 512 and ovm_sz <= 1536 and ove_sz <= 1024
             and ovu_sz <= 1536 and ovi_sz <= 2560 and ovt_sz <= 1536
             and pf_scr_w + 112 == tc_dst_w
             and tc_dst_w + 1040 + 30 == ov_bank_w)
    check(ov_ok, "overlays fit caps; PPU staging <= overlay span; PPU bank layout exact",
          f"fe={fe_sz}/{fe_cap}B ovb={ovb_sz}/512 ovm={ovm_sz}/1536 ove={ove_sz}/1024 "
          f"ovu={ovu_sz}/1536 ovi={ovi_sz}/2560 ovt={ovt_sz}/1536 ppu={ppu_cap}/{ov_cap} "
          f"bank={pf_scr_w}+112/{tc_dst_w}+1040+30/{ov_bank_w}")

    # 1c. Phase-clustered DUNE.DAT boot->FE monotonic seek layout
    boot_chain = [
        ("PPU", sym["PPU_DAT_BLK"]), ("OVB", sym["OVB_DAT_BLK"]),
        ("TP0", sym["UNI_TP0_BLK"]), ("WIN", sym["UNI_WIN_BLK"]),
        ("SND", sym["SND_STAT_BLK"]), ("OVU", sym["OVU_DAT_BLK"]),
        ("OVI", sym["OVI_DAT_BLK"]),
        ("VIR", sym["VIRGIN_IMG_BLK"]), ("FE", sym["FE_DAT_BLK"]),
        ("FED", sym["FE_DATA_BLK"]), ("BRF", sym["BRIEF_DAT_BLK"]),
        ("MNT", sym["MENTAT0_BLK"]), ("CMP", sym["CAMP_MAP_BLK"]),
        ("DIR", sym["DIR_DAT_BLK"]), ("CPU", sym["UNI_CPU_BLK"]),
        ("OVT", sym["OVT_DAT_BLK"]), ("TUT", sym["TUT_DATA_BLK"]),
    ]
    mono_ok = all(boot_chain[i][1] < boot_chain[i + 1][1] for i in range(len(boot_chain) - 1))
    check(mono_ok, "DUNE.DAT phase-clustered boot->FE->battle blocks strictly monotonic",
          " < ".join(f"{n}@{b}" for n, b in boot_chain[:8]) + " ...")

    # 2. Universal tile atlas tiny-LZ byte-exact round-trip & RAM0 I/O ceiling
    win = uni["tiles_win"]
    res_offs = struct.unpack(f"<{uni['ntiles']}H", uni["res_off_bin"])
    lookup, _il, _tc = art_bake._get_tileset_lookup()
    rev_idx = {v: k for k, v in uni["idx_of"].items()}
    lz_bad = 0
    for i in range(1, uni["ntiles"]):
        off_b = res_offs[i] * 2
        dec = artlib.lz_decompress(win[off_b:], 256)
        ic = rev_idx[i]
        src_ic = 126 if ic == 1126 else (34 if ic == 1034 else ic)
        exp_h, _p0 = artlib.tile_bytes(lookup[str(src_ic)].tile(str(src_ic)))
        if dec != bytes(exp_h):
            lz_bad += 1
    ram0_ok = (sym["P0_TILE_BASE"] + uni["tile_p0b"] <= sym["P0_OVU_BASE"]
               and sym["P0_OVU_BASE"] + 1536 <= 0o177000)
    check(uni["ntiles"] == 194 and ram0_ok
          and len(win) <= (0o162400 - 0o133040) * 2 and lz_bad == 0,
          "universal 194-tile tiny-LZ byte-exact round-trip & RAM0 tile+ov_menu caps",
          f"ntiles={uni['ntiles']} RAM0={uni['tile_p0b']}+1536@{sym['P0_OVU_BASE']:o}/177000 gap2={len(win)}/24000B bad={lz_bad}")

    # 3. All 27 campaign missions: compile, remap, bounds, object & arena caps
    sp_groups = defaultdict(lambda: [set(), set(), False, False])
    m_bad = []
    max_u = max_s = max_r = 0
    for h_id, m_num, mname in build_dune.M4B_MISSIONS:
        mr = mission_gen.compile_mission(mname, m_num)
        rr = art_bake.remap_mission(mr["seed"], mr, uni)
        mw = rr["map_w"]
        exp_w = 32 if m_num <= 2 else 64
        nu, ns, nr = mr["nunit"], mr["nstruct"], mr["nreinf"]
        max_u = max(max_u, nu); max_s = max(max_s, ns); max_r = max(max_r, nr)
        n_reinf_hdr = struct.unpack_from("<H", mr["reinf_bin"], 0)[0]
        n_choam_hdr = struct.unpack_from("<H", mr["choam_bin"], 0)[0]
        if (mw != exp_w or nu > 32 or ns > sym["MAX_STRUCT"] or nr > 16
                or n_reinf_hdr != nr or n_choam_hdr != mr["nchoam"]
                or len(mr["yard_bin"]) > 58 or len(mr["fact_bin"]) > 70
                or len(rr["bstamp_bin"]) > 166):
            m_bad.append(f"{mname}(w={mw},u={nu},s={ns},r={nr},yb={len(mr['yard_bin'])})")
        # S6 cartridge fidelity: never offer direct HeavyFactory(4) in ConYard,
        # and Atreides(1) never gets WOR(7) or Trooper/Troopers(5/3) in factories.
        ny = struct.unpack_from("<H", mr["yard_bin"], 0)[0]
        yard_types = [mr["yard_bin"][2 + k * 4 + 2] & 0x1F for k in range(ny)]
        if 4 in yard_types:
            m_bad.append(f"{mname}:direct_HF_in_yard")
        if mr["player"] == 1 and 7 in yard_types:
            m_bad.append(f"{mname}:atr_WOR_in_yard")
        nf = struct.unpack_from("<H", mr["fact_bin"], 0)[0]
        for k in range(nf):
            w0 = struct.unpack_from("<H", mr["fact_bin"], 2 + k * 4)[0]
            ft, ut = w0 & 0xF, (w0 >> 4) & 0x1F
            if mr["player"] == 1 and (ft == 7 or ut in (3, 5)):
                m_bad.append(f"{mname}:atr_WOR_unit({ft},{ut})")
        bb = rr["bstamp_bin"]
        nb = struct.unpack_from("<H", bb, 0)[0]
        bp = 2; btypes = []
        for _ in range(nb):
            t_, n_ = bb[bp], bb[bp + 1]; bp += 2
            btypes.append(t_); bp += n_ * 2
        if m_num >= 4 and 4 not in btypes:
            m_bad.append(f"{mname}:HF_bstamp_missing")
        if mname == "SCENO004" and 7 not in btypes:
            m_bad.append("SCENO004:WOR bstamp missing")
        # Check every spawned object coordinate is in bounds [0..mw-1] & max 2 Sandworms (MD slots 22-23)
        w_cnt = 0
        for k in range(mr["nobj"]):
            ty_, _ho, _hp, x, y, _fa = struct.unpack_from("<6H", mr["objs_bin"], k * 12)
            if ty_ == 25:
                w_cnt += 1
            if not (0 <= x < mw and 0 <= y < mw):
                m_bad.append(f"{mname}:obj{k}@({x},{y})")
        if w_cnt > 2 or (mname == "SCENH006" and w_cnt != 2):
            m_bad.append(f"{mname}:worms={w_cnt}")
        # Unlisted & enemy houses must default to Computer brain (1); only player is Human (0)
        for hi in range(6):
            _cr, _qu, _mu, br = struct.unpack_from("<4H", mr["houses_bin"], hi * 8)
            exp_br = 0 if hi == mr["player"] else 1
            if br != exp_br:
                m_bad.append(f"{mname}:h{hi}_brain={br}!=exp({exp_br})")
        pl, en = mr["player"], mr["enemy"]
        pl_ln = sprite_gen.HOUSE_LINE[pl]
        en_ln = sprite_gen.HOUSE_LINE[en]
        if en_ln == pl_ln:
            en_ln = 1 if pl_ln == 0 else 0
        skey = (pl, en_ln)
        sp_groups[skey][0].update(mr["pl_units"])
        sp_groups[skey][1].update(mr["en_units"])
        if m_num >= 3:
            sp_groups[skey][2] = True
        if 12 in mr["pl_units"] or 12 in mr["en_units"]:
            sp_groups[skey][3] = True
    check(len(m_bad) == 0 and sym["MAX_STRUCT"] == 73,
          "all 27 campaign missions (H/A/O x M1..9) compile, remap & fit caps",
          f"27/27 ok, max(u={max_u}/32, s={max_s}/{sym['MAX_STRUCT']}, reinf={max_r}/16)" if not m_bad else ", ".join(m_bad[:5]))

    # 4. All 6 shared sprite packs fit PPU bank, gap2 & SPR_POOL cap
    pool_cap = dict(build_dune.ARENA_FIELDS)["SPR_POOL"]
    stat_cap_b = sound_gen.SS_SH_RAM                     # 288 B (<=270 B tables + 18 B PSH_TABS)
    song_cap_b = (pf_scr_w - song_dst_w) * 2
    en_line_to_house = {0: 0, 1: 1, 3: 2}
    sp_bad = []
    max_p0w = max_cpu = max_pool = max_idx = 0

    def descs_ok(blob, cpu_len, p0_len, mask_base):
        if len(blob) % 10:
            return False
        for off in range(0, len(blob), 10):
            mo, do, po, cf, rows, dx, dy = struct.unpack_from("<HHHBBbb", blob, off)
            cols = cf & 0x3F
            cells = cols * rows
            if (cols == 0 or rows == 0 or cells > 128 or (mo & 1) or (do & 1)
                    or (po & 1) or do + cells * 2 > mask_base
                    or mo < mask_base
                    or mo + 2 * ((cells + 1) // 2) > cpu_len
                    or po + cells * 2 > p0_len):
                return False
        return True

    for skey, (pu, eu, rk, sn) in sorted(sp_groups.items()):
        pl, en_ln = skey
        sr = sprite_gen.build_sprites(0, pl, en_line_to_house[en_ln],
                                      sorted(pu), sorted(eu),
                                      need_rockets=rk, need_sonic=sn)
        p0w = len(sr["p0"]) // 2
        max_p0w = max(max_p0w, p0w)
        max_cpu = max(max_cpu, len(sr["cpu"]))
        max_pool = max(max_pool, len(sr["pool_bin"]))
        max_idx = max(max_idx, len(sr["idx_bin"]))
        desc_blobs = [sr[k] for k in ("pool_bin", "cur_bin", "fx_bin",
                                      "knob_bin", "place_bin", "harv_fx_bin",
                                      "ready_bin")]
        if (p0w > spr_bank_cap or len(sr["cpu"]) > 12800
                or len(sr["pool_bin"]) > pool_cap or len(sr["idx_bin"]) > 200
                or len(sr["type_bin"]) > 28 or len(sr["house_bin"]) > 8
                or any(not descs_ok(b, len(sr["cpu"]), len(sr["p0"]),
                                    sr["mask_base"]) for b in desc_blobs)):
            sp_bad.append(f"{skey}(p0w={p0w},cpu={len(sr['cpu'])},pool={len(sr['pool_bin'])},idx={len(sr['idx_bin'])})")
    check(len(sp_groups) == 6 and not sp_bad,
          "all 6 shared sprite packs fit PPU bank, gap2 & SPR_POOL + valid descriptors",
          f"max(p0={max_p0w}/{spr_bank_cap}w, gap2={max_cpu}/12800B, pool={max_pool}/{pool_cap}B, idx={max_idx}/200B)")

    # 5. All 27 briefings, 29 passwords, 3-plane FE art & baked VERSION string
    brief_raw = (BUILD_DIR / "briefings.bin").read_bytes()
    br_ok = len(brief_raw) == 27 * 512
    br_nonempty = sum(1 for k in range(27)
                      if brief_raw[k * 512:k * 512 + 4] != b"\0\0\0\0")
    fe_data = (BUILD_DIR / "fe_data.bin").read_bytes()
    pw_tab = fe_data[-29 * 12:]
    pw_names = {pw_tab[i * 12:i * 12 + 10].rstrip(b"\0").decode("ascii", "ignore")
                for i in range(29)}
    ver = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip().upper()
    fe_mac = (BUILD_DIR / "fe_data.mac").read_text(encoding="utf-8")
    ver_ok = bool(ver) and f"FE_VER_STR:\t.ASCIZ\t/{ver}/" in fe_mac
    vi_sz = (BUILD_DIR / "virgin_img.bin").stat().st_size
    mt_szs = [(BUILD_DIR / f"mentat_{h}.bin").stat().st_size for h in range(3)]
    cm_sz = (BUILD_DIR / "camp_map.bin").stat().st_size
    art3_ok = vi_sz > 1000 and all(s > 1000 for s in mt_szs) and cm_sz > 1024
    check(br_ok and br_nonempty == 27 and "SPLURGEOLA" in pw_names
          and "DUNERUNNER" in pw_names and ver_ok and art3_ok,
          "all 27 briefings, 29 passwords, Virgin/Mentat/Campaign 3-plane art & VERSION",
          f"briefings={br_nonempty}/27 passwords={len(pw_names)}/29 ver={ver} "
          f"virgin={vi_sz}B mentats={mt_szs} camp={cm_sz}B")

    # 6. M5 PPU-resident 3xAY sound: snd_static.bin + 4 streamed songs at 1.7734 MHz
    sb = (BUILD_DIR / "snd_static.bin").read_bytes()
    oct1 = struct.unpack_from("<12H", sb, 0)
    a4_from_oct1 = oct1[9] >> 3  # 2015 >> 3 = 251 (~441.6 Hz, within 0.4% of 440 Hz)
    songs_spec = [("title", 143, 20), ("brief", 187, 28),
                  ("battle", 204, 32), ("virgin", 204, 24)]
    songs_ok = True
    songs_desc = []
    for slug, exp_t, exp_b in songs_spec:
        raw = (BUILD_DIR / f"song_{slug}.bin").read_bytes()
        tmp, nb, oo, po, pa = struct.unpack_from("<5H", raw, 0)
        if not (len(raw) <= song_cap_b and len(raw) % 2 == 0 and tmp == exp_t and nb == exp_b
                and oo == 10 and po > oo and pa > po):
            songs_ok = False
        songs_desc.append(f"{slug}={len(raw)}B(t={tmp},b={nb})")
    check(len(sb) <= stat_cap_b and oct1[0] == 3389 and oct1[9] == 2015
          and 250 <= a4_from_oct1 <= 253 and songs_ok,
          "M5 PPU snd_static.bin + 4 songs (Title/Brief/Battle/Virgin) valid at 1.7734 MHz",
          f"static={len(sb)}/{stat_cap_b}B C1={oct1[0]} A1={oct1[9]} A4={a4_from_oct1} " + " ".join(songs_desc))

    # 7. Tutorial overlay & 8-colour disk stream (6 continuous native-art LZ scenes)
    tut_raw = (BUILD_DIR / "tut_data.bin").read_bytes()
    tut_dir_txt = (BUILD_DIR / "tut_dir.mac").read_text(encoding="utf-8")
    tut_nseg = int(re.search(r"TUT_NSEG\s*=\s*(\d+)\.", tut_dir_txt).group(1))
    tut_blks = int(re.search(r"TUT_DATA_BLKS\s*=\s*(\d+)\.", tut_dir_txt).group(1))
    seg_rows = [int(m.group(1))
                for m in re.finditer(r"\.WORD\s+(\d+)\.,TUT_T\d+", tut_dir_txt)]

    def _lz_span(buf, pos):
        out = bytearray()
        ring = bytearray(tut_gen.LZ_WINDOW)
        rpos = 0
        mask = tut_gen.LZ_WINDOW - 1
        while True:
            tok = buf[pos]; pos += 1
            if tok == 0:
                return bytes(out), pos
            if tok < 0x80:
                for _ in range(tok):
                    b = buf[pos]; pos += 1
                    out.append(b); ring[rpos] = b; rpos = (rpos + 1) & mask
            else:
                ml = (tok & 0x3F) + 3
                if tok < 0xC0:
                    dist = buf[pos] + 1; pos += 1
                else:
                    dist = int.from_bytes(buf[pos:pos + 2], "little") + 1; pos += 2
                for _ in range(ml):
                    b = ring[(rpos - dist) & mask]
                    out.append(b); ring[rpos] = b; rpos = (rpos + 1) & mask

    tut_lz_ok = (len(seg_rows) == 6 and tut_blks == len(tut_raw) // 512)
    max_bc = 0
    pos = 0
    for bc_bytes in seg_rows:
        max_bc = max(max_bc, bc_bytes)
        if bc_bytes > tut_gen.MAX_SEG_BYTES:
            tut_lz_ok = False
            break
        p12, pos1 = _lz_span(tut_raw, pos)
        p0, pos2 = _lz_span(tut_raw, pos1)
        if pos2 + bc_bytes > len(tut_raw):
            tut_lz_ok = False
            break
        bc_dec, pos3 = _lz_span(tut_raw, pos2)
        if (len(p12) == 0 or len(p12) % 16 != 0 or len(p12) > tut_gen.MAX_CELLS * 16
                or len(p0) * 2 != len(p12) or len(bc_dec) == 0
                or pos3 != pos2 + bc_bytes):
            tut_lz_ok = False
            break
        pos = pos3
    if not (0 <= len(tut_raw) - pos < 512):
        tut_lz_ok = False
    tut_blk_end = sym["TUT_DATA_BLK"] + len(tut_raw) // 512
    check(tut_nseg == 6 and len(seg_rows) == 6
          and len(tut_raw) % 512 == 0 and tut_lz_ok
          and tut_blk_end == sym["DAT_BLOCKS_GEN"],
          "Tutorial overlay (ov_tut.bin) + 6 continuous native-art LZ scenes fit caps & DUNE.DAT",
          f"ovt={ovt_sz}/1536B tut={len(tut_raw)//512}blk segs={tut_nseg} max_seg={max_bc}/{tut_gen.MAX_SEG_BYTES}B")

    # 8. Build tool & model regressions (symaddr, rt11fs, savlink, lint_mac, sound_gen, tut_gen, fe_gen, text_gen, sprite_gen, host models)
    import lint_mac, rt11fs, savlink, s3_model, s4_model, s6_model, s7_model, tempfile as _tf

    def _raises(exc, fn, *a, **kw):
        try:
            fn(*a, **kw)
            return False
        except exc:
            return True

    mcall_ok = ("RT_REPORT" in sym and "RT_OPEN_DEV" in sym
                and sym["RT_REPORT"] >= 0o1000 and sym["RT_OPEN_DEV"] >= sym["BATTLE_ARENA"]
                and not any(k[0].isdigit() for k in sym))
    undef_re_ok = (
        build_dune.UNDEF_GLOBAL_RE.search("   10 001000 012700  000000G \tMOV #FOO,R0") is not None
        and build_dune.UNDEF_GLOBAL_RE.search("      001004    000G         \t.BYTE BAR") is not None
        and build_dune.UNDEF_GLOBAL_RE.search("   10 001000 012700  000001  \tMOV #1,R0 ; 100G comment") is None
        and build_dune.UNDEF_GLOBAL_RE.search("   10 001000 012767  000001  000002' \t100G: MOV #1,X") is None
    )
    rtfs_ok = False
    with _tf.TemporaryDirectory(prefix="rtfs_chk_") as _td:
        td_p = Path(_td)
        # symaddr: leading '_' accepted; unresolved pending before '.=' / '. =' or EOF raises ValueError
        lst_ok_p = td_p / "ok.lst"
        lst_ok_p.write_text("   1 001000 000240          _UND:   NOP\n   2 000012                  _EQ = 12\n")
        lst_eq_p = td_p / "loc.lst"
        lst_eq_p.write_text("   1                        PEND:\n   2 002000                  . = 2000\n")
        lst_eof_p = td_p / "eof.lst"
        lst_eof_p.write_text("   1                        PEND:\n")
        sa_r4_ok = (symaddr.symbols(lst_ok_p) == {"_UND": 0o1000, "_EQ": 0o12}
                    and _raises(ValueError, symaddr.symbols, lst_eq_p)
                    and _raises(ValueError, symaddr.symbols, lst_eof_p))

        v = rt11fs.Volume(REPO_ROOT / "orig/RT11BASE.DSK")
        # Build a 72-real-entry + 2-byte E_EOS segment and verify round-trip
        hdr = [1, 0, 1, 0, 10]
        ents = []
        for idx in range(72):
            e = rt11fs.Entry()
            e.status = rt11fs.E_PERM if idx < 71 else rt11fs.E_MPTY
            e.n1, e.n2, e.ext = rt11fs.split_name(f"F{idx:05d}.DAT")
            e.length, e.jc, e.date, e.extra = 1, 0, 0, b""
            ents.append(e)
        eos = rt11fs.Entry()
        eos.status, eos.n1, eos.n2, eos.ext, eos.length, eos.jc, eos.date, eos.extra = (
            rt11fs.E_EOS, 0, 0, 0, 0, 0, 0, b"")
        ents.append(eos)
        v.write_segment(1, hdr, ents)
        _, rd = v.read_dir()
        # put() splitting a full 72-entry segment must fail & roll back cleanly
        ents[-2].length = 4
        v.write_segment(1, hdr, ents)
        before_dir = bytes(v.img[v.seg_off(1):v.seg_off(1) + 1024])
        f_tmp = td_p / "a.bin"; f_tmp.write_bytes(b"x" * 512)
        rolled_back = (_raises(SystemExit, v.put, "OVERFL.BIN", f_tmp)
                       and bytes(v.img[v.seg_off(1):v.seg_off(1) + 1024]) == before_dir)
        # Exact-fit put() into the 4-block empty on a full 72-entry segment succeeds (0 extra slot!)
        f_exact = td_p / "exact.bin"; f_exact.write_bytes(b"y" * (4 * 512))
        v.put("EXACT.BIN", f_exact)
        exact_ok = v.find("EXACT.BIN") is not None
        # Reject multi-dot, embedded space, <2-block image, missing E_EOS, cyclic chain & OOB get()
        bad_dot = _raises(SystemExit, rt11fs.split_name, "A.B.C")
        bad_spc = _raises(SystemExit, rt11fs.split_name, "A B.DAT")
        tiny_img = td_p / "tiny.dsk"; tiny_img.write_bytes(b"\0" * 512)
        bad_tiny = _raises(SystemExit, rt11fs.Volume, tiny_img)
        # OOB get()
        oob_e = rt11fs.Entry()
        oob_e.status, oob_e.n1, oob_e.n2, oob_e.ext = rt11fs.E_PERM, *rt11fs.split_name("OOB.BIN")
        oob_e.length, oob_e.jc, oob_e.date, oob_e.extra = v.nblocks + 5, 0, 0, b""
        v.write_segment(1, hdr, [oob_e, eos])
        bad_oob = _raises(SystemExit, v.get, "OOB.BIN", td_p / "oob.out")
        # Missing E_EOS
        v.write_segment(1, hdr, [oob_e])
        bad_noeos = _raises(SystemExit, v.read_dir)
        # Self-cycle seg 1 -> seg 1
        v.write_segment(1, [2, 1, 1, 0, 10], ents)
        bad_cyc = _raises(SystemExit, v.read_dir)
        rtfs_ok = (len(rd) == 73 and (rd[-1].status & rt11fs.E_EOS) != 0
                   and rolled_back and exact_ok and bad_dot and bad_spc
                   and bad_tiny and bad_oob and bad_noeos and bad_cyc)

        # savlink: odd transfer, RLD .LIMIT, non-.ASECT PSECT, global GSD, RLD7 non-.ASECT, RLD OOB, missing ENDMOD
        def mk_obj(rec_type, payload):
            rec = bytearray([1, 0]) + struct.pack("<H", 6 + len(payload)) + bytes([rec_type, 0]) + payload
            rec.append((-sum(rec)) & 0xFF)
            return bytes(rec)
        ABS = savlink.RAD50_ABS
        BADP = struct.pack("<HH", 0o003101, 0o000000)  # non-.ASECT PSECT name
        good_gsd = mk_obj(savlink.T_GSD, ABS + bytes([8, 3]) + struct.pack("<H", 0o1000))
        good_txt = mk_obj(savlink.T_TXT, struct.pack("<H", 0o1000) + b"\0\0\0\0")
        end_rec = mk_obj(savlink.T_ENDMOD, b"")

        def sav_rej(name, blob):
            p = td_p / f"{name}.obj"; p.write_bytes(blob)
            return _raises(SystemExit, savlink.link, str(p), str(td_p / f"{name}.sav"), quiet=True)

        savlink_ok = (
            sav_rej("odd", mk_obj(savlink.T_GSD, ABS + bytes([8, 3, 1, 0])) + good_txt + end_rec)
            and sav_rej("lim", good_gsd + good_txt + mk_obj(savlink.T_RLD, bytes([9, 4])) + end_rec)
            and sav_rej("psect", good_gsd + mk_obj(savlink.T_GSD, BADP + bytes([0, 5, 4, 0])) + good_txt + end_rec)
            and sav_rej("glob", good_gsd + mk_obj(savlink.T_GSD, BADP + bytes([0, 4, 0, 0])) + good_txt + end_rec)
            and sav_rej("rld7", good_gsd + good_txt + mk_obj(savlink.T_RLD, bytes([7, 0]) + BADP + b"\0\0") + end_rec)
            and sav_rej("rld_oob", good_gsd + good_txt + mk_obj(savlink.T_RLD, bytes([1, 8, 0, 2])) + end_rec)
            and sav_rej("rld_lo", good_gsd + good_txt + mk_obj(savlink.T_RLD, bytes([1, 2, 0, 2])) + end_rec)
            and sav_rej("noend", good_gsd + good_txt)
        )
        # Standalone sprite_gen CLI works with default --bank0=0 (no tiles.mac needed)
        spr_dir = td_p / "spr_cli"
        spr_cli_ok = (sprite_gen.main(["--out-dir", str(spr_dir)]) == 0
                      and (spr_dir / "sprites.bin").exists())
        # Round-6 artlib.read_atlas_txt validates malformed transparent lines (missing '=' / bad hex length)
        at_noeq = td_p / "bad_noeq.txt"; at_noeq.write_text("transparent FF00FF\n")
        at_badhex = td_p / "bad_hex.txt"; at_badhex.write_text("transparent=#1234\n")
        artlib_ok = (_raises(ValueError, artlib.read_atlas_txt, at_noeq)
                     and _raises(ValueError, artlib.read_atlas_txt, at_badhex))
        # lint_mac: synthetic rule checks, (PC)+ / width / src-reg guards, suppression & zero issues on build/*.lst
        syn_lst = td_p / "syn.lst"
        syn_lst.write_text(
            "      1 001000 004767  001010'         \tCALL\tFOO\n"
            "      2 001004 000207                  \tRETURN\n"
            "      3 001010 012700                  \tMOV\t(PC)+,R0\n"
            "      4 001012 000000                  \t.WORD\t0\n"
            "      5 001014 012700  000000          \tMOV\t#0,R0\n"
            "      6 001020 112201                  \tMOVB\t(R2)+,R1\n"
            "      7 001022 042701  177400          \tBIC\t#177400,R1\n"
            "      8 001026 112101                  \tMOVB\t(R1)+,R1\n"
            "      9 001030 042701  177400          \tBIC\t#177400,R1\n"
            "     10 001034 105200                  \tINCB\tR0\n"
            "     11 001036 005700                  \tTST\tR0\n"
            "     12 001040 000167  001010'         \tJMP\tFOO ; lint-ok: R03\n"
            "     13 001044 074101                  \tXOR\tR1,R1\n"
        )
        syn_rules = [it.rule for it in lint_mac.lint_file(syn_lst)]
        dune_lint_cnt = sum(len(lint_mac.lint_file(BUILD_DIR / fn))
                            for fn in lint_mac.DEFAULT_LISTINGS)
        lint_ok = (len(lint_mac.RULES) == 41
                   and syn_rules == ["R01", "R19", "R27", "R36"]
                   and dune_lint_cnt == 0)

    # SCENH009 includes Sardaukar Infantry (2) & enemy Thopter (1) in en_units (H7..9, not M6);
    # cmb.bin zeroes spawnChance for Devastator(11)/wheeled(13..15) & keeps tracked/harv > 0;
    # camp_map.bin Block 1 arrows exclude black 3D shadow pixels; tut_gen.lz_pack optimal DP round-trips.
    h9 = mission_gen.compile_mission("SCENH009", 9)
    h7 = mission_gen.compile_mission("SCENH007", 7)
    h6 = mission_gen.compile_mission("SCENH006", 6)
    h9_inf_ok = (2 in h9["en_units"] and 4 in h9["en_units"]
                 and 1 in h7["en_units"] and 1 in h9["en_units"]
                 and 1 not in h6["en_units"])
    cmb_raw = (BUILD_DIR / "cmb.bin").read_bytes()
    spawn_ok = (all(cmb_raw[t * 12 + 5] == 0 for t in (11, 13, 14, 15))
                and all(cmb_raw[t * 12 + 5] > 0 for t in (7, 8, 9, 10, 12, 16, 17)))
    from PIL import Image as _PILImage
    camp_raw = (BUILD_DIR / "camp_map.bin").read_bytes()
    arr_blk = camp_raw[512:1024]
    arr_shadow_ok = True
    shadow_seen = 0
    for ai, anm in enumerate(("up", "right", "down", "left")):
        aim = _PILImage.open(REPO_ROOT / f"src/res/art/ui/campaign_arrow_{anm}.png").convert("RGBA")
        aim = aim.resize((14, 14), _PILImage.NEAREST)
        canvas = _PILImage.new("RGBA", (16, 16), (0, 0, 0, 0))
        canvas.alpha_composite(aim, (1, 1))
        apx = canvas.load()
        for y in range(16):
            for col in range(2):
                _mw, p12 = struct.unpack_from("<HH", arr_blk, ai * 128 + (y * 2 + col) * 4)
                p1, p2 = p12 & 0xFF, p12 >> 8
                for b in range(8):
                    r_, g_, b_, a_ = apx[col * 8 + b, y]
                    if a_ >= 128 and max(r_, g_, b_) < 32:
                        shadow_seen += 1
                        if ((p1 | p2) >> b) & 1:
                            arr_shadow_ok = False
    arr_shadow_ok = arr_shadow_ok and shadow_seen > 0
    lz_sample = (b"DUNE2" * 60) + bytes(range(256)) + (b"\xAA\x55\x00\xFF" * 40) + b"END"
    lz_dec, lz_pos = _lz_span(tut_gen.lz_pack(lz_sample), 0)
    tut_lz_dp_ok = (lz_dec == lz_sample and lz_pos == len(tut_gen.lz_pack(lz_sample)))
    snd_cap_ok = (sound_gen.STAT_CODE_CAP == 270 and sound_gen.SS_SH_RAM == 288
                  and sound_gen.SND_SONG_DST == 4898
                  and (song_dst_w - spr_bank_cap) * 2 >= sound_gen.SS_SFXCH_RAM + 30
                  and len(sb) == 288 and "SS_SFXCH =" not in music_txt)
    # tut_gen dynamic SFX_*, >38-char & undrawn-glyph rejection, arrow targets
    sfx_map = {nm: i for i, (nm, _ch, _st) in enumerate(sound_gen.build_sfx_scripts(sound_gen.DEFAULT_CLOCK))}
    tut_r4_ok = (tut_gen.MAP_PIC0[2][7] == 127 and tut_gen.MAP_PIC0[5][6] == 143
                 and tut_gen.SFX_CLICK == sfx_map["CLICK"]
                 and tut_gen.SFX_EXPLODE == sfx_map["EXPLODE"]
                 and _raises(SystemExit, tut_gen.encode_text_lines, "A" * 39)
                 and _raises(SystemExit, tut_gen.encode_text_lines, "BAD@CHAR"))
    # fe_gen & text_gen direct validation of invalid VERSION / undrawn font8.txt chars
    fe_txt_ok = (_raises(SystemExit, fe_gen.validate_version_str, "V0_8_5")
                 and _raises(SystemExit, fe_gen.validate_version_str, "V0@8")
                 and _raises(SystemExit, fe_gen.encode_cyr_string, "BAD@CHAR")
                 and _raises(SystemExit, fe_gen.clean_wrap, "BAD#CHAR")
                 and _raises(SystemExit, text_gen.encode, "BAD@CHAR", "t", 90)
                 and text_gen.encode("OK 123", "t", 90) == [79, 75, 32, 49, 50, 51])
    # Host models: s3 order() + 64-stride auto-detect; s4 Guard stays 3; s6 Slab4 + 4-tuple predict_build; s7 | 128
    u_m = s3_model.Unit(0, 0, 0, 1, 100, 4, 100, 100)
    u_m.route, u_m.routei = [2, 2], 1
    u_m.order(5, 5)
    s3_64 = s3_model.path_find(0, 2, 1, bytes([0] * 4096), [1], [0, 128] * 15 * 4, set())
    s3_ok = (u_m.route == [] and u_m.routei == 0 and s3_64 == [2, 2])
    g_s4 = {0: s4_model.Gun(0, 4 * 256, 4 * 256, 64, 20, 1, 3),
            1: s4_model.Gun(1, 5 * 256, 4 * 256, 192, 20, 2, 7)}
    s4_model.simulate(g_s4, 10, cb_phase=4, mv_phase=0)
    s4_ok = (g_s4[0].action == 3)
    s6_ok = (s6_model.pick_item(0, [(16, 1 << 18, 10, 0)]) == -1
             and s6_model.pick_item(1 << 18, [(16, 1 << 18, 10, 1)], yard_upg=0) == -1
             and s6_model.pick_item(1 << 18, [(16, 1 << 18, 10, 1)], yard_upg=1) == 0)
    # 4-tuple yard item in predict_build
    _cmb_p = (BUILD_DIR / "cmb.bin").read_bytes()
    _pb4 = s6_model.predict_build(bytes([0] * 1024), [4], [(9, 0, 10, 0)], {9: [(0, 1)]},
                                  _cmb_p, 27 * 12, 0, 1000, 4, 4, anchor=4 * 32 + 5)
    s6_ok = s6_ok and (_pb4 is not None and _pb4["type"] == 9)
    # Disconnected Slab4 Pass-1: struct at (-1,-1) touches ONLY (0,0), which is concrete/blocked!
    g4 = [0] * 16
    g4[0] = 1  # concrete (blocked for Slab4) at (0,0); (1,0)/(0,1)/(1,1) are rock (idx 0)
    s6_sl4_ok = (s6_model.eval_place(g4, [4, 10], 2, 2, 0, 0,
                                     structs=[(-1, -1, 1, 1, 1)], player_house=1,
                                     map_w=4, pl_type=1) == (False, 0))
    s7_ok = s7_model.areaguard_in_leash(3 * 256 + 128, 3 * 256 + 128, 3 * 64 + 3, 0)
    check(mcall_ok and sa_r4_ok and undef_re_ok and rtfs_ok and savlink_ok and spr_cli_ok
          and artlib_ok and lint_ok and h9_inf_ok and spawn_ok and arr_shadow_ok and tut_lz_dp_ok
          and snd_cap_ok and tut_r4_ok and fe_txt_ok
          and s3_ok and s4_ok and s6_ok and s6_sl4_ok and s7_ok,
          "Build tools & models: symaddr, UNDEF_GLOBAL_RE, rt11fs, savlink, artlib, lint_mac, sound/tut/fe/text/sprite_gen, s3/s4/s6/s7",
          f"sa=({mcall_ok},{sa_r4_ok},{undef_re_ok}) rtfs={rtfs_ok} sav={savlink_ok} spr={spr_cli_ok} "
          f"art={artlib_ok} lint={lint_ok}(0/8) h9={h9_inf_ok} sp={spawn_ok} arr={arr_shadow_ok}({shadow_seen}px) lz={tut_lz_dp_ok} "
          f"snd={snd_cap_ok} tut={tut_r4_ok} fe={fe_txt_ok} mod=({s3_ok},{s4_ok},{s6_ok},{s6_sl4_ok},{s7_ok})")

    if failures:
        print(f"STATIC FAILED: {len(failures)}: {', '.join(failures)}")
        return 1

    print("\n--- running test_emu.py + verify_build.py + verify_battle.py in parallel ---", flush=True)
    suites = [
        ("test_emu.py",      "unified emulator & debugger self-test (test_emu.py)"),
        ("verify_build.py",  "live headless build/gameplay verification (verify_build.py)"),
        ("verify_battle.py", "live battle-rule & regression verification (verify_battle.py)"),
    ]
    procs = [(name, title, subprocess.Popen(
        [sys.executable, str(REPO_ROOT / "tools" / name)],
        cwd=REPO_ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT))
        for name, title in suites]
    bad = []
    for name, _title, p in procs:
        out, _ = p.communicate()
        print(out, end="", flush=True)
        if p.returncode != 0:
            bad.append(name)
    if bad:
        print(f"LIVE FAILED: {', '.join(bad)}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
