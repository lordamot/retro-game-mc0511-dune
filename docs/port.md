# The port: Mega Drive Dune II on the МС0511

The game is rebuilt from the cartridge's own rules and data
(`../retro-game-zxevo-dune/orig/sega/spec/S1-S10`, `src/res/data`), in
**MACRO-11**, for the УКНЦ's 56 KB CPU + 32 KB PPU, eight-colour planar
video and optional Aberrant 3×AY sound.  It ships as `build/dune.dsk`, a
bootable RT-11 floppy (DUNE.SAV + DUNE.DAT on the RT11BASE volume).

`orig/` is never written.  Tools read the cartridge-faithful resources and
write machine data into `build/`; `make build` turns `src/` into the disk.

## The machine, as the game sets it up

- CPU 8 MHz (4.18 on the Tang FPGA), flat 56 KB RAM, no paging.
- PPU owns plane 0, keyboard, floppy, AY, timer; the CPU reaches it over the
  КР1801ВП1-120 channel (K1 commands, K2 memory service).
- Video 320×288, mode 27, three planes, 8-slot YRGB palette, per-line
  control words → free scrolling.  CPU planes 1+2, PPU plane 0 (co-render).
- The CPU vsync ISR steps RNG; the PPU 50 Hz ISR applies scroll, publishes
  keys, runs the 3×AY music + SFX sequencer out of PPU RAM, and commits AY.

## CPU memory budget (56 KB, flat)

| range (octal) | what |
|---|---|
| `000000–000777` | RT-11 SAV header, vectors, and standard 96-word RT-11 user stack (`RT_OLDSP = 001000`) |
| `001000–117733` | `DUNE.SAV` image (**80 blocks**, `40,960 B`): resident code (all battle systems + resident modal helpers in `src/menu.mac`), `P0_STAGE` / object pool (`4,300 B`: 36 unit slots / 73 structures / 6 houses + FX/counters + `512 B` `MAP_FOG`, with intra-tick `CB_VARS` in `TILE_SCRATCH+28..83`), `gamevars`, `music`, `font8`, `strings`, `text`, arena constants, and the one-shot startup code (`rt11boot.mac`, over `SPR_POOL`) — compact enough for KMON to load on HDDs with `SET USR NOSWAP` + `SET SL ON` / `SET AC ON` (`130320₈..131704₈`) |
| `117166–135757` | runtime BSS (`7,546 B`; only the 358 B of startup code ship in `DUNE.SAV`): `BATTLE_ARENA` (`5,958 B`) + `TILES_UNI` + `move.bin` + `cmb.bin` (`1,588 B`, overlaid by `frontend.bin` `6,602 / 6,656 B`, 13 blk; Front End `fe_data.bin` `2,560 B` streams to `P0_STAGE+1536`); runtime RAM ends at `PP_START = 135760₈` (**16 B free** under `PROG_TOP = 136000₈`) |
| above `PROG_TOP` | RT-11 monitor scratch — unusable (`ram.md`, `platform.md`) |

RT-11 SJ loads `DUNE.SAV` (80 blocks) at `001000` (`RT_ENTRY`); `rt11.mac`
saves the monitor SP/vectors, clears `CONFG2` `EXNSWP`, grants memory with
`.SETTO #PROG_TOP` (`136000₈`, automatically unlocking/swapping resident `USR`
via `RMON+300` bit 9 + `.UNLOC` when an HDD boots with `SET USR NOSWAP`),
opens `DK:DUNE.DAT` (with safe `.DSTAT`/`.FETCH` below `USRLOC` and
`SY:DUNE.DAT` fallback), streams `ppu.bin` (`7,540 B`) via `BATTLE_ARENA`,
and runs `ov_boot.bin` (`OVB_BOOT`) to upload the universal 194-tile atlas
once into PPU `RAM0` gap2 and Planes 1+2 gap2 plus `snd_static.bin` into the
PPU bank and `ov_menu.bin` into `RAM0`, then runs `ov_intro.bin` and the
disk-streamed Front End.  On mission launch, `MAIN_LOAD_MIS` runs
`ov_boot.bin` (`OVB_MIS`) to restore CPU tables and stream the selected
shared sprite pack into the `13.0 KB` PPU bank + Planes 1+2 gap2, loads the
mission's `cpu_blob` into `BATTLE_ARENA`, and runs `ov_mis.bin` to stream
house records + spawn records (`OBJS`/`STAMPS`/`GENS`/`BLOOMS`/`REINF`/`CHOAM`)
via `MAP_FOG` scratch.  `P0_STAGE` becomes the object pool (`36` unit slots:
`U_CAP = 32` units + 4 projectile slots / `73` structures / `6` houses).

All 27 campaign missions (32×32 for M1–M2, 64×64 for M3–M9) share fixed
64-stride `y*64+x` map addressing (`MAP_ICON` 4,096 B, `MAP_FOG` 512 B,
runtime `MIS_MAP_W` 32 or 64) and stream from `DUNE.DAT`.

Video RAM is a separate address space reached through `@#176640/176642`
(canvas at `0100000`, `PF_STRIDE = 44.`, 64-line fixed HUD/radar at `126000₈`,
`WIN_TILE_BASE = 133040..162377₈` for tiny-LZ universal tiles, `WIN_SPR_BASE =
162400..176777₈` for active sprite CPU bytes, `WIN_MM_BASE = 177000..177777₈`
for the minimap terrain cache) and PPU `RAM0` (`P0_TILE_BASE =
133040..173037₈` for the 128 unique universal tile P0 halves and `P0_OVU_BASE =
173040..176037₈` for boot-cached `ov_menu.bin`), keeping 0 bytes
of tile/sprite art in CPU RAM.

## Disk layout (RT-11 volume)

- `orig/RT11BASE.DSK` base: boot blocks + RT11SJ.SYS/SWAP.SYS at their
  original blocks; `SET USR SWAP` / `SET EXIT SWAP` / `R DUNE` appended to
  STARTS.COM (auto-start).
- `DUNE.SAV` — the engine image (truncated at `RT_BOOT_END = 117734₈`, **80**
  unpadded blocks, header word 50 + `360..377` bitmap fixed so it loads under
  HDD `SET USR NOSWAP` + `SET SL ON` / `SET AC ON`).
- `DUNE.DAT` — **892 blocks**, phase-clustered Boot+Intro → Front End →
  Battle → Tutorial on the 800 KB floppy (or copied alongside `DUNE.SAV` onto
  an RT-11 HDD/CF/SD volume): `ppu.bin` (15 blocks), `ov_boot.bin` (1),
  universal 194-tile atlas (79 + 4 CPU tables), PPU sound data (`snd_static.bin`
  + 4 songs = 11), boot-cached `ov_menu.bin` (3), `ov_intro.bin` (5), 8-colour
  Virgin/Mentat/Campaign art (48), `frontend.bin` (13), `fe_data.bin` (5), 27
  briefings (27), `MIS_DIR` (1), 6 merged sprite packs (each incl. one
  deduplicated 3-block `OVL_SLOT`), 27 per-mission `(cpu_tail + spawn_bin)`
  payloads, `ov_mis.bin` (3) + `ov_end.bin` (2), and Tutorial Demo
  (`ov_tut.bin` 3 + `tut_data.bin` 99);
  read at run time with `.LOOKU`/`.READW`.
  `build_dune.py` computes the layout and asserts `rt11.mac`'s `DAT_BLOCKS`
  matches.

## Record layouts

Units, structures, houses and teams use **compact port records**:
`U_STRIDE = 56`, `S_STRIDE = 22`, `H_STRIDE = 18` (`MAX_UNIT = 36`: `U_CAP = 32` units + 4
projectile slots,
`MAX_STRUCT = 73`, matching the Mega Drive cartridge's structure cap), words even-aligned, the cartridge offsets remapped and
noted in `src/objects.mac` brackets (`S2-objects.md` remains the field
reference).  Mission build tables are compact too: 4 B `MIS_YARD` / `MIS_FACT`
items, 2 B `MIS_BSTAMP` entries, and the 6 house records head the streamed
spawn data (no resident `MIS_HOUSES`).  The compact tables the
build injects (`move.bin`, `cmb.bin` with `CMB_UNIT_SZ = 12`) carry
cartridge-faithful values from `tools/move_gen.py` / `combat_gen.py`.  Words
are **little-endian** (PDP-11); the cartridge-faithful text tables
(`src/res/data/*.txt`) already use little-endian and cite the ROM address of
every field.

## Module order = memory order

`src/dune.list` lists the modules `build_dune.py` concatenates into
`build/dune.mac`.  Constraints: `rt11.mac` first (`RT_ENTRY` at `001000₈`),
`ppu.mac`'s `PP_START..PP_END` contiguous at the end (extracted to
`DUNE.DAT`, copied to PPU RAM at boot, position-independent), `tail.mac`
last.  Current resident order: `defs`, `rt11`, `main`, `input`, `sound`,
`rnd`, `sync`, `ppucomm`, `render`, `objects`, `fog`, `mission`, `sprites`,
`move`, `path`, `economy`, `carryall`, `combat`, `ai`, `production`, `hud`,
`menu`, `minimap`, `gamevars`, `music`, `font8`, `strings`, `text`, then the
uninitialized runtime BSS blocks (`arena`, `move`, `cmb`, `fe_pad`), `ppu`,
`tail`.  See `ram.md` and `overlays.md` for full address and overlay tables.

## Debugging handles

- `build/dune.lst` names every routine and variable; `tools/symaddr.py`
  resolves them for peeks.
- `RESTARTS` counts bus-error restarts (TRAP4), `TRAP_PC` keeps the faulting
  PC, `FRAME_CNT` tracks the battle loop frames.
- `tools/uknc_control.py` drives the headless emulator (boot, keys,
  screenshots); `tools/verify_live.py` checks the build from memory +
  pixels + WAV.
