---
name: UKNC Toolchain Rebuild
description: Rebuilding and repairing the cross toolchain in bin/ - macro11 (shattered/macro11 + the project's two crash patches) and the unified UKNC emulator & debugger (bin/ukncbtl/uknc-emu + uknc-headless/uknc-play symlinks) built from tools/uknc-emu/ against canonical nzeemin/ukncbtl emubase and Dear ImGui. Use it whenever `make toolchain` fails, bin/ binaries are missing or stale, or you touch tools/uknc-emu/ or tools/macro11-src/.
---

# UKNC toolchain rebuild

`bin/` is committed to git — a fresh clone has a working toolchain.  Rebuild
only when upstream moves, something is broken, or `tools/uknc-emu/` changes.
Nothing is installed on the host: everything compiles under `tmp/`, only results
go into `bin/`.

## The rebuild

```sh
make toolchain                                          # both components
python3 tools/build_toolchain.py --only macro11|emu     # one at a time
```

Read the REAL exit code — never mask it with `| tail` (`${PIPESTATUS[0]}` or
redirect to a log).

### macro11 -> bin/macro11/

- Clones `shattered/macro11` (depth 1); falls back to
  `../mc0511test/toolchain` when unreachable.
- Applies `tools/macro11-src/*.patch` (01-exerr-deepcopy, 02-label-doublefree).
- Installs `macro11` + `dumpobj` + `LICENSE`.

### Unified UKNC emulator -> bin/ukncbtl/

- Clones canonical **`nzeemin/ukncbtl`** into `tmp/ukncbtl` (latest `emubase/`
  core + 32 KB `emulator/res/uknc_rom.bin`, LGPL v3) and **`ocornut/imgui`**
  into `tmp/imgui` (MIT).
- Copies `tools/uknc-emu/` into `tmp/uknc-emu/` and compiles unpatched
  `emubase/*.cpp` + `imgui*.cpp` + `tools/uknc-emu/*.cpp` with `g++ -std=c++17`.
  `compat/share.h` and `stdafx.h` provide the POSIX shim so upstream `emubase/`
  needs zero patches.
- Installs `bin/ukncbtl/uknc-emu`, creates backward-compatible `uknc-headless`
  and `uknc-play` symlinks (`argv[0]` dispatch), and copies `uknc_rom.bin` +
  `LICENSE`.
- **Zero host `-dev` packages needed:** `sdl2_dyn.h` dynamically loads the host
  runtime `libSDL2-2.0.so.0` via `dlopen` only in `--gui` mode (`--headless`,
  `--mcp`, and `--selftest` have zero SDL2/X11 runtime dependency).

## Frontend invariants (don't regress these)

- **Audio:** `emubase`'s mix is UNIPOLAR (`0` = silence). `--gui` queues the L
  sample straight to `SDL_QueueAudio` with a 3-frame cushion at 50 Hz; headless
  WAV capture keeps the DC blocker so `verify_build.py`'s silence gate (peak ~0)
  holds.
- **Palette:** defaults to physical MS-0511 GRB (`--palette rgb` switches to
  RGB).
- **Zero overhead in fast batch runs:** `SetInstructionCallback` /
  `SetInterruptCallback` stay `nullptr` unless `history`, watchpoints, or
  `trapbreak` are enabled.

## After any rebuild

Prove it:
1. `bin/ukncbtl/uknc-emu --selftest`
2. `make build` (clean exit, 0 `000000G` in `build/dune.lst`)
3. `make test` (twice green: static tests + `test_emu.py` + 78-check `verify_build.py`)
