#!/usr/bin/env python3
"""uknc_control.py - drive the headless UKNC emulator (bin/ukncbtl).

A convenience wrapper over bin/ukncbtl/uknc-headless: it writes the
low-level script (power-up, boot-from-floppy menu, key presses,
screenshots) and runs the emulator for you.  Screenshots are converted
to PNG when Pillow is available.

Usage:
    python3 tools/uknc_control.py boot [--disk build/dune.dsk]
        [--wait N] [--shot tmp/shot.png]
    python3 tools/uknc_control.py play [--disk ...] KEY [KEY ...]
        [--wait N] [--shot tmp/shot.png] [--every N]
    python3 tools/uknc_control.py script FILE.script
    python3 tools/uknc_control.py keys

`boot` powers the machine, picks "1 - диск" in the firmware loader and
waits for the game menu.  `play` does the same, then presses the given
keys (~0.5 s apart) and takes a final screenshot.  `script` runs a raw
uknc-headless script (see bin/ukncbtl/uknc-headless source for the
command set).  `keys` lists the key names.

Key names (or a raw octal UKNC scancode):
    UP DOWN LEFT RIGHT ENTER SPACE FIKS SHIFT AP2 STOP 0..9
In Dune II: arrows move the cursor (camera follows), SPACE (A) selects
a player unit, orders it to move/attack, or opens/confirms structure
build menus, FIKS (B) cancels/deselects, SHIFT (C) fast-scrolls the
cursor while held, ENTER (ВВОД) opens Pause, STOP quits to RT-11.
"""

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
EMU = REPO_ROOT / "bin/ukncbtl/uknc-headless"
ROM = REPO_ROOT / "bin/ukncbtl/uknc_rom.bin"

KEYS = {
    "UP": "154", "DOWN": "134", "LEFT": "116", "RIGHT": "133",
    "ENTER": "153", "SPACE": "113", "FIKS": "107", "SHIFT": "105",
    "FIRE1": "113", "FIRE2": "107", "AP2": "006", "STOP": "004",
    "0": "176", "1": "030", "2": "031", "3": "032", "4": "013",
    "5": "034", "6": "035", "7": "016", "8": "017", "9": "177",
}


def keycode(name):
    name = name.upper()
    if name in KEYS:
        return KEYS[name]
    if name and all(c in "01234567" for c in name):
        return name
    sys.exit(f"error: unknown key {name!r} (try: {' '.join(KEYS)})")


def boot_preamble(stay_intro=False):
    # Power-up self test, "1" + ENTER in firmware loader, RT-11 boot + DUNE.SAV
    # load into Boot Intro (Greetings splash -> Virgin/Westwood -> Title).
    lines = ["run 900", "press 030", "run 30", "press 153", "run 1350"]
    if not stay_intro:
        lines += ["press 113 8", "run 220", "press 113 8", "run 220"]
    return lines


def run_script(disk, lines, shots):
    with tempfile.NamedTemporaryFile("w", suffix=".script",
                                     delete=False) as f:
        f.write("\n".join(lines) + "\nquit\n")
        path = f.name
    try:
        r = subprocess.run([str(EMU), "--rom", str(ROM),
                            "--disk", str(disk), "--script", path])
    finally:
        Path(path).unlink(missing_ok=True)
    if r.returncode != 0:
        sys.exit("error: emulator run failed")
    for shot in shots:
        print(f"screenshot: {shot}")


def main(argv=None):
    ap = argparse.ArgumentParser(
        description=__doc__.split("\n", 1)[0],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["boot", "play", "script", "keys"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--disk", default="build/dune.dsk")
    ap.add_argument("--wait", type=int, default=100,
                    help="extra frames to run at the end")
    ap.add_argument("--shot", default=None, help="final screenshot PNG path")
    ap.add_argument("--every", type=int, default=25,
                    help="frames between key presses in `play`")
    ap.add_argument("--stay-intro", action="store_true",
                    help="do not dismiss Boot Intro (Greetings/Virgin) screens")
    args = ap.parse_args(argv)

    if args.command == "keys":
        for k, v in KEYS.items():
            print(f"{k:6s} {v}")
        return 0

    disk = Path(args.disk)
    if not disk.is_absolute():
        disk = REPO_ROOT / disk
    if not disk.exists():
        sys.exit(f"error: disk image {disk} not found (make build?)")
    if not EMU.exists():
        sys.exit("error: bin/ukncbtl/uknc-headless not built "
                 "(run: python3 tools/build_toolchain.py)")

    shots = []
    if args.command == "script":
        if not args.args:
            sys.exit("error: script FILE required")
        r = subprocess.run([str(EMU), "--rom", str(ROM),
                            "--disk", str(disk),
                            "--script", args.args[0]])
        return r.returncode

    lines = boot_preamble(stay_intro=args.stay_intro)
    if args.command == "play":
        for key in args.args:
            lines.append(f"press {keycode(key)}")
            lines.append(f"run {args.every}")
    lines.append(f"run {args.wait}")
    if args.shot:
        out = Path(args.shot)
        out.parent.mkdir(parents=True, exist_ok=True)
        lines.append(f'screenshot "{out}"')
        shots.append(out)
    run_script(disk, lines, shots)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
