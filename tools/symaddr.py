#!/usr/bin/env python3
"""symaddr.py - resolve engine symbols from build/dune.lst.

Usage:
    python3 tools/symaddr.py CREDITS OBJS        # prints octal values
    python3 tools/symaddr.py --json              # everything as JSON

Reads the macro11 listing and collects both kinds of symbol: LABELS
(lines whose source column starts with "NAME:") and the direct
assignments the engine uses for its memory map ("NAME = value", e.g.
MAP_TER).  Peeks in the test tools go through here so they survive
every rebuild.  Import as a module:
    from symaddr import symbols; symbols()['CREDITS']
"""

import argparse
import json
import re
import sys
from pathlib import Path

LST = Path(__file__).resolve().parent.parent / "build/dune.lst"

LINE = re.compile(r"^\s*\d+ ([0-7]{6})(?:\s+[0-7]{3}|\s+[0-7]{6}'?"
                  r"|\s)*\s([A-Za-z_][A-Za-z0-9_.$]*):")
# "    38 110000                    MAP_TER  = MAPRAM" - macro11 puts a
# direct assignment's VALUE in the same column as a label's address.
EQU = re.compile(r"^\s*\d+ ([0-7]{6})\s+([A-Za-z_][A-Za-z0-9_.$]*)\s*=")
# Standalone label or label on a .MCALL line (no octal address column on that
# line); macro11 prints the address on the next emitted line.
ALONE = re.compile(r"^\s*\d+\s+([A-Za-z_][A-Za-z0-9_.$]*):")
LOC = re.compile(r"^\s*\d+ ([0-7]{6})\s+\.\s*=")
ADDR = re.compile(
    r"^\s*\d+ ([0-7]{6})\s+(?:[0-7]{3}\b|[0-7]{6}'?|(?:[A-Za-z_][A-Za-z0-9_.$]*:\s*)?\.(?:BLKB|BLKW)\b)")


def symbols(lst=LST):
    syms = {}
    pending = []
    with open(lst, encoding="utf-8", errors="replace") as f:
        for line in f:
            m = EQU.match(line)
            if m:
                syms[m.group(2)] = int(m.group(1), 8)
                continue
            if LOC.match(line):
                if pending:
                    raise ValueError(
                        f"{lst}: unresolved standalone label(s) {pending} before '.='")
                continue
            ma = ADDR.match(line)
            if ma and pending:
                a = int(ma.group(1), 8)
                for nm in pending:
                    if nm not in syms:
                        syms[nm] = a
                pending.clear()
            m = LINE.match(line)
            if m:
                syms[m.group(2)] = int(m.group(1), 8)
                continue
            m2 = ALONE.match(line)
            if m2:
                pending.append(m2.group(1))
    if pending:
        raise ValueError(f"{lst}: unresolved standalone label(s) {pending} at EOF")
    return syms


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--lst", type=Path, default=LST,
                    help="path to macro11 .lst file (default: build/dune.lst)")
    ap.add_argument("--json", action="store_true",
                    help="print all symbols as JSON")
    ap.add_argument("names", nargs="*", help="symbol names to resolve")
    args = ap.parse_args(argv)
    syms = symbols(args.lst)
    if args.json:
        print(json.dumps({k: oct(v) for k, v in sorted(syms.items())}))
        return 0
    for name in args.names:
        if name not in syms:
            sys.exit(f"error: symbol {name} not found in {args.lst}")
        print(f"{syms[name]:o}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
