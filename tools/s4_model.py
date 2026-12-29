#!/usr/bin/env python3
"""s4_model.py - host model of the S4 combat slice (spec S4).

Mirrors src/combat.mac tick-for-tick so verify can cross-check the
machine's RAM: script every 5 frames, movement tick every 3 (fireDelay
countdown, hull turning, bullet flight), first-eligible-enemy targeting,
fire conditions (|signed facing error| < 8, range), reload fireDelay*2 +
rnd&1, bullet flight min(speed*16, dist, 255) a carry, burst on
arrival with the random quarter scatter, damage falloff D >> (d>>2)
within reach 16, death counters/score.

The RNG (reload +1, quarter scatter) and the script/movement clock phases
are parameters: predictions are sets over the unknown phases, and the
machine must land in them (phase-independent, like the S3 mid-walk check).
"""

from dataclasses import dataclass

CB_DIV = 5
MV_DIV = 3


def tile_distance(x1, y1, x2, y2):
    dx, dy = abs(x2 - x1), abs(y2 - y1)
    return max(dx, dy) + min(dx, dy) // 2


SIN_Q = [0, 3, 6, 9, 12, 16, 19, 22, 25, 28, 31, 34, 37, 40, 43, 46,
         49, 51, 54, 57, 60, 63, 65, 68, 71, 73, 76, 78, 81, 83, 85, 88,
         90, 92, 94, 96, 98, 100, 102, 104, 106, 107, 109, 111, 112, 113, 115, 116,
         117, 118, 120, 121, 122, 122, 123, 124, 125, 125, 126, 126, 126, 127, 127, 127,
         127]
ATAN_Q = [0, 1, 3, 4, 5, 6, 8, 9, 10, 11, 12, 13, 15, 16, 17, 18,
          19, 20, 21, 22, 23, 24, 25, 25, 26, 27, 28, 29, 29, 30, 31, 31,
          32]


def sin_of(f):
    f &= 255
    if f <= 64:
        return SIN_Q[f]
    if f <= 128:
        return SIN_Q[128 - f]
    if f <= 192:
        return -SIN_Q[f - 128]
    return -SIN_Q[256 - f]


def tile_dir(dx, dy):
    """Exact 256-direction heading (0=N, 64=E, 128=S, 192=W), mirroring combat.mac."""
    if dx == 0 and dy == 0:
        return 0
    ax, ay = abs(dx), abs(dy)
    while ax >= 1024 or ay >= 1024:
        ax >>= 1
        ay >>= 1
    if ax <= ay:
        a = ATAN_Q[(ax * 32) // ay]
        if dy <= 0:
            return a if dx >= 0 else (256 - a) & 255
        return (128 - a) if dx >= 0 else (128 + a)
    a = ATAN_Q[(ay * 32) // ax]
    if dx >= 0:
        return (64 - a) if dy <= 0 else (64 + a)
    return (192 + a) if dy <= 0 else (192 - a)


@dataclass
class Gun:
    """A mission-1 gun unit (Soldier/Infantry/Trike) + its bullet type."""
    slot: int
    x: int                  # 1/256 tile
    y: int
    face: int               # heading 0..224
    hp: int
    house: int
    action: int             # 0 Attack, 3 Guard, 8 Ambush
    firedel: int = 0
    targ: int = -1          # target slot, -1 none
    fire_delay: int = 22    # type table
    fire_dist: int = 2
    damage: int = 4
    turn_speed: int = 3
    tspd: int = 0
    tface: int = 0
    by_scenario: bool = False
    alive: bool = True


@dataclass
class Bullet:
    x: int
    y: int
    face: int
    destx: int
    desty: int
    hp: int
    origin: int
    speed: int = 12         # (200*255+80)>>8 = 199 -> 199>>4
    spdpt: int = 255
    spdrem: int = 0
    dist: int = 0x7FFF
    alive: bool = True


def clamp_pos(v, map_w=32):
    hi = (map_w << 8) - 1
    if v < 0:
        return 0
    return hi if v > hi else v


def simulate(guns, frames, cb_phase=0, mv_phase=0, rng=None,
             hp_frames=(249,), map_w=32, player_house=1):
    """Run the slice rules; return (hp_at, deaths, bullets_seen).

    guns: dict slot -> Gun (mutated).  rng(n) -> 0..n-1 (default: all
    outcomes explored by the caller via several fixed streams).
    """
    if rng is None:
        rng = lambda n: 0
    bullets = []
    deaths = []
    hp_at = {}
    cb_clk, mv_clk = cb_phase, mv_phase
    for f in range(frames):
        # ---- movement tick: countdown, turns, bullets ----
        mv_clk += 1
        if mv_clk >= MV_DIV:
            mv_clk = 0
            for g in guns.values():
                if g.alive and g.firedel > 0:
                    g.firedel -= 1
            for g in guns.values():
                if g.alive and g.tspd != 0:
                    diff = (g.tface - g.face) & 0xFF
                    if diff > 128:
                        diff -= 256
                    spd = g.tspd if g.tspd < 128 else g.tspd - 256
                    if abs(spd) >= abs(diff):
                        g.face = g.tface
                        g.tspd = 0
                    else:
                        g.face = (g.face + spd) & 0xFF
            for b in bullets:
                if not b.alive:
                    continue
                total = b.spdrem + b.spdpt
                if total < 256:
                    b.spdrem = total
                    continue
                b.spdrem = total & 255
                live_d = tile_distance(b.x, b.y, b.destx, b.desty)
                step = min(b.speed * 16, live_d, 255)
                nx = clamp_pos(b.x + ((sin_of(b.face) * step + 64) >> 7), map_w)
                ny = clamp_pos(b.y + (((-sin_of(b.face + 64)) * step + 64) >> 7), map_w)
                d = tile_distance(nx, ny, b.destx, b.desty)
                if d >= b.dist or d <= 12:
                    # burst: snap to destination + random quarter scatter clamped to map
                    w = rng(4)
                    bx = clamp_pos(b.destx + (16 if w & 1 else 0), map_w)
                    by = clamp_pos(b.desty + (16 if w & 2 else 0), map_w)
                    for g in guns.values():
                        if not g.alive:
                            continue
                        dd = tile_distance(bx, by, g.x, g.y) >> 4
                        if dd < 16:
                            dmg = b.hp >> (dd >> 2)
                            if dmg == 0:
                                continue
                            g.hp = max(g.hp - dmg, 0)
                            if g.hp == 0:
                                g.alive = False
                                deaths.append((f, g.slot))
                            elif (g.targ < 0 and g.action in (3, 8)
                                  and g.house != player_house and b.origin >= 0):
                                # computer reaction (cause = origin slot)
                                cause = guns.get(b.origin)
                                if cause and cause.alive and cause.house != g.house:
                                    g.targ = b.origin
                                    g.action = 11 if (g.action == 3 and g.by_scenario) else 0
                    b.alive = False
                else:
                    b.x, b.y, b.dist = nx, ny, d
        # ---- unit script ----
        cb_clk += 1
        if cb_clk >= CB_DIV:
            cb_clk = 0
            for g in guns.values():
                if not g.alive:
                    continue
                if g.targ >= 0 and not guns[g.targ].alive:
                    g.targ = -1
                if g.targ < 0 and g.action in (0, 3, 11):
                    for o in guns.values():
                        if (o.alive and o.house != g.house
                                and o.slot != g.slot):
                            d = tile_distance(g.x, g.y, o.x, o.y)
                            if d > g.fire_dist << 8:
                                continue
                            g.targ = o.slot
                            break
                if g.targ < 0:
                    if g.action == 0:
                        g.action = 3
                    continue
                t = guns[g.targ]
                d = tile_distance(g.x, g.y, t.x, t.y)
                if d > g.fire_dist << 8:
                    if g.action != 0:
                        g.targ = -1
                    continue
                if g.action != 3:
                    g.action = 0
                desired = tile_dir(t.x - g.x, t.y - g.y)
                diff = (desired - g.face) & 0xFF
                if diff > 128:
                    diff -= 256
                if abs(diff) >= 8:
                    g.tface = desired
                    spd = g.turn_speed * 4
                    g.tspd = spd if diff >= 0 else (-spd & 0xFF)
                    continue
                g.tspd = 0
                if g.firedel == 0:
                    bx = clamp_pos(g.x + sin_of(desired), map_w)
                    by = clamp_pos(g.y - 32 - sin_of(desired + 64), map_w)
                    bf = tile_dir(t.x - bx, t.y - by)
                    bd = tile_distance(bx, by, t.x, t.y)
                    bullets.append(Bullet(bx, by, bf, t.x, t.y,
                                          g.damage, g.slot, dist=bd))
                    g.firedel = g.fire_delay * 2 + rng(2)
        if f in hp_frames:
            hp_at[f] = {s: g.hp for s, g in guns.items()}
    return hp_at, deaths, bullets


def first_exchange():
    """u8 (player Soldier, Guard) at (4,18) vs u7 (Ordos, Ambush) at
    (2,18).  The emulator's `run N` counts 50 Hz vsyncs while the game
    loop runs ~30-42 Hz, so predictions are sets over a loop-count window:
      early  - hp pairs possible at loops 140..260  (after `run 250`)
      dead   - the latest loop at which u7 dies in any run
      u8_end - u8 hp possible at loops 1650..2350 (after `run 2500` more)
    """
    early = set()
    dead_max = 0
    u8_end = set()
    early_frames = tuple(range(100, 321, 10))
    end_frames = tuple(range(1650, 3001, 50))

    def xorshift(seed):
        st = [seed]
        def f(n):
            x = st[0]
            x ^= (x << 7) & 0xFFFF
            x ^= x >> 9
            x ^= (x << 8) & 0xFFFF
            st[0] = x
            return x & (n - 1)
        return f

    def make_streams():
        c = [0]
        return [
            lambda n: 0,
            lambda n: n - 1,
            lambda n, c=c: (c.__setitem__(0, c[0] + 1), c[0] % n)[1],
            *(xorshift(sd) for sd in (1, 62463, 0xACE1, 0x1234, 0xBEEF)),
        ]

    for cb in range(CB_DIV):
        for mv in range(MV_DIV):
            for stream in make_streams():
                guns = {
                    8: Gun(8, 4 * 256, 18 * 256, 64, 20, 1, 3),
                    7: Gun(7, 2 * 256, 18 * 256, 128, 20, 2, 8),
                }
                hp, deaths, _ = simulate(guns, 3050, cb, mv, stream,
                                         early_frames + end_frames)
                for f in early_frames:
                    early.add((hp[f][8], hp[f][7]))
                d7 = [f for f, s in deaths if s == 7]
                dead_max = max(dead_max, max(d7) if d7 else 99999)
                for f in end_frames:
                    u8_end.add(hp[f][8])
    return early, dead_max, u8_end
