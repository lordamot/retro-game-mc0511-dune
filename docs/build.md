# The build pipeline

`make build` runs `tools/build_dune.py`, which turns `src/` into
`build/dune.dsk`:

1. **Generate machine data from resources** (Python generators under `tools/`,
   invoked in-process by `build_dune.py` and reading local `src/res/` with zero
   sibling-repo dependency):
   - `move_gen.py`, `combat_gen.py` — compact cartridge-faithful
     unit/structure/landscape tables (`build/move.bin` `336 B`, `build/cmb.bin`
     `644 B` with `CMB_UNIT_SZ = 12` incl. `buildTime` at `+11`).
   - `sound_gen.py --out-dir build` — compiles `src/res/music/{title,brief,lego,virgin}.txt`
     (4 Mega Drive songs + 12 AY3 SFX scripts at real Aberrant `1,773,400 Hz`)
     into `build/snd_static.bin` (`288 B` = `252 / 270 B` tables + `18 B` `PSH_*`
     inside the `356 B` slot before `PP_AY_SH` @ `+288` & `PP_SFX_CH` @ `+324`),
     `build/song_title.bin` (`796 B`), `build/song_brief.bin` (`944 B`),
     `build/song_battle.bin` (`1,092 B`), `build/song_virgin.bin` (`1,086 B`,
     cap `1,116 B`), and the tiny CPU constants header `build/music.mac`.
   - `font_gen.py src/res/font/font8.txt --ascii --out build/font8.mac` —
     the 8×8 ASCII text font (`59` glyphs `32..90`, `472 B`), bit 0 = leftmost.
   - `text_gen.py src/res/text/strings.txt --max-code 90 --out build/strings.mac` —
     UTF-8 `label|text` → `S_<LABEL>: .BYTE <codes>,0` (bounds-checked against
     the ASCII `32..90` glyph set).
   - `fe_gen.py --out-dir build` — front-end RLE title logo & Arrakis planet
     (from `src/res/art/ui/`), `VERSION` string (`FE_VER_STR`), house intros,
     29 cartridge passwords, and `build/briefings.bin` (`27 × 512 B`).  Emits
     `fe_data.bin` (`2,560 B`: logo/planet/tables/stars/key-table/passwords, streamed to
     `P0_STAGE+1536` at Front End load) plus the inline 574 B intro text blob
     in `fe_data.mac`.
   - `tut_gen.py --out-dir build` — compiles the 6 Mega Drive tutorial scripts
     using native in-game `src/res/tiles/{terrain,buildings,units}.bmp`,
     `src/res/font/font8.txt`, and 1-px yellow modal frames into one continuous
     6-scene `(p12_lz + p0_lz + bc_lz)` 2 KB-window tiny-LZ stream (trigram-window
     cell ordering + O(n) optimal DP) (`build/tut_data.bin`, `99` blocks +
     `build/tut_dir.mac`, included inside `ov_tut.mac`).
   - `art_bake.py` — bakes the universal 194-tile atlas from committed BMPs
     in `src/res/tiles/` (`16,384 / 16,384 B` unique tile P0 for PPU `RAM0`
     gap2, `23,706 / 24,000 B` optimal-DP tiny-LZ p1+p2 streams for Planes 1+2
     `WIN_TILE_BASE`).
   - `mission_gen.py` + `sprite_gen.py` — compiles all 27 campaign missions
     (`SCENH001..009`, `SCENA001..009`, `SCENO001..009`, with compact 4 B
     `MIS_YARD`/`MIS_FACT` items, 2 B `MIS_BSTAMP` entries, and MD 2-Sandworm
     slot cap) and packs 6 merged per-house-pair `(pl_house, en_line)` sprite
     packs (`<= 4,720` words PPU bank, `<= 12,800 B` gap2 CPU, with 5-dir
     symmetry & joint CPU+PPU H/V-flip dedup).
2. **Concatenate** the modules listed in `src/dune.list` (memory order) into
   `build/dune.mac`.
3. **Assemble** with `bin/macro11/macro11 -m orig/SYSMAC.SML -yus -ysl 64
   -o build/dune.obj -l build/dune.lst build/dune.mac` (`SYSMAC.SML` = the
   RT-11 system macros: `.SETTO`/`.LOOKU`/`.READW`/…).  The build fails on
   non-zero return code, `"***ERROR"`, `"Error"` (other than `"0 Errors"`), or
   any 3- or 6-digit `G` undefined global reloc in the machine-code columns.
4. **Link the RT-11 SAV & 7 overlays (in parallel)**: `savlink.py` builds
   `build/DUNE.SAV` (enforcing single-`.ASECT`, TXT/RLD bounds, and `T_ENDMOD`),
   extracts `PP_START..PP_END` (`7,404 / 7,546 B`, `142 B`
   free) into `ppu.bin`, truncates `DUNE.SAV` at `RT_BOOT_END = 117612₈`
   (**80** unpadded blocks, `HI = 117611₈` — the one-shot startup code over
   `SPR_POOL` is the last thing shipped, the rest of the
   `BATTLE_ARENA..FE_OVL_END` BSS stays out of the `.SAV` so HDDs with
   `SET USR NOSWAP` + `SET SL ON` / `SET AC ON` load it cleanly; runtime RAM
   ends at `PP_START = 135636₈`, `98 B` free under `PROG_TOP = 136000₈`), and
   fixes word 50 + the `360..377` bitmap.  Then assembles and links the 7
   overlays in parallel at `.=BATTLE_ARENA`: `frontend.bin` (`6,564 / 6,656 B`, 13 blk),
   `ov_boot.bin` (`490 / 512 B`), `ov_mis.bin` (`1,186 / 1,536 B`),
   `ov_end.bin` (`1,008 / 1,024 B`, 2 blk), `ov_menu.bin` (`1,478 / 1,536 B`,
   boot-cached in PPU `RAM0`), `ov_intro.bin` (`2,336 / 2,560 B`), and
   `ov_tut.bin` (`1,500 / 1,536 B`, 3 blk).
   `fe_data.bin` (`2,560 / 2,750 B` cap at `P0_STAGE+1536`, `190 B` free) is
   streamed separately by `MAIN_FE`.
5. **Pack DUNE.DAT (892 blocks, phase-clustered)**: Phase 1 Boot+Intro
   (`ppu.bin` 15, `ov_boot.bin` 1, universal tile atlas P0 32 + window 47,
   `snd_static.bin` 1, boot-cached `ov_menu.bin` 3, `ov_intro.bin` 5,
   `song_virgin.bin` 3, `virgin_img.bin` 14), Phase 2 Front End (`frontend.bin`
   13, `fe_data.bin` 5, `song_title/brief.bin` 4, 27 briefings 27, 3 Mentat
   portraits 26, Arrakis campaign map 8), Phase 3 Battle (`MIS_DIR` 1,
   universal CPU tables 4, `song_battle.bin` 3, 6 merged sprite packs each
   carrying one deduplicated 3-block `OVL_SLOT` + 27 per-mission `(cpu_tail +
   spawn_bin)` payloads, with `ov_mis.bin` 3 + `ov_end.bin` 2 centered at
   blocks `617..621`), and Phase 4 Tutorial (`ov_tut.bin` 3 + `tut_data.bin`
   99); asserted against `rt11.mac`'s `DAT_BLOCKS`.
6. **Build the RT-11 volume**: `rt11fs.py`'s `Volume(orig/RT11BASE.DSK)`
   keeps the boot/system files (RT11SJ.SYS/SWAP.SYS must not move), puts
   `DUNE.SAV`/`DUNE.DAT`, appends `SET USR SWAP` / `SET EXIT SWAP` / `R DUNE`
   to `STARTS.COM`, and saves `build/dune.dsk` (819,200 bytes).

## Art sources: the editable tilesets

The art pixels are NOT converted from the cartridge at build time.
`src/res/tiles/` holds committed 24-bit BMPs plus a paired `.txt` for
each, and they are the hand-editable pixel source:

- `terrain.bmp` — every map-grid icon (sand / rock / spice ground,
  craters, …), `buildings.bmp` — the structicon family, `other.bmp` —
  the fog tile.  Each tile is a fixed 32×32 cell in a 38 px grid with a
  3 px black frame; `art_bake.py` bakes them.
- `units.bmp` — the sprite atlas: one SOURCE frame per cell (a unit
  facing on a house palette line, or a fixed-sheet bullet / explosion /
  cursor), shelf-packed with 3 px gutters (frames are variable-size).
  `sprite_gen.py` bakes them; it does the canvas composition, anchoring
  and plane encoding from these frames.

Each `.txt` carries the transparent colour and every cell's name (tile:
cartridge icon number, or `fog`; sprite: cartridge frame id, or
`<id>@<line>`), cell coordinates and size.  The three map tilesets also
tag each real tile with a `usage=<opt>` conversion mode — today every
tile is `usage=plain`, i.e. baked straight to UKNC plane data.  It is a
forward-looking hook validated by `artlib`: further modes (e.g. a
window-resident "archived" tile) become options there as they are
evaluated, and an unknown value is a hard error.  The sprite atlas omits
the field (every sprite is plain).  Every tileset also carries reference
swatches (a transparent-marker tile + one solid tile per palette colour
it uses) so an editor can eyedrop exact machine colours.
The marker is bright magenta (`ff00ff`), deliberately outside the
8-colour palette: tile pixels painted with it bake to slot 0, sprite
pixels painted with it become mask (not drawn).  Paint a pixel (within
the palette or the marker), `make build`, done.

`make art` (`tools/art_prebuild.py`) is the separate pre-build step that
(regenerates) all four tilesets from the cartridge PNGs — family-coherent
quantisation to the 8-slot palette for tiles, nearest-colour for sprites,
alpha-0 → the transparent marker.  Run it only when the cartridge art
itself changes; it OVERWRITES the tilesets, so hand edits are lost.
`tools/artlib.py` carries the shared structure (which icons a map needs,
the residency split rule, the `.txt` format) and the plane encoding.

## Run on real hardware

Put `build/dune.dsk` on an SD card (Tang Nano 20K / UKNC Nano), select it
as `FDD0:` and press `Reset`.  The image is a standard UKNC floppy
80×2×10×512; the ROM's interactive boot menu needs `030` + ENTER to load
it (see `platform.md` "Floppy").

## Toolchain

`make toolchain` runs `tools/build_toolchain.py`:
- **macro11**: clone `shattered/macro11` (or copy `../mc0511test/toolchain`
  if unreachable), apply `tools/macro11-src/*.patch` (two crash fixes),
  `make`, install `macro11`+`dumpobj` into `bin/macro11/`.
- **uknc-emu**: clone canonical `nzeemin/ukncbtl` (`emubase` +
  `emulator/res/uknc_rom.bin`) and `ocornut/imgui`, copy `tools/uknc-emu/`
  into `tmp/uknc-emu/`, `make`, and install `bin/ukncbtl/uknc-emu` (plus
  backward-compatible `uknc-headless` and `uknc-play` symlinks) with
  `uknc_rom.bin`.  `--gui` loads the host SDL2 *runtime* via `dlopen`
  (`libSDL2-2.0.so.0`, no dev package); `--headless`/`--mcp` need no SDL2.

Everything compiles under `tmp/`; only results go into `bin/`.  Nothing is
installed on the host.

## Checks

- `make build` — the image builds (`build/dune.dsk`, exactly 819,200 bytes),
  stays within the HDD-safe SAV ceiling (`<= 130000₈`, truncated at
  `RT_BOOT_END`), the runtime ceiling (`PP_START <= 136000₈`), and the overlay-span
  PPU cap (`7,546 B`), and has zero undefined global relocs.
- `make verify` — `tools/verify_live.py` runs two live suites side by side.
  `tools/verify_battle.py` plays battle rules on the real M5/M9 maps (**37
  checks** across 23 parallel `--strict-hw` scenarios: full unit pool,
  reinforcements, enemy attack after first contact, exact 48/48 path finder,
  retaliation, placement over infantry, H-flipped West sprite Planes 1+2,
  exact `MUZZLE_OFF` North shot for Tank & Rocket Turret, Carryall
  `CA_A_PR`/Repair bay/dead bay recovery, Deviator movement/pre-crush
  wear/lethal revert, slot-0 Sandworm + Saboteur 3×3 Palace contact, walled-in
  `AI_PURSUE`/`WORM_TICK` backoff, duplicate Palace guard + positive control,
  `HOV_OWN` refresh, boxed-in flyer spawn, dormant enemy Palace/repair quiet,
  0-delay Saboteur detonate & mid-route wall replan, Thopter self-splash
  immunity & fogged AA + 0 flyer score, `UD_NO_T` stale route clear,
  `HARV_ORDER_REF` busy-bay halt, convoy dust clear, `H_STORAGE` cap,
  `CA_DROP_HERE` blocked ground hover, new & Starport-delivered Thopter
  `U_AMOUNT=1`, layout-3 diagonal range, airborne projectile `U_ORIGIN` scrub,
  Saboteur structure preference, Devastator 100-dmg death AoE & 0-survivor
  (+Tank positive control), Harvester spice spill, AI structure-destruction
  credit refund + unsigned `32000` clamp, Fremen 6-unit cap (Sandworm-exempt),
  Sandworm `ACT_AMBUSH`/`LAND_OF=255`/`<=128`/same-cell/10-sq AreaGuard leash/score,
  AI HiTech 2-flyer cap / `H_MAXUNIT` exemption / Harkonnen LF Quad-only & no-Thopter
  / AI-built Thopter `ACT_STOP` + `U_AMOUNT=1`, `FIND_TARGET` 3×3 Palace `+640` bbox,
  orphan AA rocket vs Thopter, Gun Turret `Bullet` `shift=0` Mountain block,
  `SF_UPG` priority + strict pay, `UPGRADE_DONE` LF→HF `SF_REPAIR` clear,
  `HARV_ORDER_REF` mid-step `U_REFINE` preservation & `U_DELAY` clear, `AS_STP` & `UNIT_CLR_REFS`
  convoy clear, orphan-shot & Ornithopter `ACT_AMBUSH` wake, `BT_SONIC` structure blast FX,
  tick-900 enemy Harvester `U_SEEN`, `CA_DR_J` busy-Refinery `FIND_PARK`
  & no empty-Harvester divert, M9-only 150% AI refund, Deviator `GRocket` Spice Bloom
  pop, Turret own-wall flyover vs enemy-wall block, mid-step Sandworm swallow completion
  & no-wake, AI 60-cr Barracks / Outpost-gated HeavyFactory / Sardaukar M9 specials /
  Atreides WOR idle / Sardaukar M4–M8 10-Trooper throttle, Harvester Bloom `ACT_MOVE`
  + `ARRIVED` pop, no-harvest-while-moving, `CA_PF_CHK` moving-Harvester `U_REFINE`
  preservation, `HU_HOVER` enemy info hiding, on-screen Carryall skip, ConYard
  Windtrap upgrade requirement, `COMBAT_TURN` octant-only redraw, `FIND_TARGET`
  Mode-2 live-distance structure scoring, `HARV_ANIM_TICK` `U_REFINE` dust
  suppression, mid-step `AF_HLD` convoy hold without overshoot, and
  `AI_HUNT`/`AG_HOME`/`WORM_TICK` stale route clearing).
  `tools/verify_build.py` boots headless (ROM menu + RT-11
  preamble) and runs **116 live checks**: M4 Front End flow, art & `VERSION`
  ink, Options GRB↔RGB palette toggle, `MOUSE: OFF/ON` toggle & Redefine Keys, Battle Pause text-modal
  (incl. `RADAR: ON/OFF`), `RESTARTS==0`, `AY_FOUND==3`, spawn counts,
  cursor/selection/move/attack, S3–S10 model cross-checks, Mission 1 Concrete
  Slab & connectivity, 2-step placement exit, status-bar hover health (incl.
  `Y=0` unit regression), modal prices, dead-selection & destroyed-Refinery
  cleanup, M1/M2/Harkonnen M1/64×64 M9 streaming & mechanics (Barracks,
  HeavyFactory, Spice Blooms, Rocket Turret, Turret rubble, timed `REINF`,
  Sandworm swallow & Death Hand immunity, 64×64 Carryall flight, `MAX_STRUCT==73`
  full-cap placement & 74th-slot refusal, MCV deploy,
  structure & Repair Facility repair, Palace superweapons, Starport CHOAM &
  Frigate, AI rebuild/repair/Palace, 64×64 minimap, Double Fire, Sonic Tank,
  Deviator, infantry crushing, partial `Slab4`, slab HP, upgrades, Carryall
  repair ferry, Ornithopters, `A`-only convoy follow, Harvester replacement, Rank
  8 Campaign Complete), M5 PPU-resident 3×AY 4 streamed songs + AY3 SFX live
  WAV & unpaused battle mute silence, gap2 window-tile dump (11,853 words),
  pixel snapshots A/B/C vs host composite (**100.00%**), and loop-rate gate
  (`>= 20 Hz` M1 / `>= 14 Hz` M9 radar ON).
- `make test` — `tools/test_all.py` (**182 checks**): 10 static checks across
  all 27 missions, all 6 merged sprite packs, all 194 tiny-LZ tiles, all 27
  briefings, all 29 passwords, `snd_static.bin` + 4 songs at 1.7734 MHz,
  `symaddr`/`rt11fs`/`savlink`/`artlib`/`tut_gen`/`fe_gen`/host-model invariants, and
  binary/reloc caps; 16 `test_emu.py` emulator/debugger/MCP/GUI/client/no-`trace.log`
  checks (`--selftest` honours `TMPDIR`); and the 156 live checks above, all
  three live suites running concurrently.
- `make shot` — headless screenshot of the Title screen (`tmp/run-title.png`).

Traps worth knowing (tail pipes masking exit status, macro11 quirks, real-HW
PPU/K2/RAM0 rules) are collected in `AGENTS.md`.
