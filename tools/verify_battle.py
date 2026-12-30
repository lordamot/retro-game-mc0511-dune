#!/usr/bin/env python3
"""verify_battle.py - live battle-rule checks on real campaign maps (`make verify`).

Each scenario starts from a snapshot of a freshly launched mission and runs in
its own headless emulator, several at a time:
  * M9 with every unit slot taken by units built through the real factory
    menu: both armies must still be able to shoot;
  * enemy reinforcements with a full pool: the attack comes from the garrison,
    the player's own reinforcement waits instead of being lost;
  * a finished enemy unit without a slot does the same, unless its house is at
    its own MaxUnit;
  * M9 after first contact, nobody at the keyboard: produced enemies walk to
    the player's base and damage it;
  * path finder: a Tank rounds a small mountain next to it (path_follow_edge),
    and random routes equal tools/s3_model.py;
  * a unit shooting at a building turns on whoever shoots at it;
  * placing a building/Wall over infantry: enemies are crushed and counted,
    also in mid-step; allied Fremen block; a Slab harms nobody.

`--build DIR` checks another build tree.  Exit 0 when every check passes.
"""

import argparse
import json
import os
import random
import struct
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "tools"))
import s3_model
from symaddr import symbols

EMU = REPO_ROOT / "bin/ukncbtl/uknc-headless"
ROM = REPO_ROOT / "bin/ukncbtl/uknc_rom.bin"
JOBS = min(os.cpu_count() or 4, 12)  # scale parallel emulators across cores
FIRE, DOWN = "113", "134"
ATTACK, MOVE, GUARD, AREAGUARD, STOP, HUNT = 0, 1, 3, 4, 7, 11
failures = []
realhw_bad = []


def check(ok, what, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'}  {what}{'  - ' + detail if detail else ''}")
    if not ok:
        failures.append(what)


class Build:
    def __init__(self, path, tmp):
        self.dir, self.tmp = Path(path), Path(tmp)
        self.sym = symbols(self.dir / "dune.lst")
        self.splash = bool(symbols(self.dir / "ov_intro.lst").get("OI_SPL", 0))
        self.idx_of = {int(k): v for k, v in json.loads((self.dir / "idx_of.json").read_text()).items()}

    def emu(self, name, lines, state=None):
        script = self.tmp / f"{name}.txt"
        full_lines = ["realhw reset"] + list(lines) + ["realhw", "quit"]
        script.write_text("\n".join(full_lines) + "\n")
        cmd = [str(EMU), "--rom", str(ROM), "--disk", str(self.dir / "dune.dsk"),
               "--strict-hw", "--script", str(script)]
        if state:
            cmd += ["--state", str(state)]
        r = subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=280)
        rh_lines = [l for l in r.stdout.splitlines() if l.startswith("realhw:")]
        kv = {}
        if rh_lines:
            for tok in rh_lines[-1].split():
                if "=" in tok:
                    k, val = tok.split("=", 1)
                    if val.isdigit():
                        kv[k] = int(val)
        if (not kv or kv.get("ram0_rom", 1) != 0 or kv.get("double_bto", 1) != 0
                or kv.get("odd", 1) != 0 or kv.get("cart_contention", 1) != 0):
            realhw_bad.append((name, kv))

    def boot(self, house, mission):
        """Walk the front end into a mission and snapshot its first seconds."""
        s, st = self.sym, self.tmp / f"boot_{house}_{mission}.st"
        lines = ["run 900", "press 030", "run 30", "press 153", "run 1350", "realhw reset"]
        for wait in [200] * (1 + self.splash) + [30, 15, 180]:
            lines += tap(wait)
        lines += [f"pokecpu {s['FE_HOUSE']:o} {house:o}",
                  f"pokecpu {s['FE_MISSION']:o} {mission:o}"]
        lines += tap(180) + tap(600) + [f"statesave {st}"]
        self.emu(st.stem, lines)
        return st

    def boot_full_pool(self, m9_state):
        """Snapshot M9 after fill_pool() once + dump pool bytes for reuse (no extra 0-frame spawns)."""
        st = self.tmp / "m9_full.st"
        pool_f = self.tmp / "m9_full_pool.bin"
        sc = Scene(self, m9_state, "m9_full_prep")
        fill_pool(sc)
        sc.lines.append(f"dumpcpu {sc.base & ~1:o} {sc.size} {pool_f}")
        sc.lines.append(f"statesave {st}")
        self.emu(sc.name, sc.lines, sc.state)
        return st, Sample(sc, pool_f.read_bytes(), {})


def tap(wait=30):
    return [f"keydown {FIRE}", "run 20", f"keyup {FIRE}", f"run {wait}"]


COMPACT_BYTES = {"S_UPG", "S_STATE", "S_FLAGS2", "S_OBJTYPE", "S_BCREM",
                 "U_GOALX", "U_GOALY"}


class Scene:
    """One emulator run: build a script, then read the sampled pool dumps."""

    def __init__(self, build, state, name):
        self.b, self.state, self.name = build, state, name
        self.sym, self.lines, self.dumps = build.sym, [], []
        self.base = self.sym["UNITS"]
        self.size = self.sym["HOUSES"] + 6 * self.sym["H_STRIDE"] - self.base

    def addr(self, kind, i, field):
        base, stride = {"u": ("UNITS", "U_STRIDE"), "s": ("STRUCTS", "S_STRIDE"),
                        "h": ("HOUSES", "H_STRIDE")}[kind]
        return self.sym[base] + i * self.sym[stride] + self.sym[field]

    def poke(self, addr, value):
        self.lines.append(f"pokecpu {addr:o} {value & 0xFFFF:o}")

    def poke_b(self, addr, value):
        self.lines.append(f"ms cpu {addr:o}={value & 0xFF:o} bytes")

    def var(self, name, value):
        self.poke(self.sym[name], value)

    def set(self, kind, i, **fields):
        for f, v in fields.items():
            if f in COMPACT_BYTES:
                self.poke_b(self.addr(kind, i, f), v)
            else:
                self.poke(self.addr(kind, i, f), v)

    def unit(self, i, type_, house, x, y, hp, action, **more):
        """Occupy slot i with a resting unit at the centre of cell (x, y)."""
        for off in range(0, self.sym["U_STRIDE"], 2):
            self.poke(self.sym["UNITS"] + i * self.sym["U_STRIDE"] + off, 0)
        fields = dict(O_TYPE=type_, O_HOUSE=house | 0xFF00, O_HP=hp,
                      O_POSX=x * 256 + 128, O_POSY=y * 256 + 128,
                      U_ORIGIN=y * 64 + x, U_ACTION=action, O_FLAGS=7)
        fields.update(more)
        self.set("u", i, **fields)

    def run(self, frames):
        self.lines.append(f"run {frames}")

    def fire(self, x, y, wait=60):
        self.var("CUR_X", x * 32 + 16)
        self.var("CUR_Y", y * 32 + 16)
        self.run(45)
        self.lines += tap(wait)

    def sample(self, *words):
        """Dump the object pool plus the named words."""
        k = len(self.dumps)
        files = []
        for j, (a, n) in enumerate([(self.base, self.size)]
                                   + [(self.sym[w] if isinstance(w, str) else w, 2)
                                      for w in words]):
            f = self.b.tmp / f"{self.name}_{k}_{j}.bin"
            self.lines.append(f"dumpcpu {a & ~1:o} {n} {f}")
            files.append(f)
        self.dumps.append((files, words))

    def go(self):
        self.b.emu(self.name, self.lines, self.state)
        out = []
        for files, words in self.dumps:
            out.append(Sample(self, files[0].read_bytes(),
                              {w: struct.unpack("<H", f.read_bytes())[0]
                               for w, f in zip(words, files[1:])}))
        return out


class Sample:
    def __init__(self, scene, pool, words):
        self.sc, self.pool, self.words = scene, pool, words

    def w(self, kind, i, field):
        off = self.sc.addr(kind, i, field) - self.sc.base
        if field in COMPACT_BYTES:
            b = self.pool[off]
            return 0xFFFF if field == "S_OBJTYPE" and b == 0xFF else b
        return struct.unpack_from("<H", self.pool, off)[0]

    def byte(self, kind, i, field):
        return self.pool[self.sc.addr(kind, i, field) - self.sc.base]

    def slots(self, shots=False):
        """Active slots: units/aircraft, or projectiles (types 18..24)."""
        return [i for i in range(self.sc.sym["MAX_UNIT"])
                if self.w("u", i, "O_FLAGS") & 1
                and (18 <= self.byte("u", i, "O_TYPE") <= 24) == shots]

    def hp(self, mine, player=1):
        return sum(self.w("u", i, "O_HP") for i in self.slots()
                   if (self.byte("u", i, "O_HOUSE") == player) == mine
                   and self.byte("u", i, "O_TYPE") != 25)


# ---- scenarios (each returns a list of check() argument tuples) -------------

def fill_pool(sc):
    """Build Tanks through the HeavyFactory modal until no unit slot is free."""
    sc.set("s", 33, O_FLAGS=7, O_TYPE=4, O_HOUSE=1, O_POSX=40 * 256, O_POSY=44 * 256,
           O_HP=800, S_STATE=0, S_OBJTYPE=0xFFFF, S_FLAGS2=0)
    sc.set("h", 1, H_CREDITS=9000, H_BUILT=0xFFFF, H_BUILTH=0xFFFF)
    sc.run(60)
    for _ in range(5):
        sc.var("END_CLK", 0o140000)
        sc.var("CUR_X", 40 * 32)
        sc.var("CUR_Y", 44 * 32)
        sc.run(45)
        sc.lines += tap(40) + tap(40)
        sc.poke(sc.addr("s", 33, "S_COUNTDN"), 256)
        sc.run(200)


def full_pool_fight(b, st):
    s0 = st["M9_FULL_S0"]
    guns = [i for i in s0.slots() if s0.byte("u", i, "O_HOUSE") == 1
            and s0.byte("u", i, "O_TYPE") in (7, 9, 10, 11, 12, 13, 15)]
    sc = Scene(b, st["M9_FULL"], "pool1")
    # the player's tanks arrive at the enemy base and attack its SiegeTank
    cells = [(18 + k % 5, 20 + k // 5) for k in range(10)] + [(23, 20), (23, 21)]
    for i, (x, y) in zip(guns, cells):
        sc.set("u", i, O_POSX=x * 256 + 128, O_POSY=y * 256 + 128, U_SPEED=0, U_DESTX=0,
               U_DESTY=0, U_ROUTEI=0, U_DELAY=0, U_TARGATK=20, U_ACTION=ATTACK)
    sc.sample()
    for _ in range(12):
        sc.run(40)
        sc.sample()
    r = sc.go()
    cap = b.sym.get("U_CAP", b.sym["MAX_UNIT"])
    shots = sum(len(s.slots(shots=True)) for s in r)
    first, last = r[0], r[-1]
    return [(len(first.slots()) == cap and shots > 0
             and last.hp(True) < first.hp(True) and last.hp(False) < first.hp(False),
             "M9 with every unit slot taken: both armies still shoot",
             f"units={len(first.slots())}/{cap} shots seen={shots} "
             f"player hp {first.hp(True)}->{last.hp(True)} enemy hp {first.hp(False)}->{last.hp(False)}")]


def full_pool_reinf(b, st):
    sc = Scene(b, st["M9_FULL"], "reinf")
    tab = b.sym["REINF_TAB"]
    for k in range(11):
        sc.poke(tab + k * 8 + 4, 1 if k in (0, 6) else 0)   # one enemy, one player entry
    sc.sample()
    sc.var("REINF_CLK", b.sym["REINF_DIV"] - 1)
    sc.run(30)
    sc.sample(tab + 6 * 8 + 4)
    r = sc.go()
    hunters = [[i for i in s.slots() if s.byte("u", i, "U_ACTION") == HUNT
                and s.byte("u", i, "O_HOUSE") == 4 and s.byte("u", i, "O_TYPE") < 18]
               for s in r]
    # Launchers at (18,5) (20,5) (24,4) are walled in by the scenario map itself
    at = [(r[1].w("u", i, "O_POSX") >> 8,
               r[1].w("u", i, "O_POSY") >> 8) for i in hunters[1]]
    late = r[1].words[tab + 6 * 8 + 4]
    return [(len(hunters[1]) == len(hunters[0]) + 1 and late > 0
             and not set(at) & {(18, 5), (20, 5), (24, 4)},
             "Full pool: enemy reinforcement comes from the garrison, the player's waits",
             f"units={len(r[0].slots())} hunters {hunters[0]}->{hunters[1]} at {at} player timer={late}")]


def blocked_factory(b, st):
    """A finished enemy Tank finds no room: pool full -> one garrison unit
    attacks instead; house at its own MaxUnit -> the factory just waits."""
    s0 = st["M9_FULL_S0"]
    hf = next(i for i in range(b.sym["MAX_STRUCT"]) if s0.w("s", i, "O_FLAGS") & 1
              and s0.byte("s", i, "O_TYPE") == 4 and s0.byte("s", i, "O_HOUSE") == 4)
    out = []
    for tag, maxunit in (("full", 35), ("max", 5)):
        sc = Scene(b, st["M9_FULL"], f"blk_{tag}")
        sc.set("h", 4, H_MAXUNIT=maxunit)
        sc.set("s", hf, S_OBJTYPE=9, S_COUNTDN=0, S_PAID=300, S_FLAGS2=b.sym["SF_UNIT"],
               S_STATE=1)
        sc.sample()
        sc.run(200)
        sc.sample()
        r = sc.go()
        out.append([sum(s.byte("u", i, "U_ACTION") == HUNT and s.byte("u", i, "O_HOUSE") == 4
                        and s.byte("u", i, "O_TYPE") < 18 for i in s.slots()) for s in r]
                   + [r[1].w("s", hf, "S_STATE")])
    return [(out == [[0, 1, 1], [0, 0, 1]],
             "Finished enemy unit without a slot: garrison attacks once; at MaxUnit it only waits",
             f"[hunters before, after, factory state] full={out[0]} maxunit={out[1]}")]


def enemy_attacks(b, st):
    sc = Scene(b, st["M9"], "idle")
    sc.set("h", 4, H_FLAGS=0o10)                    # Sardaukar have seen the player
    sc.set("h", 0, H_FLAGS=0o10)
    sc.sample()
    for _ in range(9):
        sc.run(2000)
        sc.sample("RESTARTS")
    r = sc.go()
    hp = [s.hp(True) + sum(s.w("s", i, "O_HP") for i in range(b.sym["MAX_STRUCT"])
                           if s.w("s", i, "O_FLAGS") & 1 and s.byte("s", i, "O_HOUSE") == 1)
          for s in r]
    most = max(sum(s.byte("u", i, "U_ACTION") == HUNT and s.byte("u", i, "O_TYPE") < 18
                   for i in s.slots()) for s in r)
    return [(hp[0] - hp[-1] >= 300 and most >= 4 and r[-1].words["RESTARTS"] == 0,
             "M9 after first contact: the enemy comes and damages the player's force and base",
             f"player units+buildings hp {hp} hunters<={most}")]


def routes_match_model(b, st):
    """Random long Tank orders on M5/M9: the planned steps are s3_model's."""
    s3_model.MAP_W = 64
    sy, bad, n, out = b.sym, 0, 0, []
    for name in ("M5", "M9"):
        sc = Scene(b, st[name], f"maps_{name}")
        files = {}
        for tab, size in (("MAP_ICON", 4096), ("LAND_OF", 258), ("MOV_LAND", 120)):
            files[tab] = b.tmp / f"maps_{name}_{tab}.bin"
            sc.lines.append(f"dumpcpu {sy[tab] & ~1:o} {size} {files[tab]}")
        b.emu(sc.name, sc.lines, sc.state)
        icon, land, speed = (f.read_bytes()[sy[t] & 1:] for t, f in files.items())
        open_sq = [q for q in range(4096) if land[icon[q]] < 15 and speed[land[icon[q]] * 8 + 1]]
        rnd = random.Random(name)
        orders = [rnd.sample(open_sq, 2) for _ in range(24)]
        sc = Scene(b, st[name], f"route_{name}")
        sc.var("END_CLK", 0o140000)
        for i in range(sy["MAX_UNIT"]):
            sc.set("u", i, O_FLAGS=0)
        for a, g in orders:
            sc.unit(0, 9, 1, a % 64, a // 64, 200, MOVE, U_GOALX=g % 64, U_GOALY=g // 64)
            sc.run(12)
            sc.sample()
        for (a, g), s in zip(orders, sc.go()):
            at = sc.addr("u", 0, "U_ROUTE") - sc.base
            got = [(s.pool[at + (k >> 1)] >> (4 if k & 1 else 0)) & 0xF
                   for k in range(s.byte("u", 0, "U_ROUTEN"))]
            want = s3_model.path_find(a, g, 1, icon, land, speed, set())
            n += 1
            if got != want:
                bad += 1
                out.append((name, a, g, len(got), len(want)))
    return [(bad == 0 and n == 48, "Path finder: 48 random Tank routes on M5/M9 match s3_model bit-for-bit",
             f"mismatches={bad}/{n} {out[:3]}")]


def round_mountain(b, st):
    sc = Scene(b, st["M5"], "path")
    # Harkonnen/Ordos base, M5: the mountain (14..15, 38..39) lies between
    sc.unit(30, 9, 1, 14, 40, 200, STOP)
    sc.unit(29, 9, 1, 16, 40, 200, STOP)
    sc.set("u", 30, U_GOALX=18, U_GOALY=36, U_ACTION=MOVE)
    for _ in range(6):
        sc.run(200)
        sc.sample()
    at = [(s.w("u", 30, "O_POSX") >> 8, s.w("u", 30, "O_POSY") >> 8) for s in sc.go()]
    return [(at[-1] == (18, 36), "Path finder: a Tank rounds the mountain beside it",
             f"(14,40)->(18,36) at {at}")]


def retaliation(b, st):
    sc = Scene(b, st["M9"], "retal")
    for i in range(b.sym["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    sc.var("END_CLK", 0o140000)
    sc.unit(0, 10, 4, 43, 46, 300, HUNT, U_TARGATK=0x8021)      # shoots at the ConYard
    sc.run(200)
    sc.sample()
    sc.unit(1, 9, 1, 43, 49, 200, ATTACK, U_TARGATK=1)          # hit it from behind
    for _ in range(6):
        sc.run(60)
        sc.sample()
    r = sc.go()
    tg = [s.w("u", 0, "U_TARGATK") for s in r]
    hp = [s.w("u", 1, "O_HP") for s in r[1:]]
    return [(tg[0] == 0x8021 and r[0].w("s", 32, "O_HP") < 800 and 2 in tg[1:]
             and hp[-1] < 200,
             "Enemy attacking a building turns on the unit that shoots at it",
             f"targets={[hex(t) for t in tg]} attacker hp {hp}")]


def place(sc, type_, x, y):
    sc.set("s", 32, S_STATE=2, S_OBJTYPE=type_)
    sc.var("PC_YD", sc.sym["STRUCTS"] + 32 * sc.sym["S_STRIDE"])
    sc.var("GHOST_TYPE", type_)
    sc.var("GHOST_ON", 1)
    sc.var("SELECTED", 0xFFFF)
    sc.var("CUR_X", x * 32 + 16)
    sc.var("CUR_Y", y * 32 + 16)
    sc.run(60)


def infantry_under_building(b, st):
    sy = b.sym
    sc = Scene(b, st["M9"], "crush")
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    sc.var("END_CLK", 0o140000)
    sc.var("KILLED_ENEMY", 0)
    icon = sy["MAP_ICON"] + 41 * 64 + 43
    # 1. allied Fremen Soldier in the 2x2 footprint blocks
    sc.unit(0, 4, 3, 43, 41, 20, STOP)
    place(sc, 9, 43, 41)
    sc.sample("PL_MASK", icon)
    # 2. enemy Soldier on one cell, another stepping in from the west: crushed
    sc.unit(0, 4, 4, 44, 41, 20, STOP)
    sc.unit(1, 4, 4, 42, 42, 20, MOVE)
    sc.set("u", 1, U_GOALX=44, U_GOALY=42, U_SPEED=1, U_SPDPT=0, U_DESTX=43 * 256 + 128,
           U_DESTY=42 * 256 + 128, U_STEPX=31, U_DIST=0x7FFF)
    sc.unit(2, 4, 4, 41, 41, 20, STOP, U_TARGATK=1)     # next to it: untouched, ref cleared
    place(sc, 9, 43, 41)
    sc.sample("PL_MASK")
    sc.lines += tap(60)
    sc.sample("KILLED_ENEMY", icon, "GHOST_ON")
    # 3. a Slab harms nobody, a Wall crushes
    sc.unit(0, 4, 4, 42, 43, 20, STOP)
    place(sc, 0, 42, 43)
    sc.lines += tap(60)
    sc.sample("GHOST_ON")
    place(sc, 14, 42, 43)
    sc.lines += tap(60)
    sc.sample("KILLED_ENEMY", "GHOST_ON", "RESTARTS")
    ally, mask, built, slab, wall = sc.go()
    alive = lambda s, i: s.w("u", i, "O_FLAGS") & 1
    wt = [i for i in range(sy["MAX_STRUCT"]) if built.w("s", i, "O_FLAGS") & 1
          and built.byte("s", i, "O_TYPE") == 9 and built.byte("s", i, "O_HOUSE") == 1
          and built.w("s", i, "O_POSX") == 43 * 256 and built.w("s", i, "O_POSY") == 41 * 256]
    # icon is odd byte (43) -> upper byte of word at icon & ~1
    pre_ic = (ally.words[icon] >> 8) & 0xFF
    post_ic = (built.words[icon] >> 8) & 0xFF
    return [
        (ally.words["PL_MASK"] == 0xE and alive(ally, 0),
         "Placement: allied Fremen infantry blocks its cell", f"mask={ally.words['PL_MASK']:#x}"),
        (mask.words["PL_MASK"] == 0xF and len(wt) == 1 and post_ic != pre_ic and post_ic != 0
         and not alive(built, 0)
         and not alive(built, 1) and alive(built, 2) and built.w("u", 2, "U_TARGATK") == 0
         and built.words["KILLED_ENEMY"] == 2 and built.words["GHOST_ON"] == 0
         and built.w("s", 32, "S_STATE") == 0 and built.w("h", 1, "H_BUILT") >> 9 & 1,
         "Placement over enemy infantry (standing & mid-step): crushed, counted, stamped & refs cleared",
         f"mask={mask.words['PL_MASK']:#x} icon={pre_ic}->{post_ic} windtrap={wt} alive={[alive(built, i) for i in range(3)]} "
         f"ref={built.w('u', 2, 'U_TARGATK'):#x} kills={built.words['KILLED_ENEMY']} "
         f"yard={built.w('s', 32, 'S_STATE')} H_BUILT={built.w('h', 1, 'H_BUILT'):#x}"),
        (slab.words["GHOST_ON"] == 0 and alive(slab, 0) and wall.words["GHOST_ON"] == 0
         and not alive(wall, 0) and wall.words["KILLED_ENEMY"] == 3
         and wall.words["RESTARTS"] == 0,
         "Slab spares the infantry on it, a Wall crushes it",
         f"slab(gh={slab.words['GHOST_ON']},alive={alive(slab, 0)}) "
         f"wall(gh={wall.words['GHOST_ON']},alive={alive(wall, 0)},kills={wall.words['KILLED_ENEMY']})")]


# ---- Round 2 & v0.8.3 dedicated regression scenarios (parallelized!) --------

def hflip_and_muzzle_regressions(b, st):
    """1) H-flipped West sprite Planes 1+2 pixel integrity (sprites.mac:643);
       2) MUZZLE_OFF North bullet spawn Y (CLAMP_POS R3 clobber fix)."""
    sy = b.sym
    sc = Scene(b, st["M9"], "reg_hflip")
    sc.var("END_CLK", 0o140000)
    sc.var("REINF_N", 0)
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    for row in range(42, 48):
        sc.poke(sy["MAP_FOG"] + row * 8 + 4, 0xFFFF)
        sc.poke(sy["MAP_FOG"] + row * 8 + 6, 0xFFFF)
    # Park cursor far from (42,45) so cursor sprite doesn't overlap our test cell!
    sc.var("CUR_X", 45 * 32 + 16); sc.var("CUR_Y", 45 * 32 + 16)
    sc.run(30)
    shot_bg = b.tmp / "hf_bg.bmp"
    shot_e = b.tmp / "hf_e.bmp"
    shot_w = b.tmp / "hf_w.bmp"
    sc.lines += [f"pokecpu {sy['DEMO_PAUSE']:o} 1", "run 4", f"screenshot {shot_bg}",
                 f"pokecpu {sy['DEMO_PAUSE']:o} 0"]
    sc.sample("CAM_X", "CAM_Y")
    # Place East-facing Atreides Tank (face=64) at (42,45) — well inside viewport & unveiled!
    sc.unit(0, 9, 1, 42, 45, 200, STOP, U_FIREDEL=64 << 8)
    sc.run(20)
    sc.lines += [f"pokecpu {sy['DEMO_PAUSE']:o} 1", "run 4", f"screenshot {shot_e}",
                 f"pokecpu {sy['DEMO_PAUSE']:o} 0"]
    # Flip same Tank to West-facing (face=192, H-flipped!) at exact same cell
    sc.set("u", 0, U_FIREDEL=192 << 8, O_FLAGS=7)
    sc.run(20)
    sc.lines += [f"pokecpu {sy['DEMO_PAUSE']:o} 1", "run 4", f"screenshot {shot_w}",
                 f"pokecpu {sy['DEMO_PAUSE']:o} 0"]
    # MUZZLE_OFF North exact spawn tick:
    #   1) Tank (shift=0) at (42,45) facing North (0) shoots (42,42) -> dy == 160 (128+32)
    #   2) Rocket Turret (TURRET_TICK shift=1) at (46,45) shoots (46,41) -> dy == 256 (proves R3 shift survives CLAMP_POS!)
    sc.unit(0, 9, 1, 42, 45, 200, ATTACK, U_TARGATK=2, U_FIREDEL=0)
    sc.unit(1, 9, 4, 42, 42, 200, STOP)
    sc.set("s", 36, O_FLAGS=7, O_TYPE=16, O_HOUSE=1,
           O_POSX=46 * 256, O_POSY=45 * 256, O_HP=250, S_HPMAX=250, S_COUNTDN=0)
    sc.unit(2, 9, 4, 46, 41, 200, STOP)
    sc.var("CB_CLK", 4); sc.var("MV_CLK", 0)
    sc.run(2)  # exact CB_STEP_ALL spawn frame (before MV_DIV=3 advances bullets!)
    sc.sample("RESTARTS")
    s_cam, s_muz = sc.go()

    # Compare changed sprite pixels (vs background) for East vs West Tank!
    camx, camy = s_cam.words["CAM_X"], s_cam.words["CAM_Y"]
    x0, y0 = 42 * 32 - camx, 45 * 32 - camy
    def tile_pixels(p):
        im = Image.open(p).convert("RGB").crop((0, 0, 640, 224)).resize((320, 224), Image.NEAREST)
        raw = im.crop((x0, y0, x0 + 32, y0 + 32)).tobytes()
        return [raw[i:i + 3] for i in range(0, len(raw), 3)]
    bg_px, e_px, w_px = tile_pixels(shot_bg), tile_pixels(shot_e), tile_pixels(shot_w)
    e_cols = Counter(p for p, b0 in zip(e_px, bg_px) if p != b0)
    w_cols = Counter(p for p, b0 in zip(w_px, bg_px) if p != b0)
    # Plane 1+2 slots (slot >= 2: blue/yellow/red/grey/white/maroon; excludes black & P0-only olive)
    p0_only = {bytes((0, 0, 0)), bytes((128, 128, 0))}
    e_p12 = sum(v for rgb, v in e_cols.items() if rgb not in p0_only)
    w_p12 = sum(v for rgb, v in w_cols.items() if rgb not in p0_only)
    e_blu = e_cols.get(bytes((0, 0, 255)), 0)
    w_blu = w_cols.get(bytes((0, 0, 255)), 0)
    hflip_ok = (sum(e_cols.values()) >= 120 and sum(w_cols.values()) >= 120
                and e_p12 >= 70 and w_p12 >= 70 and abs(w_p12 - e_p12) <= 45
                and e_blu >= 40 and w_blu >= 40
                and s_muz.words["RESTARTS"] == 0)

    # Check exact spawn-tick dy for Tank (origin=1, dy==159=127+32) & Rocket Turret (origin=0x8025, dy==254=127*2)!
    buls = s_muz.slots(shots=True)
    tank_bul = [i for i in buls if s_muz.w("u", i, "U_ORIGIN") == 1]
    tur_bul = [i for i in buls if s_muz.w("u", i, "U_ORIGIN") == (0x8000 | 37)]
    shooter_y = 45 * 256 + 128
    tank_dy = (shooter_y - s_muz.w("u", tank_bul[0], "O_POSY")) if tank_bul else -1
    tur_dy = (shooter_y - s_muz.w("u", tur_bul[0], "O_POSY")) if tur_bul else -1
    muz_ok = (tank_dy == 159 and tur_dy == 254)
    return [
        (hflip_ok, "H-flipped West sprite Planes 1+2 pixels match East sprite (sprites.mac:643)",
         f"e_diff={sum(e_cols.values())}(p12={e_p12}) w_diff={sum(w_cols.values())}(p12={w_p12})"),
        (muz_ok, "MUZZLE_OFF exact North spawn dy (Tank=159, Rocket Turret shift=1 -> 254)",
         f"buls={buls} tank_dy={tank_dy} tur_dy={tur_dy}"),
    ]


def carryall_pad_regressions(b, st):
    """1) CA_A_PR with occupied U_ORIGIN spice cell (0 Trap 4, fallback EH_FINDSP);
       2) Destroyed S_STATE==3 building aborts CA_PICK_REF cleanly;
       3) Boxed-in Repair Facility CA_A_PR with blocked U_ORIGIN reverts S_STATE 3->2."""
    sy = b.sym
    sc = Scene(b, st["M9"], "reg_carry")
    sc.var("END_CLK", 0o140000); sc.var("REINF_N", 0)
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    # 1) Refinery slot 34 at (47,47) in S_STATE=3, hidden Harvester slot 0 with U_ORIGIN=(40,54) spice,
    #    and blocker Tank slot 2 occupying (40,54); Carryall slot 1 arrives in CA_PICK_REF (4).
    ref_a = sy["STRUCTS"] + 34 * sy["S_STRIDE"]
    u0_a = sy["UNITS"]
    sp_ic = b.idx_of[191]  # spice tile (land 8)
    sc.poke(sy["MAP_ICON"] + 54 * 64 + 40, sp_ic | (sp_ic << 8))  # (40,54) & (41,54) spice!
    sc.set("s", 34, O_FLAGS=7, O_TYPE=12 | (1 << 8), O_HOUSE=1,
           O_POSX=47 * 256, O_POSY=47 * 256, O_HP=900, S_HPMAX=900, S_STATE=3)
    sc.unit(0, 16, 1, 48, 48, 150, STOP, O_FLAGS=0o13, U_REFINE=ref_a, U_ORIGIN=54 * 64 + 40)
    sc.unit(2, 9, 1, 40, 54, 200, STOP)   # blocks U_ORIGIN!
    sc.unit(1, 0, 1, 48, 47, 100, STOP,
            U_DESTX=48 * 256 + 128, U_DESTY=48 * 256,
            U_TARGATK=u0_a, U_TARGMOV=ref_a, U_AMOUNT=4)  # CA_PICK_REF
    sc.run(35)
    sc.sample("RESTARTS")

    # 2) Destroyed building while Carryall in CA_PICK_REF: must abort cleanly without hiding unit!
    sc.set("s", 34, O_FLAGS=0)
    sc.unit(3, 16, 1, 46, 46, 150, STOP, O_FLAGS=7, U_REFINE=0)
    sc.unit(4, 0, 1, 48, 47, 100, STOP,
            U_DESTX=48 * 256 + 128, U_DESTY=48 * 256,
            U_TARGATK=sy["UNITS"] + 3 * sy["U_STRIDE"], U_TARGMOV=ref_a, U_AMOUNT=4)
    sc.run(25)
    sc.sample("RESTARTS")

    # 3) Boxed-in Repair Facility (41..43, 52..53) in S_STATE=3 with Tank slot 5 whose U_ORIGIN=(42,52)
    #    and all 8 neighbors are walls/building -> CA_A_PR must abort & revert S_STATE 3->2!
    rep_a = sy["STRUCTS"] + 35 * sy["S_STRIDE"]
    u5_a = sy["UNITS"] + 5 * sy["U_STRIDE"]
    wall_ic = b.idx_of[34]
    for wx in range(40, 45, 2):
        sc.poke(sy["MAP_ICON"] + 51 * 64 + wx, wall_ic | (wall_ic << 8))
        sc.poke(sy["MAP_ICON"] + 54 * 64 + wx, wall_ic | (wall_ic << 8))
    sc.poke(sy["MAP_ICON"] + 51 * 64 + 44, wall_ic | (wall_ic << 8))
    sc.poke(sy["MAP_ICON"] + 54 * 64 + 44, wall_ic | (wall_ic << 8))
    for wy in (52, 53):
        sc.poke(sy["MAP_ICON"] + wy * 64 + 40, wall_ic | (wall_ic << 8))
        sc.poke(sy["MAP_ICON"] + wy * 64 + 44, wall_ic | (wall_ic << 8))
    sc.set("s", 35, O_FLAGS=7, O_TYPE=13 | (6 << 8), O_HOUSE=1,
           O_POSX=41 * 256, O_POSY=52 * 256, O_HP=500, S_HPMAX=500, S_STATE=3)
    sc.unit(5, 9, 1, 42, 52, 200, STOP, O_FLAGS=0o13, U_REFINE=rep_a, U_ORIGIN=52 * 64 + 42)
    sc.unit(6, 0, 1, 42, 52, 100, STOP,
            U_DESTX=42 * 256 + 128, U_DESTY=52 * 256 + 128,
            U_TARGATK=u5_a, U_TARGMOV=rep_a, U_AMOUNT=4)
    sc.var("PROD_CLK", 0)   # isolate CA_A_PR -> CA_TO_ID S_STATE 3->2 revert before next PROD_TICK
    sc.run(8)
    sc.sample("RESTARTS")
    s1, s2, s3 = sc.go()

    p1_ok = (s1.words["RESTARTS"] == 0 and s1.w("s", 34, "S_STATE") == 0
             and s1.w("u", 1, "U_REFINE") == u0_a and s1.byte("u", 1, "U_AMOUNT") == 5)
    p2_ok = (s2.words["RESTARTS"] == 0 and s2.byte("u", 4, "U_AMOUNT") == 0
             and s2.w("u", 4, "U_REFINE") == 0 and (s2.w("u", 3, "O_FLAGS") & 0o11) == 1)
    p3_ok = (s3.words["RESTARTS"] == 0 and s3.w("s", 35, "S_STATE") == 2
             and (s3.w("u", 5, "O_FLAGS") & 0o11) == 0o11
             and s3.byte("u", 6, "U_AMOUNT") == 0 and s3.w("u", 6, "U_REFINE") == 0)
    return [
        (p1_ok, "Carryall CA_A_PR occupied U_ORIGIN falls back to EH_FINDSP (0 Trap 4)",
         f"rs={s1.words['RESTARTS']} ref_st={s1.w('s',34,'S_STATE')} ca_amt={s1.byte('u',1,'U_AMOUNT')}"),
        (p2_ok and p3_ok, "Carryall CA_PICK_REF aborts on dead bay & reverts boxed-in Repair S_STATE 3->2",
         f"dead(amt={s2.byte('u',4,'U_AMOUNT')},u3fl={s2.w('u',3,'O_FLAGS'):o}) "
         f"boxed(st={s3.w('s',35,'S_STATE')},u5fl={s3.w('u',5,'O_FLAGS'):o},ca_amt={s3.byte('u',6,'U_AMOUNT')})"),
    ]


def deviation_regressions(b, st):
    """1) Deviated Infantry moves cleanly (MOV_OF_U R1 clobber fix);
       2) DEV_WEAR expires before entering allied foot + clears U_DELAY;
       3) Lethal hit on deviated unit reverts O_HOUSE for KILLED_ALLIED/SCORE."""
    sy = b.sym
    sc = Scene(b, st["M9"], "reg_dev")
    sc.var("END_CLK", 0o140000); sc.var("REINF_N", 0)
    sc.var("KILLED_ALLIED", 0); sc.var("KILLED_ENEMY", 0); sc.var("SCORE", 0)
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    # 1) Deviated Atreides Infantry (type=2, O_HOUSE=2, U_OHOUSE=1, U_DEV=40) walks (42,41)->(45,41)
    #    Note: U_DEV (51) is hi byte of U_AMOUNT (50); U_OHOUSE (65) is hi byte of U_SPEED (64)!
    sc.unit(0, 2, 2, 42, 41, 50, MOVE, U_GOALX=45, U_GOALY=41,
            U_FIREDEL=64 << 8, U_AMOUNT=40 << 8, U_SPEED=1 << 8)
    # 2) Deviated Tank (O_HOUSE=2, U_OHOUSE=1, U_DEV=8, U_DELAY=20) ordered into Atreides Soldier at (43,45)
    sc.unit(1, 9, 2, 42, 45, 200, MOVE, U_GOALX=43, U_GOALY=45, U_DELAY=20,
            U_FIREDEL=64 << 8, U_AMOUNT=8 << 8, U_SPEED=1 << 8)
    sc.unit(2, 4, 1, 43, 45, 20, STOP)
    # 3) Lethal hit on Ordos-deviated Atreides Soldier (O_HOUSE=2, U_OHOUSE=1, U_DEV=20, HP=2)
    #    shot by Atreides Tank slot 3 -> reverts to Atreides before UD_DIE -> KILLED_ALLIED += 1!
    sc.unit(3, 9, 1, 46, 45, 200, ATTACK, U_TARGATK=5, U_FIREDEL=64 << 8)
    sc.unit(4, 4, 2, 47, 45, 2, STOP, U_AMOUNT=20 << 8, U_SPEED=1 << 8)
    sc.var("CB_CLK", 4); sc.var("MV_CLK", 0)
    sc.run(110)
    sc.sample("KILLED_ALLIED", "KILLED_ENEMY", "RESTARTS")
    s = sc.go()[0]

    inf_ok = s.w("u", 0, "O_POSX") > 42 * 256 + 220 and s.byte("u", 0, "U_DEV") < 40
    wear_ok = (s.byte("u", 1, "O_HOUSE") == 1 and s.byte("u", 1, "U_DEV") == 0
               and s.w("u", 1, "U_DELAY") <= 3
               and (s.w("u", 2, "O_FLAGS") & 1) == 1)
    lethal_ok = ((s.w("u", 4, "O_FLAGS") & 1) == 0
                 and s.words["KILLED_ALLIED"] == 1 and s.words["KILLED_ENEMY"] == 0)
    return [
        (inf_ok and wear_ok and lethal_ok and s.words["RESTARTS"] == 0,
         "Deviation regressions (Infantry move speed, pre-crush wear + U_DELAY clear, lethal O_HOUSE revert)",
         f"inf(x={s.w('u',0,'O_POSX')},dev={s.byte('u',0,'U_DEV')}) "
         f"wear(ho={s.byte('u',1,'O_HOUSE')},del={s.w('u',1,'U_DELAY')},ally_fl={s.w('u',2,'O_FLAGS')}) "
         f"lethal(u4fl={s.w('u',4,'O_FLAGS')},ka={s.words['KILLED_ALLIED']},ke={s.words['KILLED_ENEMY']})"),
    ]


def ai_worm_and_saboteur_regressions(b, st):
    """1) Slot-0 Sandworm does not blind Hunt/Deviator FIND_TARGET;
       2) Diagonal Saboteur reaches & detonates 3x3 Palace (perimeter clamp + EH_IN_BOX);
       3) Walled-in unreachable target drops U_TARGATK, sets U_DELAY=24, flips ATTACK->GUARD;
       4) WORM_TICK preserves U_DELAY=24 when prey is walled off."""
    sy = b.sym
    sc = Scene(b, st["M9"], "reg_ai")
    sc.var("END_CLK", 0o140000); sc.var("REINF_N", 0)
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    # 1) Slot-0 Sandworm + real enemy slot 1 + Hunt Tank slot 2 + Deviator slot 3
    sc.unit(0, 25, 3, 46, 48, 1000, STOP)
    sc.unit(1, 9, 4, 48, 48, 200, STOP)
    sc.unit(2, 9, 1, 47, 48, 200, HUNT)
    sc.unit(3, 8, 1, 47, 49, 110, GUARD)
    # 2) Diagonal Saboteur at (41,38) attacking 3x3 Atreides Palace at (42,40) (slot 36)
    sc.set("s", 36, O_FLAGS=7, O_TYPE=2, O_HOUSE=1,
           O_POSX=42 * 256, O_POSY=40 * 256, O_HP=1000, S_HPMAX=1000)
    sc.unit(4, 6, 2, 41, 38, 40, ATTACK, U_TARGATK=0x8000 | 37)
    # 3) Walled-in Tank slot 5 at (48,50) attacking Sardaukar Soldier slot 6 at (48,42)
    #    (8 cells away > fireDistance=4, AND ringed by walls so PATH_FIND returns 0 steps!)
    wall_ic = b.idx_of[34]
    for wy in (49, 51):
        for wx in (47, 48, 49):
            a = sy["MAP_ICON"] + wy * 64 + (wx & ~1)
            sc.poke(a, wall_ic | (wall_ic << 8))
    for wx in (47, 49):
        sc.poke(sy["MAP_ICON"] + 50 * 64 + (wx & ~1), wall_ic | (wall_ic << 8))
    sc.unit(6, 4, 4, 48, 42, 20, STOP)
    sc.unit(5, 9, 1, 48, 50, 200, ATTACK, U_TARGATK=7)
    # Unveil around (40..50, 38..50)
    for row in range(37, 52):
        sc.poke(sy["MAP_FOG"] + row * 8 + 4, 0xFFFF)
        sc.poke(sy["MAP_FOG"] + row * 8 + 6, 0xFFFF)
    sc.var("CB_CLK", 4)
    sc.run(35)
    sc.sample()   # s1: slot-0 worm target pick + walled-in backoff
    sc.run(220)
    sc.sample()   # s2: Saboteur detonates on 3x3 Palace!

    # 4) WORM_TICK blocked backoff: clear units, put Sandworm inside sand pocket ringed by Walls
    #    at (41,56), prey on sand outside at (44,56) -> AI_PURSUE fails -> WORM_TICK preserves U_DELAY!
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    sand_ic = b.idx_of[127]
    for wy in (55, 56, 57):
        for wx in range(40, 46, 2):
            sc.poke(sy["MAP_ICON"] + wy * 64 + wx, sand_ic | (sand_ic << 8))
    # Ring (41,56) with walls on all 8 neighbors: cols 40..42 x rows 55,57 + (40,56),(42,56)
    sc.poke(sy["MAP_ICON"] + 55 * 64 + 40, wall_ic | (wall_ic << 8))
    sc.poke(sy["MAP_ICON"] + 55 * 64 + 42, wall_ic | (sand_ic << 8))
    sc.poke(sy["MAP_ICON"] + 57 * 64 + 40, wall_ic | (wall_ic << 8))
    sc.poke(sy["MAP_ICON"] + 57 * 64 + 42, wall_ic | (sand_ic << 8))
    sc.poke(sy["MAP_ICON"] + 56 * 64 + 40, wall_ic | (sand_ic << 8))
    sc.poke(sy["MAP_ICON"] + 56 * 64 + 42, wall_ic | (sand_ic << 8))
    sc.unit(0, 25, 3, 41, 56, 1000, STOP, U_DELAY=0)
    sc.unit(1, 4, 1, 44, 56, 20, STOP)
    sc.var("CB_CLK", 4)
    sc.run(12)
    sc.sample("RESTARTS")
    s1, s2, s3 = sc.go()

    worm0_ok = s1.w("u", 2, "U_TARGATK") == 2 and s1.w("u", 3, "U_TARGATK") == 2
    wall_ok = (s1.w("u", 5, "U_TARGATK") == 0 and s1.byte("u", 5, "U_ACTION") == GUARD
               and s1.w("u", 5, "U_DELAY") >= 16)
    sab_ok = (s2.w("u", 4, "O_FLAGS") & 1) == 0 and s2.w("s", 36, "O_HP") == 500
    wdel_ok = s3.w("u", 0, "U_DELAY") >= 18 and s3.words["RESTARTS"] == 0
    return [
        (worm0_ok and sab_ok, "FIND_TARGET skips slot-0 Sandworm & diagonal Saboteur demolishes 3x3 Palace",
         f"hunt_tg={s1.w('u',2,'U_TARGATK')} dev_tg={s1.w('u',3,'U_TARGATK')} "
         f"sab_fl={s2.w('u',4,'O_FLAGS')} pal_hp={s2.w('s',36,'O_HP')}/1000"),
        (wall_ok and wdel_ok, "AI_PURSUE walled-in target drops/backs off & WORM_TICK preserves U_DELAY=24",
         f"wall(tg={s1.w('u',5,'U_TARGATK')},act={s1.byte('u',5,'U_ACTION')},del={s1.w('u',5,'U_DELAY')}) "
         f"worm_del={s3.w('u',0,'U_DELAY')}"),
    ]


def ui_and_production_regressions(b, st):
    """1) Duplicate Palace guard across 2 ConYards;
       2) HOV_OWN refreshes when hovered unit is deviated;
       3) Boxed-in HiTech Factory spawns Carryall over pad."""
    sy = b.sym
    sc = Scene(b, st["M9"], "reg_uiprod")
    sc.var("END_CLK", 0o140000); sc.var("REINF_N", 0)
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    # 1) ConYard #1 (slot 32) is building Palace (S_STATE=1, S_OBJTYPE=2);
    #    ConYard #2 (slot 33) at (40,44) tries to build Palace (item 10) -> must stay S_STATE=0!
    sc.set("h", 1, H_CREDITS=3000, H_BUILT=0xFFFB, H_BUILTH=0xFFFF)  # bit 2 (Palace) = 0!
    sc.set("s", 32, S_STATE=1, S_OBJTYPE=2, S_COUNTDN=512, S_FLAGS2=0)
    sc.set("s", 33, O_FLAGS=7, O_TYPE=8, O_HOUSE=1, O_POSX=40 * 256, O_POSY=44 * 256,
           O_HP=800, S_HPMAX=800, S_STATE=0, S_OBJTYPE=0xFFFF, S_UPG=1, S_FLAGS2=0)
    sc.var("CUR_X", 40 * 32 + 16); sc.var("CUR_Y", 44 * 32 + 16)
    sc.run(35)
    sc.lines += tap(40)  # open ConYard #2 modal
    for _ in range(10):  # item 10 = Palace (no direct HeavyFactory in M9 yard!)
        sc.lines += [f"keydown {DOWN}", "run 15", f"keyup {DOWN}", "run 10"]
    sc.sample("MENU_OPEN", "MENU_SEL")  # prove modal actually open & cursor on item 10!
    sc.lines += tap(40)  # confirm Palace -> must be locked!
    sc.sample()
    # Positive control: clear ConYard #1 Palace build -> ConYard #2 CAN start Palace (S_STATE=1, S_OBJTYPE=2)!
    sc.set("s", 32, S_STATE=0, S_OBJTYPE=0xFFFF)
    sc.lines += tap(40)
    for _ in range(10):
        sc.lines += [f"keydown {DOWN}", "run 15", f"keyup {DOWN}", "run 10"]
    sc.lines += tap(40)
    sc.sample()
    sc.set("s", 33, S_STATE=0, S_OBJTYPE=0xFFFF)

    # 2) HOV_OWN refresh when hovered unit gets deviated (O_HOUSE 1 -> 2) without moving cursor
    sc.unit(0, 9, 1, 42, 44, 200, STOP)
    sc.var("CUR_X", 42 * 32 + 16); sc.var("CUR_Y", 44 * 32 + 16)
    sc.run(25)
    sc.sample("HOV_OBJ", "HOV_OWN")
    sc.set("u", 0, O_HOUSE=2 | 0xFF00)
    sc.run(25)
    sc.sample("HOV_OBJ", "HOV_OWN")

    # 3) Boxed-in HiTech Factory (41..42, 52..53) spawns Carryall (type 0) over pad
    wall_ic = b.idx_of[34]
    for wx in range(40, 44, 2):
        sc.poke(sy["MAP_ICON"] + 51 * 64 + wx, wall_ic | (wall_ic << 8))
        sc.poke(sy["MAP_ICON"] + 54 * 64 + wx, wall_ic | (wall_ic << 8))
    for wy in (52, 53):
        sc.poke(sy["MAP_ICON"] + wy * 64 + 40, wall_ic | (wall_ic << 8))
        sc.poke(sy["MAP_ICON"] + wy * 64 + 42, (wall_ic << 8) | b.idx_of[126])  # (43,wy)=wall
    sc.set("s", 34, O_FLAGS=7, O_TYPE=5, O_HOUSE=1, O_POSX=41 * 256, O_POSY=52 * 256,
           O_HP=500, S_HPMAX=500, S_STATE=1, S_OBJTYPE=0, S_COUNTDN=0, S_FLAGS2=sy["SF_UNIT"])
    sc.var("PROD_CLK", 28)
    sc.run(40)
    sc.sample("RESTARTS")
    s_msel, s_dup, s_pos, s_h0, s_h1, s_fly = sc.go()

    dup_ok = (s_msel.words["MENU_OPEN"] == 1 and s_msel.words["MENU_SEL"] == 10
              and s_dup.w("s", 33, "S_STATE") == 0
              and s_pos.w("s", 33, "S_STATE") == 1 and s_pos.w("s", 33, "S_OBJTYPE") == 2)
    hov_ok = (s_h0.words["HOV_OBJ"] == sy["UNITS"] and s_h0.words["HOV_OWN"] == 1
              and s_h1.words["HOV_OBJ"] == sy["UNITS"] and s_h1.words["HOV_OWN"] == 2)
    flyers = [i for i in s_fly.slots() if s_fly.byte("u", i, "O_TYPE") == 0]
    fx = (s_fly.w("u", flyers[0], "O_POSX") >> 8) if flyers else -99
    fy = (s_fly.w("u", flyers[0], "O_POSY") >> 8) if flyers else -99
    fly_ok = (s_fly.w("s", 34, "S_STATE") == 0 and len(flyers) == 1
              and abs(fx - 41) <= 4 and abs(fy - 52) <= 4
              and s_fly.words["RESTARTS"] == 0)
    return [
        (dup_ok and hov_ok and fly_ok,
         "Duplicate Palace guard (+ positive control), HOV_OWN Deviator refresh & boxed-in flyer spawn",
         f"modal=({s_msel.words['MENU_OPEN']},{s_msel.words['MENU_SEL']}) dup_st={s_dup.w('s',33,'S_STATE')} "
         f"pos=({s_pos.w('s',33,'S_STATE')},{s_pos.w('s',33,'S_OBJTYPE')}) "
         f"hov_own={s_h0.words['HOV_OWN']}->{s_h1.words['HOV_OWN']} "
         f"fly(st={s_fly.w('s',34,'S_STATE')},slots={flyers})"),
    ]


def round3_combat_ai_regressions(b, st):
    """Round-3 live combat/AI/movement regressions:
       1) Dormant enemy Palace stays quiet & damaged enemy struct does not auto-repair while HF_ACTIVE==0;
       2) Saboteur 0-delay adjacent detonate (no 120-tick GIVEUP freeze) + mid-route wall replan;
       3) 5-HP Thopter survives own close MiniRocket splash & flyer death adds 0 score/killed;
       4) Rocket Turret AA detects fogged enemy Thopter;
       5) UD_NO_T retaliation clears stale U_ROUTEI/U_ROUTEN."""
    sy = b.sym
    sc = Scene(b, st["M9"], "reg_r3_cb")
    sc.var("END_CLK", 0o140000); sc.var("REINF_N", 0)
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)

    # 1) Dormant enemy Palace (HF_ACTIVE==0 on house 4) + damaged Sardaukar Windtrap (slot 36)
    sc.set("h", 4, H_FLAGS=0, H_CREDITS=2000)
    sc.set("h", 0, H_FLAGS=0)
    sc.set("s", 35, O_FLAGS=7, O_TYPE=2, O_HOUSE=4,
           O_POSX=10 * 256, O_POSY=10 * 256, O_HP=1000, S_HPMAX=1000,
           S_STATE=1, S_COUNTDN=0, S_FLAGS2=0)
    sc.set("s", 36, O_FLAGS=7, O_TYPE=9, O_HOUSE=4,
           O_POSX=14 * 256, O_POSY=10 * 256, O_HP=200, S_HPMAX=400,
           S_STATE=0, S_FLAGS2=0)
    sc.run(80)
    sc.sample()   # s_dorm

    # Remove dormant test structs; unveil (38..52, 38..52) for local tests
    sc.set("s", 35, O_FLAGS=0); sc.set("s", 36, O_FLAGS=0)
    for row in range(38, 53):
        sc.poke(sy["MAP_FOG"] + row * 8 + 4, 0xFFFF)
        sc.poke(sy["MAP_FOG"] + row * 8 + 6, 0xFFFF)

    # 2) Saboteur 0-delay adjacent detonate + mid-route building replan:
    #    Ordos Saboteur (slot 0) at (42,40) walks east to stamped 2x2 Atreides Windtrap (slot 35) at (44..45,40..41);
    #    Atreides Tank (slot 1) at (40,46) moves east to (44,46) while we stamp a Wall at (42,46) mid-route!
    sand_ic = b.idx_of[127]
    wall_ic = b.idx_of[34]
    for wy in (40, 41, 45, 46, 47):
        for wx in range(40, 46, 2):
            sc.poke(sy["MAP_ICON"] + wy * 64 + wx, sand_ic | (sand_ic << 8))
    # Stamp real Windtrap land-12 tiles ($0FB..$0FE = 251..254) so GIVEUP_P -> SS_BLK -> GIVEUP_G runs!
    sc.poke(sy["MAP_ICON"] + 40 * 64 + 44, b.idx_of[251] | (b.idx_of[252] << 8))
    sc.poke(sy["MAP_ICON"] + 41 * 64 + 44, b.idx_of[253] | (b.idx_of[254] << 8))
    sc.set("s", 35, O_FLAGS=7, O_TYPE=9, O_HOUSE=1,
           O_POSX=44 * 256, O_POSY=40 * 256, O_HP=400, S_HPMAX=400)
    sc.unit(0, 6, 2, 42, 40, 40, ATTACK, U_TARGATK=0x8000 | 36, U_FIREDEL=64 << 8)
    sc.unit(1, 9, 1, 40, 46, 200, MOVE, U_GOALX=44, U_GOALY=46, U_FIREDEL=64 << 8)
    sc.run(22)
    # Stamp Wall on (42,46) mid-route while Tank is at (40..41,46) -> must replan around (42,46)!
    sc.poke(sy["MAP_ICON"] + 46 * 64 + 42, wall_ic | (sand_ic << 8))
    sc.run(110)
    sc.sample()   # s_sab: Saboteur already detonated (< 135 frames, far below 600-frame freeze!)
    sc.run(320)
    sc.sample()   # s_replan: Tank reached (44,46) around the newly stamped Wall!

    # 3) 5-HP Thopter self-splash immunity + 0 score/killed on Thopter death + AA on fogged Thopter + UD_NO_T route clear
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    sc.set("s", 35, O_FLAGS=0)
    sc.var("KILLED_ENEMY", 0); sc.var("KILLED_ALLIED", 0); sc.var("SCORE", 0)
    # 3a) 5-HP Atreides Thopter (slot 0) right above Sardaukar Tank (slot 1) shoots MiniRocket -> survives own splash!
    sc.unit(0, 1, 1, 43, 45, 5, STOP, U_DESTX=43 * 256 + 128, U_DESTY=45 * 256 + 128,
            U_TARGATK=2, U_AMOUNT=0, U_FIREDEL=0)
    sc.unit(1, 9, 4, 43, 45, 200, STOP)
    # 3b) UD_NO_T stale route clear: idle Sardaukar Tank (slot 2, U_TARGATK=0) with stale U_ROUTEI=3, U_ROUTEN=5
    #     shot by Atreides Tank (slot 3) -> retargets slot 3 (4) AND clears U_ROUTEI/U_ROUTEN == 0!
    sc.unit(2, 9, 4, 48, 46, 200, GUARD, U_ROUTEI=3 | (5 << 8))
    sc.unit(3, 9, 1, 46, 46, 200, ATTACK, U_TARGATK=3, U_FIREDEL=64 << 8)
    sc.var("CB_CLK", 4); sc.var("MV_CLK", 0)
    sc.run(65)
    sc.sample("KILLED_ENEMY", "SCORE")   # s_th1

    # 3c) Rocket Turret AA detects FOGGED enemy Thopter (HP=5) & kills it -> 0 KILLED_ENEMY, 0 SCORE!
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    sc.var("KILLED_ENEMY", 0); sc.var("SCORE", 0)
    # Fog cells around (48, 41) completely (bit 0 of byte +6 = col 48..55)!
    for row in range(38, 45):
        sc.poke(sy["MAP_FOG"] + row * 8 + 6, 0)
    sc.set("s", 36, O_FLAGS=7, O_TYPE=16, O_HOUSE=1,
           O_POSX=46 * 256, O_POSY=44 * 256, O_HP=250, S_HPMAX=250, S_COUNTDN=0)
    # Fogged enemy Thopter flying SW (face=160) toward turret so homing ARocket intercepts cleanly
    sc.unit(0, 1, 4, 48, 41, 5, STOP, U_DESTX=48 * 256 + 128, U_DESTY=41 * 256 + 128,
            U_FIREDEL=160 << 8, U_DELAY=20)
    sc.var("CB_CLK", 4)
    sc.run(12)
    sc.sample()   # s_aa0: Rocket Turret already fired TurretRocket at fogged Thopter!
    sc.run(150)
    sc.sample("KILLED_ENEMY", "SCORE", "RESTARTS")   # s_aa

    s_dorm, s_sab, s_replan, s_th1, s_aa0, s_aa = sc.go()

    dorm_ok = (s_dorm.w("s", 35, "S_STATE") == 1
               and not s_dorm.slots(shots=True)
               and (s_dorm.w("s", 36, "S_FLAGS2") & 4) == 0
               and s_dorm.w("s", 36, "O_HP") == 200)
    sab_ok = ((s_sab.w("u", 0, "O_FLAGS") & 1) == 0
              and (s_sab.w("s", 35, "O_FLAGS") & 1) == 0)
    replan_ok = ((s_replan.w("u", 1, "O_POSX") >> 8, s_replan.w("u", 1, "O_POSY") >> 8) == (44, 46))
    th_self_ok = ((s_th1.w("u", 0, "O_FLAGS") & 1) == 1
                  and s_th1.w("u", 0, "O_HP") == 5
                  and s_th1.w("u", 1, "O_HP") < 200)
    ud_route_ok = (s_th1.w("u", 2, "U_TARGATK") == 4
                   and s_th1.w("u", 2, "U_ROUTEI") == 0)
    aa_fired = any(s_aa0.w("u", i, "U_ORIGIN") == (0x8000 | 37) for i in s_aa0.slots(shots=True))
    aa_ok = (aa_fired and (s_aa.w("u", 0, "O_FLAGS") & 1) == 0
             and s_aa.words["KILLED_ENEMY"] == 0
             and s_aa.words["SCORE"] == 0
             and s_aa.words["RESTARTS"] == 0)
    return [
        (dorm_ok and sab_ok and replan_ok,
         "Round-3 AI/move: dormant Palace quiet, 0-delay Saboteur detonate & mid-route wall replan",
         f"dorm(st={s_dorm.w('s',35,'S_STATE')},hp={s_dorm.w('s',36,'O_HP')}) "
         f"sab(ufl={s_sab.w('u',0,'O_FLAGS')},sfl={s_sab.w('s',35,'O_FLAGS')}) "
         f"tank=({s_replan.w('u',1,'O_POSX')>>8},{s_replan.w('u',1,'O_POSY')>>8})"),
        (th_self_ok and ud_route_ok and aa_ok,
         "Round-3 combat: Thopter self-splash immunity, fogged AA + 0 flyer score & UD_NO_T route clear",
         f"th(hp={s_th1.w('u',0,'O_HP')},ehp={s_th1.w('u',1,'O_HP')}) "
         f"ud(tg={s_th1.w('u',2,'U_TARGATK')},ri={s_th1.w('u',2,'U_ROUTEI')}) "
         f"aa(fired={aa_fired},fl={s_aa.w('u',0,'O_FLAGS')},ke={s_aa.words['KILLED_ENEMY']},sc={s_aa.words['SCORE']})"),
    ]


def round3_econ_carry_regressions(b, st):
    """Round-3 live economy/carryall/production regressions:
       1) HARV_ORDER_REF adjacent to busy Refinery halts moving/attacking Harvester & clears U_ROUTEI/U_HF;
       2) Convoy-halted Harvester (U_TARGMOV!=0) clears harvest dust in HA_ONE;
       3) CA_DROP_HERE hovers (U_DELAY=8) when ground drop cell is occupied, then lands once cleared;
       4) Newly produced Thopter initializes U_AMOUNT=1 (break-off first per unit.emc:1624);
       5) Refinery refine clamps credits at H_STORAGE."""
    sy = b.sym
    sc = Scene(b, st["M9"], "reg_r3_ec")
    sc.var("END_CLK", 0o140000); sc.var("REINF_N", 0)
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    for row in range(42, 54):
        sc.poke(sy["MAP_FOG"] + row * 8 + 4, 0xFFFF)
        sc.poke(sy["MAP_FOG"] + row * 8 + 6, 0xFFFF)

    # 1) HARV_ORDER_REF adjacent busy Refinery (slot 35 at 45..47, 46..47, S_STATE=1)
    #    Position cursor over (46,46) FIRST, then place moving Harvester at (44,46) & click immediately!
    ref_a = sy["STRUCTS"] + 35 * sy["S_STRIDE"]
    sc.set("s", 35, O_FLAGS=7, O_TYPE=12, O_HOUSE=1,
           O_POSX=45 * 256, O_POSY=46 * 256, O_HP=900, S_HPMAX=900, S_STATE=1)
    sc.var("CUR_X", 46 * 32 + 16); sc.var("CUR_Y", 46 * 32 + 16)
    sc.run(25)
    sc.unit(0, 16, 1, 44, 46, 150, MOVE, U_GOALX=50, U_GOALY=46,
            U_TARGATK=99, U_ROUTEI=1 | (4 << 8), U_ACTION=MOVE | (2 << 8))  # U_HF=2
    sc.var("SELECTED", 0)
    sc.lines += tap(15)   # click busy Refinery while Harvester is still adjacent at (44,46)!
    sc.sample()   # s_hor

    # 2) Convoy-halted Harvester on spice clears harvest dust (U_HF 2 -> 0) in HA_ONE
    sp_ic = b.idx_of[191]
    sc.poke(sy["MAP_ICON"] + 50 * 64 + 44, sp_ic | (sp_ic << 8))
    sc.unit(1, 16, 1, 44, 50, 150, STOP, U_TARGMOV=1, U_ACTION=STOP | (2 << 8))
    sc.var("HARV_ACLK", 9)
    sc.run(25)
    sc.sample()   # s_dust

    # 3) CA_DROP_HERE hovers when all 8 neighbors are Walls and center (42,46) is occupied by Tank slot 4,
    #    then lands cleanly on (42,46) once the blocker is cleared!
    sand_ic = b.idx_of[127]
    wall_ic = b.idx_of[34]
    # Ring (42,46) with walls on all 8 neighbors: cols 41..43 x rows 45,47 + (41,46),(43,46); center (42,46)=sand
    sc.poke(sy["MAP_ICON"] + 45 * 64 + 40, (wall_ic << 8) | sand_ic)  # (41,45)=wall
    sc.poke(sy["MAP_ICON"] + 45 * 64 + 42, (wall_ic << 8) | wall_ic)  # (42,45),(43,45)=wall
    sc.poke(sy["MAP_ICON"] + 46 * 64 + 40, (wall_ic << 8) | sand_ic)  # (41,46)=wall
    sc.poke(sy["MAP_ICON"] + 46 * 64 + 42, (wall_ic << 8) | sand_ic)  # (42,46)=sand, (43,46)=wall
    sc.poke(sy["MAP_ICON"] + 47 * 64 + 40, (wall_ic << 8) | sand_ic)  # (41,47)=wall
    sc.poke(sy["MAP_ICON"] + 47 * 64 + 42, (wall_ic << 8) | wall_ic)  # (42,47),(43,47)=wall
    u2_a = sy["UNITS"] + 2 * sy["U_STRIDE"]
    sc.unit(2, 9, 1, 42, 46, 200, STOP, O_FLAGS=0o13)  # hidden Tank cargo
    sc.unit(4, 9, 1, 42, 46, 200, STOP)                # blocks center (42,46)!
    sc.unit(3, 0, 1, 42, 46, 100, STOP, U_GOALX=42, U_GOALY=46,
            U_DESTX=42 * 256 + 128, U_DESTY=46 * 256 + 128,
            U_REFINE=u2_a, U_AMOUNT=5, U_DELAY=0)      # CA_DELIVER_FLD arriving at (42,46)
    sc.var("CB_CLK", 4)
    sc.run(8)
    sc.sample()   # s_hov: still carrying, U_DELAY > 0, cargo still hidden!
    sc.set("u", 4, O_FLAGS=0)  # clear blocker
    sc.run(60)
    sc.sample()   # s_drop: dropped cleanly onto (42,46)!

    # 4) Newly spawned Thopter from HiTech Factory (slot 36) starts with U_AMOUNT == 1
    sc.set("s", 36, O_FLAGS=7, O_TYPE=5, O_HOUSE=1,
           O_POSX=40 * 256, O_POSY=48 * 256, O_HP=500, S_HPMAX=500,
           S_STATE=1, S_OBJTYPE=1, S_COUNTDN=0, S_FLAGS2=sy["SF_UNIT"])
    sc.var("PROD_CLK", 28)
    sc.run(35)
    sc.sample()   # s_thsp

    # 5) Refinery refine clamps credits at H_STORAGE (1000 cr)
    sc.set("h", 1, H_CREDITS=995, H_STORAGE=1000)
    sc.var("NO_SILO", 0)
    u5_a = sy["UNITS"] + 5 * sy["U_STRIDE"]
    sc.unit(5, 16, 1, 46, 47, 150, STOP, O_FLAGS=0o13, U_REFINE=ref_a, U_AMOUNT=50)
    sc.set("s", 35, S_STATE=2, O_TYPE=12 | (6 << 8))  # S_LINKED=6 (slot 5 + 1)
    sc.var("REF_CLK", 43)
    sc.run(20)
    sc.sample("RESTARTS")   # s_ref

    s_hor, s_dust, s_hov, s_drop, s_thsp, s_ref = sc.go()

    hor_ok = (s_hor.w("u", 0, "U_REFINE") == ref_a
              and s_hor.byte("u", 0, "U_ACTION") == STOP
              and s_hor.w("u", 0, "U_TARGATK") == 0
              and s_hor.w("u", 0, "U_ROUTEI") == 0
              and s_hor.byte("u", 0, "U_HF") == 0)
    dust_ok = (s_dust.byte("u", 1, "U_HF") == 0)
    hov_ok = (s_hov.w("u", 3, "U_REFINE") == u2_a
              and s_hov.w("u", 3, "U_DELAY") >= 4
              and (s_hov.w("u", 2, "O_FLAGS") & 8) == 8)
    drop_ok = (s_drop.w("u", 3, "U_REFINE") == 0
               and (s_drop.w("u", 2, "O_FLAGS") & 9) == 1
               and (s_drop.w("u", 2, "O_POSX") >> 8, s_drop.w("u", 2, "O_POSY") >> 8) == (42, 46))
    th_slots = [i for i in s_thsp.slots() if s_thsp.byte("u", i, "O_TYPE") == 1]
    th_amt_ok = (len(th_slots) == 1 and s_thsp.byte("u", th_slots[0], "U_AMOUNT") == 1)
    ref_ok = (s_ref.w("h", 1, "H_CREDITS") == 1000
              and s_ref.byte("u", 5, "U_AMOUNT") < 50
              and s_ref.words["RESTARTS"] == 0)
    return [
        (hor_ok and dust_ok and ref_ok,
         "Round-3 economy: HARV_ORDER_REF halts adjacent unit, convoy clears dust & H_STORAGE cap",
         f"hor(act={s_hor.byte('u',0,'U_ACTION')},tg={s_hor.w('u',0,'U_TARGATK')},ri={s_hor.w('u',0,'U_ROUTEI')},hf={s_hor.byte('u',0,'U_HF')}) "
         f"dust_hf={s_dust.byte('u',1,'U_HF')} ref(cr={s_ref.w('h',1,'H_CREDITS')},amt={s_ref.byte('u',5,'U_AMOUNT')})"),
        (hov_ok and drop_ok and th_amt_ok,
         "Round-3 carryall/prod: CA_DROP_HERE hovers on blocked ground drop & new Thopter U_AMOUNT=1",
         f"hov(ref={s_hov.w('u',3,'U_REFINE')==u2_a},del={s_hov.w('u',3,'U_DELAY')}) "
         f"drop(ref={s_drop.w('u',3,'U_REFINE')},fl={s_drop.w('u',2,'O_FLAGS')}) "
         f"th_slots={th_slots} amt={[s_thsp.byte('u',i,'U_AMOUNT') for i in th_slots]}"),
    ]


def round4_combat_ai_regressions(b, st):
    """Round-4 live combat/AI regressions (every assertion non-vacuous):
       1) Layout-3 (2x2) diagonal range-2 Soldier damages 2x2 Windtrap without stalling;
       2) Shooter death scrubs airborne projectile U_ORIGIN to 0 while projectile stays alive;
       3) Saboteur (type 6) prefers enemy Windtrap (score 101) over adjacent Devastator (score 356);
       4) Devastator (type 11) killed by 4-dmg Soldier deals 100-dmg AoE (drops u6 by >=25 HP);
       5) Loaded Harvester (type 16) death on sand spills spice;
       6) Enemy Repair Facility destruction refunds 150% M9 buildCredits & clamps unsigned at 32000;
       7) Atreides ready Palace (S_STATE=1) refuses Fremen launch at 5 live, spawns 2 at 4 live;
       8) Sandworm ACT_AMBUSH sleeps in fog, ignores non-ground/struct prey (LAND_OF=255) & dist 192,
          then swallows sand prey at <= 128 & updates KILLED_ALLIED;
       9) AI HiTech produces Carryall at <2 flyers and refuses at 2 flyers."""
    sy = b.sym
    sc = Scene(b, st["M9"], "reg_r4_ca")
    sc.var("END_CLK", 0o140000); sc.var("REINF_N", 0)
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    for i in range(sy["MAX_STRUCT"]):
        sc.set("s", i, O_FLAGS=0)
    for row in range(42, 54):
        sc.poke(sy["MAP_FOG"] + row * 8 + 4, 0xFFFF)
        sc.poke(sy["MAP_FOG"] + row * 8 + 6, 0xFFFF)

    # 1) Layout-3 (2x2) diagonal range-2: Soldier at (44,47) vs enemy 2x2 Windtrap (type 9) at (45,45)
    #    Centre of 2x2 Windtrap is (46.0,46.0); Soldier at (44.5,47.5) -> dx=384, dy=-384 -> dist=576.
    #    Old layout #4. gave range 512 (576 > 512 -> stalled!); fixed layout #3. gives 512+256=768!
    sc.set("s", 0, O_FLAGS=3, O_TYPE=9, O_HOUSE=4,
           O_POSX=45 * 256, O_POSY=45 * 256, O_HP=400, S_HPMAX=400)
    sc.unit(0, 4, 1, 44, 47, 20, GUARD, U_FIREDEL=32 << 8)
    sc.var("CB_CLK", 4)
    sc.run(80)
    sc.sample()   # s_lay3

    # 2) Airborne projectile U_ORIGIN (1-based: slot 1 -> 2) scrubbed to 0 when shooter (slot 1) dies
    sc.set("s", 0, O_FLAGS=0); sc.set("u", 0, O_FLAGS=0)
    sc.unit(1, 9, 1, 42, 46, 1, STOP)                        # shooter slot 1 (1 HP)
    sc.unit(2, 9, 4, 44, 46, 200, STOP)                      # enemy Tank kills slot 1
    sc.unit(32, 23, 1, 43, 46, 10, MOVE,                     # airborne Bullet from slot 1 (U_ORIGIN=2)
            U_ORIGIN=2, U_DESTX=58 * 256, U_DESTY=46 * 256,
            U_SPEED=1 | (64 << 8), U_FIREDEL=20 | (64 << 8), U_DIST=0x7FFF)
    sc.set("u", 2, U_ACTION=ATTACK, U_TARGATK=2, U_FIREDEL=192 << 8, U_DELAY=0)
    sc.var("CB_CLK", 4)
    sc.run(40)
    sc.sample()   # s_orig

    # 3) Saboteur (type 6) prefers enemy Windtrap (s1 at d=3, score 101) over adjacent Devastator (u4 at d=1, score 356!)
    for i in (1, 2, 32):
        sc.set("u", i, O_FLAGS=0)
    sc.set("s", 1, O_FLAGS=3, O_TYPE=9, O_HOUSE=4,
           O_POSX=48 * 256, O_POSY=46 * 256, O_HP=400, S_HPMAX=400)
    sc.unit(4, 11, 4, 46, 46, 400, STOP)                     # adjacent high-priority Devastator (score 356 >> 101!)
    sc.unit(3, 6, 1, 45, 46, 10, HUNT)                       # player Saboteur
    sc.var("CB_CLK", 4)
    sc.run(15)
    sc.sample()   # s_sab

    # 4 & 5 & 6) Devastator (u5) killed by 4-dmg Soldier deals 100-dmg AoE to u6 at dx=72 (HP 200 -> <=175);
    #            Loaded Harvester (u7) death on sand spills spice;
    #            Enemy Repair Facility (s1, buildCredits=700, M9 150%=1050) + H_CREDITS=31800 -> 32850
    #            (wraps signed 16-bit!) clamps cleanly to 32000 via unsigned BLOS!
    for i in (3, 4):
        sc.set("u", i, O_FLAGS=0)
    sand_ic = b.idx_of[127]
    sc.poke(sy["MAP_ICON"] + 50 * 64 + 44, sand_ic | (sand_ic << 8))
    sc.poke(sy["MAP_ICON"] + 50 * 64 + 46, sand_ic | (sand_ic << 8))
    sc.set("h", 4, H_CREDITS=31800, H_FLAGS=0o10)
    sc.set("s", 1, O_FLAGS=3, O_TYPE=13, O_HOUSE=4,          # Repair Facility (700 cr -> 1050 M9 refund)
           O_POSX=48 * 256, O_POSY=46 * 256, O_HP=1, S_HPMAX=700)
    sc.unit(5, 11, 4, 45, 48, 1, STOP)                       # 1-HP Devastator at (45*256+128, 48*256+128)
    sc.unit(6, 9, 1, 45, 48, 200, STOP,                      # bystander Tank at dx=+72 (< 256!)
            O_POSX=45 * 256 + 200, O_POSY=48 * 256 + 128)
    sc.unit(7, 16, 4, 45, 50, 1, STOP, U_AMOUNT=64)          # 1-HP loaded Harvester on sand
    sc.unit(8, 10, 1, 46, 46, 300, ATTACK, U_TARGATK=0x8002, U_FIREDEL=64 << 8)  # kills s1 (1-based 2!)
    sc.unit(9, 4, 1, 44, 48, 20, ATTACK, U_TARGATK=6, U_FIREDEL=64 << 8)         # 4-dmg Soldier kills Devastator u5
    sc.unit(10, 10, 1, 44, 50, 300, ATTACK, U_TARGATK=8, U_FIREDEL=64 << 8)      # kills Harvester u7
    sc.var("CB_CLK", 4)
    sc.run(80)
    sc.sample(sy["MAP_ICON"] + 50 * 64 + 44)  # s_dies

    # 7) Atreides ready Palace (S_STATE=1!): with 5 live Fremen, launch refused (stays S_STATE=1, cnt=5);
    #    positive control: remove 1 Fremen (4 live) -> exact same launch spawns 2 Fremen (cnt=6) & resets S_STATE=0!
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    sc.set("s", 1, O_FLAGS=0)
    for i in range(5):
        sc.unit(i, 3, 3, 40 + i, 44, 110, STOP)
    sc.set("s", 2, O_FLAGS=3, O_TYPE=2, O_HOUSE=1,
           O_POSX=42 * 256, O_POSY=46 * 256, O_HP=1000, S_HPMAX=1000, S_STATE=1, S_COUNTDN=0)
    sc.var("CUR_X", 43 * 32 + 16); sc.var("CUR_Y", 47 * 32 + 16)
    sc.run(30)
    sc.lines += tap(30) + tap(30)      # open Palace modal -> click Launch (refused at 5 live!)
    sc.sample()   # s_frem5
    sc.set("u", 4, O_FLAGS=0)          # drop to 4 live Fremen -> positive control!
    sc.lines += tap(30) + tap(30)      # open Palace modal -> click Launch (succeeds -> 6 live, S_STATE=0!)
    sc.sample()   # s_frem6

    # 8) Sandworm ACT_AMBUSH sleeps in fog; awake worm ignores non-ground struct tile (LAND_OF=255) & dist 192 (>128),
    #    then swallows sand prey at <= 128 & updates KILLED_ALLIED!
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    sc.set("s", 2, O_FLAGS=0)
    sc.var("KILLED_ALLIED", 0)
    # Place non-ground tile 0 (LAND_OF == 255!) at (42,51) and sand at (42,52)..(43,52)
    sc.poke(sy["MAP_ICON"] + 51 * 64 + 42, 0 | (sand_ic << 8))
    sc.poke(sy["MAP_ICON"] + 52 * 64 + 42, sand_ic | (sand_ic << 8))
    sc.poke(sy["MAP_FOG"] + 52 * 8 + 4, 0)                   # fog row 52 cols 32..47
    sc.unit(0, 25, 0, 42, 52, 1000, 8, O_HOUSE=0 | (1 << 8)) # Sandworm ACT_AMBUSH in fog at (42*256+128, 52*256+128)
    sc.unit(1, 9, 1, 42, 52, 200, STOP,                      # Tank at dx=+192 (> 128, <= 256!)
            O_POSX=43 * 256 + 64, O_POSY=52 * 256 + 128)
    sc.unit(2, 9, 1, 42, 51, 200, STOP)                      # Tank on struct tile (LAND_OF=255 -> ignored!)
    sc.var("CB_CLK", 4)
    sc.run(30)
    sc.sample("KILLED_ALLIED")   # s_worm0: fogged Ambush worm sleeps (u1 & u2 alive)
    sc.poke(sy["MAP_FOG"] + 52 * 8 + 4, 0xFFFF)              # unfog (42,52) -> wakes worm!
    sc.var("CB_CLK", 4)
    sc.run(8)                                                # 1 CB tick: dist 192 > 128 -> NOT swallowed yet!
    sc.sample("KILLED_ALLIED")   # s_worm1: u1 NOT swallowed at dx=192, u2 on struct ignored!
    sc.set("u", 1, O_POSX=42 * 256 + 128, O_POSY=52 * 256 + 128)  # move u1 to dist <= 128!
    sc.run(40)
    sc.sample("KILLED_ALLIED")   # s_worm2: u1 swallowed, u2 on struct tile still alive!

    # 9) AI HiTech Factory (type 5) produces Carryall (type 0) when <2 flyers, and refuses when house has 2 flyers!
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    sc.set("h", 4, H_CREDITS=2000, H_MAXUNIT=20, H_FLAGS=0o10)
    sc.set("s", 3, O_FLAGS=3, O_TYPE=5, O_HOUSE=4,
           O_POSX=42 * 256, O_POSY=46 * 256, O_HP=500, S_HPMAX=500, S_STATE=0, S_OBJTYPE=0xFFFF)
    sc.var("PROD_CLK", 28)
    sc.run(35)
    sc.sample()   # s_ht0: starts Carryall (S_STATE=1, S_OBJTYPE=0)
    sc.set("s", 3, S_STATE=0, S_OBJTYPE=0xFFFF)
    sc.unit(0, 0, 4, 40, 46, 100, STOP)                      # 2 live House-4 flyers -> cap hit!
    sc.unit(1, 1, 4, 41, 46, 50, STOP)
    sc.var("PROD_CLK", 28)
    sc.run(35)
    sc.sample("RESTARTS")   # s_ht1: stays idle (S_STATE=0) at 2-flyer cap!

    s_lay3, s_orig, s_sab, s_dies, s_frem5, s_frem6, s_worm0, s_worm1, s_worm2, s_ht0, s_ht1 = sc.go()

    lay3_ok = (s_lay3.w("s", 0, "O_HP") < 400)
    orig_ok = ((s_orig.w("u", 1, "O_FLAGS") & 1) == 0
               and (s_orig.w("u", 32, "O_FLAGS") & 1) == 1
               and s_orig.w("u", 32, "U_ORIGIN") == 0)
    sab_ok = (s_sab.w("u", 3, "U_TARGATK") == (0x8000 | 2))
    dev_ok = ((s_dies.w("u", 5, "O_FLAGS") & 1) == 0 and s_dies.w("u", 6, "O_HP") <= 175)
    sp_w = s_dies.words[sy["MAP_ICON"] + 50 * 64 + 44]
    harv_sp_ok = ((s_dies.w("u", 7, "O_FLAGS") & 1) == 0
                  and ((sp_w >> 8) != sand_ic or (sp_w & 0xFF) != sand_ic))
    refund_ok = ((s_dies.w("s", 1, "O_FLAGS") & 1) == 0 and s_dies.w("h", 4, "H_CREDITS") == 32000)
    frem5_cnt = sum(1 for i in s_frem5.slots() if s_frem5.byte("u", i, "O_HOUSE") == 3)
    frem6_cnt = sum(1 for i in s_frem6.slots() if s_frem6.byte("u", i, "O_HOUSE") == 3)
    frem_ok = (frem5_cnt == 5 and s_frem5.w("s", 2, "S_STATE") == 1
               and frem6_cnt == 6 and s_frem6.w("s", 2, "S_STATE") == 0)
    worm_ok = ((s_worm0.w("u", 1, "O_FLAGS") & 1) == 1 and s_worm0.words["KILLED_ALLIED"] == 0
               and (s_worm1.w("u", 1, "O_FLAGS") & 1) == 1 and s_worm1.words["KILLED_ALLIED"] == 0
               and (s_worm2.w("u", 1, "O_FLAGS") & 1) == 0 and s_worm2.words["KILLED_ALLIED"] == 1
               and (s_worm2.w("u", 2, "O_FLAGS") & 1) == 1)
    ht_ok = (s_ht0.w("s", 3, "S_STATE") == 1 and s_ht0.w("s", 3, "S_OBJTYPE") == 0
             and s_ht1.w("s", 3, "S_STATE") == 0
             and s_ht1.words["RESTARTS"] == 0)
    return [
        (lay3_ok and orig_ok and sab_ok and dev_ok and harv_sp_ok and refund_ok,
         "Round-4 combat: layout-3 diag range, proj U_ORIGIN scrub, Saboteur struct pref, Devastator AoE, Harv spice & AI refund clamp",
         f"lay3_hp={s_lay3.w('s',0,'O_HP')} orig=(fl={s_orig.w('u',32,'O_FLAGS')},o={s_orig.w('u',32,'U_ORIGIN')}) "
         f"sab_tg=0x{s_sab.w('u',3,'U_TARGATK'):x} dev_adj_hp={s_dies.w('u',6,'O_HP')} h_sp=0x{sp_w:x} ref_cr={s_dies.w('h',4,'H_CREDITS')}"),
        (frem_ok and worm_ok and ht_ok,
         "Round-4 AI: Fremen 6-unit cap (+pos), Sandworm ACT_AMBUSH/LAND_OF=255/<=128/score & AI HiTech 2-flyer cap",
         f"frem=({frem5_cnt}:st{s_frem5.w('s',2,'S_STATE')}->{frem6_cnt}:st{s_frem6.w('s',2,'S_STATE')}) "
         f"worm(u1={s_worm0.w('u',1,'O_FLAGS')}->{s_worm1.w('u',1,'O_FLAGS')}->{s_worm2.w('u',1,'O_FLAGS')},u2={s_worm2.w('u',2,'O_FLAGS')},ka={s_worm2.words['KILLED_ALLIED']}) "
         f"ht(st={s_ht0.w('s',3,'S_STATE')}->{s_ht1.w('s',3,'S_STATE')},ot={s_ht0.w('s',3,'S_OBJTYPE')})"),
    ]


def round4_move_econ_prod_ppu_regressions(b, st):
    """Round-4 live move/econ/prod/PPU regressions:
       1) SF_UPG priority > SF_REPAIR in PROD_ONE & no partial-credit leniency when SF_UPG set;
       2) Starport-delivered Thopter (CA_UNH_GO) lands with ACT_STOP & U_AMOUNT=1;
       3) AS_STP Stop order on Harvester clears U_TARGMOV (breaks convoy);
       4) Tick-900 enemy replacement Harvester spawns with U_SEEN = FOG_BIT(house) (not 0xFF);
       5) Carryall CA_DR_J busy Refinery falls back cleanly to FIND_PARK (preserves R2/U_TARGMOV);
       6) Battle song active with non-zero AY1+AY2 volumes (PP_MUS_INIT & tick-0 drum envelope)."""
    sy = b.sym
    sc = Scene(b, st["M9"], "reg_r4_mp")
    sc.var("END_CLK", 0o140000); sc.var("REINF_N", 0)
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    for i in range(sy["MAX_STRUCT"]):
        sc.set("s", i, O_FLAGS=0)
    for row in range(42, 54):
        sc.poke(sy["MAP_FOG"] + row * 8 + 4, 0xFFFF)
        sc.poke(sy["MAP_FOG"] + row * 8 + 6, 0xFFFF)

    # 1) SF_UPG priority > SF_REPAIR + strict full-slice credit check (1 credit < slice -> stalls!)
    #    ConYard (type 8) damaged (500/1000 HP) with BOTH SF_UPG (10o) and SF_REPAIR (4) set, 1 credit:
    #    must NOT repair HP and must NOT advance S_COUNTDN with only 1 credit!
    sc.set("h", 1, H_CREDITS=1, H_BUILT=0xFFFF, H_BUILTH=0xFFFF)
    sc.set("s", 0, O_FLAGS=3, O_TYPE=8, O_HOUSE=1,
           O_POSX=42 * 256, O_POSY=46 * 256, O_HP=500, S_HPMAX=1000,
           S_STATE=1, S_OBJTYPE=8, S_COUNTDN=10 * 256,
           S_FLAGS2=sy["SF_UPG"] | sy["SF_REPAIR"])
    sc.var("PROD_CLK", 28)
    sc.run(40)
    sc.sample()   # s_upg0: stalled (HP still 500, countdn still 2560, credits still 1!)
    sc.set("h", 1, H_CREDITS=500)
    sc.var("PROD_CLK", 28)
    sc.run(40)
    sc.sample()   # s_upg1: upgrade advanced (countdn < 2560, HP still 500 -> UPG > REPAIR!)

    # 2) Starport-delivered Thopter (CA_DELIV_PARK=1 -> CA_UNH_GO) gets ACT_STOP & U_AMOUNT == 1
    sc.set("s", 0, O_FLAGS=0)
    u1_a = sy["UNITS"] + 1 * sy["U_STRIDE"]
    sc.set("s", 1, O_FLAGS=3, O_TYPE=11, O_HOUSE=1,
           O_POSX=44 * 256, O_POSY=46 * 256, O_HP=500, S_HPMAX=500, S_STATE=0)
    sc.unit(1, 1, 1, 45, 47, 50, MOVE, O_FLAGS=0o13, U_AMOUNT=0)  # hidden Thopter cargo (U_AMOUNT=0!)
    sc.unit(0, 0, 1, 45, 47, 100, STOP, O_FLAGS=0o27,             # Frigate/delivery Carryall arriving
            U_GOALX=45, U_GOALY=47, U_DESTX=45 * 256 + 128, U_DESTY=47 * 256 + 128,
            U_REFINE=u1_a, U_AMOUNT=1, U_TARGMOV=sy["STRUCTS"] + 1 * sy["S_STRIDE"])
    sc.var("CB_CLK", 4)
    sc.run(25)
    sc.sample()   # s_th

    # 3) AS_STP Stop order clears U_TARGMOV (convoy) when selected Harvester clicks enemy building
    #    Keep an ALIVE leader in slot 4 so AI_FOLLOW preserves U_TARGMOV=5 until AS_STP runs!
    sc.set("u", 0, O_FLAGS=0); sc.set("u", 1, O_FLAGS=0); sc.set("s", 1, O_FLAGS=0)
    sc.set("s", 1, O_FLAGS=3, O_TYPE=9, O_HOUSE=4,
           O_POSX=47 * 256, O_POSY=46 * 256, O_HP=400, S_HPMAX=400)
    sc.unit(4, 9, 1, 45, 45, 200, STOP)                   # alive convoy leader (slot 4 -> ref 5!)
    sc.unit(2, 16, 1, 45, 46, 150, MOVE, U_GOALX=50, U_GOALY=46, U_TARGMOV=5)
    sc.var("SELECTED", 2)
    sc.var("CUR_X", 47 * 32 + 16); sc.var("CUR_Y", 46 * 32 + 16)
    sc.run(25)
    sc.sample()   # s_stp0: prove U_TARGMOV is STILL 5 before AS_STP click!
    sc.var("HARV_CLK", 0)
    sc.lines += tap(8)
    sc.sample()   # s_stp1: AS_STP cleared U_TARGMOV -> 0 & ACT_STOP!

    # 4) Tick-900 enemy replacement Harvester spawns with U_SEEN == FOG_BIT(4) (0x10), NOT 0xFF!
    sc.set("u", 2, O_FLAGS=0); sc.set("u", 4, O_FLAGS=0); sc.set("s", 1, O_FLAGS=0)
    sc.set("s", 2, O_FLAGS=3, O_TYPE=12, O_HOUSE=4,
           O_POSX=10 * 256, O_POSY=10 * 256, O_HP=900, S_HPMAX=900, S_STATE=0)
    sc.set("h", 4, H_CREDITS=0, H_MAXUNIT=20)
    sc.var("PWR_CLK", 899)   # trigger 900-tick ECON_PWR_STEP -> CHECK_HARV on next tick!
    sc.run(30)
    sc.sample()   # s_hrep

    # 5) Carryall CA_DELIV_DOCK=3 -> CA_DR_J busy Refinery falls back cleanly to FIND_PARK (preserves R2/U_TARGMOV!):
    #    Block ALL 3 free 8-neighbors of (45,47) ((44,48),(45,48),(46,48)) with friendly units so old R2=0
    #    (CA_FIND_NB) cannot drop; only FIND_PARK(ref) succeeds and lands u4 at Refinery perimeter (43,45)!
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    sc.set("s", 2, O_FLAGS=0)
    ref_a = sy["STRUCTS"] + 3 * sy["S_STRIDE"]
    sc.set("s", 3, O_FLAGS=3, O_TYPE=12, O_HOUSE=1,
           O_POSX=44 * 256, O_POSY=46 * 256, O_HP=900, S_HPMAX=900, S_STATE=2)  # BUSY Refinery (44..46,46..47)!
    sc.unit(5, 4, 1, 44, 48, 20, STOP)
    sc.unit(6, 4, 1, 45, 48, 20, STOP)
    sc.unit(7, 4, 1, 46, 48, 20, STOP)
    u4_a = sy["UNITS"] + 4 * sy["U_STRIDE"]
    sc.unit(4, 16, 1, 45, 47, 150, STOP, O_FLAGS=0o13, U_AMOUNT=100, U_REFINE=ref_a)
    sc.unit(3, 0, 1, 45, 47, 100, STOP,
            U_GOALX=45, U_GOALY=47, U_DESTX=45 * 256 + 128, U_DESTY=47 * 256 + 128,
            U_REFINE=u4_a, U_AMOUNT=3, U_TARGMOV=ref_a)   # CA_DELIV_DOCK=3 arriving at BUSY ref!
    sc.var("CB_CLK", 4)
    sc.run(40)
    sc.sample("SND_VOL1", "SND_VOL2", "RESTARTS")   # s_park

    s_upg0, s_upg1, s_th, s_stp0, s_stp1, s_hrep, s_park = sc.go()

    upg_ok = (s_upg0.w("s", 0, "O_HP") == 500 and s_upg0.w("s", 0, "S_COUNTDN") == 10 * 256
              and s_upg0.w("h", 1, "H_CREDITS") == 1
              and s_upg1.w("s", 0, "O_HP") == 500 and s_upg1.w("s", 0, "S_COUNTDN") < 10 * 256)
    th_ok = ((s_th.w("u", 1, "O_FLAGS") & 9) == 1
             and s_th.byte("u", 1, "U_ACTION") == STOP
             and s_th.byte("u", 1, "U_AMOUNT") == 1)
    stp_ok = (s_stp0.w("u", 2, "U_TARGMOV") == 5
              and s_stp1.byte("u", 2, "U_ACTION") == STOP and s_stp1.w("u", 2, "U_TARGMOV") == 0)
    en_harvs = [i for i in s_hrep.slots() if s_hrep.byte("u", i, "O_TYPE") == 16 and s_hrep.byte("u", i, "O_HOUSE") == 4]
    hrep_ok = (len(en_harvs) == 1 and s_hrep.byte("u", en_harvs[0], "U_SEEN") == (1 << 4))
    u4_xy = (s_park.w("u", 4, "O_POSX") >> 8, s_park.w("u", 4, "O_POSY") >> 8)
    park_ok = (s_park.w("u", 3, "U_REFINE") == 0
               and (s_park.w("u", 4, "O_FLAGS") & 9) == 1
               and u4_xy == (43, 45)
               and (s_park.words["SND_VOL1"] + s_park.words["SND_VOL2"]) > 0
               and s_park.words["RESTARTS"] == 0)
    return [
        (upg_ok and th_ok and stp_ok,
         "Round-4 prod/move: SF_UPG > SF_REPAIR + strict pay, Starport Thopter U_AMOUNT=1 & AS_STP convoy clear",
         f"upg(hp={s_upg0.w('s',0,'O_HP')}->{s_upg1.w('s',0,'O_HP')},cd={s_upg0.w('s',0,'S_COUNTDN')}->{s_upg1.w('s',0,'S_COUNTDN')}) "
         f"th(act={s_th.byte('u',1,'U_ACTION')},amt={s_th.byte('u',1,'U_AMOUNT')}) "
         f"stp(act={s_stp1.byte('u',2,'U_ACTION')},tm={s_stp0.w('u',2,'U_TARGMOV')}->{s_stp1.w('u',2,'U_TARGMOV')})"),
        (hrep_ok and park_ok,
         "Round-4 carryall/sound: tick-900 enemy Harv U_SEEN, CA_DR_J busy-Ref FIND_PARK & active battle music",
         f"hrep(slots={en_harvs},seen={[hex(s_hrep.byte('u',i,'U_SEEN')) for i in en_harvs]}) "
         f"park(ref={s_park.w('u',3,'U_REFINE')},u4={u4_xy},v={s_park.words['SND_VOL1']}+{s_park.words['SND_VOL2']})"),
    ]


def round5_combat_ai_regressions(b, st):
    """Round-5 live combat & AI regressions:
       1) Devastator(11) & Quad(15) death spawns 0 Soldier survivors & exact +1 kill each;
       2) FIND_TARGET South of 3x3 Palace at exact FT_RANGE+256 (|dy|=1152 > +512, <= +640) acquires;
       3) Orphan AA ARocket(20) (U_ORIGIN=0 after shooter died) still damages flying Thopter;
       4) Gun Turret Bullet(23) uses shift=0 and collides with adjacent 1-tile Mountain;
       5) Atreides Palace Fremen cap ignores live House-3 Sandworms (2 worms + 4 Fremen -> spawns 6);
       6) Saboteur(6) approaching 3x3 Palace from South preserves aiming (AI_CHECK_RANGE R2/R3) & detonates;
       7) Same-cell Sandworm (U_ROUTEN==0) does NOT freeze at U_DELAY=24; ACT_AREAGUARD 10-sq leash;
       8) AI factories: Hark LF Quad-only, HiTech exempt from H_MAXUNIT, Hark HiTech no Thopter,
          M9 non-Hark AI-built Thopter spawns with ACT_STOP & U_AMOUNT=1."""
    sy = b.sym
    sc = Scene(b, st["M9"], "reg_r5_ca")
    sc.var("END_CLK", 0o140000); sc.var("REINF_N", 0)
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    for i in range(sy["MAX_STRUCT"]):
        sc.set("s", i, O_FLAGS=0)
    for row in range(42, 54):
        sc.poke(sy["MAP_FOG"] + row * 8 + 4, 0xFFFF)
        sc.poke(sy["MAP_FOG"] + row * 8 + 6, 0xFFFF)
    sand_ic = b.idx_of[127]
    mtn_ic = b.idx_of[100]
    for row in range(44, 52):
        for col in range(40, 58, 2):
            sc.poke(sy["MAP_ICON"] + row * 64 + col, sand_ic | (sand_ic << 8))

    # 1) Devastator (11) & Quad (15) killed with RND_SEED=0 (xorshift fixed point -> RND_B() == 0 < 64!):
    #    positive-control tracked Tank (9, spawnChance=64) MUST spawn 1 Soldier at x=52,
    #    while Devastator & Quad MUST spawn 0 survivors & KILLED_ENEMY == +3 (exact!)
    sc.var("KILLED_ENEMY", 0)
    sc.var("RND_SEED", 0)
    sc.unit(0, 11, 4, 44, 46, 1, STOP)                       # 1-HP enemy Devastator (spawnChance=0)
    sc.unit(1, 15, 4, 48, 46, 1, STOP)                       # 1-HP enemy Quad       (spawnChance=0)
    sc.unit(2, 9, 4, 52, 46, 1, STOP)                        # 1-HP enemy Tank       (spawnChance=64 -> MUST spawn!)
    sc.unit(32, 23, 1, 44, 46, 50, MOVE,
            U_ORIGIN=0, O_POSX=44 * 256 + 100, U_DESTX=44 * 256 + 128, U_DESTY=46 * 256 + 128,
            U_SPEED=1, U_SPDPT=255, U_FIREDEL=5 | (64 << 8), U_DIST=28)
    sc.unit(33, 23, 1, 48, 46, 50, MOVE,
            U_ORIGIN=0, O_POSX=48 * 256 + 100, U_DESTX=48 * 256 + 128, U_DESTY=46 * 256 + 128,
            U_SPEED=1, U_SPDPT=255, U_FIREDEL=5 | (64 << 8), U_DIST=28)
    sc.unit(34, 23, 1, 52, 46, 50, MOVE,
            U_ORIGIN=0, O_POSX=52 * 256 + 100, U_DESTX=52 * 256 + 128, U_DESTY=46 * 256 + 128,
            U_SPEED=1, U_SPDPT=255, U_FIREDEL=5 | (64 << 8), U_DIST=28)
    sc.run(20)
    sc.sample("KILLED_ENEMY")   # s_surv: ONLY 1 Soldier survivor (from Tank @ x=52), KE=3!
    sc.var("RND_SEED", 0o62463)

    # 2) FIND_TARGET South of 3x3 Palace (origin 40,44; centre 41.5,45.5) with Soldier at (41,48):
    #    |O_POSY - FT_SY| = 1152 (> old 512+512=1024, <= new 512+640=1152), dist_centre = 768 <= 512+256!
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    sc.set("s", 0, O_FLAGS=3, O_TYPE=2, O_HOUSE=4,
           O_POSX=40 * 256, O_POSY=44 * 256, O_HP=1000, S_HPMAX=1000)
    sc.unit(1, 4, 1, 41, 48, 20, GUARD)
    sc.var("CB_CLK", 4)
    sc.run(20)
    sc.sample()   # s_bbox

    # 3) Orphan AA ARocket(20) (U_ORIGIN=0) STILL hits flying enemy Thopter(1)
    sc.set("u", 1, O_FLAGS=0); sc.set("s", 0, O_FLAGS=0)
    sc.unit(4, 1, 4, 44, 48, 50, STOP)                       # flying enemy Thopter
    sc.unit(32, 20, 1, 44, 48, 30, MOVE,                     # orphan ARocket (U_ORIGIN=0!)
            U_ORIGIN=0, U_TARGATK=5,
            O_POSX=44 * 256 + 110, O_POSY=48 * 256 + 128,
            U_DESTX=44 * 256 + 128, U_DESTY=48 * 256 + 128,
            U_SPEED=192, U_SPDPT=255, U_FIREDEL=20 | (64 << 8), U_DIST=0x7FFF)
    sc.run(15)
    sc.sample()   # s_aa

    # 4) Gun Turret (type 15) firing North across 1-tile Mountain at (44,47) collides with Mountain
    #    (shift=0 spawns Bullet at 48*256+1 instead of jumping over 44,47 into 44,45!)
    sc.set("u", 4, O_FLAGS=0); sc.set("u", 32, O_FLAGS=0)
    sc.poke(sy["MAP_ICON"] + 47 * 64 + 44, mtn_ic | (mtn_ic << 8))
    sc.set("s", 0, O_FLAGS=3, O_TYPE=15, O_HOUSE=1,
           O_POSX=44 * 256, O_POSY=48 * 256, O_HP=400, S_HPMAX=400, S_COUNTDN=0)
    sc.unit(2, 9, 4, 44, 45, 200, STOP)                      # target 2 tiles behind Mountain (in 5-sq range, out of splash!)
    sc.var("CB_CLK", 4)
    sc.run(45)
    sc.sample()   # s_tur (target HP still 200 because Bullet hit Mountain at 44,47!)
    sc.poke(sy["MAP_ICON"] + 47 * 64 + 44, sand_ic | (sand_ic << 8))

    # 5) Atreides Palace Fremen cap with 2 live House-3 Sandworms + 4 Fremen still allows 6 Fremen!
    sc.set("u", 2, O_FLAGS=0); sc.set("s", 0, O_FLAGS=0)
    sc.unit(0, 25, 3, 40, 50, 1000, STOP)                    # 2 House-3 Sandworms (must NOT consume Fremen cap!)
    sc.unit(1, 25, 3, 41, 50, 1000, STOP)
    for i in range(4):
        sc.unit(2 + i, 3, 3, 40 + i, 44, 110, STOP)          # 4 Fremen (total House-3 slots = 6!)
    sc.set("s", 2, O_FLAGS=3, O_TYPE=2, O_HOUSE=1,
           O_POSX=42 * 256, O_POSY=46 * 256, O_HP=1000, S_HPMAX=1000, S_STATE=1, S_COUNTDN=0)
    sc.var("CUR_X", 43 * 32 + 16); sc.var("CUR_Y", 47 * 32 + 16)
    sc.run(30)
    sc.lines += tap(30) + tap(30)
    sc.sample()   # s_fremw: Palace fired (S_STATE=0) & 6 Fremen alive (+2 worms = 8 House-3 slots)

    # 6) Saboteur(6) attacking 3x3 Palace from South preserves aiming (AI_CHECK_RANGE R2/R3) & detonates!
    #    Sample at run(10): U_FACE=0 already faces North so fixed code detonates on frame 1;
    #    buggy clobbered R2/R3 turns SE (96) for ~26 frames and would NOT detonate by frame 10!
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    sc.set("s", 2, O_FLAGS=0)
    sc.set("s", 0, O_FLAGS=3, O_TYPE=2, O_HOUSE=1,
           O_POSX=40 * 256, O_POSY=44 * 256, O_HP=1000, S_HPMAX=1000)
    sc.unit(6, 6, 4, 41, 47, 10, ATTACK, U_TARGATK=0x8001)   # South of 3x3 Palace (40..42, 44..46)
    sc.var("CB_CLK", 4)
    sc.run(10)
    sc.sample()   # s_sab: Saboteur detonated immediately (flags=0/4) & Palace HP <= 500!

    # 7) Same-cell Sandworm (U_ROUTEN==0) does NOT freeze at U_DELAY=24; ACT_AREAGUARD 10-sq leash
    sc.set("u", 6, O_FLAGS=0); sc.set("s", 0, O_FLAGS=0)
    sc.unit(0, 25, 3, 44, 48, 1000, HUNT,                    # NW corner of (44,48)
            O_POSX=44 * 256 + 16, O_POSY=48 * 256 + 16)
    sc.unit(1, 4, 1, 44, 48, 20, STOP,                       # SE corner of SAME cell (44,48), dist ~316 > 128!
            O_POSX=44 * 256 + 240, O_POSY=48 * 256 + 240)
    sc.var("CB_CLK", 4)
    sc.run(12)
    sc.sample()   # s_wsame: U_DELAY < 20 (NOT frozen at 24!)
    # ACT_AREAGUARD leash: origin (44,48); prey at (56,48) (dx=12 sq > 10) ignored; move to (52,48) (dx=8 <= 10) chased!
    sc.unit(0, 25, 3, 44, 48, 1000, AREAGUARD, U_ORIGIN=48 * 64 + 44)
    sc.unit(1, 4, 1, 56, 48, 20, STOP)
    sc.var("CB_CLK", 4)
    sc.run(30)
    sc.sample()   # s_wfar: stays at (44,48) (dx=12 > 10 leash)
    sc.set("u", 1, O_POSX=52 * 256 + 128, O_POSY=48 * 256 + 128)
    sc.set("u", 0, U_DELAY=0)
    sc.var("CB_CLK", 4)
    sc.run(40)
    sc.sample()   # s_wnear: moves East toward (52,48)!

    # 8) AI factories: Hark LF builds Quad(15) only; HiTech exempt from H_MAXUNIT & Hark HiTech never Thopter;
    #    non-Hark AI HiTech finishes Thopter -> spawns with ACT_STOP & U_AMOUNT=1!
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    sc.set("h", 0, H_CREDITS=2000, H_MAXUNIT=1, H_FLAGS=0o10)
    sc.set("h", 2, H_CREDITS=2000, H_MAXUNIT=1, H_FLAGS=0o10)
    sc.unit(0, 9, 0, 40, 44, 200, STOP)                      # House 0 at H_MAXUNIT=1
    sc.unit(1, 0, 0, 41, 44, 100, STOP)                      # House 0 already has 1 Carryall -> Hark HiTech must NOT build Thopter!
    sc.unit(2, 9, 2, 40, 45, 200, STOP)                      # House 2 at H_MAXUNIT=1 (ground full!)
    sc.unit(3, 0, 2, 41, 45, 100, STOP)                      # House 2 has 1 Carryall -> HiTech STILL builds Thopter despite H_MAXUNIT=1!
    sc.set("s", 0, O_FLAGS=3, O_TYPE=3, O_HOUSE=0,           # Hark LF (H_MAXUNIT raised below to test Quad-only)
           O_POSX=42 * 256, O_POSY=46 * 256, O_HP=400, S_HPMAX=400, S_STATE=0, S_OBJTYPE=0xFFFF)
    sc.set("s", 1, O_FLAGS=3, O_TYPE=5, O_HOUSE=0,           # Hark HiTech (must stay idle S_STATE=0: no Thopter!)
           O_POSX=45 * 256, O_POSY=46 * 256, O_HP=500, S_HPMAX=500, S_STATE=0, S_OBJTYPE=0xFFFF)
    sc.set("s", 2, O_FLAGS=3, O_TYPE=5, O_HOUSE=2,           # Ordos HiTech (exempt from H_MAXUNIT=1 -> starts Thopter 1!)
           O_POSX=48 * 256, O_POSY=46 * 256, O_HP=500, S_HPMAX=500, S_STATE=0, S_OBJTYPE=0xFFFF)
    sc.var("PROD_CLK", 28)
    sc.run(35)
    sc.sample()   # s_aif0: Hark HiTech idle (0), Ordos HiTech building Thopter (st=1, ot=1) despite H_MAXUNIT=1!
    # Let Ordos HiTech finish its AI Thopter -> verify spawns with ACT_STOP & U_AMOUNT=1;
    # raise Hark H_MAXUNIT=10 so Hark LF builds Quad(15) (never Trike 13), even with odd RND_SEED!
    sc.set("h", 0, H_MAXUNIT=10)
    sc.set("s", 2, S_COUNTDN=1)
    sc.var("RND_SEED", 1)
    sc.var("PROD_CLK", 28)
    sc.run(45)
    sc.sample("RESTARTS")   # s_aif1

    (s_surv, s_bbox, s_aa, s_tur, s_fremw, s_sab,
     s_wsame, s_wfar, s_wnear, s_aif0, s_aif1) = sc.go()

    surv_slots = s_surv.slots()
    surv_ok = (len(surv_slots) == 1
               and s_surv.byte("u", surv_slots[0], "O_TYPE") == 4
               and (s_surv.w("u", surv_slots[0], "O_POSX") >> 8) == 52
               and s_surv.words["KILLED_ENEMY"] == 3)
    bbox_ok = (s_bbox.w("u", 1, "U_TARGATK") == 0x8001)
    aa_ok = ((s_aa.w("u", 4, "O_FLAGS") & 1) == 0 or s_aa.w("u", 4, "O_HP") < 50)
    tur_ok = (s_tur.w("u", 2, "O_HP") == 200 and s_tur.w("s", 0, "S_COUNTDN") > 0)
    frem_cnt = sum(1 for i in s_fremw.slots()
                   if s_fremw.byte("u", i, "O_HOUSE") == 3 and s_fremw.byte("u", i, "O_TYPE") != 25)
    fremw_ok = (frem_cnt == 6 and s_fremw.w("s", 2, "S_STATE") == 0)
    sab_ok = ((s_sab.w("u", 6, "O_FLAGS") & 1) == 0 and s_sab.w("s", 0, "O_HP") <= 500)
    worm_ok = (s_wsame.byte("u", 0, "U_DELAY") < 20
               and s_wfar.w("u", 0, "O_POSX") == 44 * 256 + 128
               and s_wnear.w("u", 0, "O_POSX") > 44 * 256 + 128)
    ai_ths = [i for i in s_aif1.slots()
              if s_aif1.byte("u", i, "O_HOUSE") == 2 and s_aif1.byte("u", i, "O_TYPE") == 1]
    aif_ok = (s_aif0.w("s", 1, "S_STATE") == 0
              and s_aif0.w("s", 2, "S_STATE") == 1 and s_aif0.w("s", 2, "S_OBJTYPE") == 1
              and s_aif1.w("s", 0, "S_STATE") == 1 and s_aif1.w("s", 0, "S_OBJTYPE") == 15
              and len(ai_ths) == 1
              and s_aif1.byte("u", ai_ths[0], "U_ACTION") == STOP
              and s_aif1.byte("u", ai_ths[0], "U_AMOUNT") == 1
              and s_aif1.words["RESTARTS"] == 0)
    return [
        (surv_ok and bbox_ok and aa_ok and tur_ok,
         "Round-5 combat: Devastator/Quad 0-survivor (+Tank pos), 3x3 Palace bbox+640, orphan AA rocket & Turret shift=0",
         f"surv=(u={len(surv_slots)}@x={[s_surv.w('u',i,'O_POSX')>>8 for i in surv_slots]},ke={s_surv.words['KILLED_ENEMY']}) "
         f"bbox=0x{s_bbox.w('u',1,'U_TARGATK'):x} aa_hp={s_aa.w('u',4,'O_HP')} "
         f"tur=(hp={s_tur.w('u',2,'O_HP')},cd={s_tur.w('s',0,'S_COUNTDN')})"),
        (fremw_ok and sab_ok and worm_ok and aif_ok,
         "Round-5 AI: Fremen worm-exempt cap, Saboteur South aim, Worm same-cell/10-sq leash & AI factory/Thopter",
         f"frem={frem_cnt}(st={s_fremw.w('s',2,'S_STATE')}) sab=(fl={s_sab.w('u',6,'O_FLAGS')},hp={s_sab.w('s',0,'O_HP')}) "
         f"worm=(del={s_wsame.byte('u',0,'U_DELAY')},far={s_wfar.w('u',0,'O_POSX')>>8},near={s_wnear.w('u',0,'O_POSX')>>8}) "
         f"aif=(h_ht={s_aif0.w('s',1,'S_STATE')},o_ht={s_aif0.w('s',2,'S_OBJTYPE')},h_lf={s_aif1.w('s',0,'S_OBJTYPE')},th={ai_ths})"),
    ]


def round5_econ_carry_prod_regressions(b, st):
    """Round-5 live economy/carryall/production/combat-FX regressions:
       1) CA_DR_J does NOT divert empty damaged Harvester bound for busy Repair Facility to an idle Refinery;
       2) UPGRADE_DONE LF->HF morph clears stale SF_REPAIR flag;
       3) HARV_ORDER_REF mid-step (U_SPEED!=0) preserves U_REFINE instead of dropping repair target;
       4) UNIT_CLR_REFS clears U_DELAY on convoy Harvester when leader dies;
       5) UNIT_DAMAGE with UD_CAUSE<=0 (orphan shot) wakes ACT_AMBUSH enemy;
       6) BT_SONIC destroying a structure spawns blast FX (FX_POOL active)."""
    sy = b.sym
    sc = Scene(b, st["M9"], "reg_r5_ep")
    sc.var("END_CLK", 0o140000); sc.var("REINF_N", 0)
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    for i in range(sy["MAX_STRUCT"]):
        sc.set("s", i, O_FLAGS=0)
    for row in range(42, 54):
        sc.poke(sy["MAP_FOG"] + row * 8 + 4, 0xFFFF)
        sc.poke(sy["MAP_FOG"] + row * 8 + 6, 0xFFFF)
    sand_ic = b.idx_of[127]
    for row in range(44, 52):
        for col in range(38, 54, 2):
            sc.poke(sy["MAP_ICON"] + row * 64 + col, sand_ic | (sand_ic << 8))

    # 1) CA_DR_J: empty damaged Harvester (U_AMOUNT=0) bound for BUSY Repair(s1) with IDLE Refinery(s0) nearby:
    #    must drop near Repair (x >= 45), NOT divert to Refinery (s0 stays S_STATE=0)!
    ref_a = sy["STRUCTS"] + 0 * sy["S_STRIDE"]
    rep_a = sy["STRUCTS"] + 1 * sy["S_STRIDE"]
    sc.set("s", 0, O_FLAGS=3, O_TYPE=12, O_HOUSE=1,          # IDLE Refinery at (39..41, 46..47)
           O_POSX=39 * 256, O_POSY=46 * 256, O_HP=900, S_HPMAX=900, S_STATE=0)
    sc.set("s", 1, O_FLAGS=3, O_TYPE=13, O_HOUSE=1,          # BUSY Repair Facility at (47..49, 46..47)
           O_POSX=47 * 256, O_POSY=46 * 256, O_HP=700, S_HPMAX=700, S_STATE=2)
    u2_a = sy["UNITS"] + 2 * sy["U_STRIDE"]
    sc.unit(2, 16, 1, 48, 47, 50, STOP, O_FLAGS=0o13, U_AMOUNT=0, U_REFINE=rep_a)
    sc.unit(3, 0, 1, 48, 47, 100, STOP,
            U_GOALX=48, U_GOALY=47, U_DESTX=48 * 256 + 128, U_DESTY=47 * 256 + 128,
            U_REFINE=u2_a, U_AMOUNT=3, U_TARGMOV=rep_a)
    sc.var("CB_CLK", 4)
    sc.run(35)
    sc.sample()   # s_nodiv

    # 2) UPGRADE_DONE LF(type 3) -> HF(type 4) morph clears stale SF_REPAIR immediately!
    #    Sample at run(18) with S_COUNTDN=1 (right after 1st PROD_ONE, well before 2nd tick ~65 frames later!)
    sc.set("u", 2, O_FLAGS=0); sc.set("u", 3, O_FLAGS=0)
    sc.set("s", 0, O_FLAGS=0); sc.set("s", 1, O_FLAGS=0)
    sc.set("h", 1, H_CREDITS=2000, H_BUILT=0xFFFF, H_BUILTH=0xFFFF)
    sc.set("s", 0, O_FLAGS=3, O_TYPE=3, O_HOUSE=1,
           O_POSX=44 * 256, O_POSY=46 * 256, O_HP=300, S_HPMAX=400,
           S_STATE=1, S_OBJTYPE=3, S_COUNTDN=1,
           S_FLAGS2=sy["SF_UPG"] | sy["SF_REPAIR"])
    sc.var("PROD_CLK", 28)
    sc.run(18)
    sc.sample()   # s_morph

    # 3) HARV_ORDER_REF mid-step (U_SPEED!=0) adjacent to BUSY Repair Facility (S_STATE=2):
    #    settle camera/cursor on s1 first, then place u2 mid-step leaving (44,46)->(43,46) and click s1;
    #    fixed code skips EH_IN_BOX -> FIND_PARK -> ACT_MOVE + U_GOALX>=44; buggy code halted u2 (ACT_STOP, 0)!
    sc.set("s", 0, O_FLAGS=0)
    sc.set("s", 1, O_FLAGS=3, O_TYPE=13, O_HOUSE=1,          # BUSY Repair at (45..47, 46..47)
           O_POSX=45 * 256, O_POSY=46 * 256, O_HP=700, S_HPMAX=700, S_STATE=2)
    sc.var("CUR_X", 46 * 32 + 16); sc.var("CUR_Y", 46 * 32 + 16)
    sc.run(15)
    sc.unit(2, 16, 1, 44, 46, 50, STOP,                      # mid-step leaving perimeter (U_SPEED!=0!)
            O_POSX=44 * 256 + 100, O_POSY=46 * 256 + 128,
            U_DESTX=43 * 256 + 128, U_DESTY=46 * 256 + 128,
            U_SPEED=1, U_SPDPT=4, U_REFINE=0, U_GOALX=0, U_AMOUNT=0)
    sc.var("SELECTED", 2)
    sc.var("HARV_CLK", 0)
    sc.lines += tap(10)
    sc.sample()   # s_midref: U_REFINE == rep_a, ACT_MOVE(1), U_GOALX >= 44!

    # 4) UNIT_CLR_REFS clears U_DELAY on convoy Harvester when leader Tank dies
    sc.set("u", 2, O_FLAGS=0); sc.set("s", 1, O_FLAGS=0)
    sc.unit(1, 9, 1, 45, 45, 1, STOP)                        # leader Tank (slot 1 -> ref 2)
    sc.unit(2, 16, 1, 45, 48, 150, MOVE, U_TARGMOV=2, U_DELAY=120)
    sc.unit(32, 23, 4, 45, 45, 50, MOVE,                     # enemy Bullet kills leader Tank
            U_ORIGIN=0, O_POSX=45 * 256 + 100, U_DESTX=45 * 256 + 128, U_DESTY=45 * 256 + 128,
            U_SPEED=1, U_SPDPT=255, U_FIREDEL=5 | (64 << 8), U_DIST=28)
    sc.run(15)
    sc.sample()   # s_conv: U_TARGMOV == 0 AND U_DELAY < 100!

    # 5) UNIT_DAMAGE with UD_CAUSE <= 0 (orphan shot) wakes fogged ACT_AMBUSH(8) enemy to HUNT(11)
    sc.set("u", 1, O_FLAGS=0); sc.set("u", 2, O_FLAGS=0); sc.set("u", 32, O_FLAGS=0)
    sc.poke(sy["MAP_FOG"] + 48 * 8 + 4, 0)                   # keep (46,48) fogged so unfog cannot wake it!
    sc.unit(4, 9, 4, 46, 48, 200, 8)                         # fogged ACT_AMBUSH=8 enemy Tank
    sc.unit(32, 23, 1, 46, 48, 20, MOVE,                     # orphan player Bullet (U_ORIGIN=0 -> UD_CAUSE=0!)
            U_ORIGIN=0, O_POSX=46 * 256 + 100, U_DESTX=46 * 256 + 128, U_DESTY=48 * 256 + 128,
            U_SPEED=1, U_SPDPT=255, U_FIREDEL=5 | (64 << 8), U_DIST=28)
    sc.run(15)
    sc.sample()   # s_amb: HP < 200 & U_ACTION == HUNT (11) even while fogged!
    sc.poke(sy["MAP_FOG"] + 48 * 8 + 4, 0xFFFF)

    # 6) BT_SONIC destroying enemy structure spawns blast FX in FX_POOL
    sc.set("u", 4, O_FLAGS=0); sc.set("u", 32, O_FLAGS=0)
    for k in range(sy["FX_N"]):
        sc.poke(sy["FX_POOL"] + k * sy["FX_STRIDE"] + 10, 0)
    sc.set("s", 0, O_FLAGS=3, O_TYPE=9, O_HOUSE=4,           # 10-HP Windtrap at (46,48)
           O_POSX=46 * 256, O_POSY=48 * 256, O_HP=10, S_HPMAX=400)
    sc.unit(32, 24, 1, 45, 48, 45, MOVE,                     # SonicBlast flying East into (46,48)
            U_ORIGIN=0, U_DESTX=48 * 256 + 128, U_DESTY=48 * 256 + 128,
            U_SPEED=192, U_SPDPT=255, U_FIREDEL=6 | (64 << 8), U_DIST=0x7FFF)
    sc.run(8)
    sc.sample(sy["FX_POOL"] + 10, "RESTARTS")   # s_sfx

    s_nodiv, s_morph, s_midref, s_conv, s_amb, s_sfx = sc.go()

    nodiv_ok = (s_nodiv.w("s", 0, "S_STATE") == 0
                and s_nodiv.w("u", 3, "U_REFINE") == 0
                and (s_nodiv.w("u", 2, "O_POSX") >> 8) >= 45)
    morph_ok = (s_morph.w("s", 0, "S_STATE") == 0
                and s_morph.byte("s", 0, "O_TYPE") == 4
                and (s_morph.w("s", 0, "S_FLAGS2") & sy["SF_REPAIR"]) == 0)
    midref_ok = (s_midref.w("u", 2, "U_REFINE") == rep_a
                 and s_midref.byte("u", 2, "U_ACTION") == MOVE
                 and s_midref.w("u", 2, "U_GOALX") >= 44)
    conv_ok = (s_conv.w("u", 2, "U_TARGMOV") == 0 and s_conv.byte("u", 2, "U_DELAY") < 100)
    amb_ok = (s_amb.w("u", 4, "O_HP") < 200 and s_amb.byte("u", 4, "U_ACTION") == HUNT)
    sfx_ok = ((s_sfx.w("s", 0, "O_FLAGS") & 1) == 0
              and (s_sfx.words[sy["FX_POOL"] + 10] & 1) == 1
              and s_sfx.words["RESTARTS"] == 0)
    return [
        (nodiv_ok and morph_ok and midref_ok,
         "Round-5 econ/carry/prod: CA_DR_J no empty-Harv divert, LF->HF clears SF_REPAIR & mid-step U_REFINE",
         f"nodiv=(ref_st={s_nodiv.w('s',0,'S_STATE')},x={s_nodiv.w('u',2,'O_POSX')>>8}) "
         f"morph=(ty={s_morph.byte('s',0,'O_TYPE')},fl2=0x{s_morph.w('s',0,'S_FLAGS2'):x}) "
         f"midref=(ref={s_midref.w('u',2,'U_REFINE')==rep_a},act={s_midref.byte('u',2,'U_ACTION')},gx={s_midref.w('u',2,'U_GOALX')})"),
        (conv_ok and amb_ok and sfx_ok,
         "Round-5 refs/combat: convoy U_DELAY clear, orphan-shot ACT_AMBUSH wake & Sonic struct blast FX",
         f"conv=(tm={s_conv.w('u',2,'U_TARGMOV')},del={s_conv.byte('u',2,'U_DELAY')}) "
         f"amb=(hp={s_amb.w('u',4,'O_HP')},act={s_amb.byte('u',4,'U_ACTION')}) "
         f"sfx=(sfl={s_sfx.w('s',0,'O_FLAGS')},fx={s_sfx.words[sy['FX_POOL']+10]})"),
    ]


def round6_combat_ai_regressions(b, st):
    """Round-6 combat & AI regressions (M9):
      1. AI 150% structure-loss refund is M9-only (M8=100%=300cr, M9=150%=450cr).
      2. Ornithopter bomb wakes fogged non-AA ACT_AMBUSH enemy to ACT_HUNT (UNIT_DAMAGE UD_HALF).
      3. Deviator GRocket(21) pops unveiled Spice Bloom on arrival (BT_DV).
      4. Turret SmallBullet flies over own Wall (idx 34) & stops on enemy Wall (idx 1034).
      5. Mid-step Sandworm swallow finishes step to exact tile centre, swallows 2nd prey (no deadlock),
         and moving Sandworm never sets U_SEEN / HF_ACTIVE (SU_ES).
      6. AI Factory rules: 60cr Barracks, HF without Outpost -> Quad(15), Sardaukar M9 HF+HiTech ->
         Devastator(11) vs Atr, Atreides WOR stays idle; Sardaukar M8 10-Trooper reinf throttle (+M9 control).
    """
    sc, sy = Scene(b, st["M9"], "round6_combat_ai"), b.sym
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    for i in range(sy["MAX_STRUCT"]):
        sc.set("s", i, O_FLAGS=0)
    sc.var("REINF_N", 0)
    # Keep distant dummy player/enemy Silos alive so MISSION_CHECK never triggers LEVEL_OVER mid-scenario!
    sc.set("s", 20, O_FLAGS=3, O_TYPE=17, O_HOUSE=1, O_POSX=8 * 256, O_POSY=8 * 256, O_HP=200, S_HPMAX=200)
    sc.set("s", 21, O_FLAGS=3, O_TYPE=17, O_HOUSE=4, O_POSX=10 * 256, O_POSY=8 * 256, O_HP=200, S_HPMAX=200)
    for row in range(42, 54):
        sc.poke(sy["MAP_FOG"] + row * 8 + 4, 0xFFFF)
        sc.poke(sy["MAP_FOG"] + row * 8 + 6, 0xFFFF)
    sand_ic = b.idx_of[127]
    for row in range(44, 52):
        for col in range(38, 54, 2):
            sc.poke(sy["MAP_ICON"] + row * 64 + col, sand_ic | (sand_ic << 8))

    # 1) AI refund: M8=100% (300cr) vs M9=150% (450cr) on 300cr Windtrap
    sc.set("h", 4, H_CREDITS=0, H_FLAGS=0)
    sc.var("FE_MISSION", 8)
    sc.set("s", 0, O_FLAGS=3, O_TYPE=9, O_HOUSE=4,
           O_POSX=45 * 256, O_POSY=46 * 256, O_HP=10, S_HPMAX=400)
    sc.unit(32, 23, 1, 45, 46, 50, MOVE,
            U_ORIGIN=0, O_POSX=45 * 256 + 100, U_DESTX=45 * 256 + 128, U_DESTY=46 * 256 + 128,
            U_SPEED=1, U_SPDPT=255, U_FIREDEL=5 | (64 << 8), U_DIST=28)
    sc.run(10)
    sc.sample()   # s_ref8: H4 credits == 300

    sc.set("h", 4, H_CREDITS=0, H_FLAGS=0)
    sc.var("FE_MISSION", 9)
    sc.set("s", 0, O_FLAGS=3, O_TYPE=9, O_HOUSE=4,
           O_POSX=45 * 256, O_POSY=46 * 256, O_HP=10, S_HPMAX=400)
    sc.unit(32, 23, 1, 45, 46, 50, MOVE,
            U_ORIGIN=0, O_POSX=45 * 256 + 100, U_DESTX=45 * 256 + 128, U_DESTY=46 * 256 + 128,
            U_SPEED=1, U_SPDPT=255, U_FIREDEL=5 | (64 << 8), U_DIST=28)
    sc.run(10)
    sc.sample()   # s_ref9: H4 credits == 450

    # 2) Ornithopter bomb wakes fogged non-AA ACT_AMBUSH enemy Tank to HUNT (11)
    sc.set("s", 0, O_FLAGS=0); sc.set("u", 32, O_FLAGS=0)
    sc.poke(sy["MAP_FOG"] + 48 * 8 + 4, 0)                   # keep (46,48) fogged!
    sc.unit(1, 1, 1, 46, 48, 100, STOP)                      # player Ornithopter (slot 1 -> ref 2)
    sc.unit(4, 9, 4, 46, 48, 200, 8)                         # fogged non-AA ACT_AMBUSH(8) Tank
    sc.unit(32, 20, 1, 46, 48, 25, MOVE,                     # Rocket from Ornithopter (U_ORIGIN=2!)
            U_ORIGIN=2, O_POSX=46 * 256 + 100, U_DESTX=46 * 256 + 128, U_DESTY=48 * 256 + 128,
            U_SPEED=1, U_SPDPT=255, U_FIREDEL=5 | (64 << 8), U_DIST=28)
    sc.run(12)
    sc.sample()   # s_thamb: HP < 200 & U_ACTION == HUNT(11)
    sc.poke(sy["MAP_FOG"] + 48 * 8 + 4, 0xFFFF)

    # 3) Deviator GRocket(21) pops unveiled Spice Bloom on arrival
    sc.set("u", 1, O_FLAGS=0); sc.set("u", 4, O_FLAGS=0); sc.set("u", 32, O_FLAGS=0)
    bloom_ic = b.idx_of[208]
    sc.poke(sy["MAP_ICON"] + 46 * 64 + 48, bloom_ic | (sand_ic << 8))
    sc.unit(32, 21, 1, 48, 46, 1, MOVE,                      # GRocket(21) arriving on (48,46)
            U_ORIGIN=0, O_POSX=48 * 256 + 100, U_DESTX=48 * 256 + 128, U_DESTY=46 * 256 + 128,
            U_SPEED=1, U_SPDPT=255, U_FIREDEL=5 | (64 << 8), U_DIST=28)
    sc.run(10)
    sc.sample(sy["MAP_ICON"] + 46 * 64 + 48)   # s_dvbl: low byte != bloom_ic!
    sc.poke(sy["MAP_ICON"] + 46 * 64 + 48, sand_ic | (sand_ic << 8))

    # 4) Turret SmallBullet flies over own Wall (idx 34) & stops on enemy Wall (idx 1034)
    sc.set("u", 32, O_FLAGS=0)
    pl_wall_ic = b.idx_of[34]
    en_wall_ic = b.idx_of[1034]
    sc.set("s", 0, O_FLAGS=3, O_TYPE=15, O_HOUSE=1,
           O_POSX=44 * 256, O_POSY=46 * 256, O_HP=250, S_HPMAX=250, S_COUNTDN=99)
    sc.unit(5, 9, 4, 47, 46, 200, STOP)
    # 4a: player Wall at (45,46) -> player turret bullet (U_ORIGIN=0x8001) flies over & hits u5
    sc.poke(sy["MAP_ICON"] + 46 * 64 + 44, sand_ic | (pl_wall_ic << 8))
    sc.unit(32, 23, 1, 44, 46, 25, MOVE,
            U_ORIGIN=0x8001, U_DESTX=47 * 256 + 128, U_DESTY=46 * 256 + 128,
            U_SPEED=192, U_SPDPT=255, U_FIREDEL=10 | (64 << 8), U_DIST=0x7FFF)
    sc.run(28)
    sc.sample()   # s_wown: u5 HP < 200!
    # 4b: enemy Wall at (45,46) -> player turret bullet stops on enemy Wall (u5 untouched @ 200 HP)
    sc.set("u", 32, O_FLAGS=0)
    sc.set("u", 5, O_HP=200)
    sc.poke(sy["MAP_ICON"] + 46 * 64 + 44, sand_ic | (en_wall_ic << 8))
    sc.unit(32, 23, 1, 44, 46, 25, MOVE,
            U_ORIGIN=0x8001, U_DESTX=47 * 256 + 128, U_DESTY=46 * 256 + 128,
            U_SPEED=192, U_SPDPT=255, U_FIREDEL=10 | (64 << 8), U_DIST=0x7FFF)
    sc.run(28)
    sc.sample()   # s_wen: u5 HP == 200!
    sc.poke(sy["MAP_ICON"] + 46 * 64 + 44, sand_ic | (sand_ic << 8))

    # 5) Mid-step Sandworm swallow finishes step to exact tile centre, swallows 2nd prey, & SU_ES no wake
    sc.set("s", 0, O_FLAGS=0); sc.set("u", 5, O_FLAGS=0); sc.set("u", 32, O_FLAGS=0)
    sc.set("h", 3, H_FLAGS=0); sc.set("h", 4, H_FLAGS=0)
    sc.unit(2, 25, 3, 44, 46, 1000, HUNT,                    # Sandworm mid-step (44,46)->(45,46)
            O_HOUSE=3,                                       # house=3(lo), U_SEEN=0(hi)
            O_POSX=45 * 256 + 60, O_POSY=46 * 256 + 128,
            U_DESTX=45 * 256 + 128, U_DESTY=46 * 256 + 128,
            U_STEPX=32, U_STEPY=0, U_SPEED=1, U_SPDPT=255,
            U_DIST=68, U_AMOUNT=3)
    sc.unit(4, 4, 4, 45, 46, 40, STOP)                       # prey #1 on (45,46)
    sc.var("CB_CLK", 4)
    sc.run(18)
    sc.sample()   # s_w1: u4 dead, u2 at exact 45*256+128, U_SPEED==0, U_AMOUNT==2, U_SEEN==0, H3 HF_ACTIVE==0
    sc.unit(5, 4, 4, 45, 46, 40, STOP)                       # prey #2 on SAME cell (45,46)
    sc.set("u", 2, U_DELAY=0)
    sc.var("CB_CLK", 4)
    sc.run(12)
    sc.sample()   # s_w2: u5 dead, U_AMOUNT==1 (no same-cell deadlock!)

    # 6) AI Factory rules & Sardaukar M4-M8 10-Trooper throttle
    sc.set("u", 2, O_FLAGS=0); sc.set("u", 4, O_FLAGS=0); sc.set("u", 5, O_FLAGS=0)
    # 6a: 60cr AI Barracks builds (H2 Ordos) & HF without Outpost builds Quad(15) (H4 Sardaukar)
    sc.set("h", 2, H_CREDITS=60, H_FLAGS=sy["HF_ACTIVE"], H_MAXUNIT=20, H_BUILT=0xFFFF, H_BUILTH=0xFFFF)
    sc.set("h", 4, H_CREDITS=2000, H_FLAGS=sy["HF_ACTIVE"], H_MAXUNIT=20, H_BUILT=0x0010, H_BUILTH=0)
    sc.set("s", 0, O_FLAGS=3, O_TYPE=10, O_HOUSE=2, O_POSX=40 * 256, O_POSY=46 * 256, O_HP=300, S_HPMAX=300, S_STATE=0)
    sc.set("s", 1, O_FLAGS=3, O_TYPE=4, O_HOUSE=4, O_POSX=44 * 256, O_POSY=46 * 256, O_HP=600, S_HPMAX=600, S_STATE=0)
    sc.var("PROD_CLK", 28)
    sc.run(20)
    sc.sample()   # s_aif1: s0 S_STATE==1 (60cr Barracks!), s1 S_STATE==1 & S_OBJTYPE==15 (Quad!)

    # 6b: Sardaukar M9 HF+HiTech builds Devastator(11) vs Atreides player (12 factories -> 25% each -> P=97%)
    sc.set("s", 0, O_FLAGS=0); sc.set("s", 1, O_FLAGS=0)
    sc.set("h", 4, H_CREDITS=20000, H_FLAGS=sy["HF_ACTIVE"], H_MAXUNIT=30, H_BUILT=0x0030, H_BUILTH=0xFFFF)
    for k in range(1, 13):
        sc.set("s", k, O_FLAGS=3, O_TYPE=4, O_HOUSE=4,
               O_POSX=44 * 256, O_POSY=46 * 256, O_HP=600, S_HPMAX=600, S_STATE=0)
    sc.var("PROD_CLK", 28)
    sc.run(20)
    sc.sample()   # s_sard: at least one Sardaukar HF builds Devastator (11)!
    for k in range(1, 13):
        sc.set("s", k, O_FLAGS=0)

    # 6c: Atreides WOR stays idle (H1 computer while player temporarily Harkonnen=0)
    sc.poke(sy["MIS_HEADER"] + 10, 0)
    sc.set("h", 1, H_CREDITS=2000, H_FLAGS=sy["HF_ACTIVE"], H_MAXUNIT=20, H_BUILT=0xFFFF, H_BUILTH=0xFFFF)
    sc.set("s", 2, O_FLAGS=3, O_TYPE=7, O_HOUSE=1, O_POSX=44 * 256, O_POSY=46 * 256, O_HP=400, S_HPMAX=400, S_STATE=0)
    sc.var("PROD_CLK", 28)
    sc.run(20)
    sc.sample()   # s_awor: s2 S_STATE == 0!
    sc.poke(sy["MIS_HEADER"] + 10, 1)                        # restore Atreides player

    # 6d: Sardaukar M8 10-Trooper reinforcement throttle (+ M9 unthrottled control)
    sc.set("s", 2, O_FLAGS=0)
    sc.set("s", 0, O_FLAGS=3, O_TYPE=9, O_HOUSE=4,           # Sardaukar base anchor for FIND_PARK
           O_POSX=44 * 256, O_POSY=46 * 256, O_HP=400, S_HPMAX=400)
    for k in range(10):                                      # 10 active House-4 Troopers (type 5)
        sc.unit(k, 5, 4, 40 + (k % 5), 48 + (k // 5), 50, STOP)
    sc.var("FE_MISSION", 8)
    sc.var("REINF_N", 1)
    # REINF_TAB[0]: house=4(lo), type=3(hi); loc=5(lo), rep=0(hi); timer=1; reload=1
    sc.poke(sy["REINF_TAB"] + 0, 4 | (3 << 8))
    sc.poke(sy["REINF_TAB"] + 2, 5)
    sc.poke(sy["REINF_TAB"] + 4, 1)
    sc.poke(sy["REINF_TAB"] + 6, 1)
    sc.var("REINF_CLK", 119)
    sc.var("CB_CLK", 4)
    sc.run(12)
    sc.sample(sy["REINF_TAB"] + 4)   # s_r8: timer pushed back to 10 (throttled!), u10 inactive
    # Positive control: FE_MISSION=9 has NO throttle -> spawns u10!
    sc.var("FE_MISSION", 9)
    sc.poke(sy["REINF_TAB"] + 4, 1)
    sc.var("REINF_CLK", 119)
    sc.var("CB_CLK", 4)
    sc.run(12)
    sc.sample(sy["REINF_TAB"] + 4, "RESTARTS")   # s_r9: timer==0 & u10 active!

    s_ref8, s_ref9, s_thamb, s_dvbl, s_wown, s_wen, s_w1, s_w2, s_aif1, s_sard, s_awor, s_r8, s_r9 = sc.go()

    ref_ok = (s_ref8.w("h", 4, "H_CREDITS") == 300 and s_ref9.w("h", 4, "H_CREDITS") == 450)
    thamb_ok = (s_thamb.w("u", 4, "O_HP") < 200 and s_thamb.byte("u", 4, "U_ACTION") == HUNT)
    dvbl_ok = ((s_dvbl.words[sy["MAP_ICON"] + 46 * 64 + 48] & 0xFF) != bloom_ic)
    wall_ok = (s_wown.w("u", 5, "O_HP") < 200 and s_wen.w("u", 5, "O_HP") == 200)
    worm_ok = ((s_w1.w("u", 4, "O_FLAGS") & 1) == 0
               and s_w1.w("u", 2, "O_POSX") == 45 * 256 + 128
               and s_w1.byte("u", 2, "U_SPEED") == 0
               and s_w1.byte("u", 2, "U_AMOUNT") == 2
               and s_w1.byte("u", 2, "U_SEEN") == 0
               and (s_w1.w("h", 3, "H_FLAGS") & sy["HF_ACTIVE"]) == 0
               and (s_w2.w("u", 5, "O_FLAGS") & 1) == 0
               and s_w2.byte("u", 2, "U_AMOUNT") == 1)
    sard_types = [s_sard.w("s", k, "S_OBJTYPE") for k in range(1, 13) if s_sard.w("s", k, "S_STATE") == 1]
    aif_ok = (s_aif1.w("s", 0, "S_STATE") == 1
              and s_aif1.w("s", 1, "S_STATE") == 1
              and s_aif1.w("s", 1, "S_OBJTYPE") == 15
              and 11 in sard_types
              and s_awor.w("s", 2, "S_STATE") == 0)
    reinf_ok = (s_r8.words[sy["REINF_TAB"] + 4] == 10
                and (s_r8.w("u", 10, "O_FLAGS") & 1) == 0
                and s_r9.words[sy["REINF_TAB"] + 4] == 0
                and (s_r9.w("u", 10, "O_FLAGS") & 1) == 1
                and s_r9.words["RESTARTS"] == 0)
    return [
        (ref_ok and thamb_ok and dvbl_ok and wall_ok,
         "Round-6 combat: M9-only 150% AI refund, Thopter ambush wake, GRocket bloom pop & turret own-wall",
         f"ref=(m8:{s_ref8.w('h',4,'H_CREDITS')},m9:{s_ref9.w('h',4,'H_CREDITS')}) "
         f"thamb=(hp={s_thamb.w('u',4,'O_HP')},act={s_thamb.byte('u',4,'U_ACTION')}) "
         f"dvbl={dvbl_ok} wall=(own={s_wown.w('u',5,'O_HP')},en={s_wen.w('u',5,'O_HP')})"),
        (worm_ok and aif_ok and reinf_ok,
         "Round-6 AI/worm: mid-step swallow centre+2nd prey, worm no-wake, AI 60cr/Outpost/Sard/AtrWOR & 10-Trooper throttle",
         f"worm=(x={s_w1.w('u',2,'O_POSX')},sp={s_w1.byte('u',2,'U_SPEED')},seen={s_w1.byte('u',2,'U_SEEN')},a={s_w1.byte('u',2,'U_AMOUNT')}->{s_w2.byte('u',2,'U_AMOUNT')}) "
         f"aif=(b60={s_aif1.w('s',0,'S_STATE')},noOP={s_aif1.w('s',1,'S_OBJTYPE')},sard={sard_types[:4]},awor={s_awor.w('s',2,'S_STATE')}) "
         f"reinf=(m8t={s_r8.words[sy['REINF_TAB']+4]},m9u10={s_r9.w('u',10,'O_FLAGS')&1})"),
    ]


def round6_econ_carry_ui_regressions(b, st):
    """Round-6 economy, movement, carryall, UI & upgrade regressions (M9):
      1. Clicking unveiled Spice Bloom with Harvester issues ACT_MOVE (not ACT_STOP), AND
         Bloom pops on ARRIVED (not mid-step crossing).
      2. Moving Harvester crossing spice does NOT harvest/deplete; stationary Harvester harvests & sets ACT_HARVEST.
      3. CA_PF_CHK busy-Refinery abort preserves U_REFINE on moving Harvester.
      4. HARV_ORDER_REF clears U_DELAY when halting beside busy Refinery.
      5. HU_HOVER hides enemy REPAIR & enemy Harvester % (with player positive control).
      6. CARRY_DELIVER_UNIT skips on-screen owned Carryall (spawns UF_SCEN replacement).
      7. YARD_CAN_UPG requires Windtrap alongside Outpost for ConYard (+ positive control).
      8. COMBAT_TURN octant-only redraw skips redraw on intra-octant turn & completes full turn.
    """
    sc, sy = Scene(b, st["M9"], "round6_econ_carry_ui"), b.sym
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    for i in range(sy["MAX_STRUCT"]):
        sc.set("s", i, O_FLAGS=0)
    sc.var("REINF_N", 0)
    # Keep distant dummy player/enemy Silos alive so MISSION_CHECK never triggers LEVEL_OVER mid-scenario!
    sc.set("s", 20, O_FLAGS=3, O_TYPE=17, O_HOUSE=1, O_POSX=8 * 256, O_POSY=8 * 256, O_HP=200, S_HPMAX=200)
    sc.set("s", 21, O_FLAGS=3, O_TYPE=17, O_HOUSE=4, O_POSX=10 * 256, O_POSY=8 * 256, O_HP=200, S_HPMAX=200)
    for row in range(42, 54):
        sc.poke(sy["MAP_FOG"] + row * 8 + 4, 0xFFFF)
        sc.poke(sy["MAP_FOG"] + row * 8 + 6, 0xFFFF)
    sand_ic = b.idx_of[127]
    spice_ic = b.idx_of[191]
    bloom_ic = b.idx_of[208]
    for row in range(44, 52):
        for col in range(38, 54, 2):
            sc.poke(sy["MAP_ICON"] + row * 64 + col, sand_ic | (sand_ic << 8))

    # 1) Click unveiled Bloom with Harvester -> ACT_MOVE (not ACT_STOP), pops on ARRIVED (not mid-step!)
    sc.poke(sy["MAP_ICON"] + 46 * 64 + 46, bloom_ic | (sand_ic << 8))
    sc.var("CUR_X", 46 * 32 + 16); sc.var("CUR_Y", 46 * 32 + 16)
    sc.run(15)
    sc.unit(2, 16, 1, 45, 46, 300, STOP, U_FIREDEL=0 | (64 << 8), U_AMOUNT=0)
    sc.var("SELECTED", 2)
    sc.var("HARV_CLK", 0)
    sc.lines += tap(6)
    sc.sample()   # s_blclk: ACT_MOVE(1) & U_GOALX == 46!
    # Also test mid-step crossing into bloom cell: place u2 already mid-step at 46*256+10 (crossed x=46, dist=118)
    sc.set("u", 2, O_FLAGS=3, O_POSX=46 * 256 + 10, O_POSY=46 * 256 + 128,
           U_DESTX=46 * 256 + 128, U_DESTY=46 * 256 + 128,
           U_STEPX=32, U_STEPY=0, U_SPEED=1, U_SPDPT=64, U_DIST=118, U_ACTION=MOVE)
    sc.run(5)
    sc.sample(sy["MAP_ICON"] + 46 * 64 + 46)   # s_blmid: still mid-step -> bloom NOT popped yet!
    sc.run(65)
    sc.sample(sy["MAP_ICON"] + 46 * 64 + 46)   # s_blarr: ARRIVED -> bloom popped & u2 killed!
    for row in range(41, 52):
        for col in range(40, 52, 2):
            sc.poke(sy["MAP_ICON"] + row * 64 + col, sand_ic | (sand_ic << 8))

    # 2) Moving Harvester crossing spice does NOT harvest; stationary Harvester DOES harvest (ACT_HARVEST=2)
    sc.set("u", 2, O_FLAGS=0)
    sc.poke(sy["MAP_ICON"] + 48 * 64 + 44, spice_ic | (spice_ic << 8))
    sc.poke(sy["MAP_ICON"] + 48 * 64 + 46, spice_ic | (sand_ic << 8))
    sc.unit(3, 16, 1, 45, 48, 300, MOVE, U_FIREDEL=0 | (64 << 8), U_AMOUNT=10,
            U_GOALX=48, U_GOALY=48, U_ROUTEI=0 | (3 << 8), U_ROUTE=0x0222)
    sc.unit(4, 16, 1, 46, 48, 300, STOP, U_FIREDEL=0 | (64 << 8), U_AMOUNT=10)
    sc.var("HARV_CLK", 24)
    sc.run(45)
    sc.sample()   # s_hmov: u3 stayed U_AMOUNT==10 while driving!
    sc.run(120)
    sc.sample()   # s_hstat: stationary u4 harvested (U_AMOUNT > 10) & U_ACTION == 2 (ACT_HARVEST)!

    # 3) CA_PF_CHK busy-Refinery abort preserves U_REFINE on moving Harvester
    sc.set("u", 3, O_FLAGS=0); sc.set("u", 4, O_FLAGS=0)
    ref_a = sy["STRUCTS"] + 0 * sy["S_STRIDE"]
    u5_a = sy["UNITS"] + 5 * sy["U_STRIDE"]
    sc.set("s", 0, O_FLAGS=3, O_TYPE=12, O_HOUSE=1,
           O_POSX=45 * 256, O_POSY=46 * 256, O_HP=900, S_HPMAX=900, S_STATE=2)
    sc.unit(5, 16, 1, 42, 46, 300, MOVE, U_REFINE=ref_a, U_AMOUNT=80,
            U_GOALX=44, U_GOALY=46, U_ROUTEI=0 | (2 << 8), U_ROUTE=0x0022)
    sc.unit(6, 0, 1, 42, 46, 100, STOP, U_AMOUNT=2, U_TARGMOV=u5_a, U_TARGATK=ref_a,
            U_DESTX=42 * 256 + 128, U_DESTY=46 * 256 + 128)
    sc.run(15)
    sc.sample()   # s_capf: Carryall aborted (U_AMOUNT==0), u5 KEPT U_REFINE == ref_a!

    # 4) HARV_ORDER_REF clears U_DELAY when halting beside busy Refinery (keep s0 genuinely busy via docked u10!)
    sc.set("u", 6, O_FLAGS=0)
    sc.unit(10, 16, 1, 46, 46, 300, STOP, O_FLAGS=0o13, U_AMOUNT=90, U_REFINE=ref_a)
    sc.set("s", 0, O_TYPE=12 | (11 << 8), S_STATE=2)         # O_TYPE=12(lo), S_LINKED=11(hi, slot 10+1)!
    sc.var("CUR_X", 46 * 32 + 16); sc.var("CUR_Y", 46 * 32 + 16)
    sc.run(10)
    sc.unit(5, 16, 1, 44, 46, 300, STOP, U_DELAY=8, U_AMOUNT=50, U_REFINE=0)
    sc.var("SELECTED", 5)
    sc.var("HARV_CLK", 0)
    sc.lines += tap(6)
    sc.sample()   # s_hdel: U_REFINE == ref_a, still outside (not docked) AND U_DELAY == 0!
    sc.set("u", 10, O_FLAGS=0)

    # 5) HU_HOVER hides enemy REPAIR & enemy Harvester %, shows player Harvester %
    sc.set("u", 5, O_FLAGS=0); sc.set("s", 0, O_FLAGS=0)
    u7_a = sy["UNITS"] + 7 * sy["U_STRIDE"]
    s2_a = sy["STRUCTS"] + 2 * sy["S_STRIDE"]
    sc.unit(7, 16, 4, 44, 48, 300, STOP, U_AMOUNT=75)        # enemy Harvester (75%)
    sc.unit(8, 16, 1, 47, 48, 300, STOP, U_AMOUNT=75)        # player Harvester (75%)
    sc.set("s", 2, O_FLAGS=3, O_TYPE=9, O_HOUSE=4,
           O_POSX=44 * 256, O_POSY=46 * 256, O_HP=200, S_HPMAX=400, S_FLAGS2=sy["SF_REPAIR"])
    sc.var("CUR_X", 44 * 32 + 16); sc.var("CUR_Y", 48 * 32 + 16)
    sc.run(12)
    sc.sample("HOV_OBJ", "HOV_FL")   # s_hehv: HOV_OBJ == u7_a, HOV_FL == 0!
    sc.var("CUR_X", 44 * 32 + 16); sc.var("CUR_Y", 46 * 32 + 16)
    sc.run(12)
    sc.sample("HOV_OBJ", "HOV_FL")   # s_hest: HOV_OBJ == s2_a, HOV_FL == 0!
    sc.var("CUR_X", 47 * 32 + 16); sc.var("CUR_Y", 48 * 32 + 16)
    sc.run(12)
    sc.sample("HOV_OBJ", "HOV_FL")   # s_hphv: HOV_FL == 0o1000 | 75!

    # 6) CARRY_DELIVER_UNIT skips on-screen owned Carryall (spawns UF_SCEN instead)
    sc.set("u", 7, O_FLAGS=0); sc.set("u", 8, O_FLAGS=0); sc.set("s", 2, O_FLAGS=0)
    sc.set("s", 0, O_FLAGS=3, O_TYPE=12, O_HOUSE=1,
           O_POSX=45 * 256, O_POSY=46 * 256, O_HP=900, S_HPMAX=900, S_STATE=0)
    sc.unit(6, 0, 1, 46, 46, 100, STOP, U_AMOUNT=0)          # owned Carryall ON-SCREEN!
    sc.var("PWR_CLK", 899)
    sc.run(15)
    sc.sample()   # s_cdu: owned u6 stays idle (U_REFINE==0), a temporary UF_SCEN Carryall spawned!

    # 7) YARD_CAN_UPG requires Windtrap alongside Outpost for ConYard (+ positive control)
    #    Cap MIS_YARD count to 1 (yard[0]=Windtrap, req=0) so MD_END shows exact 1 -> 2 (UPGRADE row)!
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    sc.set("s", 0, O_FLAGS=0)
    sc.var("FE_MISSION", 6)
    sc.poke(sy["MIS_YARD"], 1)
    sc.set("h", 1, H_CREDITS=2000, H_BUILT=0x0100, H_BUILTH=4)   # Outpost YES, Windtrap (0o1000) NO!
    sc.set("s", 3, O_FLAGS=3, O_TYPE=8, O_HOUSE=1,
           O_POSX=45 * 256, O_POSY=46 * 256, O_HP=400, S_HPMAX=400, S_STATE=0, S_UPG=0)
    sc.var("CUR_X", 45 * 32 + 16); sc.var("CUR_Y", 46 * 32 + 16)
    sc.var("SELECTED", 0xFFFF)
    sc.run(10)
    sc.lines += tap(15)
    sc.sample("MENU_OPEN", "MD_END")   # s_yno: no Windtrap -> MD_END == base items (no UPGRADE!)
    sc.lines += ["keydown 107", "run 15", "keyup 107", "run 20"]  # B closes menu
    sc.set("h", 1, H_BUILT=0x0300, H_BUILTH=4)                   # add Windtrap (bit 9 = 0o1000 = 0x200)!
    sc.lines += tap(15)
    sc.sample("MENU_OPEN", "MD_END")   # s_yyes: with Windtrap -> MD_END == s_yno.MD_END + 1!
    sc.lines += ["keydown 107", "run 15", "keyup 107", "run 20"]

    # 8) COMBAT_TURN octant-only redraw skips redraw on intra-octant turn & completes full turn to East
    sc.set("s", 3, O_FLAGS=0)
    sc.unit(9, 9, 1, 45, 46, 200, STOP, O_FLAGS=1, U_FIREDEL=0, U_TSPD=8 | (64 << 8))
    sc.var("MV_CLK", 2)
    sc.run(3)                                                # 1 turn step: 0 -> 8 (still octant 0!)
    sc.sample()   # s_t1: U_FACE == 8 & (O_FLAGS & 4) == 0 (no intra-octant redraw!)
    sc.run(45)                                               # complete turn to East (64)
    sc.sample("RESTARTS")   # s_t2: U_FACE == 64 & U_TSPD == 0!

    s_blclk, s_blmid, s_blarr, s_hmov, s_hstat, s_capf, s_hdel, s_hehv, s_hest, s_hphv, s_cdu, s_yno, s_yyes, s_t1, s_t2 = sc.go()

    bl_ok = (s_blclk.byte("u", 2, "U_ACTION") == MOVE
             and s_blclk.w("u", 2, "U_GOALX") == 46
             and (s_blmid.words[sy["MAP_ICON"] + 46 * 64 + 46] & 0xFF) == bloom_ic
             and (s_blarr.words[sy["MAP_ICON"] + 46 * 64 + 46] & 0xFF) != bloom_ic
             and (s_blarr.w("u", 2, "O_FLAGS") & 1) == 0)
    harv_ok = (s_hmov.byte("u", 3, "U_AMOUNT") == 10
               and s_hstat.byte("u", 4, "U_AMOUNT") > 10
               and s_hstat.byte("u", 4, "U_ACTION") == sy["ACT_HARVEST"])
    capf_ok = (s_capf.byte("u", 6, "U_AMOUNT") == 0 and s_capf.w("u", 5, "U_REFINE") == ref_a)
    hdel_ok = (s_hdel.w("u", 5, "U_REFINE") == ref_a
               and (s_hdel.w("u", 5, "O_FLAGS") & 0o10) == 0
               and s_hdel.w("u", 5, "U_DELAY") == 0)
    hov_ok = (s_hehv.words["HOV_OBJ"] == u7_a and s_hehv.words["HOV_FL"] == 0
              and s_hest.words["HOV_OBJ"] == s2_a and s_hest.words["HOV_FL"] == 0
              and s_hphv.words["HOV_FL"] == (0o1000 | 75))
    scen_cars = [i for i in range(sy["MAX_UNIT"])
                 if i != 6 and (s_cdu.w("u", i, "O_FLAGS") & (1 | sy["UF_SCEN"])) == (1 | sy["UF_SCEN"])
                 and s_cdu.byte("u", i, "O_TYPE") == 0]
    cdu_ok = (s_cdu.w("u", 6, "U_REFINE") == 0 and len(scen_cars) == 1)
    yupg_ok = (s_yno.words["MENU_OPEN"] == 1 and s_yyes.words["MENU_OPEN"] == 1
               and s_yyes.words["MD_END"] == s_yno.words["MD_END"] + 1)
    turn_ok = (s_t1.byte("u", 9, "U_FACE") == 8 and (s_t1.w("u", 9, "O_FLAGS") & 4) == 0
               and s_t2.byte("u", 9, "U_FACE") == 64 and s_t2.byte("u", 9, "U_TSPD") == 0
               and s_t2.words["RESTARTS"] == 0)
    return [
        (bl_ok and harv_ok and capf_ok and hdel_ok,
         "Round-6 econ/move: Harv Bloom ACT_MOVE+ARRIVED pop, no-harvest-moving, CA_PF_CHK U_REFINE & HARV_ORDER_REF U_DELAY",
         f"bl=(act={s_blclk.byte('u',2,'U_ACTION')},mid={s_blmid.words[sy['MAP_ICON']+46*64+46]&0xFF==bloom_ic},arr={s_blarr.w('u',2,'O_FLAGS')&1}) "
         f"harv=(mov={s_hmov.byte('u',3,'U_AMOUNT')},st={s_hstat.byte('u',4,'U_AMOUNT')},act={s_hstat.byte('u',4,'U_ACTION')}) "
         f"capf={capf_ok} hdel={hdel_ok}"),
        (hov_ok and cdu_ok and yupg_ok and turn_ok,
         "Round-6 carry/UI/turn: HU_HOVER hides enemy REPAIR/%, on-screen Carryall skip, ConYard Windtrap UPG & octant turn",
         f"hov=(eh={s_hehv.words['HOV_FL']},es={s_hest.words['HOV_FL']},ph=0o{s_hphv.words['HOV_FL']:o}) "
         f"cdu=(u6ref={s_cdu.w('u',6,'U_REFINE')},scen={scen_cars}) "
         f"yupg=({s_yno.words['MD_END']}->{s_yyes.words['MD_END']}) "
         f"turn=(f1={s_t1.byte('u',9,'U_FACE')},fl1={s_t1.w('u',9,'O_FLAGS')},f2={s_t2.byte('u',9,'U_FACE')})"),
    ]


def round7_regressions(b, st):
    """Round-7 combat & economy regressions (M9):
      1. FIND_TARGET Mode 2 (ACT_AREAGUARD) scores enemy structures by live distance to
         the unit (not U_ORIGIN) while still filtering within 2*fireDistance of U_ORIGIN.
      2. HARV_ANIM_TICK (HA_ONE) suppresses harvest dust while U_REFINE != 0 (halted on
         spice awaiting Carryall or busy bay), with U_REFINE == 0 positive control.
    """
    sc, sy = Scene(b, st["M9"], "round7_regs"), b.sym
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    for i in range(sy["MAX_STRUCT"]):
        sc.set("s", i, O_FLAGS=0)
    sc.var("REINF_N", 0)
    # Keep distant dummy player/enemy Silos alive so MISSION_CHECK never sets LEVEL_OVER
    sc.set("s", 20, O_FLAGS=3, O_TYPE=17, O_HOUSE=1, O_POSX=8 * 256, O_POSY=8 * 256, O_HP=200, S_HPMAX=200)
    sc.set("s", 21, O_FLAGS=3, O_TYPE=17, O_HOUSE=4, O_POSX=10 * 256, O_POSY=8 * 256, O_HP=200, S_HPMAX=200)
    for row in range(44, 52):
        sc.poke(sy["MAP_FOG"] + row * 8 + 4, 0xFFFF)
        sc.poke(sy["MAP_FOG"] + row * 8 + 6, 0xFFFF)
    sand_ic = b.idx_of[127]
    spice_ic = b.idx_of[191]
    for row in range(45, 51):
        for col in range(38, 54, 2):
            sc.poke(sy["MAP_ICON"] + row * 64 + col, sand_ic | (sand_ic << 8))

    # 1) FIND_TARGET Mode 2 (ACT_AREAGUARD): Launcher (type 7, fireDistance=9, leash=18 sq)
    #    at (48,46) with U_ORIGIN=(40,46). Two identical enemy Windtraps:
    #    s0 at (41,46) (dist 1.75 sq from U_ORIGIN, 6.75 sq from unit)
    #    s1 at (49,46) (dist 9.75 sq from U_ORIGIN [inside 18-sq leash], 1.75 sq from unit)
    #    Live-distance scoring MUST pick s1 (0x8002), not s0 (0x8001)!
    sc.set("s", 0, O_FLAGS=3, O_TYPE=9, O_HOUSE=4, O_POSX=41 * 256, O_POSY=46 * 256, O_HP=200, S_HPMAX=200)
    sc.set("s", 1, O_FLAGS=3, O_TYPE=9, O_HOUSE=4, O_POSX=49 * 256, O_POSY=46 * 256, O_HP=200, S_HPMAX=200)
    sc.unit(0, 7, 1, 48, 46, 100, sy["ACT_AREAGUARD"],
            U_ORIGIN=46 * 64 + 40, U_DELAY=0, U_FIREDEL=30 | (64 << 8))

    # 2) HA_ONE U_REFINE dust suppression:
    #    u2 halted on spice with U_REFINE=ref_a -> U_HF stays 0 & no dust flag (0o20)!
    #    u3 halted on spice with U_REFINE=0 (positive control) -> U_HF > 0!
    ref_a = sy["STRUCTS"] + 5 * sy["S_STRIDE"]
    sc.set("s", 5, O_FLAGS=3, O_TYPE=12, O_HOUSE=1,
           O_POSX=40 * 256, O_POSY=50 * 256, O_HP=900, S_HPMAX=900, S_STATE=2)
    sc.poke(sy["MAP_ICON"] + 48 * 64 + 44, spice_ic | (spice_ic << 8))
    sc.poke(sy["MAP_ICON"] + 48 * 64 + 46, spice_ic | (spice_ic << 8))
    sc.unit(2, 16, 1, 46, 48, 300, STOP, U_AMOUNT=30, U_REFINE=ref_a, U_DELAY=99)
    sc.unit(3, 16, 1, 44, 48, 300, STOP, U_AMOUNT=30, U_REFINE=0, U_DELAY=0)

    sc.var("CB_CLK", 4)
    sc.var("HARV_CLK", 0)
    sc.run(28)
    sc.sample("RESTARTS")
    s = sc.go()[0]

    ft_ok = s.w("u", 0, "U_TARGATK") == (0x8000 | 2)
    dust_ok = (s.byte("u", 2, "U_HF") == 0
               and (s.w("u", 2, "O_FLAGS") & 0o20) == 0
               and s.byte("u", 3, "U_HF") > 0)
    return [
        (ft_ok and dust_ok and s.words["RESTARTS"] == 0,
         "Round-7 regs: Mode-2 AreaGuard live-dist structure scoring & HA_ONE U_REFINE dust suppression",
         f"ft_targ=0x{s.w('u',0,'U_TARGATK'):x} u2(hf={s.byte('u',2,'U_HF')},fl=0o{s.w('u',2,'O_FLAGS'):o}) "
         f"u3_hf={s.byte('u',3,'U_HF')} rs={s.words['RESTARTS']}"),
    ]


def round8_regressions(b, st):
    """Round-8 AI & convoy regressions (M9):
      1. AF_HLD sets ACT_GUARD before mid-step return so a fast convoy follower
         (Quad, type 15) finishes its current 1-cell step cleanly and stops without
         re-planning to the docked/lifted leader's stale U_GOAL.
      2. AI_HUNT (Deviator with no enemy units), AG_HOME (AreaGuard Tank at U_ORIGIN),
         and WORM_TICK WT_UD (Sandworm with no prey on sand/spice) all clear stale
         U_ROUTEI(R0) on idle backoff instead of ghost-marching along the old route.
    """
    sc, sy = Scene(b, st["M9"], "round8_regs"), b.sym
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    for i in range(sy["MAX_STRUCT"]):
        sc.set("s", i, O_FLAGS=0)
    sc.var("REINF_N", 0)
    # Keep distant player/enemy Silos alive so MISSION_CHECK never sets LEVEL_OVER
    sc.set("s", 20, O_FLAGS=3, O_TYPE=17, O_HOUSE=1, O_POSX=8 * 256, O_POSY=8 * 256, O_HP=200, S_HPMAX=200)
    sc.set("s", 21, O_FLAGS=3, O_TYPE=17, O_HOUSE=4, O_POSX=10 * 256, O_POSY=8 * 256, O_HP=200, S_HPMAX=200)
    # Paint rows 45..51 cols 40..50 as plain Rock (land 5: passable, non-sand/non-spice)
    # and row 52 cols 18..28 as plain Sand (land 0) for the isolated Sandworm.
    rock_ic = b.idx_of[143]
    sand_ic = b.idx_of[127]
    for row in range(45, 52):
        for col in range(40, 52, 2):
            sc.poke(sy["MAP_ICON"] + row * 64 + col, rock_ic | (rock_ic << 8))
    for col in range(18, 30, 2):
        sc.poke(sy["MAP_ICON"] + 52 * 64 + col, sand_ic | (sand_ic << 8))

    # 1) AF_HLD mid-step hold: leader u0 docked at (48,46); follower Quad u1 mid-step
    #    heading East from (42,46) to (43,46) with stale U_GOAL=(48,46) and 6-step route.
    sc.unit(0, 16, 1, 48, 46, 300, STOP, O_FLAGS=0o13)
    sc.unit(1, 15, 1, 42, 46, 130, MOVE,
            O_POSX=42 * 256 + 180, O_POSY=46 * 256 + 128,
            U_DESTX=43 * 256 + 128, U_DESTY=46 * 256 + 128,
            U_STEPX=28, U_STEPY=0, U_SPEED=1, U_SPDPT=64, U_DIST=204,
            U_TARGMOV=1, U_GOALX=48, U_GOALY=46, U_DELAY=0,
            U_ROUTEI=0 | (6 << 8), U_ROUTE=0x2222, U_FIREDEL=0 | (64 << 8))

    # 2a) AI_HUNT (Deviator ignores structures, no enemy units alive) with stale 4-step route
    sc.unit(2, 8, 1, 42, 48, 120, HUNT, U_DELAY=0, U_GOALX=48, U_GOALY=48,
            U_ROUTEI=0 | (4 << 8), U_ROUTE=0x2222, U_FIREDEL=0 | (64 << 8))
    # 2b) AG_HOME (AreaGuard Tank at exact U_ORIGIN=(42,50), no enemies in leash) with stale 4-step route
    sc.unit(3, 9, 1, 42, 50, 200, sy["ACT_AREAGUARD"], U_ORIGIN=50 * 64 + 42,
            U_DELAY=0, U_GOALX=48, U_GOALY=50,
            U_ROUTEI=0 | (4 << 8), U_ROUTE=0x2222, U_FIREDEL=0 | (64 << 8))
    # 2c) WORM_TICK WT_UD (Sandworm at (20,52) on sand, all units on rock or docked) with stale 4-step route
    sc.unit(4, 25, 3, 20, 52, 1000, HUNT, U_DELAY=0, U_GOALX=26, U_GOALY=52,
            U_ROUTEI=0 | (4 << 8), U_ROUTE=0x2222, U_FIREDEL=0 | (64 << 8))

    # Run CB_STEP_ALL on frame 1 (CB_CLK=4) before MV_ONE starts stepping u2/u3/u4,
    # then run 90 frames (~30 MOVE_TICKs) to catch any re-plan or ghost-march!
    sc.var("CB_CLK", 4)
    sc.var("MV_CLK", 0)
    sc.run(90)
    sc.sample("RESTARTS")
    s = sc.go()[0]

    af_ok = (s.w("u", 1, "O_POSX") == 43 * 256 + 128
             and s.byte("u", 1, "U_SPEED") == 0
             and s.byte("u", 1, "U_ACTION") == GUARD
             and s.w("u", 1, "U_ROUTEI") == 0)
    hunt_ok = (s.w("u", 2, "O_POSX") == 42 * 256 + 128
               and s.w("u", 2, "U_ROUTEI") == 0 and s.w("u", 2, "U_DELAY") > 0)
    ag_ok = (s.w("u", 3, "O_POSX") == 42 * 256 + 128
             and s.w("u", 3, "U_ROUTEI") == 0 and s.w("u", 3, "U_DELAY") > 0)
    worm_ok = (s.w("u", 4, "O_POSX") == 20 * 256 + 128
               and s.w("u", 4, "U_ROUTEI") == 0 and s.w("u", 4, "U_DELAY") > 0)
    return [
        (af_ok and hunt_ok and ag_ok and worm_ok and s.words["RESTARTS"] == 0,
         "Round-8 AI/convoy: mid-step AF_HLD stops without overshoot & AI_HUNT/AG_HOME/WORM_TICK drop stale routes",
         f"af=(x={s.w('u',1,'O_POSX')},act={s.byte('u',1,'U_ACTION')},sp={s.byte('u',1,'U_SPEED')}) "
         f"hunt=(x={s.w('u',2,'O_POSX')},ri={s.w('u',2,'U_ROUTEI')},d={s.w('u',2,'U_DELAY')}) "
         f"ag=(x={s.w('u',3,'O_POSX')},ri={s.w('u',3,'U_ROUTEI')},d={s.w('u',3,'U_DELAY')}) "
         f"worm=(x={s.w('u',4,'O_POSX')},ri={s.w('u',4,'U_ROUTEI')},d={s.w('u',4,'U_DELAY')})"),
    ]


def mouse_control_and_radar(b, st):
    """Kakave+ mouse battle control, screen-edge scrolling & tactical radar click-to-jump:
       1) Keyboard ENTER (Pause), A/B/C stay active alongside mouse; arrows (+ C fast pan)
          scroll map ONLY (no center-lock);
       2) Mouse moves playfield cursor freely across screen without scrolling CAM_X/CAM_Y;
       3) Mouse LB duplicates A (select/order unit, open structure modal), RB duplicates B
          (deselect, close modal), while keyboard SPACE/FIKS also work at the mouse cursor;
       4) Pointer on bottom HUD/radar hides playfield cursor, draws exact 13-px Plane-1 XOR '+'
          crosshair with 0 stray pixels on radar, ignores left-HUD clicks, and LB click on online
          radar jumps screen center to clicked tile;
       5) Pointer within MOU_EDGE (4 px) of any screen edge scrolls CAM_X/CAM_Y as if arrow keys
          were pressed (cardinals, corners, C/SHIFT fast pan, silent just inside margin & when OFF)."""
    sy = b.sym
    sc = Scene(b, st["M9"], "mouse_radar")
    sc.var("END_CLK", 0o140000); sc.var("REINF_N", 0)
    for i in range(sy["MAX_UNIT"]):
        sc.set("u", i, O_FLAGS=0)
    for i in range(sy["MAX_STRUCT"]):
        sc.set("s", i, O_FLAGS=0)
    for row in range(42, 54):
        sc.poke(sy["MAP_FOG"] + row * 8 + 4, 0xFFFF)
        sc.poke(sy["MAP_FOG"] + row * 8 + 6, 0xFFFF)
    sand_ic = b.idx_of[127]
    for row in range(46, 52):
        for col in range(40, 52, 2):
            sc.poke(sy["MAP_ICON"] + row * 64 + col, sand_ic | (sand_ic << 8))
    # Player ConYard (40,44), Windtrap (42,44), Outpost (44,44) -> powered online radar!
    sc.set("h", 1, H_CREDITS=2000, H_POWERPROD=100, H_POWERUSE=50,
           H_BUILT=0xFFFF, H_BUILTH=0xFFFF)
    sc.set("s", 0, O_FLAGS=7, O_TYPE=8, O_HOUSE=1,
           O_POSX=40 * 256, O_POSY=44 * 256, O_HP=800, S_HPMAX=800, S_STATE=0, S_OBJTYPE=0xFFFF)
    sc.set("s", 1, O_FLAGS=7, O_TYPE=9, O_HOUSE=1,
           O_POSX=42 * 256, O_POSY=44 * 256, O_HP=400, S_HPMAX=400, S_STATE=0, S_OBJTYPE=0xFFFF)
    sc.set("s", 2, O_FLAGS=7, O_TYPE=18, O_HOUSE=1,
           O_POSX=44 * 256, O_POSY=44 * 256, O_HP=600, S_HPMAX=600, S_STATE=0, S_OBJTYPE=0xFFFF)
    # Player Tank in slot 0 at (42,48) -> screen (80, 144) when CAM=(1280, 1408)
    sc.unit(0, 9, 1, 42, 48, 200, STOP)

    # Enable Kakave+ hardware + game mouse mode (KEY_BIND_V syncs PPU arrows-only & PMOU_EN)
    sc.lines.append("mouse on")
    sc.var("FE_OPT_MOU", 1); sc.var("KEY_BIND_V", 1)
    sc.var("CAM_X", 1280); sc.var("CAM_Y", 1408)
    sc.var("PP_MOU_X", 160); sc.var("PP_MOU_Y", 112)
    sc.var("MM_FORCE", 1)
    sc.run(25)
    sc.sample("KEY_BIND_V", "MM_ONLINE", "CAM_X", "CAM_Y", "PP_MOU_X", "PP_MOU_Y", "CUR_X", "CUR_Y", "HCUR_X")

    # 1) Keyboard ENTER (Start/Pause) stays active when MOUSE: ON
    sc.lines += ["keydown 153", "run 15", "keyup 153", "run 80"]
    sc.sample("PAUSE_OPEN")
    sc.lines += ["keydown 153", "run 15", "keyup 153", "run 100"]
    sc.sample("PAUSE_OPEN")

    # 2) Keyboard RIGHT arrow (+ SHIFT C fast scroll) scrolls CAM_X only while mouse stays at (160, 112)
    sc.lines += ["keydown 133", "run 16", "keyup 133", "run 8"]
    sc.sample("CAM_X", "CAM_Y", "PP_MOU_X", "PP_MOU_Y", "CUR_X", "CUR_Y")
    sc.var("CAM_X", 1280); sc.run(30)
    sc.lines += ["keydown 105", "run 4", "keydown 133", "run 16", "keyup 133", "keyup 105", "run 8"]
    sc.sample("CAM_X")

    # Restore exact camera (1280, 1408) and move mouse freely to Tank at screen (80, 144)
    # Note: emulator `mouse DX DY L R` uses host screen coords (Y-down: +DY moves down, -DY up).
    sc.var("CAM_X", 1280); sc.var("CAM_Y", 1408)
    sc.run(30)
    sc.lines += ["mouse -40 16 0 0", "run 6", "mouse -40 16 0 0", "run 12"]
    sc.sample("CAM_X", "CAM_Y", "PP_MOU_X", "PP_MOU_Y", "CUR_X", "CUR_Y")

    # 3a) Keyboard A (SPACE) & B (FIKS) stay active alongside mouse!
    sc.lines += ["keydown 113", "run 10", "keyup 113", "run 10"]
    sc.sample("SELECTED")
    sc.lines += ["keydown 107", "run 10", "keyup 107", "run 10"]
    sc.sample("SELECTED")

    # 3b) Mouse LB duplicates A (selects Tank), RB duplicates B (deselects), LB+move+LB orders Tank to (44, 48)
    sc.lines += ["mouse 0 0 1 0", "run 6", "mouse 0 0 0 0", "run 10"]
    sc.sample("SELECTED")
    sc.lines += ["mouse 0 0 0 1", "run 6", "mouse 0 0 0 0", "run 10"]
    sc.sample("SELECTED")
    sc.lines += ["mouse 0 0 1 0", "run 6", "mouse 0 0 0 0", "run 10",
                 "mouse 32 0 0 0", "run 6", "mouse 32 0 0 0", "run 10",
                 "mouse 0 0 1 0", "run 6", "mouse 0 0 0 0", "run 12"]
    sc.sample("SELECTED")

    # 4) Move mouse to ConYard (screen 32, 32), LB opens build modal, RB closes it
    sc.lines += ["mouse -56 -56 0 0", "run 6", "mouse -56 -56 0 0", "run 12",
                 "mouse 0 0 1 0", "run 10", "mouse 0 0 0 0", "run 20"]
    sc.sample("MENU_OPEN")
    sc.lines += ["mouse 0 0 0 1", "run 10", "mouse 0 0 0 0", "run 25"]
    sc.sample("MENU_OPEN")

    # Clean radar snapshot while mouse is on playfield (32, 32); stop Tank u0 (already verified above)
    # so the 64x64 radar background stays stationary between shot_clean and shot_cur.
    sc.set("u", 0, O_FLAGS=0)
    sc.var("MM_FORCE", 1)
    sc.run(10)
    sc.var("DEMO_PAUSE", 1); sc.run(6)
    shot_clean = b.tmp / "mouse_rad_clean.bmp"
    sc.lines.append(f"screenshot {shot_clean}")
    sc.var("DEMO_PAUSE", 0)

    # 5) Move mouse onto left HUD (80, 252): LB ignored, playfield cursor hidden, HCUR drawn
    for _ in range(4):
        sc.lines += ["mouse 12 55 0 0", "run 4"]
    sc.lines += ["run 10", "mouse 0 0 1 0", "run 6", "mouse 0 0 0 0", "run 12"]
    sc.sample("CAM_X", "CAM_Y", "HCUR_X", "HCUR_Y", "CUR_KIND", "MENU_OPEN", "SELECTED")

    # 6) Move mouse onto radar pixel (20, 18) = screen (276, 242), capture crosshair screenshot
    for _ in range(4):
        sc.lines += ["mouse 49 0 0 0", "run 4"]
    sc.lines += ["mouse 0 -10 0 0", "run 16"]
    sc.var("DEMO_PAUSE", 1); sc.run(6)
    shot_cur = b.tmp / "mouse_rad_cur.bmp"
    sc.lines.append(f"screenshot {shot_cur}")
    sc.var("DEMO_PAUSE", 0)
    sc.sample("PP_MOU_X", "PP_MOU_Y", "HCUR_X", "HCUR_Y", "CUR_KIND")

    # 7) LB click on radar (20, 18) jumps screen center -> CAM_X = 20*32-144 = 496, CAM_Y = 18*32-96 = 480
    sc.lines += ["mouse 0 0 1 0", "run 6", "mouse 0 0 0 0", "run 25"]
    sc.sample("CAM_X", "CAM_Y", "HCUR_X", "HCUR_Y")

    # 8) Move mouse back up onto playfield (y < 224) -> HCUR erased (-1), playfield cursor back!
    sc.lines += ["mouse 0 -50 0 0", "run 4", "mouse 0 -50 0 0", "run 16"]
    sc.sample("PP_MOU_Y", "HCUR_X", "CUR_KIND", "RESTARTS")

    # 8b) No Outpost -> empty black-square minimap with exact yellow viewport frame & red border;
    #     mouse click navigation still works!  Turning RADAR OFF (MM_OPT=0) hides & disables click.
    sc.set("s", 2, O_FLAGS=0)
    sc.set("h", 1, H_BUILTH=0)
    sc.run(25)
    sc.var("DEMO_PAUSE", 1); sc.run(6)
    shot_empty = b.tmp / "mouse_rad_empty.bmp"
    sc.lines.append(f"screenshot {shot_empty}")
    sc.var("DEMO_PAUSE", 0)
    sc.sample("MM_ACTIVE", "MM_ONLINE", "CAM_X", "CAM_Y")
    sc.var("PP_MOU_X", 271); sc.var("PP_MOU_Y", 249); sc.run(6)  # radar (15, 25) -> CAM=(336, 704)
    sc.lines += ["mouse 0 0 1 0", "run 6", "mouse 0 0 0 0", "run 25"]
    sc.sample("CAM_X", "CAM_Y", "MM_CAM_X", "MM_CAM_Y")
    sc.var("MM_OPT", 0); sc.run(20)
    sc.var("PP_MOU_X", 276); sc.var("PP_MOU_Y", 242); sc.run(6)
    sc.lines += ["mouse 0 0 1 0", "run 6", "mouse 0 0 0 0", "run 16"]
    sc.sample("MM_ACTIVE", "CAM_X", "CAM_Y")
    sc.var("MM_OPT", 1); sc.run(12)

    # 9) Screen-edge scrolling (MOU_EDGE = 4 px: x<4, x>=316, y<4, y>=284)
    # 9a) Just inside margin ((4,4) and (315,283) on radar) -> 0 scroll!
    sc.var("CAM_X", 640); sc.var("CAM_Y", 640)
    sc.var("PP_MOU_X", 4); sc.var("PP_MOU_Y", 4); sc.run(30)
    sc.sample("CAM_X", "CAM_Y")
    sc.var("PP_MOU_X", 315); sc.var("PP_MOU_Y", 283); sc.run(12)
    sc.sample("CAM_X", "CAM_Y")

    # 9b) Left edge via real Kakave+ motion (4->2) scrolls CAM_X down, CUR_X tracks CAM_X+16
    sc.var("CAM_X", 640); sc.var("CAM_Y", 640)
    sc.var("PP_MOU_X", 4); sc.var("PP_MOU_Y", 112); sc.run(30)
    sc.lines += ["mouse -2 0 0 0", "run 16"]
    sc.sample("PP_MOU_X", "CAM_X", "CAM_Y", "CUR_X")

    # 9c) Right edge (clamped to 319) scrolls CAM_X up, CUR_X tracks CAM_X+304
    sc.var("CAM_X", 640); sc.var("CAM_Y", 640)
    sc.var("PP_MOU_X", 300); sc.var("PP_MOU_Y", 112); sc.run(30)
    sc.lines += ["mouse 40 0 0 0", "run 16"]
    sc.sample("PP_MOU_X", "CAM_X", "CAM_Y", "CUR_X")

    # 9d) Top edge (clamped to 0) scrolls CAM_Y up, CUR_Y tracks CAM_Y+13
    sc.var("CAM_X", 640); sc.var("CAM_Y", 640)
    sc.var("PP_MOU_X", 160); sc.var("PP_MOU_Y", 10); sc.run(30)
    sc.lines += ["mouse 0 -20 0 0", "run 16"]
    sc.sample("PP_MOU_Y", "CAM_X", "CAM_Y", "CUR_Y")

    # 9e) Bottom screen edge (y=286 on HUD) scrolls CAM_Y down while keeping HCUR clean & CUR_KIND=-1
    sc.var("CAM_X", 640); sc.var("CAM_Y", 640)
    sc.var("PP_MOU_X", 160); sc.var("PP_MOU_Y", 280); sc.run(30)
    sc.lines += ["mouse 0 6 0 0", "run 16"]
    sc.sample("PP_MOU_Y", "CAM_X", "CAM_Y", "HCUR_X", "HCUR_Y", "CUR_KIND")

    # 9f) Bottom-right corner (319,287): diagonal scroll, accelerated by C / SHIFT (105)
    sc.var("PP_MOU_X", 160); sc.var("PP_MOU_Y", 112)
    sc.var("CAM_X", 640); sc.var("CAM_Y", 640); sc.run(30)
    sc.var("PP_MOU_X", 319); sc.var("PP_MOU_Y", 287); sc.run(24)
    sc.sample("CAM_X", "CAM_Y")
    sc.var("PP_MOU_X", 160); sc.var("PP_MOU_Y", 112)
    sc.var("CAM_X", 640); sc.var("CAM_Y", 640); sc.run(30)
    sc.lines += ["keydown 105", "run 4"]
    sc.var("PP_MOU_X", 319); sc.var("PP_MOU_Y", 287); sc.run(24)
    sc.sample("CAM_X", "CAM_Y")
    sc.lines += ["keyup 105", "run 4"]

    # 9g) Mouse OFF (FE_OPT_MOU=0) with pointer parked at (0,0) -> 0 edge scroll
    sc.var("FE_OPT_MOU", 0); sc.var("KEY_BIND_V", 1)
    sc.var("PP_MOU_X", 0); sc.var("PP_MOU_Y", 0)
    sc.var("CUR_X", 800); sc.var("CUR_Y", 752)
    sc.var("CAM_X", 640); sc.var("CAM_Y", 640); sc.run(30)
    sc.sample("CAM_X", "CAM_Y", "CUR_X", "CUR_Y", "RESTARTS")

    (s0, s_p1, s_p0, s_arr, s_farr, s_mov, s_ksel, s_kdes, s_sel, s_des, s_ord, s_mop, s_mcl,
     s_lhud, s_rhov, s_rjmp, s_back, s_no_op, s_ejmp, s_roff,
     s_in1, s_in2, s_el, s_er, s_eu, s_ed, s_ec, s_ecf, s_off) = sc.go()

    # Exact pixel diff inside 64x64 radar (x=256..319, y=224..287): ONLY the 13 pixels of 7x7 '+' at (276,242),
    # and 0 leftover trail pixels around the previous left-HUD crosshair position (80, 252)!
    im0 = Image.open(shot_clean).convert("RGB").load()
    im1 = Image.open(shot_cur).convert("RGB").load()
    ime = Image.open(shot_empty).convert("RGB").load()
    exp_plus = ({(276 + d, 242) for d in range(-3, 4)}
                | {(276, 242 + d) for d in range(-3, 4)})
    diff_rad = {(x, y) for y in range(224, 288) for x in range(256, 320)
                if im0[2 * x, y] != im1[2 * x, y]}
    diff_old = sum(1 for y in range(248, 260) for x in range(72, 88)
                   if im0[2 * x, y] != im1[2 * x, y])
    # Empty no-Outpost minimap at CAM=(496,480) -> tile (15,15): exact 252 red border px,
    # exact 30 yellow hollow 10x7 viewport px (x=15..24, y=15..21), exact 8 white player-building px
    # (ConYard 2x2 @ 40,44 + Windtrap 2x2 @ 42,44), all other interior px black!
    exp_vp = ({(256 + x, 224 + 15) for x in range(15, 25)}
              | {(256 + x, 224 + 21) for x in range(15, 25)}
              | {(256 + 15, 224 + y) for y in range(15, 22)}
              | {(256 + 24, 224 + y) for y in range(15, 22)})
    exp_bld = {(256 + x, 224 + y) for x in range(40, 44) for y in range(44, 46)}
    emp_brd = sum(1 for x in range(256, 320) for y in (224, 287) if ime[2 * x, y] == (255, 0, 0))
    emp_brd += sum(1 for y in range(225, 287) for x in (256, 319) if ime[2 * x, y] == (255, 0, 0))
    emp_yel = {(x, y) for y in range(225, 287) for x in range(257, 319)
               if ime[2 * x, y] == (255, 255, 0)}
    emp_wht = {(x, y) for y in range(225, 287) for x in range(257, 319)
               if ime[2 * x, y] == (255, 255, 255)}
    emp_other = sum(1 for y in range(225, 287) for x in range(257, 319)
                    if ime[2 * x, y] not in ((0, 0, 0), (255, 255, 0), (255, 255, 255)))
    emp_ok = (s_no_op.words["MM_ACTIVE"] == 1 and s_no_op.words["MM_ONLINE"] == 0
              and emp_brd == 252 and emp_yel == exp_vp
              and emp_wht == exp_bld and emp_other == 0
              and s_ejmp.words["CAM_X"] == 336 and s_ejmp.words["CAM_Y"] == 704
              and s_ejmp.words["MM_CAM_X"] == 336 and s_ejmp.words["MM_CAM_Y"] == 704
              and s_roff.words["MM_ACTIVE"] == 0
              and s_roff.words["CAM_X"] == 336 and s_roff.words["CAM_Y"] == 704)

    kbd_ok = (s0.words["KEY_BIND_V"] == 0 and s0.words["MM_ONLINE"] == 1
              and s_p1.words["PAUSE_OPEN"] == 1 and s_p0.words["PAUSE_OPEN"] == 0
              and s_arr.words["CAM_X"] > 1280 and s_arr.words["CAM_Y"] == 1408
              and s_farr.words["CAM_X"] > s_arr.words["CAM_X"]
              and s_arr.words["PP_MOU_X"] == 160 and s_arr.words["PP_MOU_Y"] == 112
              and s_arr.words["CUR_X"] == s_arr.words["CAM_X"] + 160
              and s_ksel.words["SELECTED"] == 0 and s_kdes.words["SELECTED"] == 0xFFFF)
    play_ok = (s_mov.words["CAM_X"] == 1280 and s_mov.words["CAM_Y"] == 1408
               and s_mov.words["PP_MOU_X"] == 80 and s_mov.words["PP_MOU_Y"] == 144
               and s_mov.words["CUR_X"] == 1360 and s_mov.words["CUR_Y"] == 1552
               and s_sel.words["SELECTED"] == 0 and s_des.words["SELECTED"] == 0xFFFF
               and s_ord.words["SELECTED"] == 0xFFFF
               and s_ord.byte("u", 0, "U_ACTION") == MOVE
               and s_ord.w("u", 0, "U_GOALX") == 44 and s_ord.w("u", 0, "U_GOALY") == 48
               and s_mop.words["MENU_OPEN"] == 1 and s_mcl.words["MENU_OPEN"] == 0)
    rad_ok = (s_lhud.words["CAM_X"] == 1280 and s_lhud.words["CAM_Y"] == 1408
              and s_lhud.words["HCUR_X"] == 80 and s_lhud.words["HCUR_Y"] == 28
              and s_lhud.words["CUR_KIND"] == 0xFFFF
              and s_lhud.words["MENU_OPEN"] == 0 and s_lhud.words["SELECTED"] == 0xFFFF
              and s_rhov.words["PP_MOU_X"] == 276 and s_rhov.words["PP_MOU_Y"] == 242
              and s_rhov.words["HCUR_X"] == 276 and s_rhov.words["HCUR_Y"] == 18
              and s_rhov.words["CUR_KIND"] == 0xFFFF
              and diff_rad == exp_plus and diff_old == 0
              and s_rjmp.words["CAM_X"] == 496 and s_rjmp.words["CAM_Y"] == 480
              and s_back.words["PP_MOU_Y"] == 142 and s_back.words["HCUR_X"] == 0xFFFF
              and s_back.words["CUR_KIND"] == 0 and s_back.words["RESTARTS"] == 0
              and emp_ok)
    edge_ok = (s_in1.words["CAM_X"] == 640 and s_in1.words["CAM_Y"] == 640
               and s_in2.words["CAM_X"] == 640 and s_in2.words["CAM_Y"] == 640
               and s_el.words["PP_MOU_X"] == 2 and s_el.words["CAM_X"] < 640
               and s_el.words["CAM_Y"] == 640 and s_el.words["CUR_X"] == s_el.words["CAM_X"] + 16
               and s_er.words["PP_MOU_X"] == 319 and s_er.words["CAM_X"] > 640
               and s_er.words["CAM_Y"] == 640 and s_er.words["CUR_X"] == s_er.words["CAM_X"] + 304
               and s_eu.words["PP_MOU_Y"] == 0 and s_eu.words["CAM_X"] == 640
               and s_eu.words["CAM_Y"] < 640 and s_eu.words["CUR_Y"] == s_eu.words["CAM_Y"] + 13
               and s_ed.words["PP_MOU_Y"] == 286 and s_ed.words["CAM_X"] == 640
               and s_ed.words["CAM_Y"] > 640 and s_ed.words["HCUR_X"] == 160
               and s_ed.words["HCUR_Y"] == 62 and s_ed.words["CUR_KIND"] == 0xFFFF
               and s_ec.words["CAM_X"] > 640 and s_ec.words["CAM_Y"] > 640
               and s_ecf.words["CAM_X"] > s_ec.words["CAM_X"]
               and s_ecf.words["CAM_Y"] > s_ec.words["CAM_Y"]
               and s_off.words["CAM_X"] == 640 and s_off.words["CAM_Y"] == 640
               and s_off.words["CUR_X"] == 800 and s_off.words["CUR_Y"] == 752
               and s_off.words["RESTARTS"] == 0)
    return [
        (kbd_ok and play_ok,
         "Kakave+ mouse playfield: arrows scroll map only, free cursor (0 cam drag), LB=A & RB=B",
         f"arr_cam={s_arr.words['CAM_X']} mov=({s_mov.words['CAM_X']},{s_mov.words['CAM_Y']},"
         f"cur={s_mov.words['CUR_X']},{s_mov.words['CUR_Y']}) "
         f"sel={s_sel.words['SELECTED']}->{s_des.words['SELECTED']} "
         f"ord=({s_ord.w('u',0,'U_GOALX')},{s_ord.w('u',0,'U_GOALY')}) "
         f"mod={s_mop.words['MENU_OPEN']}->{s_mcl.words['MENU_OPEN']}"),
        (rad_ok,
         "Kakave+ mouse HUD/radar: exact 13-px XOR '+' crosshair, online & empty no-Outpost click-jump, RADAR OFF blocks click",
         f"lhud=({s_lhud.words['HCUR_X']},{s_lhud.words['HCUR_Y']},k={s_lhud.words['CUR_KIND']:04x}) "
         f"plus={len(diff_rad)}/{len(exp_plus)}(exact={diff_rad==exp_plus}) "
         f"jump=({s_rjmp.words['CAM_X']},{s_rjmp.words['CAM_Y']}) "
         f"empty=(brd={emp_brd}/252,vp={len(emp_yel)}/{len(exp_vp)},bld={len(emp_wht)}/{len(exp_bld)},oth={emp_other},"
         f"ejmp=({s_ejmp.words['CAM_X']},{s_ejmp.words['CAM_Y']}),roff=({s_roff.words['MM_ACTIVE']},{s_roff.words['CAM_X']},{s_roff.words['CAM_Y']})) "
         f"back=(h={s_back.words['HCUR_X']:04x},k={s_back.words['CUR_KIND']},rs={s_back.words['RESTARTS']})"),
        (edge_ok,
         "Kakave+ mouse edge scroll: 4-px L/R/U/D/corner scroll + SHIFT fast pan, idle inside margin & when OFF",
         f"in=({s_in1.words['CAM_X']},{s_in1.words['CAM_Y']};{s_in2.words['CAM_X']},{s_in2.words['CAM_Y']}) "
         f"L={s_el.words['CAM_X']} R={s_er.words['CAM_X']} U={s_eu.words['CAM_Y']} D={s_ed.words['CAM_Y']} "
         f"BR=({s_ec.words['CAM_X']},{s_ec.words['CAM_Y']})->SHIFT({s_ecf.words['CAM_X']},{s_ecf.words['CAM_Y']}) "
         f"off=({s_off.words['CAM_X']},{s_off.words['CAM_Y']},rs={s_off.words['RESTARTS']})"),
    ]


SCENARIOS_M9 = [enemy_attacks, retaliation,
                infantry_under_building, hflip_and_muzzle_regressions,
                carryall_pad_regressions, deviation_regressions,
                ai_worm_and_saboteur_regressions, ui_and_production_regressions,
                round3_combat_ai_regressions, round3_econ_carry_regressions,
                round4_combat_ai_regressions, round4_move_econ_prod_ppu_regressions,
                round5_combat_ai_regressions, round5_econ_carry_prod_regressions,
                round6_combat_ai_regressions, round6_econ_carry_ui_regressions,
                round7_regressions, round8_regressions, mouse_control_and_radar]
SCENARIOS_M5 = [round_mountain, routes_match_model]
SCENARIOS_FULL = [full_pool_fight, full_pool_reinf, blocked_factory]
SCENARIOS = SCENARIOS_M9 + SCENARIOS_M5 + SCENARIOS_FULL


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--build", default=str(REPO_ROOT / "build"))
    args = ap.parse_args()
    print(f"verify_battle: {args.build}")
    with tempfile.TemporaryDirectory(prefix="dune_battle_") as td, \
            ThreadPoolExecutor(JOBS) as pool:
        b = Build(args.build, td)
        m9_fut, m5_fut = pool.submit(b.boot, 1, 9), pool.submit(b.boot, 1, 5)
        m9_st = m9_fut.result()
        # Submit M9-only scenarios + boot_full_pool immediately (overlaps m5_fut!)
        m9_full_fut = pool.submit(b.boot_full_pool, m9_st)
        st_m9 = {"M9": m9_st}
        jobs = [pool.submit(f, b, st_m9) for f in SCENARIOS_M9]
        m5_st = m5_fut.result()
        st = {"M9": m9_st, "M5": m5_st}
        jobs += [pool.submit(f, b, st) for f in SCENARIOS_M5]
        m9_full_st, m9_full_s0 = m9_full_fut.result()
        st_full = {"M9": m9_st, "M5": m5_st, "M9_FULL": m9_full_st, "M9_FULL_S0": m9_full_s0}
        jobs += [pool.submit(f, b, st_full) for f in SCENARIOS_FULL]
        for job in jobs:
            for result in job.result():
                check(*result)
    check(len(realhw_bad) == 0,
          "All verify_battle scenarios pass --strict-hw (0 RAM0>=120000, 0 double-BTO, 0 odd, 0 cart)",
          f"violations={realhw_bad[:3]}" if realhw_bad else f"{len(SCENARIOS)} scenarios clean")
    if failures:
        print(f"FAILED: {len(failures)}: {', '.join(failures)}")
        return 1
    print("all battle checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
