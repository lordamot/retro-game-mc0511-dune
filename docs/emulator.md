# UKNC-EMU: Unified Emulator & Debugger (`bin/ukncbtl/uknc-emu`)

`bin/ukncbtl/uknc-emu` is a single C++17 binary built from `tools/uknc-emu/`
against the latest canonical `emubase` core of
[nzeemin/ukncbtl](https://github.com/nzeemin/ukncbtl) (LGPL v3), with a
command-line debugger derived from
[nzeemin/ukncbtl-debugger](https://github.com/nzeemin/ukncbtl-debugger) and an
optional interactive desktop GUI + CPU/PPU debugger panel built with runtime
SDL2 (`dlopen("libSDL2-2.0.so.0")`) and Dear ImGui (MIT).

Backward-compatible symlinks `bin/ukncbtl/uknc-headless` and
`bin/ukncbtl/uknc-play` dispatch to `uknc-emu` via `argv[0]`.

---

## 1. Run modes

| Mode | Command | Purpose |
|---|---|---|
| **Clean play window** | `make run` or `bin/ukncbtl/uknc-play --rom bin/ukncbtl/uknc_rom.bin --disk build/dune.dsk --symbols build/dune.lst` | Menu-less 4:3 scaled play window (640×480 aspect), 50 Hz audio, UKNC keyboard, autoboot into Dune II. Press **`F1`** anytime to reveal the menu bar and open standalone tool windows. |
| **Normal UKNC start (ROM menu)** | `make emu` or `bin/ukncbtl/uknc-emu --gui --rom bin/ukncbtl/uknc_rom.bin --disk build/dune.dsk --symbols build/dune.lst` | Boots normally and waits at the UKNC ROM start menu (`1 - диск`, etc.) with 4:3 screen, top menu bar, and `dune.dsk` mounted in FDD1. |
| **Desktop GUI + Debugger** | `make debug-gui` or `bin/ukncbtl/uknc-emu --gui --debugger --rom bin/ukncbtl/uknc_rom.bin --disk build/dune.dsk --symbols build/dune.lst --control-sock tmp/uknc.sock` | Normal start at the UKNC ROM boot menu with standalone **UKNC Debugger** OS window, menu bar (**File -> Reset & Autoboot Floppy** available), and live control socket for agent co-debugging. |
| **Headless batch script** | `bin/ukncbtl/uknc-headless --rom bin/ukncbtl/uknc_rom.bin --disk build/dune.dsk --script FILE` | Automated test runner (used by `make verify`). Zero SDL2/X11 dependency. |
| **Headless interactive REPL** | `bin/ukncbtl/uknc-emu --headless --rom bin/ukncbtl/uknc_rom.bin --disk build/dune.dsk --symbols build/dune.lst` | Interactive `CPU:001000>` / `PPU:104134>` console debugger. |
| **Persistent daemon** | `python3 tools/uknc_emu.py start --disk build/dune.dsk --symbols build/dune.lst` | Keeps a live VM open on `tmp/uknc.sock` across commands; pairs with `boot-snap` for instant (<50 ms) RT-11 snapshot reloads. |
| **MCP stdio server** | `bin/ukncbtl/uknc-emu --mcp --rom bin/ukncbtl/uknc_rom.bin --disk build/dune.dsk --symbols build/dune.lst` | JSON-RPC 2.0 MCP server on stdin/stdout (`--mcp-trace` logs traffic to stderr). |
| **Built-in self-test** | `bin/ukncbtl/uknc-emu --selftest` | Verifies CPU/PPU stepping, RAM/plane R/W, breakpoints, watchpoints, history ring, snapshots, colour PNG, KOI8-R OCR, display list, and AY toggle. |

### Startup flags

- `--rom PATH` — 32 KB system ROM (auto-discovers `uknc_rom.bin` next to binary or in `bin/ukncbtl/`).
- `--disk PATH` / `--disk1..4 PATH` — attach up to 4 floppy images (`.dsk`/`.rtd`).
- `--hdd1..2 PATH` — attach up to 2 IDE/WD hard drive images (`.img`).
- `--cart1..2 PATH` — attach up to 2 24 KB ROM cartridges.
- `--state PATH` — restore a `.uknc` VM state snapshot immediately after init.
- `--symbols PATH` — load MACRO-11 `.lst` symbol table (`build/dune.lst`).
- `--palette grb|rgb` — physical MS-0511 colour wiring (`grb` default).
- `--no-ay` / `--no-sound` — disable Aberrant 3×AY module (raises authentic Q-bus Trap 4 bus timeout on `177360/62/64`) / disable host audio output.
- `--mouse` / `--no-mouse` — enable / disable the Kakave+ mouse adapter on PPU port `0177400`/`0177401` (default: off; when off, accesses raise authentic Q-bus Trap 4, matching Tang Nano UKNC `kakave.v`). Supports the full Kakave+ v3.6 command protocol (`0` RTC present → `0000`, `1` PS/2 ID → `00AA`, `7` firmware `"3.6"` → `3336`, other echoed) and `[dy7..1 L dx7..1 R]` signed 7-bit relative motion (PS/2 Y-up positive, saturated to `±63`, cleared on read).
- `--strict-hw` — enforce real MS-0511 / KM1801VM2 hardware constraints: PPU direct reads and instruction fetches (`nextop`) from `120000..176777₈` (and `100000..117777₈` when `177054` bit 0 is set) always return PPU ROM (even under `177054` RAM0 mapping, distinguishing real source reads from `MOVB`/`CLRB`/`MFPS` dummy destination reads), flag `177054` writes combining RAM0 block 0 (bit 4) with cartridge bank bits `2:1` (and track/drop colliding `110000..117777₈` HDD-window RAM0 reads and writes), raise Trap 4 and double-BTO HALT (vector `0174`) on both even and odd absent-AY ports (`177360..177365₈`), track odd-address word accesses, and initialize RAM planes to `0xA5` on reset.
- `--dirty-ram` — initialize RAM planes to `0xA5` on reset (implied by `--strict-hw`).
- `--drop-k1 N` / `--drop-k1-vp120` — fault-inject dropped Channel K1 CPU→PPU VIRQs every `N`-th write (with optional Tang FPGA `vp1_120.v` `177066` re-arm semantics).
- `--jitter SEED` — deterministic async CPU/PPU `EVNT` phase and step jitter (`SEED >= 1`).
- `--stopped` — start paused at instruction 0 (useful before setting boot breakpoints).
- `--speed X|max` — speed multiplier (`0.5`, `1`, `2`, `4`, `max`).
- `--size WxH|full` — initial GUI window size (`1920x1440` / `full` default = exact `3×5` integer 4:3; presets `1280x960`, `960x720`, or any `WxH`).
- `--filter sharp|nearest` — scaling filter for non-integer sizes (`sharp` default = 2-pass sharp bilinear via `1920×1440`; `nearest` = raw nearest-neighbor). Mouse window resizing snaps the 4:3 output in integer `320×240` steps (`640×480`, `960×720`, `1280×960`, `1600×1200`, `1920×1440`, …); size, filter, and step-snap are switchable live under `Debug / View -> Display Size & Filter`.
- `--scale 1|2|3` — size preset shorthand (`1` = `960x720`, `2` = `1280x960`, `3` = `1920x1440`, default `3`).
- `--control-sock PATH` — bind Unix domain control socket (works in **both** `--headless` and `--gui`).
- `--json` — emit single-line structured JSON responses in headless mode.

---

## 2. Desktop GUI & optional Debugger UI

### Global GUI hotkeys

| Key | Action |
|---|---|
| `F1` | Toggle between clean menu-less play window and full desktop menus/panels |
| `F5` / `F6` | Quick-save / quick-load state snapshot (`tmp/quicksave.uknc`) |
| `F9` / `Shift+F9` | Run with breakpoints / Run ignoring breakpoints |
| `F12` / `Ctrl+F12` | Toggle Pause/Resume whole machine / Save colour PNG screenshot (`tmp/uknc_shot.png`) |
| `Alt+P` | Live switch physical palette wiring (`GRB` ↔ `RGB`) |
| `Alt+M` | Toggle Kakave+ Mouse hardware (`0177400`) On / Off |
| `Alt+G` / Middle-Click / `Ctrl+Alt` | Release captured mouse cursor (click the UKNC screen when Mouse is ON to capture) |
| `F2` | Toggle breakpoint at disassembly cursor (Debugger open, paused) |
| `F4` | Run to disassembly cursor (Debugger open, paused) |
| `F7` | Step Into 1 instruction on active processor (whole-machine time-synced) |
| `F8` / `Ctrl+F8` | Step Over (`JSR`/`CALL`/`EMT`/`TRAP`) / Step Out (`RTS`/`RTI`) |

### Debugger window (`Debug / View -> Debugger`)

- **Standalone OS windows (`Debug / View` menu):** the **UKNC Debugger**,
  **Disassembler & Patcher**, **Virtual UKNC Keyboard**, **Drives & State
  Manager**, and **Display Line Table** each open as separate top-level OS
  windows outside the 4:3 main emulator window (raised when opened).  Closing a
  tool window never exits the emulator.
- **Changing drive images (`Drives` menu):** each FDD1–4, HDD1–2, and Cart1–2
  entry has a submenu with **Attach / Change Image...** and **Eject**.
  **Attach / Change Image...** opens the image picker in the main window
  (always raised above the emulator): browse folders (`Up` / `Go` / folder
  list, `.dsk`/`.rtd`/`.img`/`.bin`/`.rom`/`.cart` filter toggle), type or paste
  a path directly, then click **Attach** (or double-click a file) to mount it.
  **Drives / Carts / State Window...** opens the standalone manager with
  per-slot **Browse** / **Attach** / **Eject** buttons, state save/load, symbol
  loading, and result messages.
- **Standalone Disassembler & Patcher (`Debug / View -> Disassembler & Patcher Window`, or `--disasm`):**
  - Built on canonical KM1801VM2 `Disasm.cpp` (full PDP-11 + KM1801VM2 HALT-mode
    opcodes + FIS floats + `Disasm_GetHint` live operand/branch hints + jump
    arrows) paired with an inline KM1801VM2/PDP-11 single-line assembler.
  - **Navigation:** `CPU`/`PPU` toggle, Back/Forward jump history (double-click
    any branch/call to follow target), Follow PC, Go-to address or MACRO-11 symbol.
  - **Live editing:** assemble PDP-11/MACRO-11 instructions directly into live
    RAM (`MOV #10, R0`, `CALL MOVE_TICK`, `BNE 1020`, `NOP`, `.WORD ...`) with
    live octal preview, optional **NOP-padding** when shortening an instruction,
    direct per-word opcode/operand editors (`Op`, `W1`, `W2`), and **Undo Patch**.
  - **Region export:** mark Start/End (`= Cursor` / `= After Cursor` or address/
    symbol) and export to re-assemblable **MACRO-11 (`.mac`)** (with `.ASECT`,
    `.=origin`, loaded symbols, and auto-generated `Lxxxxxx:` branch labels) or
    an annotated **Listing (`.lst`)**.
- **Non-disruptive lifecycle:** opening the Debugger does not pause the machine;
  closing it resumes if paused and suspends breakpoint traps while preserving
  all configured breakpoints.
- **Whole-machine stepping:** pausing freezes CPU, PPU, timers, video, audio,
  and disks together. Stepping one processor advances the other processor and
  peripherals across the same emulated time slice so K1/K2 handshakes never
  desync. A 1-second `WAIT`/`HLT` guard prevents deadlocks.
- **Upper split (`CPU` & `PPU` tabs):**
  - *Disassembly:* left-gutter breakpoint dots, current-PC arrow, in-window
    **jump arrows**, `CALL`/`RET` aliases + MACRO-11 labels, double-click
    branch target jump (or BP toggle), mouse-wheel scroll, and 200 ms live
    refresh for disk-streamed overlays.
  - *Registers & Flags:* `R0..R5`, `SP`, `PC`, `PSW` in octal + binary with
    **red highlights** for values changed since the last run/step, plus
    clickable PSW flag toggles (`H`, `P`, `T`, `N`, `Z`, `V`, `C`).
- **Lower split (synced tabs):**
  - **Memory:** 8 address spaces (`CPU`, `PPU`, `Plane0..2`, `ROM`, `Cart1..2`),
    address/symbol jump, Octal/Hex and Word/Byte toggles, search, and a footer
    identifying which UKNC hardware region/device owns the address under the
    cursor.
  - **Stack:** words around `SP` with symbol+offset labels; double-click jumps
    disassembly to return address.
  - **Breakpoints:** manage CPU/PPU breakpoints, memory watchpoints, and
    **Break on Trap 4** (bus error / odd PC).
  - **History:** 256-entry executed PC/opcode/SP trail for CPU & PPU;
    double-click jumps disassembly.
  - **Devices:** live FDD/HDD/Cart/AY/Channels/Timer readout.
  - **Console:** interactive REPL sharing the exact same command engine.
- **Virtual UKNC Keyboard (`Debug / View -> Virtual UKNC Keyboard`):** clickable
  full MS-0511 layout (`STOP`, `K1..K5`, `POM`, `UST`, `ISP`, `SBROS`, `AR2`,
  `UPR`, `ALF`, `GRAF`, `FIKS`, `SHIFT`, arrows, numpad, letters/digits).

---

## 3. Unified command reference

All numeric arguments default to **octal** (UKNC radix). Prefix overrides work
everywhere: `$hex` / `0xHEX`, `&oct`, `_dec` / `dec.`, or any loaded MACRO-11
symbol (`SYM`, `SYM+off`, or `SYM-off`).

### Execution & snapshots
- `run N` / `cf N` / `cfN` — run `N` frames (50 Hz); stops early on BP/watchpoint/trap.
- `c [ADDR|SYM] [MAXFRAMES]` / `until [cpu|ppu] ADDR|SYM [MAXFRAMES]` — run until PC hits target.
- `start` / `go` / `go-nobp` / `stop` / `pause` / `speed X|max` / `reset` / `evnt`.
- `s [cpu|ppu] [N]` / `step [cpu|ppu] [N]` — time-synced step into (1 s WAIT guard).
- `n` / `over` — step over `JSR`/`CALL`/`EMT`/`TRAP`.
- `out` / `step-out` — run until return address at `[SP]`.
- `statesave FILE` / `stateload FILE` — save/restore complete VM snapshot (`.uknc`).

### Processors, breakpoints, watchpoints, history
- `p` / `cpu` / `ppu` — switch active processor target.
- `regs [cpu|ppu|both|ext]` / `r` / `rN[=VAL]` / `rpc|rsp|rps[=VAL]`.
- `b [cpu|ppu] [ADDR|SYM]` — list or add breakpoint (up to 256 per processor).
- `bc [cpu|ppu] [ADDR|SYM]` — remove one or all breakpoints.
- `watch [cpu|ppu|p0|p1|p2] [ADDR|SYM] [byte]` / `watchc [ID]` — break on memory write/change.
- `trapbreak on|off [VEC|all]` — break on CPU/PPU interrupt or trap (default vector `4`).
- `history on|off|clear|[cpu|ppu] [N]` — 256-entry CPU & PPU executed PC ring buffer.
- `traphist [N]` — recent interrupts/traps (`oldPC -> handler`).
- `stack [cpu|ppu] [N]` — stack words with symbol+offset annotations.
- `d [cpu|ppu] [ADDR|SYM] [N]` / `disasm` — disassemble instructions with symbols.
- `asm [cpu|ppu] ADDR|SYM <instruction>` — assemble a KM1801VM2/PDP-11 instruction (with symbols, octal/`$hex`/`_dec`, all 8 addressing modes, branches, `CALL`/`RET`, `.WORD`) directly into live RAM.
- `disasm-export [cpu|ppu] START END FILE [mac|lst]` — export disassembled region as re-assemblable MACRO-11 (`.mac`, with auto `Lxxxxxx:` labels) or annotated listing (`.lst`).
- `t [FLAGS]` / `tc` — control `emubase` `trace.log` flags (`TRACE_CPU`, `TRACE_PPU`, `TRACE_FLOPPY`, etc.).

### Memory, ROM & video planes
- `m [space] [ADDR|SYM] [bytes] [hex] [nochars] [ROWS]` — formatted memory dump.
- `ms [space] ADDR=VAL [bytes]` — write word or byte.
- `find [space] <vals|"text">` — search bytes or text.
- `peekcpu ADDR|SYM`, `pokecpu ADDR|SYM VAL`, `dumpcpu ADDR LEN FILE`, `loadcpu ADDR FILE`, `peekmapped ADDR`.
- `peekppu ADDR`, `pokeppu ADDR VAL`, `dumpppu ADDR LEN FILE`, `ppuport ADDR`.
- `peekw PLAN ADDR`, `pokew PLAN ADDR VAL`, `dump PLAN ADDR LEN FILE`, `memsave [FILE]`.
- `rom load FILE`, `peekrom ADDR`, `dumprom FILE`, `peekcart 1|2 ADDR`.
- `sym load FILE` / `sym NAME|ADDR` — load or query MACRO-11 `.lst` symbols.

### Peripherals, video & introspection
- `disk1..4 attach FILE | detach` — floppy drives.
- `hdd1..2 attach FILE | detach` — IDE/WD hard drives.
- `cart1..2 attach FILE | detach` — 24 KB ROM cartridges.
- `ay on|off`, `sound on|off`, `covox on|off`, `palette grb|rgb`, `realhw [reset]`, `wav FILE`, `wavclose`.
- `k/kd/ku KEY`, `k MOD+KEY`, `press CODE [HOLD]`, `keydown CODE`, `keyup CODE`, `mouse [on|off | DX DY L R]`.
- `screenshot [FILE|-]` / `screen [FILE|-]` — colour BMP or PNG (`-` returns in-memory PNG bytes over socket/MCP).
- `screentext [FILE]` — KOI8-R OCR of the text screen to UTF-8.
- `dlist [START] [COUNT]` — decode UKNC display line table (`000270`).
- `chan` — dump CPU↔PPU K0..K2 TX/RX channel state.
- `timer` — dump PPU programmable timer value/reload/state.
- `i [floppy|hdd]`, `devices`, `describe DEV`, `status`, `json on|off`.

---

## 4. Python CLI (`tools/uknc_emu.py`) & MCP

### Persistent daemon + fast boot snapshot

```sh
python3 tools/uknc_emu.py start --disk build/dune.dsk --symbols build/dune.lst
python3 tools/uknc_emu.py boot-snap                     # boots once, caches tmp/dune_booted.uknc
python3 tools/uknc_emu.py cmd "b cpu MOVE_TICK" "run 50" "regs" "chan"
python3 tools/uknc_emu.py shot tmp/check.png
python3 tools/uknc_emu.py ocr
python3 tools/uknc_emu.py stop
```

Pass `--gui --debugger` to `start` to open the live desktop window while keeping
`tmp/uknc.sock` active for scripted/agent inspection.

### MCP server (`--mcp`)

Register `uknc-emu` as a stdio MCP server exposing `uknc_run` (atomic batch),
`uknc_screenshot` (returns PNG image directly), `uknc_status`, `uknc_devices`,
and `uknc_describe`:

```json
{
  "mcpServers": {
    "uknc-emu": {
      "command": "/abs/path/to/bin/ukncbtl/uknc-emu",
      "args": ["--mcp", "--rom", "/abs/path/to/bin/ukncbtl/uknc_rom.bin",
               "--disk", "/abs/path/to/build/dune.dsk",
               "--symbols", "/abs/path/to/build/dune.lst"]
    }
  }
}
```
