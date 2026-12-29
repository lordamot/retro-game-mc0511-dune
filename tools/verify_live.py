#!/usr/bin/env python3
"""verify_live.py - run both live suites side by side (`make verify`).

verify_build.py (boot, front end, Mission 1 slice, all systems) and
verify_battle.py (battle rules on real campaign maps) are independent
emulator runs.  Prints each report whole; exit 0 when both pass.
"""

import subprocess
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent


def main():
    runs = [(n, subprocess.Popen([sys.executable, str(TOOLS / n)], text=True,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT))
            for n in ("verify_build.py", "verify_battle.py")]
    bad = []
    for name, p in runs:
        out, _ = p.communicate()
        print(out, end="", flush=True)
        if p.returncode:
            bad.append(name)
    if bad:
        print(f"LIVE FAILED: {', '.join(bad)}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
