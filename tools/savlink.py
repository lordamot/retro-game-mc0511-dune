#!/usr/bin/env python3
"""savlink.py - MACRO-11 object file -> RT-11 .SAV, for one absolute module.

    savlink.py IN.obj OUT.sav [--stack ADDR]

Enough of a linker for a program that is a single .ASECT at a fixed
origin, which is what this game uses: the TXT records are laid into a
memory image, the RLD records are applied - macro11 leaves every
PC-relative operand as the target address plus a "displaced internal
relocation" entry, so a linker that only copies TXT records makes `MOV
VAR,R1` fetch from the wrong place, silently - the transfer address is
the GSD entry of type 3 that .END writes (NOT RLD type 7, which is a
location-counter definition and happens to say 1000), and block 0 gets
the words RT-11's R
command reads - 40 start, 42 initial stack, 50 high limit - filled the way
LINK fills them (checked against MOUTST.SAV, linked by the real thing).
No globals, no libraries, no second section: those are errors.
"""

import argparse
import struct

T_GSD, T_ENDGSD, T_TXT, T_RLD, T_ISD, T_ENDMOD = 1, 2, 3, 4, 5, 6
RAD50_ABS = struct.pack("<HH", 0o127401, 0o007624)    # ". ABS."
RAD50_BLANK = b"\x00\x00\x00\x00"                     # default unnamed 0-len PSECT
# macro11 object.h RLD codes (octal 01..017 == decimal 1..15).  Sizes are
# the exact RLD record bytes written by object.c (code word(s) + operands).
RLD_SIZE = {1: 4, 2: 6, 3: 4, 4: 6, 5: 8, 6: 8, 7: 8, 8: 4, 9: 2,
            10: 6, 12: 6, 13: 8, 14: 8}


def records(blob):
    i, n = 0, len(blob)
    while i < n:
        while i < n and blob[i] == 0:
            i += 1
        if i >= n:
            return
        if i + 4 > n or blob[i] != 1 or blob[i + 1] != 0:
            raise SystemExit(f"bad record framing at {i}")
        length = blob[i + 2] | blob[i + 3] << 8
        if length < 6 or i + length >= n:
            raise SystemExit(f"truncated record at {i} (len={length}, size={n})")
        if (sum(blob[i:i + length + 1]) & 0xFF) != 0:
            raise SystemExit(f"bad record checksum at {i}")
        yield blob[i + 4], bytes(blob[i + 6:i + length])
        i += length + 1


def link(obj, sav, stack=None, quiet=False):
    with open(obj, "rb") as f:
        blob = f.read()
    mem = bytearray(0o1000)
    transfer = None
    high = 0
    txt_addr = None
    txt_end = None
    saw_endmod = False
    for t, p in records(blob):
        if t == T_GSD:
            if len(p) % 8 != 0:
                raise SystemExit(f"{obj}: truncated GSD record ({len(p)} B)")
            for j in range(0, len(p), 8):
                name = p[j:j + 4]
                gt = p[j + 5]
                val = p[j + 6] | p[j + 7] << 8
                if gt == 3:                               # transfer address
                    if name != RAD50_ABS:
                        raise SystemExit(f"{obj}: transfer address in non-.ASECT PSECT")
                    transfer = val
                elif gt == 4:                             # global symbol def/ref
                    raise SystemExit(f"{obj}: global symbol in GSD - not a single .ASECT")
                elif gt == 5:                             # PSECT name/size
                    if name != RAD50_ABS and not (name == RAD50_BLANK and val == 0):
                        raise SystemExit(f"{obj}: non-.ASECT PSECT in GSD (size={val:o})")
        elif t == T_TXT:
            if len(p) < 2:
                raise SystemExit(f"{obj}: truncated TXT record ({len(p)} B)")
            if len(p) == 2:
                continue
            addr = p[0] | p[1] << 8
            data = p[2:]
            if addr < 0o1000:
                raise SystemExit(f"{obj}: text below 1000 at {addr:o}")
            end = addr + len(data)
            if end > len(mem):
                mem.extend(b"\0" * (end - len(mem)))
            mem[addr:end] = data
            high = max(high, end)
            txt_addr = addr
            txt_end = end
        elif t == T_RLD:
            j = 0
            while j < len(p):
                et = p[j] & 0o177
                byte_mode = p[j] & 0o200
                if et not in RLD_SIZE:
                    raise SystemExit(f"{obj}: unknown RLD entry type {et:o}")
                sz = RLD_SIZE[et]
                if j + sz > len(p):
                    raise SystemExit(f"{obj}: truncated RLD entry type {et:o} at {j}")
                if et in (1, 3):
                    # internal relocation, plain or displaced: the word in
                    # the last TXT record at (displacement - 4) is the
                    # target address; displaced means PC-relative to the
                    # operand after it.  Section base is 0 in an .ASECT.
                    if txt_addr is None or txt_end is None:
                        raise SystemExit(f"{obj}: RLD type {et:o} before any TXT record")
                    disp = p[j + 1]
                    if disp < 4:
                        raise SystemExit(f"{obj}: RLD type {et:o} invalid displacement {disp}")
                    at = txt_addr + disp - 4
                    width = 1 if byte_mode else 2
                    if at < 0o1000 or at + width > txt_end:
                        raise SystemExit(
                            f"{obj}: RLD target {at:o} outside TXT [{txt_addr:o}..{txt_end:o})")
                    value = p[j + 2] | p[j + 3] << 8
                    if et == 3:
                        value = (value - (at + width)) & 0xFFFF
                    if byte_mode:
                        mem[at] = value & 0xFF
                    else:
                        struct.pack_into("<H", mem, at, value)
                elif et == 7:                             # location counter def (PSECT + offset)
                    if p[j + 2:j + 6] != RAD50_ABS:
                        raise SystemExit(f"{obj}: RLD type 7 non-.ASECT PSECT")
                elif et == 8:                             # location counter mod within .ASECT
                    pass
                else:
                    raise SystemExit(f"{obj}: RLD entry type {et:o} (a global, .LIMIT, or "
                                     f"relocatable/other PSECT) - not a single .ASECT")
                j += sz
        elif t == T_ENDMOD:
            saw_endmod = True
            break
    if not saw_endmod:
        raise SystemExit(f"{obj}: missing ENDMOD record (truncated object file)")
    if transfer is None or (transfer & 1) or transfer < 0o1000:
        raise SystemExit(f"{obj}: invalid or missing transfer address (.END START): "
                         f"{None if transfer is None else oct(transfer)}")
    if not (0 < high <= 65536):
        raise SystemExit(f"{obj}: invalid image high address {high:#x}")
    struct.pack_into("<H", mem, 0o40, transfer)
    struct.pack_into("<H", mem, 0o42, stack if stack is not None else transfer)
    struct.pack_into("<H", mem, 0o50, (high - 1) | 1)
    # The memory-usage bitmap at 360-377: one bit per 256-word block of
    # memory, MSB of byte 360 = block 0 (MOUTST.SAV, high 6712, has 376 =
    # blocks 0-6; PIP's root, 0-7777, has 377), set for every block the
    # image occupies, block 0 included.  The R command loads the file
    # without it; typing the program's name at the prompt loads by this
    # map, and with it zero, or in the other bit order, the program is
    # not in memory when its start address is jumped to.
    for blk in range(0, (high - 1) // 512 + 1):
        mem[0o360 + blk // 8] |= 0x80 >> (blk % 8)
    mem.extend(b"\0" * (-len(mem) % 512))
    with open(sav, "wb") as f:
        f.write(mem)
    msg = f"{sav}: {len(mem) // 512} blocks, start {transfer:o}, high {high - 1:o}"
    if not quiet:
        print(msg)
    return msg


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("obj")
    ap.add_argument("sav")
    ap.add_argument("--stack", type=lambda s: int(s, 8),
                    help="initial SP, octal (default: the start address)")
    a = ap.parse_args()
    link(a.obj, a.sav, a.stack)


if __name__ == "__main__":
    main()
