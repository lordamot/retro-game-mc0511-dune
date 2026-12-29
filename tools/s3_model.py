"""s3_model.py - host transcription of the S3 ground-movement slice.

Predicts a unit's position/facing frame by frame so verify_build can
cross-check the machine's RAM against the cartridge's rules (the same
methodology as the pixel cross-check).  Mirrors src/move.mac exactly:

  * a movement tick every 3 frames (S1's unit_move_tick timer);
  * plan -> turn on the spot -> start step -> accumulator carries;
  * tile_direction_packed (rom $0115A2 table + bit tests);
  * unit_set_speed with the +$50 rounding and v>=16 saturation;
  * fixed 32/28 step offsets (West 31), arrival snap at d<=12.

Straight-at-goal routing this slice (the obstacle path finder is next);
an impassable square ahead gives the route up (action Stop).
"""

# heading words from rom $0115A2 (16 words, big-endian pairs), index bits
# dy<0 (8), dx<0 (4), |dy|>2|dx| (2), |dx|>2|dy| (1)
DIR_TAB = [0x0060, 0x0040, 0x0080, 0xFFFF, 0x00A0, 0x00C0, 0x0080, 0xFFFF,
           0x0020, 0x0040, 0x0000, 0xFFFF, 0x00E0, 0x00C0, 0x0000, 0xFFFF]
# square deltas N NE E SE S SW W NW
STEP8 = [(0, -1), (1, -1), (1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1)]
# per-carry offsets (stepX, stepY) in 1/256 square, by octant
STEP_TAB = [(0, -32), (28, -28), (32, 0), (28, 28),
            (0, 32), (-28, 28), (-31, 0), (-28, -28)]


def dir_packed(dx, dy):
    """Heading (0..224) from square delta, cartridge bit tests + table."""
    idx = 0
    if dy < 0:
        idx += 8
    if dx < 0:
        idx += 4
    if abs(dy) > 2 * abs(dx):
        idx += 2
    if abs(dx) > 2 * abs(dy):
        idx += 1
    return DIR_TAB[idx]


def wrap128(d):
    d &= 0xFF
    return d - 256 if d > 128 else d


def tile_distance(dx, dy):
    ax, ay = abs(dx), abs(dy)
    return max(ax, ay) + min(ax, ay) // 2


def set_speed(factor, s):
    v = (factor * s + 0x50) >> 8
    if v >= 16:
        return v >> 4, 255
    return 1, (v << 4) & 255


class Unit:
    def __init__(self, posx, posy, face, movement_type, factor, turning, hp, maxhp,
                 is_harv=False):
        self.posx, self.posy, self.face = posx, posy, face
        self.mt, self.factor, self.turning = movement_type, factor, turning
        self.hp, self.maxhp = hp, maxhp
        self.is_harv = is_harv
        self.action = 7          # Stop
        self.goalx = self.goaly = 0
        self.destx = self.desty = 0
        self.tface, self.tspd = face, 0
        self.speed = self.spdpt = self.spdrem = 0
        self.dist = 0
        self.stepx = self.stepy = 0
        self.route, self.routei = [], 0

    def _idle_act(self):
        return 7 if self.is_harv else 3  # SET_IDLE_ACT: Stop for Harv, Guard else

    def order(self, gx, gy):
        self.goalx, self.goaly = gx, gy
        self.action = 1          # Move
        self.destx = self.desty = 0
        self.speed = self.spdrem = 0
        self.tface, self.tspd = self.face, 0
        self.route, self.routei = [], 0

    def tick(self, map_icon, land_of, mov_land, map_w=None):
        if map_w is None:
            map_w = 64 if len(map_icon) == 4096 else MAP_W
        if self.action != 1:
            return
        sx, sy = self.posx >> 8, self.posy >> 8
        if self.speed == 0:
            if (sx, sy) == (self.goalx, self.goaly):
                self.action = self._idle_act()
                return
            if self.routei >= len(self.route):
                self.route = path_find(sy * map_w + sx,
                                       self.goaly * map_w + self.goalx, self.mt,
                                       map_icon, land_of, mov_land, set(),
                                       map_w=map_w)
                self.routei = 0
                if not self.route:
                    self.action = self._idle_act()
                    return
            h = self.route[self.routei] * 32
            self.tface = h
            diff = wrap128(h - self.face)
            ts = (self.turning * 4) & 255
            self.tspd = ts if diff > 0 else (-ts & 255) if diff < 0 else 0
        if self.face != self.tface:
            diff = wrap128(self.tface - self.face)
            spd = self.tspd if self.tspd < 128 else self.tspd - 256
            if abs(spd) >= abs(diff):
                self.face = self.tface
                self.tspd = 0
            else:
                self.face = (self.face + spd) & 255
            return
        if self.speed == 0:
            d = self.tface // 32
            self.routei += 1
            nx, ny = sx + STEP8[d][0], sy + STEP8[d][1]
            if not (0 <= nx < map_w and 0 <= ny < map_w):
                self.action = self._idle_act()
                return
            lt = land_of[map_icon[ny * map_w + nx]]
            if lt == 255:
                self.action = self._idle_act()
                return
            s = mov_land[lt * 8 + self.mt]
            if s == 0:
                self.action = self._idle_act()
                return
            if self.hp < self.maxhp // 2:
                s -= s >> 2
            self.speed, self.spdpt = set_speed(self.factor, s)
            self.spdrem = 0
            self.stepx, self.stepy = STEP_TAB[d]
            self.destx, self.desty = nx * 256 + 128, ny * 256 + 128
            self.dist = 0x7FFF
            return
        total = self.spdrem + self.spdpt
        if total < 256:
            self.spdrem = total
            return
        self.spdrem = total & 255
        nx = (self.posx + self.stepx) & 0x3FFF
        ny = (self.posy + self.stepy) & 0x3FFF
        d = tile_distance(self.destx - nx, self.desty - ny)
        if d > self.dist or d <= 12:
            self.posx, self.posy = self.destx, self.desty
            self.destx = self.desty = 0
            self.speed = 0
        else:
            self.posx, self.posy = nx, ny
            self.dist = d


MAP_W = 32          # squares per map row (M3-M9 maps: 64)


def sq_delta(sq, d, map_w=None):
    if map_w is None:
        map_w = MAP_W
    if sq < 0:
        return -1
    nx = sq % map_w + STEP8[d][0]
    ny = sq // map_w + STEP8[d][1]
    if not (0 <= nx < map_w and 0 <= ny < map_w):
        return -1
    return ny * map_w + nx


def dir_idx(cur, goal, map_w=None):
    if map_w is None:
        map_w = MAP_W
    return dir_packed(goal % map_w - cur % map_w, goal // map_w - cur // map_w) // 32


def enter_cost(sq, mt, map_icon, land_of, mov_land, occupied, goal=None, map_w=None):
    """unit_tile_enter_score (PPF_ENT_COST): goal sq always cost 0;
    256 = wall, else 255 - speed."""
    if map_w is None:
        map_w = 64 if len(map_icon) == 4096 else MAP_W
    if sq < 0 or sq >= map_w * map_w:
        return 256
    if goal is not None and sq == goal:
        return 0
    lt = land_of[map_icon[sq]]
    if lt >= 15:
        return 256
    s = mov_land[lt * 8 + mt]
    if s == 0:
        return 256
    if sq in occupied:
        return 256
    return 255 - s


def follow_edge(to, frm, turn, first, cost, bud, ccw_sc=None, max_steps=32, map_w=None):
    """Mirror of src/ppu.mac PPF_FOLLOW: Brent cycle detector, 32-step per-side
    cap, shared PPF_BUD budget, and CW branch-and-bound pruning."""
    if map_w is None:
        map_w = MAP_W
    cur, sd, piece, steps, score = frm, first, [], 0, 0
    tort = -1
    while True:
        start_sd = sd
        while True:
            sd = (sd + turn) & 7
            cand = sd
            if (sd & 1) and sq_delta(cur, (sd + turn) & 7, map_w) == to:
                cand = (sd + turn) & 7
            nxt = sq_delta(cur, cand, map_w)
            sd = cand
            c = cost(nxt)
            if c < 256:
                break
            if sd == start_sd:
                return None, score
        score += c
        if turn > 0 and ccw_sc is not None and score > ccw_sc:
            return None, score
        if steps < 16:
            piece.append(sd)
        cur = nxt
        steps += 1
        if cur == to:
            return piece, score
        if cur == frm or steps >= max_steps:
            return None, score
        bud[0] -= 1
        if bud[0] <= 0:
            return None, score
        sd = (sd - 3 * turn) & 7
        state = (sd << 12) | cur
        if state == tort:
            return None, score
        if (steps & (steps - 1)) == 0:
            tort = state


def path_find(start, goal, mt, map_icon, land_of, mov_land, occupied, room=16,
              bud_max=64, max_edge_steps=32, map_w=None):
    """Exact mirror of src/ppu.mac COMMAND_14 (PPF_LOOP/PPF_WALK/PPF_ROUND/PPF_OPEN)."""
    if map_w is None:
        map_w = 64 if len(map_icon) == 4096 else MAP_W
    def cost(sq):
        return enter_cost(sq, mt, map_icon, land_of, mov_land, occupied, goal=goal, map_w=map_w)

    route, cur = [], start
    bud = [bud_max]
    while len(route) < room and cur != goal:
        d = dir_idx(cur, goal, map_w)
        nxt = sq_delta(cur, d, map_w)
        if cost(nxt) < 256:
            route.append(d)
            cur = nxt
            continue
        best = None
        while True:
            # PPF_WALK: advance nxt toward goal until passable or exhausted
            c_nxt = 256
            while True:
                if nxt == goal:
                    c_nxt = -1
                    break
                nxt = sq_delta(nxt, dir_idx(nxt, goal, map_w), map_w)
                if nxt < 0:
                    c_nxt = -1
                    break
                c_nxt = cost(nxt)
                if c_nxt < 256:
                    break
            if c_nxt < 0:
                break
            ccw, ccw_sc = follow_edge(nxt, cur, -1, d, cost, bud, None, max_edge_steps, map_w)
            cw, cw_sc = follow_edge(nxt, cur, +1, d, cost, bud,
                                    ccw_sc if ccw is not None else None, max_edge_steps, map_w)
            if ccw is not None or cw is not None:
                if cw is None:
                    best = ccw
                elif ccw is None:
                    best = cw
                else:
                    best = ccw if ccw_sc < cw_sc else cw
                break
            # PPF_OPEN: return partial prefix if already have steps, or stop when budget spent
            if route or bud[0] <= 0:
                break
            # Advance across open terrain until hitting the next wall
            c_open = 0
            while True:
                if nxt == goal:
                    c_open = -1
                    break
                nxt = sq_delta(nxt, dir_idx(nxt, goal, map_w), map_w)
                if nxt < 0:
                    c_open = -1
                    break
                c_open = cost(nxt)
                if c_open >= 256:
                    break
            if c_open < 0:
                break
        if best is None:
            break
        n = min(room - len(route), len(best))
        route += best[:n]
        cur = nxt
    return route


def predict(u, frames, map_icon, land_of, mov_land, map_w=None):
    """Return [(posx, posy, face)] after each frame 1..frames (tick every 3)."""
    if map_w is None:
        map_w = 64 if len(map_icon) == 4096 else MAP_W
    out = []
    for f in range(1, frames + 1):
        if f % 3 == 0:
            u.tick(map_icon, land_of, mov_land, map_w=map_w)
        out.append((u.posx, u.posy, u.face))
    return out
