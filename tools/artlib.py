#!/usr/bin/env python3
"""artlib.py - shared tile-art inventory and plane encoding.

Used by tools/art_prebuild.py (cartridge art -> the editable BMP tilesets
under src/res/tiles/) and tools/art_bake.py (BMP tilesets -> the UKNC plane
binaries the build injects).  Everything here is STRUCTURE and ENCODING -
which cartridge icons a map/mission needs, which are window-resident, and
how 32x32 slot rows become plane bytes.  The pixels themselves live only in
the BMPs + their paired .txt files, never here.
"""

from pathlib import Path


def read_icon_landscape(path):
    """The 360-entry icon->landscape-type table (tables.txt, rom $005818)."""
    lines = Path(path).read_text().splitlines()
    out, in_tab, in_data = [], False, False
    for raw in lines:
        line = raw.split(";", 1)[0].strip()
        if line.startswith("table "):
            in_tab = line == "table icon_landscape"
            in_data = False
            continue
        if not in_tab:
            continue
        if line == "data":
            in_data = True
            continue
        if line == "end":
            break
        if in_data and line:
            out.extend(int(v) for v in line.split())
    return out


def lz_compress(data):
    """Optimal DP RLE+LZ77 codec for 256 B tile halves (mirror of render.mac LZ_UNPACK_WIN).

    Tokens:
      0..127   : literal of (ctrl + 1) bytes (1..128)
      128..191 : RLE run of (ctrl & 63) + 3 copies of next byte (3..66)
      192..255 : back-copy (ctrl & 63) + 3 bytes from out_pos - dist (dist 1..255)
    """
    from collections import deque

    n = len(data)
    if n == 0:
        return b""
    # Precompute max RLE run and best back-copy distance via 3-byte hash table
    rle_max = [0] * n
    best_dist = [None] * n  # i -> list of (length, dist) for length >= 3
    ht = {}
    for i in range(n):
        b0 = data[i]
        rl = 1
        lim = min(66, n - i)
        while rl < lim and data[i + rl] == b0:
            rl += 1
        rle_max[i] = rl
        if lim >= 3:
            key = (b0 << 16) | (data[i + 1] << 8) | data[i + 2]
            cands = ht.get(key)
            if cands:
                bd = []
                max_l = 0
                for pos in reversed(cands):
                    d = i - pos
                    if d > 255:
                        break
                    l = 3
                    while l < lim and data[pos + l] == data[i + l]:
                        l += 1
                    if l > max_l:
                        for k in range(max(3, max_l + 1), l + 1):
                            bd.append((k, d))
                        max_l = l
                        if max_l == lim:
                            break
                if bd:
                    best_dist[i] = bd
                cands.append(i)
            else:
                ht[key] = [i]

    # Backwards DP with O(1) monotonic deque for literal runs (1..128):
    #   min_{1<=l<=min(128,n-i)} (1 + l + dp[i+l]) = 1 - i + min_{j in [i+1..i+128]} (j + dp[j])
    INF = 1 << 30
    dp = [INF] * (n + 1)
    choice = [None] * n  # (kind, length, arg): kind 0=lit, 1=rle, 2=copy
    dp[n] = 0
    dq = deque([(n, n)])  # (j, j + dp[j]), increasing by value
    for i in range(n - 1, -1, -1):
        while dq and dq[0][0] > i + 128:
            dq.popleft()
        best_j, best_v = dq[0]
        best_c = 1 - i + best_v
        best_op = (0, best_j - i, 0)
        # 1) RLE runs (3..rle_max[i]), cost 2 bytes
        rl = rle_max[i]
        if rl >= 3:
            v = data[i]
            for l in range(rl, 2, -1):
                c = 2 + dp[i + l]
                if c < best_c:
                    best_c = c
                    best_op = (1, l, v)
        # 2) Back-copy matches (3..max_l), cost 2 bytes
        bd = best_dist[i]
        if bd:
            for l, d in bd:
                c = 2 + dp[i + l]
                if c < best_c:
                    best_c = c
                    best_op = (2, l, d)
        dp[i] = best_c
        choice[i] = best_op
        val_i = i + best_c
        while dq and dq[-1][1] >= val_i:
            dq.pop()
        dq.append((i, val_i))

    out = bytearray()
    i = 0
    while i < n:
        kind, l, arg = choice[i]
        if kind == 0:
            out.append(l - 1)
            out.extend(data[i:i + l])
        elif kind == 1:
            out.append(128 + (l - 3))
            out.append(arg)
        else:
            out.append(192 + (l - 3))
            out.append(arg)
        i += l
    return bytes(out)


def lz_decompress(stream, size):
    """Mirror of render.mac LZ_UNPACK_WIN (round-trip checked at bake time)."""
    out = bytearray()
    i = 0
    while len(out) < size:
        c = stream[i]; i += 1
        if c < 128:
            cnt = c + 1
            out.extend(stream[i:i + cnt]); i += cnt
        elif c < 192:
            cnt = (c & 63) + 3
            v = stream[i]; i += 1
            out.extend(bytes((v,)) * cnt)
        else:
            cnt = (c & 63) + 3
            d = stream[i]; i += 1
            for _ in range(cnt):
                out.append(out[-d])
    if len(out) != size:
        raise ValueError(f"LZ stream overran: {len(out)} != {size}")
    return bytes(out)


def plane_bytes(slots):
    """One 8-pixel group of slot values -> (plane0, plane1, plane2) bytes."""
    p0 = p1 = p2 = 0
    for i, s in enumerate(slots):
        p0 |= (s & 1) << i
        p1 |= ((s >> 1) & 1) << i
        p2 |= ((s >> 2) & 1) << i
    return p0, p1, p2


def tile_bytes(rows):
    """32 rows of 32 slot values -> (cpu, p0) plane halves.

    cpu: 256 B - 32 rows x 4 groups, each group the little-endian word
         plane1 | plane2<<8 (bit 0 = leftmost pixel); planes 1+2 are the
         CPU-writable video planes.
    p0:  128 B - 32 rows x 4 plane-0 bytes (the PPU-only plane).
    """
    cpu, p0 = bytearray(), bytearray()
    for row in rows:
        for g in range(4):
            b0, b1, b2 = plane_bytes(row[g * 8:g * 8 + 8])
            cpu += bytes((b1, b2))      # little-endian word: plane1, plane2
            p0.append(b0)
    return cpu, p0


# The per-tile "usage" keyword in the atlas .txt format.  `plain` is the only
# option so far: the tile is converted straight to UKNC plane data at bake
# time.  Further options (to be evaluated after hand redraws - e.g. a
# window-resident / "archived" mode) get added to USAGE_OPTIONS; the value is
# validated here and carried through to the bake, which will branch on it once
# the options are real.
USAGE_DEFAULT = "plain"
USAGE_OPTIONS = ("plain",)


def read_atlas_txt(path):
    """Parse one atlas .txt -> (transparent RGB, {name: (x, y, w, h, usage)}).

    The shared cell-directory format used by the tile tilesets (terrain /
    buildings / other) and the sprite atlas (units).  Lines:

      transparent = <rrggbb>            the marker colour (transparent px)
      tile <name> <x> <y> <w> <h> [usage=<opt>]
                                        a real cell (baked)
      fake <name> <x> <y> <w> <h>       a reference swatch (skipped)

    Coordinates are top-left origin and point at the cell itself; the 3 px
    margin between cells is never read.  `usage` defaults to USAGE_DEFAULT
    and must be one of USAGE_OPTIONS; the three tilesets carry it explicitly,
    the sprite atlas omits it (every sprite is plain).  Raises ValueError on
    a malformed file; callers turn that into a clean build error.
    """
    path = Path(path)
    transparent, entries = None, {}
    for raw in path.read_text().splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("transparent"):
            if "=" not in line:
                raise ValueError(f"{path.name}: bad transparent line {line!r}")
            hexv = line.split("=", 1)[1].strip()
            if len(hexv) != 6:
                raise ValueError(f"{path.name}: bad transparent colour "
                                 f"{hexv!r}")
            try:
                transparent = tuple(int(hexv[i:i + 2], 16)
                                    for i in (0, 2, 4))
            except ValueError:
                raise ValueError(f"{path.name}: bad transparent colour "
                                 f"{hexv!r}")
            continue
        parts = line.split()
        if parts[0] == "tile":
            if len(parts) < 6:
                raise ValueError(f"{path.name}: short tile entry {line!r}")
            name, x, y, w, h = parts[1], *map(int, parts[2:6])
            if name in entries:
                raise ValueError(f"{path.name}: duplicate cell name {name}")
            usage = USAGE_DEFAULT
            for tok in parts[6:]:
                if tok.startswith("usage="):
                    usage = tok[len("usage="):]
                    break
            if usage not in USAGE_OPTIONS:
                raise ValueError(
                    f"{path.name}: tile {name} has unknown usage {usage!r} "
                    f"(known: {', '.join(USAGE_OPTIONS)})")
            entries[name] = (x, y, w, h, usage)
        elif parts[0] != "fake":
            raise ValueError(f"{path.name}: unknown entry {parts[0]!r}")
    if transparent is None:
        raise ValueError(f"{path.name}: no transparent = line")
    return transparent, entries