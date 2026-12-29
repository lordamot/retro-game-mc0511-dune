"""s6_model.py - host transcription of the S6 build loop (battle slice).

Mirrors src/production.mac so verify_build can cross-check the machine:
  * PICK_ITEM: the first MIS_YARD item whose req the house satisfies
    (H_BUILT & req == req) and whose type is not built yet; the fallback
    (all built) is the first req-satisfied item (v1 allows the duplicate).
  * PROD_ONE: a build counts down from buildTime<<8 in 1/256 build ticks;
    each build tick (every PROD_DIV=30 game ticks) pays
    div_shl8(buildCredits, buildTime) + the carried S_BCREM remainder,
    pay = cost>>8 clamped to credits, 0 credits whose slice pays puts the
    structure onHold (S_FLAGS2 bit 0) until credits arrive; the countdown
    drops 256 a tick, floored at 0.
  * PLACE_STRUCT: a Chebyshev ring scan around the yard's anchor (r = 1..31,
    dy then dx ascending, ring = the |dx|==r or |dy|==r shell) finds the
    first anchor whose whole MIS_BSTAMP footprint is on the map, free of
    allocated units and on buildable landscape (the cartridge building bit:
    4/5/10/13).  The battle slice places MANUALLY instead (the cartridge's
    manual-place rule): at state 2 the building waits, and CHECK_ANCHOR
    validates the CURSOR cell, so predict_build takes the chosen `anchor`
    (a packed square) and only validates it with the same rule.
  * completion stamps the built icons into MAP_ICON and sets H_BUILT.

The map grid is an INPUT (verify dumps the machine's MAP_ICON at scenario
time with dumpcpu), so the ring scan is checked against the real terrain,
not a reconstruction.
"""

from s5_model import div_shl8  # b*256/a, halving while b > 255

BUILDABLE = (4, 5, 10, 13)     # the cartridge's "building bit" landscape types
PROD_DIV = 30                  # game ticks per build tick (S1)


def pick_item(house_built, yard, in_progress=frozenset(), yard_upg=0):
    """yard: [(type, req, time)] or [(type, req, time, req_upg)].
    -> the item index PICK_ITEM returns (-1 when nothing is req-satisfied).
    Checks full prerequisite bitmask (incl. Outpost bit 18), yard upgrade level,
    Repair LF|HF prerequisite, and single Palace(2)/Starport(11) cap."""
    fb = -1
    for i, item in enumerate(yard):
        t, req, _time = item[0], item[1], item[2]
        req_upg = item[3] if len(item) > 3 else 0
        if req_upg > yard_upg:
            continue
        if req & ~house_built:               # any req bit (0..18) the house lacks
            continue
        if t == 13 and not (house_built & ((1 << 3) | (1 << 4))):
            continue                          # Repair requires LF or HF
        if t in (2, 11) and ((house_built & (1 << t)) or t in in_progress):
            continue                          # max 1 Palace / Starport
        if fb == -1:
            fb = i                            # first satisfied: the fallback
        if not (house_built & (1 << t)):
            return i                          # unbuilt and satisfied
    return fb


def ring_scan(grid, landof, stamps, ax, ay, occupied=frozenset(), maxr=31, map_w=32):
    """PLACE_STRUCT: the first valid anchor cell around (ax, ay), or -1.
    grid: MAP_ICON bytes (stride map_w); landof: LAND_OF per tile;
    stamps: [(off, tile)] (stride map_w); occupied: cells holding a unit."""
    mask_x = map_w - 1
    shift_y = 6 if map_w == 64 else 5
    for r in range(1, maxr + 1):
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1):
                if not (dx == -r or dx == r or dy == -r or dy == r):
                    continue                  # interior: not on this ring
                cx, cy = ax + dx, ay + dy
                ok = True
                for (off, _tic) in stamps:
                    sx, sy = cx + (off & mask_x), cy + (off >> shift_y)
                    if not (0 <= sx < map_w and 0 <= sy < map_w):
                        ok = False
                        break
                    sq = sy * map_w + sx
                    if sq in occupied or landof[grid[sq]] not in BUILDABLE:
                        ok = False
                        break
                if ok:
                    return cy * map_w + cx
    return -1


def eval_place(grid, landof, w, h, cx, cy, occupied=frozenset(),
               structs=None, player_house=1, map_w=32, fog=None,
               pl_type=9, slab_tile=None, wall_tile=None,
               enemy_slab_tile=None, enemy_wall_tile=None):
    """EVAL_PLACE / CHECK_ANCHOR: evaluate every cell of the w x h footprint
    at (cx, cy) plus 1-cell Chebyshev base connectivity against `structs`
    (list of (sx, sy, sw, sh, house)) and optional player slabs/walls.
    Matches src/production.mac: buildings (pl_type > 1) reject fogged cells
    and enemy concrete/walls; slabs (pl_type <= 1) ignore fog and reject
    existing slabs; partial Slab4 succeeds when mask != 0."""
    def _touches(rx, ry, rw, rh):
        if structs is None:
            return True
        if any(ho == player_house
               and sx <= rx + rw and rx <= sx + sw
               and sy <= ry + rh and ry <= sy + sh
               for sx, sy, sw, sh, ho in structs):
            return True
        if slab_tile is not None or wall_tile is not None:
            pl_tiles = {t for t in (slab_tile, wall_tile) if t is not None}
            for sy in range(max(0, ry - 1), min(map_w, ry + rh + 1)):
                for sx in range(max(0, rx - 1), min(map_w, rx + rw + 1)):
                    if grid[sy * map_w + sx] in pl_tiles:
                        return True
        return False

    connected = _touches(cx, cy, w, h)
    fog_stride = 8 if (fog is not None and len(fog) == 512) else 4
    mask = 0
    all_ok = connected
    bit = 1
    for oy in range(h):
        for ox in range(w):
            sx, sy = cx + ox, cy + oy
            ok = (0 <= sx < map_w and 0 <= sy < map_w)
            if ok:
                sq = sy * map_w + sx
                tic = grid[sq]
                lt = landof[tic]
                ok = (sq not in occupied and lt in BUILDABLE)
                if ok and pl_type > 1 and fog is not None:
                    if not ((fog[sy * fog_stride + (sx >> 3)] >> (sx & 7)) & 1):
                        ok = False            # buildings reject fogged cells
                if ok and pl_type <= 1 and lt == 10:
                    ok = False                # no Slab-on-Slab
                if ok and tic in (enemy_slab_tile, enemy_wall_tile):
                    ok = False                # reject enemy GEN concrete/walls
            if ok and structs is not None:
                for ax, ay, sw, sh, _ho in structs:
                    if ax <= sx < ax + sw and ay <= sy < ay + sh:
                        ok = False
                        break
            if ok:
                if connected:
                    mask |= bit
            else:
                all_ok = False
            bit <<= 1
    if pl_type == 1:
        # Pass 1: at least one valid cell in mask must itself touch own base
        if mask and any((mask & (1 << (oy * w + ox))) and _touches(cx + ox, cy + oy, 1, 1)
                        for oy in range(h) for ox in range(w)):
            all_ok = True
        else:
            mask = 0
            all_ok = False
    return all_ok, mask


def anchor_valid(grid, landof, stamps, ax, ay, occupied=frozenset(),
                 structs=None, player_house=1, map_w=32, **kw):
    """CHECK_ANCHOR: whole footprint on map, buildable landscape, free of
    units and structures, and connected to the player's base."""
    mask_x = map_w - 1
    shift_y = 6 if map_w == 64 else 5
    if structs is not None:
        w = max((off & mask_x) for off, _ in stamps) + 1
        h = max((off >> shift_y) for off, _ in stamps) + 1
        ok, _mask = eval_place(grid, landof, w, h, ax, ay, occupied,
                               structs, player_house, map_w=map_w, **kw)
        return ok
    for (off, _tic) in stamps:
        sx, sy = ax + (off & mask_x), ay + (off >> shift_y)
        if not (0 <= sx < map_w and 0 <= sy < map_w):
            return False
        sq = sy * map_w + sx
        if sq in occupied or landof[grid[sq]] not in BUILDABLE:
            return False
    return True


def run_countdown(countdn0, build_credits, build_time, credits0, refill=None):
    """PROD_ONE's paying countdown.  Returns {"credits": final} or None when
    the build cannot finish (stuck onHold with no refill).  refill: the
    credits to inject when the build first goes onHold (models the verify
    poke); onHold freezes the countdown, so the final state is injection-
    tick independent."""
    base = div_shl8(build_credits, build_time)
    countdn, bcrem, credits, on_hold, refilled = countdn0, 0, credits0, False, False
    for _ in range(4096):
        if on_hold:
            if not refilled and refill is not None:
                refilled, on_hold, credits = True, False, refill
            elif credits > 0:
                on_hold = False
            else:
                return None
        cost = base + bcrem
        pay = cost >> 8
        if credits != 0 and pay >= credits:
            pay = credits                     # leniency: pay what it has
        if pay > credits:                     # only at 0 credits
            on_hold = True
            continue
        bcrem = cost & 0xFF
        credits -= pay
        countdn = max(0, countdn - 256)
        if countdn == 0:
            return {"credits": credits}
    return None


def cmb_struct(cmb, cs_off, t):
    """(hitpoints, buildCredits, buildTime) for type t from cmb.bin.
    Rows are 14 bytes: [hp(2), buildCredits(2), pad(6), buildTime(2),
    ...] - the same CMB_STRUCT_SZ the assembler side uses (economy.mac's
    creditsStorage lives at +12)."""
    b = cs_off + t * 14
    return (int.from_bytes(cmb[b:b + 2], "little"),
            int.from_bytes(cmb[b + 2:b + 4], "little"),
            int.from_bytes(cmb[b + 10:b + 12], "little"))


def predict_build(grid, landof, yard, bstamp, cmb, cs_off,
                  house_built, credits, ax, ay, occupied=frozenset(),
                  refill=None, anchor=None, structs=None, player_house=1,
                  item=None, map_w=32):
    """One full build from the current state.  grid is read, not mutated.
    anchor: a packed square (cy*map_w+cx) to place at (the manual-place mode -
    the scenario moves the cursor there and FIRE places it); when None the
    ring scan picks it.  item: explicit menu index (None -> pick_item).
    Returns {"item","type","anchor","posx","posy","hp",
    "h_built","credits","grid"} or None when there is no item / no spot /
    the build cannot pay / the chosen anchor is invalid."""
    mask_x = map_w - 1
    shift_y = 6 if map_w == 64 else 5
    idx = pick_item(house_built, yard) if item is None else item
    if idx < 0:
        return None
    t, _req, time = yard[idx][:3]
    hp, bc, bt = cmb_struct(cmb, cs_off, t)
    res = run_countdown(time << 8, bc, bt, credits, refill)
    if res is None:
        return None
    stamps = bstamp.get(t, [])
    if anchor is None:
        anchor = ring_scan(grid, landof, stamps, ax, ay, occupied, map_w=map_w)
    elif not anchor_valid(grid, landof, stamps, anchor & mask_x, anchor >> shift_y,
                          occupied, structs=structs, player_house=player_house,
                          map_w=map_w, pl_type=t):
        return None
    if anchor < 0:
        return None
    # Cartridge S6: initial HP scales with underlying concrete slab coverage
    n_noslab = sum(1 for (off, _tic) in stamps if landof[grid[anchor + off]] != 10)
    if n_noslab > 0 and stamps:
        frac = div_shl8(n_noslab, len(stamps))
        loss = ((hp >> 1) * frac + 80) >> 8
        hp = max(1, hp - loss)
    g2 = bytearray(grid)
    for (off, tic) in stamps:
        g2[anchor + off] = tic
    return {"item": idx, "type": t, "anchor": anchor,
            "posx": (anchor & mask_x) << 8, "posy": (anchor >> shift_y) << 8,
            "hp": hp, "h_built": house_built | (1 << t),
            "credits": res["credits"], "grid": bytes(g2)}
