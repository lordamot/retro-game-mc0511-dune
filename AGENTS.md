# AGENTS.md

This file provides guidance to coding agents working in this repository.

## Project overview

This project ports the Mega Drive **Dune II - The Battle for Arrakis** to
the Soviet **МС0511 (УКНЦ)** - a two-processor PDP-11-compatible machine
(К1801ВМ2 CPU + peripheral processor) - with an **optional Aberrant 3×AY
sound module**.  It is built as **`build/dune.dsk`**, a standard **RT-11 volume**
(a copy of `orig/RT11BASE.DSK` carrying `DUNE.SAV` + `DUNE.DAT`, with
`R DUNE` appended to `STARTS.COM`), which is what both the real machine
and the UKNCBTL emulator run.  No custom loader: the game uses `.SETTO /
.LOOKU / .READW / .PURGE / .EXIT` (darkroom pattern) and returns to the
monitor on STOP.

The port is **MACRO-11 assembly** written from the cartridge's own rules
and data.  All build-time assets live locally under `src/res/`.  Five sibling
repos serve as read-only design/hardware references:

- **`../retro-game-zxevo-dune`** - MD→ZX Evolution port: cartridge
  (`orig/dune2.gen`), deconstruction specs (`orig/sega/spec/S1-S10`), and
  source methodology.
- **`../tang-uknc`** - authoritative FPGA hardware truth (register maps,
  video, Aberrant module, clocks).
- **`../mc0511-dune-demo`** - proven UKNC platform layer (PPU co-renderer,
  line-table scrolling, keyboard, AY driver, toolchain).
- **`../retro-game-mc0511-darkroom`** - RT-11 reference (`tools/rt11fs.py`,
  `tools/savlink.py`, `orig/RT11BASE.DSK`, `src/rt11.mac` conventions).
- **`../retro-game-mc0511-dizzy`** - RAM0 window-mapping (`177054 |= 360`)
  and `177010/177014` polling conventions.

Nothing is installed on the host.  The repo builds its own assembler
(macro11) and its own unified UKNC emulator & debugger (`tools/uknc-emu/`,
built on canonical `nzeemin/ukncbtl`'s `emubase` + runtime SDL2/Dear ImGui)
into `bin/`.

```
make toolchain # build macro11 + unified UKNC emulator (bin/ukncbtl/uknc-emu)
make build     # src/ -> build/dune.dsk (what a real machine runs)
make lint      # run the 41-rule MACRO-11 listing peephole linter (tools/lint_mac.py)
make run       # play it (clean SDL2 window; F1 toggles menus & debugger)
make debug-gui # full desktop GUI + virtual UKNC keyboard + CPU/PPU debugger + socket
make shot      # boot headless and screenshot the running game
make verify    # boot it headless and run the full live check suite
make test      # static campaign/budget checks + emulator tests + make verify
```

Key documentation: `docs/ram.md` (authoritative byte/address map),
`docs/overlays.md` (disk-streamed overlays), `docs/platform.md` (the machine),
`docs/graphics.md` (co-renderer & scrolling canvas), `docs/port.md` (memory,
disk, records, module order), `docs/gamedesign.md` (cartridge fidelity &
deliberate differences), `docs/build.md` (pipeline & tilesets),
`docs/emulator.md` (unified UKNC emulator, debugger UI, CLI/socket/MCP),
`docs/tools.md` (CLIs), `docs/sound.md` (Aberrant 3×AY), `docs/keyboard.md`
(key chain), `docs/originals.md` (provenance), `docs/progress.md` (state of
the port).  Follow `rules/guideline.md` and `rules/git.md`.  Operational
playbooks live under `.opencode/skills/` (`uknc-debug`, `build-verify`,
`game-slice`, `art-pipeline`, `ram-budget`, `toolchain`).

## Current status

The full 27-mission campaign (Atreides, Ordos, Harkonnen × Missions 1–9,
32×32 for M1–M2 and 64×64 for M3–M9), all 27 Mentat briefings, the Boot Intro
overlay (`ov_intro.bin`: 8-colour Virgin Interactive & Westwood Studios opening
screen playing Front Bank Song 0; Russian/English greetings & snowfall splash is
shown before it via `OI_SPL = 1`), the Front End
overlay (Title with `START GAME`/`PASSWORD`/`OPTIONS`/`TUTORIAL`, House,
8-colour Mentat Briefing & Advice, 8-colour Arrakis 10-territory Campaign Map,
Options with live GRB↔RGB palette switch, optional Kakave+ mouse control
(`MOUSE: OFF/ON`, keeping Redefine Keys & all 8 keyboard keys active while
arrows + `C` and 4-px screen-edge pointer scroll the map, free screen cursor,
LB/RB duplicating A/B, HUD XOR crosshair & radar click-to-jump), & Redefine Keys, 29 Passwords), the
separate disk-streamed **Tutorial Demo** overlay (`ov_tut.bin` + `tut_data.bin`,
porting all 6 original Mega Drive tutorial scripts using native in-game UKNC
tiles, buildings, sprites, `FONT8`, and 1-px yellow modal frames with
bottom-bar instructions and live UKNC control indicators), all S1–S10 gameplay systems (incl. MCV deploy, structure
& Repair Facility repair, Palace superweapons, Starport CHOAM & Frigate
delivery, enemy base AI rebuild/repair/Palace auto-fire, bottom-right 64×64
solid 7-colour tactical radar, Double Fire, Sonic Tank piercing waves,
Deviator gas, infantry crushing, partial `Slab4`, slab-scaled HP, upgrades,
Carryall repair ferrying, Ornithopters, `A`-only convoy follow, and 900-tick
Harvester replacement), and PPU-resident Aberrant 3×AY music (4 streamed
songs: Virgin Intro, Chosen Destiny, Command Post, The Lego Tune — tuned for
richer 6-voice melodic notes and low noise) + 3-channel SFX run from one
800 KB RT-11 floppy (`build/dune.dsk`).

All active battle logic and all mid-battle structure/build/Factory/CHOAM
modals are **zero-disk-I/O** (`ov_menu.bin`, `1,494 / 1,536 B`, is preloaded
once at boot into PPU `RAM0` at `P0_OVU_BASE = 173040₈` and swapped in/out in
~4 ms via PPU `COMMAND_16` with zero floppy reads and zero music pause).
Only 6 disk-streamed overlays read `DUNE.DAT` (`892` blocks, phase-clustered
with 6 merged per-house-pair sprite packs + deduplicated per-pack `OVL_SLOT`)
on demand outside live battle:
`ov_intro.bin` (`2,336 / 2,560 B`, once at boot), `frontend.bin`
(`6,602 / 6,656 B`, 13 blocks) plus Front End `fe_data.bin`
(`2,560 / 2,764 B` at `P0_STAGE+1536`) and streamed 8-colour
Virgin/Mentat/Campaign art (`48` blocks), `ov_tut.bin` (`1,500 / 1,536 B`, 3 blocks) plus
`tut_data.bin` (`99` blocks, single continuous 6-scene stream), `ov_boot.bin`
(`490 / 512 B`, with `LAST_SPR_PACK` same-pack cache), `ov_mis.bin`
(`1,212 / 1,536 B`), and `ov_end.bin` (`1,008 / 1,024 B`, 2 blocks, Pause &
Victory/Defeat).  `DUNE.SAV` is **80 blocks**
(truncated at `RT_BOOT_END = 117734₈` so untouched HDDs with `SET USR NOSWAP` +
`SET SL ON` / `SET AC ON` load it cleanly and `RT_ENTRY` auto-swaps `USR`;
runtime RAM ends at `PP_START = 135760₈`, `16 B` free under `PROG_TOP =
136000₈`); `ppu.bin` is `7,540 / 7,546 B` (`6 B` free) plus a `6,638`-word
(`13.0 KB`) PPU bank (`~1.8 KB` free on floppy / `~1.3 KB` with `WDR.SAV` on
HDD, incl. `36 B` `PP_AY_SH` @ `SND_STAT_DST + 288`, `30 B` `PP_SFX_CH` @
`+324`, `112 w` `PF_SCR_DST` scratch, and `30 w` `PP_VOICES`).
`make verify` runs `tools/verify_live.py`: the 116 checks of `verify_build.py`
and the 40 battle-rule checks (24 parallel `--strict-hw` scenarios) of
`verify_battle.py` (real M5/M9 maps) side by side; `make test` adds the 10
static and 16 `test_emu.py` checks (`182` checks total, running all three live
suites in parallel; `uknc-emu --selftest` honours `TMPDIR`).  See `docs/ram.md`,
`docs/overlays.md`, and `docs/progress.md`.

## Traps worth remembering

### MACRO-11 & PDP-11 assembly
- **No operator precedence**: expressions evaluate strictly left-to-right.
  Wrap every product inside a sum in `<angle brackets>`:
  `PF_BASE+<60.*PF_STRIDE>`.
- **Default radix is OCTAL; trailing dot is DECIMAL**: `#8`/`#9` fail;
  `.BLKB 23040` is octal (9760 B), not decimal.  **Record displacements obey
  the same rule**: any offset `>= 8` needs a dot (`10.(R1)`).
- **Undefined symbols assemble silently as `000000G` global relocs** and
  break linking or link zero.  `build_dune.py` rejects any 3- or 6-digit `G`
  reloc (`UNDEF_GLOBAL_RE`) in the machine-code columns across `build/dune.lst`
  and all overlay listings.
- **Forward EQU chains through later labels resolve to 0 in earlier modules**:
  emit a runtime word where the chain resolves (`POOL_BASE: .WORD UNITS`) and
  load it from earlier modules.  Also avoid macro11 pass-looping on huge
  inline `.WORD`/`.BYTE` lists — inject binaries post-link via `build_dune.py`.
- **`CMP src,dst` computes `src - dst` (standard PDP-11 & К1801ВМ2)**:
  `CMP a,b / BLT` branches when `a < b`.  Only `SUB src,dst` computes
  `dst - src`.  Do not invert `CMP` operands thinking `emubase` differs from
  real hardware — both implement standard PDP-11 `src - dst`.
- **Condition codes & byte/shift quirks**:
  - `MOV (SP)+,Rn` clobbers `N/Z` flags — never pop into a register between a
    flag-returning call (`FOG_TEST`, etc.) and its conditional branch.
  - `MOVB mem,Rn` **sign-extends**; mask unsigned bytes with `BIC #177400,Rn`.
  - `BIC mask,Rn` clears the bits **set** in `mask` (`& 7` is `BIC #177770,Rn`).
  - `ASR` sign-extends; compute word addresses for symbols `>= 32768` as
    constants (`#<SYM/2>`), never `ASR`.
  - `DIV src,Rn` (even `Rn`) divides 32-bit `Rn(hi):Rn+1(lo)` -> quotient in
    `Rn`, remainder in `Rn+1`.  Always `CLR Rn` for 16-bit dividends.
  - `MUL` low word lands in the **odd** register of the pair (`MUL R0,R1` or
    single-reg `MUL #imm,Rodd`).  Avoid even-dest `MUL` for 16-bit products.
  - Word fields in records must sit at **even** offsets.
  - `TST (Rn)+` is not a cheap `ADD #2,Rn`: it reads memory at `Rn` and traps
    on an odd value.  Use it only on real word pointers (`--strict-hw` in
    `verify_build.py` counts such accesses).
  - Save loop counters (`SOB Rn`) across any `CALL` that clobbers `Rn`
    (`SCR_ADDR`, `DIRTY_RECT`, `DIRTY_TILE` clobber `R2..R5`).
  - Keep `build/dune.lst` symbol lines parseable: put labels on the same line
    as `.BLKB` (`FOO: .BLKB 16.`), or use `EQU` for end markers.

### Video, rendering & PPU co-processor
- **Plane ownership**: CPU writes only Planes 1+2 via `@#176640` (latch, no
  auto-increment — latch once per row, `INC @R4` per column) / `@#176642`
  (even palette slots 0,2,4,6).  PPU owns Plane 0 (odd slots 1,3,5,7).
- **Fixed frame & sync order**: `VIEW_UPDATE` pipelines terrain tiles
  (`TQ_BEGIN`/`TQ_SEND` via `PP_BUSY`), waits at `TQ_BEGIN` (`PP_WAIT`),
  draws CPU sprites/markers + flushes their Plane-0 entries via `TQ_SEND`,
  then applies `SCROLL_SET` and async `MM_FRAME`.  `COMMAND_15` (fixed-HUD
  radar at `MM_VRAM = BAR_BASE + 32`, cols `32..39`) writes only to the
  disjoint bottom-right radar box of the 64-line HUD while `HUD_UPDATE`
  writes cols `1..30`, so `MM_SEND` runs asynchronously in parallel with CPU
  simulation (waiting `PP_WAIT` before updating `MM_ARG`).
- **PPU code is position-independent (`PP_START..PP_END`)**: never use
  `@label` absolute-deferred data operands inside `src/ppu.mac` (use
  PC-relative loads into a register and `@Rn`).  Keep `PP_START..PP_END`
  contiguous in `src/dune.list`.
- **Masked sprites & repair**: repair the FULL old sprite footprint (up to 2
  cells); keep off-screen sprites' redraw flag (`O_FLAGS` bit 2) until an
  actual blit; mid-step movement sentinel is `TSTB U_SPEED(R0)` (never
  `U_DESTX|U_DESTY`, which fails at `(0,0)`).
- **Palette is GRB on the wire**: `PALWORD2` (`027572₈`) pre-swaps R↔G;
  Options live-toggles `PALWORD2_RGB` (`047574₈`).  Quantise tiles
  family-coherently (`map_view.py`), not nearest-mean.
- **No PPU-side decompression in hot blits**: keep PPU bank halves expanded;
  tiny-LZ lives on the CPU side (`WIN_TILE_BASE` + `TCACHE`).
- **Front End data split**: `fe_data.bin` streams to `P0_STAGE+1536`, never
  lower — `BANK_STREAM`/`SONG_PRELOAD` stage 1,536 B at `P0_STAGE` and
  `FE_BRIEF_BUF` uses the first 512 B, which would clobber FE art below +1536.

### Real UKNC hardware (K2, RT-11, RAM0, AY)
- **K2 sync**: K2 request `1` (alloc) and `2` (free) require `K2WAIT`
  (`MOVB #100,L2376$` / `CMPB L2376$,#100` — never `-1`/`0377`, which UKNC
  ROM returns on alloc failure!) before reading `L2402$`; request `20` (copy)
  does NOT write `L2376$` on UKNC ROM (use `K2SEND`).  Keep `>= 2 KB` free in
  32 KB PPU RAM for ROM/driver revisions.
- **Real-HW `RAM0` reads**: **never read `RAM0` directly from
  `100000..176777₈` via `177054` RAM0 mapping** — UKNCBTL allows it, but real
  MS-0511 / Tang FPGA hardwires `120000..176777₈` reads to PPU ROM (and
  `100000..117777₈` when bit 0 is set).  All `RAM0` reads above `100000₈`
  (`TC_LOAD`, sprite RMW, `P0_BAND_CPY`, `COMMAND_15/16`) must use
  `@#177010/@#177012`; direct writes to `RAM0` blocks 0–1 must update
  `@#177054` atomically via `MOV @#177054,R0 / MOV R0,MAPSAV / BIC #377,R0 /
  BIS #60,R0 / MOV R0,@#177054` (clearing ROM0 bit 0, cartridge bank/slot bits
  1–3, and upper RAM0 bits 6–7 while preserving timer bits 8–9, preventing HDD
  cartridge bus contention).  Restore `MAPSAV` and yield `MTPS #0` periodically in
  long PPU loops (`CLS_LEN_PP`, `COMMAND_13/14/15`) so keyboard/V100/FDD IRQs
  are never starved.
- **RT-11 `.READW` & HDD compatibility**: keep all initialized data before
  `BATTLE_ARENA` in `src/dune.list` (only the one-shot startup code of
  `src/rt11boot.mac` ships on top of `SPR_POOL`) and truncate `DUNE.SAV` at
  `RT_BOOT_END`
  (`<= 130000₈`) so HDDs booting with `SET USR NOSWAP + SET SL ON` load
  `DUNE.SAV` without `?KMON-F-Insufficient memory`, allowing `RT_ENTRY` to
  clear `RMON+300` bit 9 (`USRNOSWP`) + `RMON+370` bit 5 (`EXNSWP`), `.UNLOC`,
  and `.SETTO #PROG_TOP`; always check `PROG_TOP + handler_size <= USRLOC`
  (`RMON+266`) before `.FETCH` to avoid `?MON-F-Bad Fetch`; set `RT_IOBUSY=1`
  (via `AY_IO_ARM`) during `.READW` so PPU `K1_PP` (`MTPS #0` before
  `JMP @K1_SAVE`) and `PP_V100` (`V100_SAVE`) forward cleanly to firmware
  FDD/HDD/SD drivers; wait one `PP_V100` tick (`TB_K1_SYNC`) before sending
  K1 commands.
- **Optional Aberrant 3×AY**: absent chips cause bus timeouts (Trap 4), not
  zero reads.  Probe `@#177360/62/64` under a PPU trap-4 guard (`AY_DETECT`)
  and skip writes when `AY_FOUND == 0`.  Real clock is `1.7734 MHz`.

### Build, verification & emulator quirks
- **Tests describe the game, not the build**: when a live check goes red,
  prove which side is wrong against the cartridge data before touching the
  check, and never pin a value by poking it on every sample.
- **Exit codes & pixels**: never pipe build/verify commands through `tail`
  without checking `${PIPESTATUS[0]}`; verify screenshots by PIL pixel counts
  and exact diffs, not visual guesswork.
- **Headless emulator**: `peekcpu`/`pokecpu` truncate odd addresses to the
  word below (`addr/2`) — poke byte fields as aligned words; video planes use
  `dump PLAN OCTAL-ADDR LEN FILE` (direct plane address), whereas CPU RAM
  uses `peekcpu`/`dumpcpu`.  `run N` counts 50 Hz vsyncs (not battle ticks);
  wait for settled repaints (`run 40`) before snapshots; ROM boot menu needs
  `press 030 / run 30 / press 153`.
- **Unipolar emubase audio**: DC-block headless WAV captures (silent peak ~0);
  pace SDL2 playback at `FRAMERATE` (50 Hz).
