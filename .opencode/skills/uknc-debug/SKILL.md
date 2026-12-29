---
name: UKNC Emulator Debugging
description: Playbook for driving the unified UKNC emulator & debugger (bin/ukncbtl/uknc-emu, tools/uknc_emu.py, and --mcp) - persistent daemon + instant boot snapshots, symbolic CPU/PPU breakpoints, memory watchpoints, 256-entry crash history, trap-4 breaks, peripheral hot-swap (FDD/HDD/Cart/AY/Palette), KOI8-R OCR, colour screenshots, and live GUI co-debugging. Use it whenever you inspect or debug the running UKNC machine.
---

# UKNC emulator debugging

The unified emulator lives at `bin/ukncbtl/uknc-emu` (with backward-compatible
symlinks `uknc-headless` and `uknc-play`).  Full command reference is in
`docs/emulator.md`.

## Fast iterative debugging workflow (prefer this!)

Instead of rebooting RT-11 (3,100 frames) on every probe, keep a persistent
daemon running over `tmp/uknc.sock` and use a cached boot snapshot:

```sh
# 1. Start daemon with build/dune.lst symbols loaded (headless, or add --gui --debugger)
python3 tools/uknc_emu.py start --disk build/dune.dsk --symbols build/dune.lst

# 2. Boot RT-11 once and cache tmp/dune_booted.uknc (subsequent calls restore in <50 ms!)
python3 tools/uknc_emu.py boot-snap

# 3. Send atomic multi-command batches (all reads execute on the exact same cycle!)
python3 tools/uknc_emu.py cmd "peekcpu FRAME_CNT" "regs" "chan" "dlist 0 8"

# 4. Screenshot (colour PNG) or KOI8-R OCR
python3 tools/uknc_emu.py shot tmp/check.png
python3 tools/uknc_emu.py ocr

# 5. Clean shutdown when done
python3 tools/uknc_emu.py stop
```

Always stop the daemon before rebuilding `uknc-emu` or when finishing a task.

## Symbolic debugging, breakpoints, watchpoints & crash post-mortem

With `--symbols build/dune.lst` loaded, EVERY command accepts MACRO-11 symbols
(`SYM` or `SYM+off`) as well as `$hex`, `&oct`, `_dec`, or default octal:

- **Symbolic breakpoints (CPU or PPU, up to 256 each):**
  ```sh
  python3 tools/uknc_emu.py cmd "b cpu MOVE_TICK" "run 120" "regs" "stack 8"
  python3 tools/uknc_emu.py cmd "b ppu 104134" "run 20" "d ppu"
  ```
- **Memory watchpoints (catch who clobbered a variable):**
  ```sh
  python3 tools/uknc_emu.py cmd "watch cpu SELECTED" "run 100" "regs"
  python3 tools/uknc_emu.py cmd "watch p0 000270" "run 10"
  ```
- **Trap-4 / odd-PC / hang post-mortem (256-entry PC history ring):**
  ```sh
  python3 tools/uknc_emu.py cmd "history on" "trapbreak on 4" "run 200"
  python3 tools/uknc_emu.py cmd "history cpu 40" "traphist 16" "stack cpu 12"
  ```
  Turn `history off` again when running long frame loops for maximum speed.
- **Time-synchronized dual-CPU stepping:**
  `step [cpu|ppu] [N]`, `over` (steps over `JSR`/`CALL`/`EMT`/`TRAP`), `out`
  (runs to `[SP]` return address), `until [cpu|ppu] ADDR|SYM`. Stepping advances
  both processors + timers synchronously and aborts cleanly with `[stalled]` if
  a `WAIT`/`HLT` lasts >1 emulated second.

## Peripheral & compatibility testing

- **Test without Aberrant 3×AY (e.g. stock MS-0511 / ukncbtl-wasm):**
  Start with `--no-ay` or send `ay off` before launching a mission, then verify
  `peekcpu AY_FOUND` == `0` and no trap-4 hang.
- **Test HDD boot (e.g. `WDC170inv_P.img`):**
  `python3 tools/uknc_emu.py start --hdd PATH/TO/HDD.img --disk "" --symbols build/dune.lst`
  or live `hdd1 attach FILE`, `i hdd`.
- **Inspect CPU↔PPU hang or display-list corruption:**
  `chan` dumps all K0/K1/K2 TX/RX registers and ready/IRQ bits; `dlist 0 40`
  decodes the UKNC video line table at `000270₈`; `regs ext` dumps `176640..66`
  and `177010..54`.
- **Live instruction/operand patching & region disassembly export:**
  ```sh
  python3 tools/uknc_emu.py cmd "asm cpu 002464 NOP" "disasm-export cpu MOVE_TICK MOVE_TICK+100 tmp/move.mac mac"
  python3 tools/uknc_emu.py cmd "disasm-export ppu 175070 175160 tmp/rom_cursor.lst lst"
  ```
- **Live GUI co-debugging (human watches while agent inspects):**
  `make debug-gui` (or `uknc_emu.py start --gui --debugger --disasm --running`)
  opens the 4:3 SDL2 window + standalone OS Debugger/Disassembler windows AND
  binds `tmp/uknc.sock` simultaneously.

## Legacy script & address rules (still apply to `verify_build.py`)

- **Boot preamble** (if writing raw headless scripts instead of `boot-snap`):
  `run 900` -> `press 030` -> `run 30` -> `press 153` -> `run 2200`.
- **Key press timing:** PPU key-scan latency needs `run 20` between `keydown`
  and `keyup` (or use `press CODE 20` / `k KEY 20`).
- **Addresses:**
  - `peekcpu`/`pokecpu`/`dumpcpu`/`loadcpu` use CPU byte addresses directly
    (word-aligned for peek/poke).
  - `peekw`/`pokew`/`dump` take raw plane `0..2` + video byte address directly
    (no doubling; `LEN` decimal).
  - `peekppu`/`pokeppu`/`dumpppu`/`ppuport` address PPU mapped space directly.
- **Timing:** `run N` counts 50 Hz vsyncs, not battle-loop ticks (~30–42 Hz).
- **Verify pixels, not vision:** read screenshots back via PIL (ink histograms,
  palette colours, `match_pct`); default palette wiring is GRB (slot 7 = maroon
  `(128,0,0)`).
