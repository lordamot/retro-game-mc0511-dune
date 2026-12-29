#!/usr/bin/env python3
"""mission_gen.py - compile a cartridge mission (SCEN*.txt) to machine data.

Parses the tagged mission text (BASIC/MAP/HOUSE/UNIT/STRUCT/GEN/REINF/CHOAM),
maps type and house names to their table indices, and returns structured
mission data for tools/build_dune.py (which remaps icons via art_bake onto
the universal 194-tile atlas and packs all 27 missions into DUNE.DAT).

When run standalone, also emits the 32-stride remapped legacy compatibility
blobs (build/mission01.bin + build/structicons.txt) used by host models.

Squares in SCEN*.txt are native 64-stride (y*64+x).

Usage:
    python3 tools/mission_gen.py [--mission SCENA001] [--out-dir build]
"""

import argparse
import functools
import re
import struct
from pathlib import Path

from data_gen import num

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "src/res/data"
ART = ROOT / "src/res/art"


@functools.lru_cache(maxsize=None)
def struct_art():
    """type -> (layout offsets in the 64-grid, built icon numbers)."""
    text = (ART / "structanims.txt").read_text()
    layouts = {}
    for m in re.finditer(r"^\s*(\d+)\s+\S+\s+\d+\s+squares:\s+([\d ]+)",
                         text, re.M):
        layouts[int(m.group(1))] = tuple(int(v) for v in m.group(2).split())
    types = {}
    for m in re.finditer(
            r"^\s*(\d+)\s+[^:]+:\s+layout\s+(\d+)[^\n]*\n"
            r"\s*built:\s+([\$0-9A-Fa-f ]+)", text, re.M):
        t, lay = int(m.group(1)), int(m.group(2))
        icons = tuple(int(v.lstrip("$"), 16) for v in m.group(3).split())
        types[t] = (layouts[lay], icons)
    return types

# cartridge headings (0..224, 256ths of a turn), not octants
FACING = {"N": 0, "NE": 32, "E": 64, "SE": 96, "S": 128, "SW": 160, "W": 192, "NW": 224}


@functools.lru_cache(maxsize=None)
def idents(path):
    """record N IDENT -> {IDENT: N}."""
    out = {}
    for line in Path(path).read_text().splitlines():
        m = re.match(r"record\s+(\d+)\s+(\S+)", line)
        if m:
            out[m.group(2)] = int(m.group(1))
    return out


@functools.lru_cache(maxsize=None)
def struct_fields(path):
    """type -> {field: value} from the record blocks (raw text values)."""
    out, cur = {}, None
    for raw in Path(path).read_text().splitlines():
        line = raw.split(";", 1)[0].strip()
        m = re.match(r"record\s+(\d+)\s+\S+", line)
        if m:
            cur = int(m.group(1))
            out[cur] = {}
            continue
        if cur is not None and "=" in line:
            k, v = line.split("=", 1)
            out[cur][k.strip()] = v.strip()
    return out


# Construction Yard buildable structures per campaign & house (S6-production.md)
# Mega Drive cartridge never offers 1x1 Slab (upgradeLevelRequired=9); 2x2 Slab4
# is always offered from Mission 1 onwards ($00FFC8).
def yard_types_for(mission_num, player_house):
    if mission_num <= 1:
        return ["Windtrap", "Refinery", "Slab4"]
    out = ["Windtrap", "Refinery", "Outpost"]
    if player_house == 0:  # Harkonnen: WOR (no Barracks)
        out.append("WOR")
    else:
        out.append("Barracks")
    out.append("Silo")
    if mission_num >= 3 or player_house != 0:
        out.append("LightFactory")
    if mission_num >= 5:
        out.append("HiTech")
        out.append("Turret")
    if mission_num >= 6:
        out.append("RTurret")
    if mission_num >= 5:  # B3-7 S6: Repair unlocked at M5 (c>=4)
        out.append("Repair")
    if mission_num >= 8:
        out.append("Palace")
    out.append("Slab4")
    if mission_num >= 4:
        out.append("Wall")
    if mission_num >= 6:
        out.append("Starport")
    return out


def factory_items_for(mission_num, player_house):
    """(factory_name, unit_name) pairs buildable in this mission."""
    if mission_num <= 1:
        return []
    out = []
    if player_house == 0:
        out += [("WOR", "Trooper"), ("WOR", "Troopers")]
    else:
        out += [("Barracks", "Soldier"), ("Barracks", "Infantry")]
        if player_house == 2 and mission_num >= 4:
            # B3-6 S6: morphed Ordos Barracks->WOR retains Soldier + Infantry (lvl 0)
            out += [("WOR", "Soldier"), ("WOR", "Infantry"),
                    ("WOR", "Trooper"), ("WOR", "Troopers")]
    if player_house == 1:
        out.append(("LightFactory", "Trike"))
    elif player_house == 2:
        out.append(("LightFactory", "RaiderTrike"))
    if mission_num >= 3:
        out.append(("LightFactory", "Quad"))
    if mission_num >= 4:
        # B3-6/B3-7 S6: HeavyFactory retains Tank first (item 0), adds MCV at M4+,
        # and retains LF units (Trike/RaiderTrike/Quad) after LF->HF morph!
        out += [("HeavyFactory", "Tank"), ("HeavyFactory", "Harvester"),
                ("HeavyFactory", "MCV")]
        if player_house == 1:
            out.append(("HeavyFactory", "Trike"))
        elif player_house == 2:
            out.append(("HeavyFactory", "RaiderTrike"))
        out.append(("HeavyFactory", "Quad"))
    if mission_num >= 5:
        if player_house != 2:
            out.append(("HeavyFactory", "Launcher"))
        out.append(("HiTech", "Carryall"))
    if mission_num >= 6:
        out.append(("HeavyFactory", "SiegeTank"))
    if mission_num >= 7:
        if player_house != 0:
            out.append(("HiTech", "Thopter"))
        # B3-7 S6: special tanks unlocked at M7+ (c>=6, requires HiTech)
        if player_house == 0:
            out.append(("HeavyFactory", "Devastator"))
        elif player_house == 1:
            out.append(("HeavyFactory", "SonicTank"))
        else:
            out.append(("HeavyFactory", "Deviator"))
    return out


GEN_ICONS = {"Slab": 126, "Wall": 34}
# Non-player GEN slabs/walls use distinct universal tile slots so CHECK_TOUCH
# can tell enemy concrete/walls from the player's own (owner bit encoded in
# the tile index itself; both variants share the same art/landscape).
GEN_ICONS_ENEMY = {"Slab": 1126, "Wall": 1034}
BLOOM_ICON = 208
REINF_LOC = {"North": 0, "East": 1, "South": 2, "West": 3,
             "Homebase": 4, "Enemybase": 5}


def compile_mission(mission_name, mission_num=1):
    """Compile one SCEN*.txt -> structured dict for art_bake + build_dune."""
    units = idents(DATA / "units.txt")
    structs = idents(DATA / "structures.txt")
    houses = idents(DATA / "houses.txt")
    orders = idents(DATA / "actions.txt")
    sf = struct_fields(DATA / "structures.txt")
    uf = struct_fields(DATA / "units.txt")

    text = (DATA / "missions" / f"{mission_name}.txt").read_text()
    seed = curx = cury = win = lose = 0
    player = 1
    enemy = 2
    hd = {h: [0, 0, 0, 1] for h in range(6)}
    objs = []
    gens = []
    blooms = []
    reinfs = []
    choams = []
    nunit = nstruct = 0

    for raw in text.splitlines():
        line = raw.split(";", 1)[0].strip()
        if not line or line.startswith("#"):
            continue
        w = line.split()
        tag = w[0]
        if tag == "MAP" and w[1] == "Seed":
            seed = int(w[2])
        elif tag == "MAP" and w[1] == "Bloom":
            for sq_s in w[2:]:
                blooms.append(int(sq_s))
        elif tag == "BASIC":
            if w[1] == "CursorPos":
                sq = int(w[2]); curx, cury = sq % 64, sq // 64
            elif w[1] == "WinFlags":
                win = int(w[2])
            elif w[1] == "LoseFlags":
                lose = int(w[2])
        elif tag == "HOUSE":
            h = houses[w[1]]
            key, val = w[2], w[3]
            if key == "Credits":
                hd[h][0] = int(val)
            elif key == "Quota":
                hd[h][1] = int(val)
            elif key == "MaxUnit":
                hd[h][2] = int(val)
            elif key == "Brain":
                hd[h][3] = 0 if val == "H" else 1
                if val == "H":
                    player = h
                else:
                    enemy = h
        elif tag == "UNIT":
            h = houses[w[2]]; t = units[w[3]]; hp = int(w[4]); sq = int(w[5])
            # MD units.txt record 25 (indexStart=22, indexEnd=23): max 2 Sandworms per mission!
            if t == 25 and sum(1 for o in objs if o[0] == 25) >= 2:
                continue
            face = FACING.get(w[6], 0); order = orders.get(w[7], 7)
            objs.append((t, h, hp, sq % 64, sq // 64, face | (order << 8)))
            nunit += 1
        elif tag == "STRUCT":
            h = houses[w[2]]; t = structs[w[3]]; hp = int(w[4]); sq = int(w[5])
            objs.append((t | 0x8000, h, hp, sq % 64, sq // 64, 0))
            nstruct += 1
        elif tag == "GEN":
            # GEN square house Slab|Wall (native 64-stride square)
            sq = int(w[1]); gname = w[3]
            if gname in GEN_ICONS:
                h = houses[w[2]]
                ic = GEN_ICONS[gname] if h == player else GEN_ICONS_ENEMY[gname]
                gens.append((sq, ic))
        elif tag == "REINF":
            # REINF id House UnitType Location Delay[+]
            h = houses[w[2]]; t = units[w[3]]
            loc = REINF_LOC.get(w[4], 0)
            ds = w[5]
            rep = 1 if ds.endswith("+") else 0
            delay = max(1, int(ds.rstrip("+")))
            if len(reinfs) >= 16:
                raise SystemExit(f"error: {mission_name}: more than 16 REINF records")
            reinfs.append((h, t, loc, rep, delay))
        elif tag == "CHOAM" and mission_num >= 6:
            ut = units.get(w[1])
            if ut is not None:
                if len(choams) >= 8:
                    raise SystemExit(f"error: {mission_name}: more than 8 CHOAM records")
                choams.append((ut, min(127, max(0, int(w[2])))))

    # B3-16 S9: if player MaxUnit == 0, set 77 - sum(other houses' MaxUnit) (capped at 32)
    if hd[player][2] == 0:
        other_max = sum(hd[h][2] for h in range(6) if h != player)
        hd[player][2] = max(1, min(32, 77 - other_max))
    header_bin = struct.pack("<8H", seed, curx, cury, win, lose, player, nunit, nstruct)
    houses_bin = b"".join(struct.pack("<4H", *hd[h]) for h in range(6))
    objs_bin = b"".join(struct.pack("<6H", *o) for o in objs)

    art = dict(struct_art())
    # Add Slab (type 0), Slab4 (type 1), and Wall (type 14) built icons
    art[0] = ((0,), (GEN_ICONS["Slab"],))
    art[1] = ((0, 1, 64, 65), (GEN_ICONS["Slab"],) * 4)
    art[14] = ((0,), (GEN_ICONS["Wall"],))
    stamps, icons_needed = [], set()
    for (t, h, hp, x, y, o) in objs:
        if not t & 0x8000:
            continue
        offs, icons = art[t & 0x7FFF]
        conv = list(offs)
        stamps.append((x, y, conv, icons))
        icons_needed.update(icons)
    stamped_cells = {y * 64 + x + off for x, y, conv, _ic in stamps for off in conv}
    gens = [(cell, ic) for cell, ic in gens if cell not in stamped_cells]
    for _cell, ic in gens:
        if ic == GEN_ICONS_ENEMY["Slab"]:
            ic = GEN_ICONS["Slab"]
        elif ic == GEN_ICONS_ENEMY["Wall"]:
            ic = GEN_ICONS["Wall"]
        icons_needed.add(ic)
    if blooms:
        icons_needed.add(BLOOM_ICON)

    stamps_bin = bytearray(struct.pack("<H", len(stamps)))
    for x, y, conv, icons in stamps:
        stamps_bin += struct.pack("<3H", x, y, len(conv))
        for off, ic in zip(conv, icons):
            stamps_bin += struct.pack("<2H", off, ic)

    # S6 ConYard build list: 8 B/item -> type(w), req_lo(w), req_hi(w), time(w)
    yard, bstamp, bstamp_types = [], [], set()
    for name in yard_types_for(mission_num, player):
        t = structs[name]
        req = num(sf[t].get("structuresRequired", "0"))
        # B3-7 S6: Harkonnen WOR needs no Barracks; Palace needs Windtrap+Starport;
        # Repair requires Windtrap+Outpost (+ LF|HF checked dynamically in YARD_ITEM_OK).
        if name == "WOR" and player == 0:
            req &= ~(1 << structs["Barracks"])
        if name == "Palace":
            req = (1 << structs["Windtrap"]) | (1 << structs["Starport"])
        if name == "Repair":
            req = (1 << structs["Windtrap"]) | (1 << structs["Outpost"])
        time = num(sf[t].get("buildTime", "0"))
        req_upg = 1 if name == "RTurret" else 0
        yard.append((t, req & 0xFFFF, (req >> 16) & 0xFFFF, time | (req_upg << 8)))
        offs, icons = art[t]
        conv = list(offs)
        if t not in (0, 1, 14):  # Slab/Slab4/Wall stamped via MIS_SLAB_IC/MIS_WALL_IC
            bstamp.append((t, conv, icons))
            bstamp_types.add(t)
        icons_needed.update(icons)
    # M4+ LF->HF morph needs HeavyFactory (type 4) built stamps even if no enemy HF on map
    if mission_num >= 4 and 4 not in bstamp_types:
        offs, icons = art[4]
        bstamp.append((4, list(offs), icons))
        bstamp_types.add(4)
        icons_needed.update(icons)
    # Ordos M4+ Barracks->WOR morph needs WOR built stamps even if no enemy WOR on map
    if player == 2 and mission_num >= 4 and 7 not in bstamp_types:
        offs, icons = art[7]
        bstamp.append((7, list(offs), icons))
        bstamp_types.add(7)
        icons_needed.update(icons)
    # M6-5: include stamps for any enemy-only structure types (e.g. enemy WOR/Barracks/Repair)
    # so AI ConYard rebuilds stamp real built tiles cleanly (max 330 B <= 332 B cap).
    for (t, h, _hp, _x, _y, _o) in objs:
        if not (t & 0x8000) or h == player:
            continue
        st = t & 0x7FFF
        if st not in bstamp_types and st not in (0, 1, 8, 14):
            offs, icons = art[st]
            bstamp.append((st, list(offs), icons))
            bstamp_types.add(st)
            icons_needed.update(icons)
    # S6 ConYard build list: 4 B/item:
    #   word req_lo | byte (type | req_hi<<5) | byte (time | req_upg<<6)
    yard_bin = bytearray(struct.pack("<H", len(yard)))
    for t, rlo, rhi, tm in yard:
        req_upg = (tm >> 8) & 0x7F
        time = tm & 0xFF
        if t > 31 or rhi > 7 or time > 63 or req_upg > 1:
            raise SystemExit(f"error: yard item out of packed range: "
                             f"t={t} rhi={rhi} time={time} upg={req_upg}")
        yard_bin += struct.pack("<HBB", rlo, (t & 0x1F) | ((rhi & 7) << 5),
                                time | (req_upg << 6))

    # Raw intermediate bstamp (art_bake remaps and packs it to 2 B entries):
    # count(w), per type type(w)/n(b)/pad(b), then n x (offset(w), icon(w)).
    bstamp_bin = bytearray(struct.pack("<H", len(bstamp)))
    for t, conv, icons in bstamp:
        bstamp_bin += struct.pack("<HBB", t, len(conv), 0)
        for off, ic in zip(conv, icons):
            bstamp_bin += struct.pack("<2H", off, ic)

    # S6 Unit Factory build list: 4 B/item:
    #   word fact_type | unit_type<<4 | time<<9  (bits 0..13)
    #   word cost (bits 0..9) | req_upg<<10       (bits 10..11)
    f_items = []
    upg_req_map = {
        ("Barracks", "Infantry"): 1,
        ("WOR", "Troopers"): 1,
        ("LightFactory", "Quad"): 1,
        ("HeavyFactory", "MCV"): 1,
        ("HeavyFactory", "Launcher"): 2,
        ("HeavyFactory", "SiegeTank"): (2 if player == 2 else 3) if mission_num <= 6 else 0,
        ("HiTech", "Thopter"): 1,
    }
    for fname, uname in factory_items_for(mission_num, player):
        ft, ut = structs[fname], units[uname]
        time = num(uf[ut].get("buildTime", "0"))
        cost = num(uf[ut].get("buildCredits", "0"))
        req_upg = upg_req_map.get((fname, uname), 0)
        f_items.append((ft, ut, time | (req_upg << 8), cost))
    fact_bin = bytearray(struct.pack("<H", len(f_items)))
    for ft, ut, tm, cost in f_items:
        time = tm & 0xFF
        req_upg = (tm >> 8) & 0xFF
        if ft > 15 or ut > 31 or time > 31 or req_upg > 3 or cost > 1023:
            raise SystemExit(f"error: fact item out of packed range: "
                             f"ft={ft} ut={ut} time={time} upg={req_upg} cost={cost}")
        fact_bin += struct.pack("<HH",
                                ft | (ut << 4) | (time << 9),
                                cost | (req_upg << 10))

    gens_bin = bytearray(struct.pack("<H", len(gens)))
    for cell, ic in gens:
        gens_bin += struct.pack("<2H", cell, ic)

    blooms_bin = bytearray(struct.pack("<H", len(blooms)))
    for cell in blooms:
        blooms_bin += struct.pack("<H", cell)

    reinf_bin = bytearray(struct.pack("<H", len(reinfs)))
    for h, t, loc, rep, delay in reinfs:
        # B3-8 S9 (scen_read_reinforcement): timeLeft = delay * 6 + 1 (600-tick intervals)
        t_init = delay * 6 + 1
        reinf_bin += struct.pack("<BBBBHH", h, t, loc, rep, t_init, t_init)

    choam_bin = bytearray(struct.pack("<H", len(choams)))
    for ut, stk in choams:
        choam_bin += struct.pack("<BB", ut, stk)

    # S8 rubble icons: 3x2 (347..352) and 2x2 (353..356)
    icons_needed.update(range(347, 357))

    # Unit types active per house (spawned + buildable + Harvester/Carryall).
    # Note: like Carryalls and Thopters, enemy replacement Harvesters (16)
    # share the player Harvester sprite slot to stay within WIN_SPR_BASE (12.8 KB)
    # and SPR_POOL (826 B) across all 12 sprite packs.
    pl_u = {0, 16}
    en_u = set()
    for (t, h, _hp, _x, _y, _o) in objs:
        if t & 0x8000:
            continue
        if h == player:
            pl_u.add(t)
        else:
            en_u.add(t)
    for h, t, _loc, _rep, _d in reinfs:
        if h == player:
            pl_u.add(t)
        else:
            en_u.add(t)
    for _ft, ut, _tm, _cs in f_items:
        pl_u.add(ut)
    for ut, _stk in choams:
        pl_u.add(ut)
    if mission_num >= 2:
        # Enemy base AI produces infantry / quads / heavy units by mission tier
        has_enemy_wor = any(
            (t & 0x8000) and ((t & 0x7FFF) == 7) and h != player
            for (t, h, _hp, _x, _y, _o) in objs)
        has_enemy_barracks = any(
            (t & 0x8000) and ((t & 0x7FFF) == 10) and h != player
            for (t, h, _hp, _x, _y, _o) in objs)
        if enemy in (0, 4) or has_enemy_wor:
            en_u |= {3, 5}
        if enemy not in (0, 4) or has_enemy_barracks:
            en_u |= {2, 4}
        if mission_num >= 3:
            en_u |= {15}
        if mission_num >= 4:
            en_u |= {9}
        if mission_num >= 6:
            en_u |= {10, 7}
        if mission_num >= 7:
            # AI non-Harkonnen Hi-Tech builds Ornithopters (type 1) from M7+
            if any((t & 0x8000) and ((t & 0x7FFF) == 5) and h != player and h != 0
                   for (t, h, _hp, _x, _y, _o) in objs):
                en_u.add(1)
    if mission_num >= 8:
        # M6-3 Palace superweapons: Atreides Fremen (Troopers 3 -> Trooper 5), Ordos Saboteur (4)
        if player == 1:
            pl_u |= {3, 5}
        elif player == 2:
            pl_u.add(4)
    # M3: tracked/heavy vehicles that call survivor in unit.emc (excludes
    # Devastator 11 and wheeled 13/14/15) can leave a Soldier (4) survivor.
    spawn_vehicles = {7, 8, 9, 10, 12, 16, 17}
    for uset in (pl_u, en_u):
        if uset & spawn_vehicles:
            uset.add(4)
    # H5: half-HP squad split (Infantry 2 -> Soldier 4, Troopers 3 -> Trooper 5)
    for uset in (pl_u, en_u):
        if 2 in uset:
            uset.add(4)
        if 3 in uset:
            uset.add(5)

    return {
        "mission": mission_name, "seed": seed, "player": player, "enemy": enemy,
        "curx": curx, "cury": cury, "nunit": nunit, "nstruct": nstruct,
        "nobj": len(objs), "ngen": len(gens), "nbloom": len(blooms),
        "header_bin": header_bin, "houses_bin": houses_bin, "objs_bin": objs_bin,
        "stamps_bin": bytes(stamps_bin), "yard_bin": bytes(yard_bin),
        "fact_bin": bytes(fact_bin), "bstamp_bin": bytes(bstamp_bin),
        "gens_bin": bytes(gens_bin), "blooms_bin": bytes(blooms_bin),
        "reinf_bin": bytes(reinf_bin), "nreinf": len(reinfs),
        "choam_bin": bytes(choam_bin), "nchoam": len(choams),
        "icons_needed": sorted(icons_needed),
        "pl_units": sorted(pl_u), "en_units": sorted(en_u),
        "has_bloom": bool(blooms),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--mission", default="SCENA001")
    ap.add_argument("--out-dir", default="build")
    args = ap.parse_args(argv)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    mnum = int(args.mission[-1])
    res = compile_mission(args.mission, mnum)
    # Remap icons onto the universal 194-tile atlas and convert to 32-stride
    # legacy mission01.bin compatibility format (matching build_dune.py).
    import art_bake
    uni = art_bake.bake_universal_tiles(cache_dir=out)
    rres = art_bake.remap_mission(res["seed"], res, uni)

    def conv_stamps_32(sb):
        buf = bytearray(sb)
        pos = 0
        nst = struct.unpack_from("<H", buf, pos)[0]; pos += 2
        for _ in range(nst):
            k = struct.unpack_from("<H", buf, pos + 4)[0]; pos += 6
            for _j in range(k):
                off = struct.unpack_from("<H", buf, pos)[0]
                struct.pack_into("<H", buf, pos, (off % 64) + (off // 64) * 32)
                pos += 4
        return bytes(buf)

    def conv_bstamp_32(bb):
        buf = bytearray(bb[:2])
        pos = 2
        nb = struct.unpack_from("<H", bb, 0)[0]
        for _ in range(nb):
            t = bb[pos]; k = bb[pos + 1]; pos += 2
            buf += struct.pack("<HBB", t, k, 0)
            for _j in range(k):
                off = bb[pos]; ic = bb[pos + 1]; pos += 2
                buf += struct.pack("<2H", (off % 64) + (off // 64) * 32, ic)
        return bytes(buf)

    ny = struct.unpack_from("<H", res["yard_bin"], 0)[0]
    leg_yard = bytearray(struct.pack("<H", ny))
    for k in range(ny):
        rlo, b2, b3 = struct.unpack_from("<HBB", res["yard_bin"], 2 + k * 4)
        t = b2 & 0x1F
        time = (b3 & 0x3F) | (((b3 >> 6) & 1) << 8)
        leg_yard += struct.pack("<3H", t, rlo, time)
    blob = (res["header_bin"] + res["houses_bin"] + res["objs_bin"]
            + conv_stamps_32(rres["stamps_bin"]) + bytes(leg_yard)
            + conv_bstamp_32(rres["bstamp_bin"]))
    (out / "mission01.bin").write_bytes(blob)
    (out / "structicons.txt").write_text(
        "\n".join(str(i) for i in res["icons_needed"]) + "\n")
    print(f"mission_gen: {args.mission} seed {res['seed']}, {res['nunit']} units + "
          f"{res['nstruct']} structs, player house {res['player']}, "
          f"cursor ({res['curx']},{res['cury']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
