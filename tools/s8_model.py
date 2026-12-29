#!/usr/bin/env python3
"""s8_model.py - host-side reference model for S8 map fog of war & rubble.

Mirrors src/fog.mac and S8-map.md (map_unfog_radius $019FFE):
  - MAP_FOG is a 128-byte bitset (32x32 = 1024 bits; byte y*4 + (x>>3),
    bit 1 << (x & 7)): 0 = fogged (tile 0), 1 = unveiled (permanent).
  - Unfog circle: max(|dx|,|dy|) + ((min(|dx|,|dy|) + 1) >> 1) <= r
    (identically equal to ((max*256 + min*128 + 128) >> 8) <= r).
  - Structure sight uses pos + LAY_CENTRE[layout], then >> 8.
  - Rubble icons: 2x2 (layout 3) -> 353..356, 3x2 (layout 5) -> 347..352
    (landscape 13 = DestroyedWall, passable & buildable).
"""

import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _fog_stride(fog):
    return 8 if len(fog) == 512 else 4


def fog_get(fog, cx, cy):
    """Return True if cell (cx, cy) is unveiled in 128 B (32x32) or 512 B (64x64) MAP_FOG."""
    return bool((fog[cy * _fog_stride(fog) + (cx >> 3)] >> (cx & 7)) & 1)


def fog_set(fog, cx, cy):
    """Mark cell (cx, cy) unveiled in bytearray MAP_FOG."""
    fog[cy * _fog_stride(fog) + (cx >> 3)] |= 1 << (cx & 7)


def unfog_radius(fog, cx, cy, r, map_w=None):
    """Apply cartridge map_unfog_radius ($019FFE) to bytearray fog."""
    if r <= 0:
        return
    if map_w is None:
        map_w = 64 if len(fog) == 512 else 32
    for y in range(max(0, cy - r), min(map_w, cy + r + 1)):
        for x in range(max(0, cx - r), min(map_w, cx + r + 1)):
            a, b = abs(x - cx), abs(y - cy)
            if a < b:
                a, b = b, a
            if a + ((b + 1) >> 1) <= r:
                fog_set(fog, x, y)


def initial_fog_mission(build_dir=None, stride_bytes=128):
    """Compute exact MAP_FOG (128 B 32-stride or 512 B 64-stride) after Mission 1 load."""
    bd = Path(build_dir) if build_dir else ROOT / "build"
    mblob = (bd / "mission01.bin").read_bytes()
    cblob = (bd / "cmb.bin").read_bytes()
    _seed, _cx, _cy, _win, _lose, player, nunit, nstruct = struct.unpack(
        "<8H", mblob[:16])
    nobj = nunit + nstruct

    # cmb.bin layout: CMB_UNIT (27*12), CMB_STRUCT (19*14), LAY_CENTRE (7*4)
    cu_sz, cs_sz = 12, 14
    cs_off = 27 * cu_sz
    lc_off = cs_off + 19 * cs_sz

    fog = bytearray(stride_bytes)
    pos = 64
    for _ in range(nobj):
        t, h, _hp, x, y, _o = struct.unpack("<6H", mblob[pos:pos + 12])
        pos += 12
        # OBJ_IS_PL: player house OR allied Fremen (3) when player is Atreides (1)
        if h != player and not (player == 1 and h == 3):
            continue
        if t & 0x8000:
            st = t & 0x7FFF
            sight = cblob[cs_off + st * cs_sz + 9]
            lay = cblob[cs_off + st * cs_sz + 8]
            cy_off, cx_off = struct.unpack_from("<2H", cblob, lc_off + lay * 4)
            cx = (x * 256 + cx_off) >> 8
            cy = (y * 256 + cy_off) >> 8
            unfog_radius(fog, cx, cy, sight, map_w=32)
        else:
            sight = cblob[t * cu_sz + 10]
            unfog_radius(fog, x, y, sight, map_w=32)
    return bytes(fog)


def count_unveiled(fog):
    return sum(bin(b).count("1") for b in fog)
