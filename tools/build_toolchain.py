#!/usr/bin/env python3
"""build_toolchain.py - (re)build the cross toolchain into bin/.

Everything compiles under tmp/ and only the results are installed into
bin/, per the project guideline.  Two components:

  macro11        Richard Krehbiel's portable MACRO-11 assembler
                 (the shattered/macro11 fork) + this project's two
                 crash fixes from tools/macro11-src/*.patch.
                 Source: cloned from github, or copied from
                 ../mc0511test/toolchain if the clone is unreachable.

  uknc-emu       unified UKNC (MS-0511) emulator & debugger (headless CLI,
                 interactive console debugger, Unix control socket daemon,
                 MCP stdio server, and SDL2 + Dear ImGui desktop window with
                 menus, virtual keyboard, and optional CPU/PPU debugger UI),
                 built from tools/uknc-emu/ against the canonical emubase core
                 of nzeemin/ukncbtl (LGPL) and Dear ImGui (MIT).  Installs
                 bin/ukncbtl/uknc-emu plus compatible uknc-headless and
                 uknc-play symlinks, and uknc_rom.bin from nzeemin/ukncbtl.
                 SDL2 is loaded dynamically at runtime in --gui mode (zero
                 host -dev packages needed, zero SDL2 dependency headless).

Usage:
    python3 tools/build_toolchain.py [--only macro11|headless|emu]
"""

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TMP = REPO_ROOT / "tmp"
MACRO11_REPO = "https://github.com/shattered/macro11"
UKNCBTL_REPO = "https://github.com/nzeemin/ukncbtl.git"
IMGUI_REPO = "https://github.com/ocornut/imgui.git"
MACRO11_FALLBACK = REPO_ROOT.parent / "mc0511test/toolchain"


def run(argv, cwd, fail):
    r = subprocess.run(argv, cwd=cwd)
    if r.returncode != 0:
        sys.exit(f"error: {fail}")


def build_macro11():
    src = TMP / "macro11-src"
    if not (src / "macro11.c").exists():
        if shutil.which("git"):
            r = subprocess.run(["git", "clone", "--depth", "1",
                                MACRO11_REPO, str(src)])
            cloned = r.returncode == 0
        else:
            cloned = False
        if not cloned:
            if not (MACRO11_FALLBACK / "macro11.c").exists():
                sys.exit("error: cannot clone macro11 and no local copy at "
                         f"{MACRO11_FALLBACK}")
            shutil.copytree(MACRO11_FALLBACK, src, dirs_exist_ok=True)
        for patch in sorted((REPO_ROOT / "tools/macro11-src").glob("*.patch")):
            r = subprocess.run(["patch", "-p0", "--forward", "-d", str(src),
                               "-i", str(patch)])
            if r.returncode != 0:
                print(f"note: {patch.name} did not apply cleanly "
                      "(possibly already applied)")
    run(["make"], src, "macro11 build failed")
    dest = REPO_ROOT / "bin/macro11"
    dest.mkdir(parents=True, exist_ok=True)
    for f in ("macro11", "dumpobj"):
        shutil.copy2(src / f, dest / f)
    if (src / "LICENSE").exists():
        shutil.copy2(src / "LICENSE", dest / "LICENSE")
    print(f"installed {dest}/macro11")


def _sync_tree_preserve(src_dir: Path, dst_dir: Path, keep_names=()):
    """Sync src_dir -> dst_dir in-place, touching only changed files so Make obj/ survives."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    src_entries = {p.name: p for p in src_dir.iterdir()}
    for existing in list(dst_dir.iterdir()):
        if existing.name in keep_names:
            continue
        if existing.name not in src_entries:
            if existing.is_dir() and not existing.is_symlink():
                shutil.rmtree(existing)
            else:
                existing.unlink()
    for name, sp in src_entries.items():
        if name in keep_names:
            continue
        dp = dst_dir / name
        if sp.is_dir():
            if dp.exists() and not dp.is_dir():
                dp.unlink()
            _sync_tree_preserve(sp, dp)
        else:
            if dp.is_dir():
                shutil.rmtree(dp)
            data = sp.read_bytes()
            if not dp.exists() or dp.read_bytes() != data:
                dp.write_bytes(data)


def _emubase_stamp(emu_src: Path, patches, makefile: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(emu_src.rglob("*")):
        if p.is_file():
            h.update(str(p.relative_to(emu_src)).encode("utf-8"))
            h.update(p.read_bytes())
    for patch in patches:
        h.update(patch.name.encode("utf-8"))
        h.update(patch.read_bytes())
    if makefile.exists():
        h.update(b"Makefile")
        h.update(makefile.read_bytes())
    return h.hexdigest()


def build_emu():
    emu = TMP / "ukncbtl"
    if not (emu / "emulator/emubase/Board.cpp").exists():
        run(["git", "clone", "--depth", "1", UKNCBTL_REPO, str(emu)],
            REPO_ROOT, "cannot clone nzeemin/ukncbtl (network?)")
    imgui = TMP / "imgui"
    if not (imgui / "imgui.cpp").exists():
        run(["git", "clone", "--depth", "1", IMGUI_REPO, str(imgui)],
            REPO_ROOT, "cannot clone ocornut/imgui (network?)")
    work = TMP / "uknc-emu"
    src_emu = REPO_ROOT / "tools/uknc-emu"
    _sync_tree_preserve(src_emu, work, keep_names=("obj", "emubase", "uknc-emu"))
    # Copy canonical emubase into the build workspace (leaving tmp/ukncbtl
    # clean) and apply our opt-in real-HW strictness & absent-AY Trap 4 patch,
    # reusing patched emubase + obj/ when neither upstream nor patches changed.
    work_emubase = work / "emubase"
    patches = sorted(src_emu.glob("*.patch"))
    stamp = _emubase_stamp(emu / "emulator/emubase", patches, src_emu / "Makefile")
    stamp_file = work_emubase / ".patch_sha"
    if not stamp_file.exists() or stamp_file.read_text().strip() != stamp:
        if work_emubase.exists():
            shutil.rmtree(work_emubase)
        if (work / "obj").exists():
            shutil.rmtree(work / "obj")
        shutil.copytree(emu / "emulator/emubase", work_emubase)
        for patch in patches:
            run(["patch", "-p1", "--fuzz=0", "-d", str(work_emubase), "-i", str(patch)],
                REPO_ROOT, f"failed to apply {patch.name} to emubase")
        stamp_file.write_text(stamp + "\n")
    jobs = str(os.cpu_count() or 2)
    run(["make", "EMUBASE_DIR=emubase", f"-j{jobs}"], work, "uknc-emu build failed")
    dest = REPO_ROOT / "bin/ukncbtl"
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(work / "uknc-emu", dest / "uknc-emu")
    # Backward-compatible entry points (argv[0] dispatch in uknc-emu)
    for alias in ("uknc-headless", "uknc-play"):
        ap = dest / alias
        if ap.exists() or ap.is_symlink():
            ap.unlink()
        ap.symlink_to("uknc-emu")
    shutil.copy2(emu / "emulator/res/uknc_rom.bin", dest / "uknc_rom.bin")
    shutil.copy2(emu / "LICENSE", dest / "LICENSE")
    print(f"installed {dest}/uknc-emu (with uknc-headless & uknc-play symlinks)")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--only", choices=["macro11", "headless", "emu"])
    args = ap.parse_args(argv)
    TMP.mkdir(exist_ok=True)
    if args.only in (None, "macro11"):
        build_macro11()
    if args.only in (None, "headless", "emu"):
        build_emu()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
