# Progress: the state of the port

Current state only - history lives in git.  Traps and MACRO-11 pitfalls
live in `AGENTS.md`; what the game keeps from the cartridge and where it
deviates lives in `gamedesign.md`.

## Working today

M4 Front End, **M4b-2 (full 27-mission campaign: all 3 Houses × Missions
1–9 + all 27 cartridge Mentat Briefings + true 64×64 maps)**, and **M5
(Aberrant 3×AY music & SFX)** run end to end on the machine from a single
800 KB RT-11 floppy:

- **Boot, universal gap2 atlas & per-mission streaming**: `build/dune.dsk`
  is an RT-11 volume (RT11BASE + **80-block** `DUNE.SAV` + **892-block**
  phase-clustered `DUNE.DAT`, `SET USR SWAP` / `SET EXIT SWAP` / `R DUNE` in
  STARTS.COM).  `DUNE.SAV` is truncated at `RT_BOOT_END = 117734₈` (leaving
  all `7,546 B` of uninitialized arena/table BSS out of the `.SAV`) so copying
  `DUNE.SAV` + `DUNE.DAT` onto an untouched RT-11SJ HDD with `SET USR NOSWAP`
  + `SET SL ON` / `SET AC ON` (`130320₈..131704₈`) loads cleanly without
  `?KMON-F-Insufficient memory`; `RT_ENTRY` clears `CONFG2` `EXNSWP`,
  automatically unlocks/swaps resident `USR` (`RMON+300` bit 9 + `.UNLOC`) if
  needed to grant `.SETTO #136000` (`PP_START = 135760₈`, `16 B` free under
  `PROG_TOP`), and opens `DK:DUNE.DAT` (with safe `.DSTAT`/`.FETCH` at
  `PROG_TOP` when a non-resident handler fits `<= USRLOC` and `SY:DUNE.DAT`
  fallback).  Boot
  streams `ppu.bin` (`7,540 / 7,546 B`, `6 B` free, staged via free
  `BATTLE_ARENA` at boot, carrying the PPU 3×AY sequencer + synchronous
  pre-load `PP_IO_MUTE`, dynamic keymap + raw-key sync + lossless press-edge latch,
  50 Hz Trap-4-guarded Kakave+ mouse poller `@#177400`, atomic `@#332=340` K1 masking with
  50 Hz dropped-K1 recovery, single-write double-BTO-safe `AY_DETECT`,
  `COMMAND_14` S3 obstacle pathfinder with preloaded `PFB_ML` terrain-first
  check, Brent cycle detection, 32-step side / 64-step total budget, CW
  branch-and-bound pruning and 64-word `PFB_OCC` cap,
  `COMMAND_15` fixed-HUD dirty-row / byte-span tactical radar, and
  `COMMAND_16` in-place `BATTLE_ARENA <-> RAM0` `ov_menu` swap), allocates the
  **13.0 KB** PPU bank (`OV_BANK_W = 6638.`: 4,720w sprite P0 + 178w static
  sound/SFX, `PP_AY_SH` & `PP_SFX_CH` + 558w active song + 112w `PF_SCR_DST` scratch + 1,040w 16-entry
  low-RAM tile-P0 cache & tags + 30w `PP_VOICES`; `20.3 KB` / `20,786 B` total PPU RAM with
  `~1.8 KB` free on floppy / `~1.3 KB` free with `WDR.SAV` on HDD)
  via synchronized `K2WAIT`, probes all 3 Aberrant AY chips
  (`@#177360`/`62`/`64`) under a PPU trap-4 guard (`AY_DETECT` -> `AY_FOUND =
  0..3`), keeps disk `.READW` calls compatible with floppy, HDD, CF, and SD
  RT-11 drivers (saving/restoring CPU `@#100` and `@#4` around `.READW`,
  issuing single multi-block `.READW` transfers in `RT_LOAD_SPAN` with 8-block
  `2,048 w` boot/mission staging, flushing latched keys via `KEY_FLUSH` after
  overlay I/O, and transparently forwarding PPU K1 `@#330` and V100 `@#100` to
  `K1_SAVE`/`V100_SAVE` whenever `RT_IOBUSY != 0`), and
  streams the M6-0 **boot & mission-asset overlay** `ov_boot.bin`
  (`490 / 512 B`, 1 block at `BATTLE_ARENA`, with `LAST_SPR_PACK` same-pack
  cache skipping 23–43 floppy blocks on consecutive same-pack missions): `OVB_BOOT` silences the terminal,
  hooks CPU `@#4`/`@#100` vectors, loads the
  **universal 194-tile atlas ONCE** (`16,384 B` tile P0 into PPU
  `RAM0` gap2 `133040..173037₈` via `@#177010/@#177012`, cached into low PPU
  RAM on demand by 4×-unrolled `TC_LOAD` so no direct PPU reads from
  `100000..176777₈` ever occur on real MS-0511 hardware; `23,706 / 24,000 B`
  optimal-DP tiny-LZ p1+p2 streams into Planes 1+2 `WIN_TILE_BASE =
  133040..162377₈` at `PF_STRIDE = 44.`, unpacked via even-word
  `LZ_UNPACK_WIN` with 4×-unrolled Fog fast-path), uploads `snd_static.bin`
  once, and **preloads `ov_menu.bin` (`1,494 / 1,536 B`) ONCE into PPU `RAM0`
  at `P0_OVU_BASE = 173040..176037₈`** (480 B below `177000₈`) before running
  the one-time **Boot Intro overlay** `ov_intro.bin` (`2,336 / 2,560 B`:
  8-colour Virgin Interactive & Westwood Studios opening screen playing
  `SONG_VIRGIN` / Front Bank Song 0; the Russian/English credits & snowfall
  splash `OVI_SPLASH` is shown via `OI_SPL = 1`) and then entering the disk-streamed M4
  Front End overlay (`frontend.bin`, `6,602 / 6,656 B`, 13 blocks: Title with
  `START GAME`/`PASSWORD`/`OPTIONS`/`TUTORIAL`, House, Options, Password with
  continuous `SONG_TITLE`, 8-colour House Mentat Briefing & Advice + 8-colour
  10-territory Arrakis Campaign Map with `SONG_BRIEF`), plus the separate
  disk-streamed **Tutorial Demo** overlay (`ov_tut.bin`, `1,500 / 1,536 B`, 3 blocks +
  `tut_data.bin`, `99` blocks: all 6 original Mega Drive tutorial scripts
  rendered from native in-game `terrain.bmp`/`buildings.bmp`/`units.bmp` art,
  `FONT8`, and 1-px yellow modal frames with bottom-bar instructions and live
  UKNC control indicators in one continuous 6-scene LZ stream).  On
  mission launch, `MAIN_LOAD_MIS` mutes music
  cleanly during disk I/O, streams `ov_boot.bin` (`OVB_MIS`) to read the
  1-block `MIS_DIR` directory (which carries the deduplicated pack
  `MIS_OVL_BLK` in word 2, `spr_p0_blk`/`spr_cpu_blk` in words 3–4, and
  `spr_p0w`/`spr_cpu_w` in words 5–6, avoiding an extra disk peek),
  restore `TILES_UNI` + `move.bin` +
  `cmb.bin` (`1,588 B`), stream one of 6 merged `(pl_house, en_line)`
  sprite packs (skipped when `LAST_SPR_PACK` matches; `spr_p0` into the PPU bank, `spr_cpu` into Planes 1+2
  `WIN_SPR_BASE = 162400..176777₈` = `12,800 B`, leaving `WIN_MM_BASE =
  177000..177777₈` = `1,024 B` for the minimap terrain cache), and upload
  `SONG_BATTLE` (*The Lego Tune*) into the PPU song slot while `P0_STAGE` is
  free; then loads the shared pack's `SPR_POOL..READY_DESC` (`1,536 B` at
  offset 0, worst pack `81/82` entries = `810 B` with `16 B` free) and the
  mission's `cpu_blob` (`MIS_SPN_BLK..MIS_BSTAMP` and `MAP_ICON`) into
  `BATTLE_ARENA`.  **All active battle simulation
  logic is 100% resident** with zero mid-battle overlays or `CALL_OV_*`
  trampolines.
  Only 3 paused-UI / init overlays share the **3-block (`1,536 B`)
  `BATTLE_ARENA` slot** (`LOAD_OV_3` for `ov_mis`, 2-block `LOAD_OV_2` /
  `RESTORE_ARENA_2` for `ov_end`, and RAM0 `SWAP_OVU` for `ov_menu`, with true PPU
  `PP_MUS_CMD = 3` music resume preserving song bar/step, leaving
  `MIS_SPN_BLK..MAP_ICON` and `P0_STAGE` untouched):
  - `ov_mis.bin` (`1,212 / 1,536 B`): mission start/replay init only (`COMBAT_INIT`,
    `HUD_INIT`, `CLS_320`, `SET_COLORS`, `MISSION_LOAD`, `ECON_INIT`, `PROD_INIT`,
    minimap & mouse pointer reset, tile-centered spawns/cursor, cartridge Palace initial
    countdown & Sandworm 3-meal init).
  - `ov_end.bin` (`1,008 / 1,024 B`, 2 blocks): Victory/Defeat modals + cartridge 9-step
    rank ladder and Battle Pause modal (`ENTER`, incl. `RADAR: ON/OFF` toggle).
  - `ov_menu.bin` (`1,494 / 1,536 B`, **boot-cached in PPU `RAM0` `173040₈`**,
    swapped in-place via `COMMAND_16` in ~4 ms with **zero floppy reads and
    zero music pause**): unified Structure / Build / Factory / CHOAM text modal
    (structure-name header, local `FACT_ITEM_OK`, `YARD_ITEM_OK`,
    `MENU_BASE_CNT`, `MENU_ITEM_CNT`, Mode A builders + upgrades +
    repair, Mode B `PLACE <NAME>` / `CANCEL <NAME>` / `LAUNCH` / `EJECT UNIT` /
    `REPAIR` / `STOP REPAIR` / `EXIT`, with resident deferred execution in
    `MENU_EXEC_ACT`).
  STOP returns to RT-11.
- **Battlefield**: 32×32 (M1–M2) and 64×64 (M3–M9) cartridge maps render
  with CPU+PPU co-rendering (8 colours), tap-and-repeat 8-px arrow-key scrolling
  (`CURSOR_MOVE`: short tap = exact `+8 px`, ~140 ms repeat delay, held repeat
  `8 px / 2 ticks`, `24 px/tick` with `C` held; line-table ring canvas at
  `PF_STRIDE = 44.` with `TRY_HSHIFT` off-screen 8th-ring-row double-buffered
  band shift via `RING_OFF`/`RING_Y`, parallel PPU `P0_BAND_CPY` copying
  32×40 Plane-0 bytes so all sprites/knobs/cursor stay 100% intact in Plane 0,
  and atomic ring-wrapping PPU `COMMAND_12` swaps for zero visual back-kick,
  zero per-band flash, and zero sprite flicker),
  and a fixed 64-line bottom HUD (`320×64`, `BAR_BASE = 126000₈`, `10×7`
  `320×224` battlefield above an 8-row power-of-2 ring canvas) integrating the
  **M7-1 fixed-HUD bottom-right `64×64` solid 7-colour tactical radar /
  minimap** (`src/minimap.mac`, `MM_VRAM = BAR_BASE + 32`, screen cols
  `32..39` `X = 256..319`, scanlines `Y = 224..287`, leaving cols `0..31` for
  hover info, credits, power, and 3 dedicated builder-progress rows).  Because
  the radar never overlaps the scrolling playfield, scrolling needs zero radar
  repairs and runs at full minimap-OFF speed; terrain updates in `WIN_MM_BASE`
  are strictly dirty-row driven via a 64-bit `MM_RMASK` bitmask (`MM_DIRTY_*`),
  and PPU `COMMAND_15` renders asynchronously with byte-span fills and fast
  opaque horizontal borders (solid muted Olive sand / Grey rock / Maroon spice
  / Black fog, 1×1 px on 64×64 and 2×2 px on 32×32, with vivid `P0=0` White
  player, Red enemy, and Yellow `10×7` viewport box + border; cartridge S8
  Outpost + power balance rules, and Battle Pause `RADAR: ON/OFF` toggle).
  The render matches the independent host art pipeline pixel-for-pixel
  (snapshots A/B/C and post-`TRY_HSHIFT` in `make verify`).
- **Objects and input**: 18 units + the ConstYard spawn from the cartridge
  mission data; the cursor drives the camera; SPACE (A) selects a player
  unit, orders the selected one to move or attack, and (on the player's
  ConYard) opens the build menu; ФИКС (B) cancels; SHIFT (C) fast-scrolls
  (see `keyboard.md`).
- **Movement (S3)**: the cartridge's movement rules - speed by terrain,
  accumulator carries, hull turning, arrival snap - plus the obstacle
  path finder (path_find / follow_edge / enter_cost, bounds-checked map
  edges, inline contour scoring, goal-behind-obstacle routing, automatic
  route re-planning for orders > 16 squares, and **ground-unit collision
  detection** via `UNIT_OCC` checking both current cells and reserved step
  targets in `PF_EC` (PPU `COMMAND_14`), `START_STEP`, `EH_FINDSP`, and `FIND_PARK` so
  Harvesters spread across spice squares and moving ground units detour
  around occupied tiles or stop beside an occupied goal).  Cross-checked
  tick-for-tick against the host model `tools/s3_model.py`, including a
  detour, a goal directly behind an obstacle, a 21-square long-range
  walk, unit-collision detour/stop, and a south-west regression.
- **Combat (S4)**: the full Mega Drive combat engine - target acquisition
  (keeping the cartridge's list-order quirk, normal-unit filter, and Deviator
  structure skip), full 256-direction aiming and bullet flight (`TILE_DIR`/
  `SIN_OF` quarter-wave tables, live-distance step clamp so shots hit dead-on
  across all directions including knight's moves and adjacent squares without
  overshooting), shortest-arc turning, explosion falloff, death explosions,
  score/killed counters, structure destruction, player attack orders on units
  and structures, and **M7-2 special unit behaviours** (100% resident, zero
  combat disk I/O):
  - **Double Fire (`firesTwice`, bit 10)**: `SiegeTank`, `Launcher`, and
    `Devastator` fire twice per reload cycle while `O_HP > maxhp/2` (`UF_TWICE`
    alternating `5 + rnd&1` quick follow-up and `(fireDelay*2)&255 + rnd&1`
    full reload), dropping to single slow shots once damaged to `<= 50%` HP.
  - **Sonic Tank Blasts (`SonicBlast`, `type 24`)**: pierces linearly across
    the full `min(speed*16, 255)` travel path without stopping on targets or
    walls, damaging every unprotected normal unit (`sonicProtection` bit 3
    exempts Sonic Tanks) or underlying structure per square for `(hp>>2)+1`
    while decaying `O_HP` per step until `O_HP <= 0` or `U_FIREDEL == 0`.
  - **Deviator Gas (`Deviator` `type 8` -> `GRocket` `type 21`)**: skips
    structures during target acquisition; `GRocket` detonates into a 2-square
    (`dist>>4 < 32`) gas cloud converting non-allied normal units (exempting
    already-deviated units, `isNotDeviatable` units like `Harvester`/`MCV`/
    `Saboteur`, and Fremen `house 3`) with cartridge `H_TOUGH` odds (`200/77/
    128/10/128`, `-1/8` for non-player), saving `U_OHOUSE`, setting
    `U_DEV = 120`, clearing stale target/selection refs, and reverting cleanly
    via `DEV_WEAR` (`-1` every 60 ticks, `-20` on firing, `-H_TOUGH[house]` on
    surviving damage).
  Cross-checked against `tools/s4_model.py`.
- **M4 Front End & Full 27-Mission Campaign (M4b-2)**: `src/frontend.mac` +
  `tools/fe_gen.py` assemble at `.=BATTLE_ARENA` (`6,602 B / 6,656 B` cap,
  `54 B` free, 0 permanent battle RAM cost) while the 2,560 B logo/planet/
  intro/stars/key-table/password tables (`fe_data.bin`, `2,560 / 2,750 B` cap at
  `P0_STAGE+1536`, `190 B` free) stream separately with Front End; both ship
  in `DUNE.DAT` alongside `briefings.bin` (all 27 cartridge missions' Mentat briefings, advices,
  campaign objectives, and next-mission passwords at 1 block per mission)
  and **all 27 mission payloads** (`SCENH001..009`, `SCENA001..009`,
  `SCENO001..009`, 32×32 for M1–M2 and true 64×64 for M3–M9):
  - **Title screen**: real cartridge `title_logo.png` + `title_planet.png`
    (4-colour word-RLE on planes 1+2) + stars + `START GAME / PASSWORD /
    OPTIONS / TUTORIAL` + bottom-right version string baked from `VERSION`.
  - **House Select**: Atreides / Ordos / Harkonnen cards with real
    cartridge house introductions and `A:YES B:NO` confirmation; launches
    that house's campaign with house-coloured sprites across the full
    roster (`Soldier`, `Infantry`, `Trooper`, `Troopers`, `Trike`,
    `RaiderTrike`, `Quad`, `Harvester`, `MCV`, `Tank`, `SiegeTank`,
    `Launcher`, `Deviator`, `SonicTank`, `Devastator`, `Carryall`,
    `Sandworm`, `Bullet`, `Rocket`, `SonicBlast`) and per-house round
    building marker orbs.
  - **Mentat Briefing**: house Mentat header, `MISSION N`, word-wrapped
    streamed cartridge briefing text for all 27 missions, and `PROCEED /
    ADVICE` toggle.
  - **Campaign Map**: 8-colour `256×108` 10-territory Arrakis continent map
    (`camp_map.bin`) in house colours with highlighted target territory,
    black-outlined cartridge target arrow, and per-mission objective; `A`
    streams the selected mission payload and launches battle.
  - **Options**: Music ON/OFF, Sounds ON/OFF, live **COLOR: GRB / RGB**
    palette toggle (switches `COLORWORD2`/`COLORWORD4` between `027572₈` GRB
    default and `047574₈` RGB wiring and applies immediately via `SET_COLORS`),
    **MOUSE: OFF / ON** (optional Kakave+ PPU mouse `@#177400` with Trap-4
    guard; when ON, keeps Redefine Keys and all 8 keyboard keys active while
    arrows + `C` fast-pan scroll the map only, moves the cursor freely across
    `320×288` with 4-px screen-edge map scrolling and LB/RB duplicating A/B,
    draws a `7×7` Plane-1 XOR `+` crosshair on the bottom HUD/radar, and jumps
    screen center on radar clicks),
    **Redefine Keys** (all 8 gameplay controls synced live to PPU `PP_KMAP`,
    duplicate swap, `CTRL` `0046` & full Latin/special key labels, reset
    defaults), and live `AY CARD: 3XAY / 1XAY / NONE` readout from `AY_FOUND`.
  - **Password Entry**: 10-letter A–Z grid checking all 29 cartridge
    passwords (`passwords.txt`), jumping straight into any of the 27
    campaign missions plus `SPLURGEOLA` (25,000 credits).
  - **M2–M9 Gameplay**: true 64×64 `MAP_ICON`/`MAP_FOG` (`MAX_UNIT = 36` at
    `U_STRIDE = 56`: 32 units + 4 reserved projectile slots, `MAX_STRUCT = 73` at `S_STRIDE = 22` and `H_STRIDE = 18`
    matching the full Mega Drive cartridge cap and giving 39–40 free building slots even on 33–34-struct M8/M9 bases), `GEN` concrete
    slabs/walls, `MAP Bloom` spice blooms (`BLOOM_CHECK` / `BLOOM_POP` spreads
    a radius-5 spice circle with thick-spice centre on unit arrival or projectile
    impact), 32-bit `H_BUILT`/`H_BUILTH` prerequisites, full ConYard
    tech tree (`Windtrap`, `Refinery`, `Outpost`, `Barracks`/`WOR`, `Silo`,
    `LightFactory` -> upgraded `HeavyFactory`, `HiTech`, `Repair`, `Palace`, `Slab`,
    `Slab4` 2×2 concrete from M4+, `Wall`, `Turret`, `RTurret`, `Starport`
    from M6+) with a **scrollable 6-row ConYard modal** for `>6` items,
    **Starport CHOAM delivery** (M6–M9 per-mission CHOAM stock & 60–160%
    fluctuating prices, 18,000-tick price re-roll, 1,800-tick restock, 600-tick
    countdown + temporary `UF_SCEN` Frigate delivery from nearest map edge via
    `CARRY_DELIVER_UNIT`, locked while Frigate is en route, clean abort if
    Starport is destroyed),
    multi-factory unit production at `Barracks`/`WOR`/`LightFactory`/
    `HeavyFactory`/`HiTech`, `TURRET_TICK` auto-fire for Gun Turrets
    (range 5, `Bullet`) and Rocket Turrets (range 8, `TurretRocket`, 24 sq
    anti-air vs Ornithopters, `Bullet` at `< 3` sq),
    `WORM_TICK` Sandworm predator AI hunting and swallowing ground units on
    sand/dunes/spice, `REINF_TICK` timed reinforcements (600-game-tick
    cadence, repeating & one-shot waves at edges/bases), enemy base
    `AIF_ONE` (inside `STRUCT_FSM_TICK`) activating enemy Barracks/WOR/LightFactory/
    HeavyFactory production on `HF_ACTIVE`, enemy base AI completion
    (`AI_REB_TAB` 8-slot rebuild queue rebuilt at original anchors by surviving
    enemy ConYards with full enemy `MIS_BSTAMP` stamps, automatic AI repair
    below 50% HP at `+6/+8 HP/tick`, and automatic enemy Palace superweapon
    launches on M8–M9), and full S9 win/loss
    (`ST_OT == 0` enemy base destruction OR quota).
  - Victory displays the cartridge 9-step `RANK:` ladder (`SAND SNAKE` ..
    `RULER OF ARRAKIS` from `SCORE / 50`) and next-mission password (or
    `"CAMPAIGN COMPLETE!"` on Mission 9); pressing **A** on Victory
    advances directly into the next mission's Mentat Briefing; **A** on
    Defeat reloads the pristine map for replay; **B** returns cleanly to
    the Title screen.
- **Economy (S5)**: harvest (random&1 a call, 1-in-32 square depletion),
  3-frame cartridge harvesting dust overlay animation (`282..284` at exact
  per-direction offsets, 10-tick / 5 fps cadence, dust-only redraw via
  `O_FLAGS` bit 4 `20₈` so the stationary Harvester body is never erased or
  redrawn while harvesting, cleanly repaired when full or moving), Carryall flight (`src/carryall.mac`, 8-dir empty `0..7` &
  loaded `8..15` sprites, temporary `UF_SCEN` Refinery delivery Carryall
  for every placed Refinery plus automatic spice↔Refinery ferrying for
  owned Carryalls), multi-Refinery parking (`EH_FINDREF` picks nearest
  idle unclaimed Refinery, `EH_JRET` redirects if busy/destroyed,
  `FIND_PARK` avoids cells occupied by ground units, clicking a friendly
  Refinery with a selected Harvester orders return/dock even on partial
  loads), **visible docked Harvester** parked facing North on the
  Refinery's bottom-right pad `(ax+2, ay+1)` while refining (and repaired
  cleanly on release), docked-Refinery refine (`min((3*ratio+$50)>>8,
  amount)`, 7 credits a spice, storage-capped), live `STORAGE_RECOUNT` +
  `NO_SILO` allowance + `H_POWERPROD`/`H_POWERUSE` (including damaged
  Windtrap proportional output clamped `128..255` via
  `DIV_SHL8`/`MUL_SHR8`), 900-tick `POWER_TICK` / `POWER_TO_HEALTH`
  (`S_HPMAX` ceiling and `((hp-hpMax)>>3)+1` over-max decay damage),
  status-bar power readout (`P:PPP/UUU` in yellow or `LOW PWR` in red at
  row 12 col 9), and the fill-dock-refine-release cycle.  Cross-checked
  against `tools/s5_model.py`.
- **Production (S6)**: SPACE (A) on the idle player ConYard opens a
  centered **playfield text modal** (192×96 px box with yellow frame,
  plane-0 cleared via fog-tile blocks, battle clock paused while open,
  `VIEW_RESET` on close) while keeping the **bottom status bar intact** for
  credits and up to **3 simultaneous builder progress readouts**
  (`NAME: NN%` / `NAME: READY`).  Up/down pick a MIS_YARD item and A
  confirms it - a 1/256 countdown paying `buildCredits/buildTime` with
  carried remainder every 30 ticks, onHold at 0 credits, prerequisite test
  (`H_BUILT & req == req`, Windtrap then Refinery).  At completion the
  building is **ready**: a per-cell `w x h` **placement area cursor**
  follows the cursor (valid cells yellow/olive frame; invalid cells red
  frame + X; `MAP_ICON` is untouched until placement).  Placement strictly
  enforces buildable rock/concrete (`4/5/10./13.`), no building overlap,
  no ground-unit overlap (Carryalls flying overhead never block), and
  1-cell Chebyshev base connectivity (`CHECK_TOUCH`, incl. rejecting
  `Slab`/`Slab4` stacking on existing concrete while letting placed slabs
  extend connectivity).  SPACE places on a valid anchor (or buzzes `SFX_ERROR`
  if full).  ФИКС (B) follows 4-step priority: close open modal → exit
  placement mode (`GHOST_ON -> 0`, keeping the ready building waiting in state
  2 so units can be moved; pressing A on the waiting ConYard resumes placement)
  → cancel an active or waiting build over its builder with 100% `S_PAID`
  refund → deselect unit.  **MCV deployment (M6-1)**: pressing `A` on an
  already-selected player `MCV` (`type 17`) runs `MCV_DEPLOY`, trying the 4
  cartridge `mcv_squares` 2×2 anchors `(0,0)`, `(-1,0)`, `(0,-1)`, `(-1,-1)`
  on clear buildable rock/concrete/rubble (ignoring base connectivity and the
  MCV itself): on success it allocates a full-HP `ConYard` (`type 8`, 800 HP)
  in `STRUCTS`, stamps `MIS_CY_IC[0..3]` into `MAP_ICON`, updates `H_BUILT`,
  `STORAGE_RECOUNT`, and `UNFOG_STRUCT`, repairs & frees the MCV slot, clears
  `SELECTED`/`HOV_OBJ` and stale enemy `U_TARGATK`, and plays `SFX_PLACE`; on
  invalid terrain or full pool it restores the MCV and plays `SFX_ERROR`.
  **Structure repair & Repair Facility (M6-2)**: structure repair is strictly
  **modal-only** (`REPAIR` / `STOP REPAIR` row in the unified `ov_menu.bin`
  modal — single-clicking a damaged building never silently starts repair),
  toggling `SF_REPAIR` (`S_FLAGS2` bit 2), healing `+14 HP/tick` (AI: `+6` on
  M1–M3, `+8` from M4+) up to true `CMB_STRUCT[type].hitpoints` (`type_hp`,
  preventing low-power Windtrap repair deadlock) for MD `repairCost` (`0` for
  Palace, else `(buildCredits * (2048/hp) + 80) >> 8`), refreshing power on
  Windtraps, appending `REPAIR` on status-bar row 2 (`HU_HOVER`, player-only),
  and stopping at full HP, 0 credits, or via `STOP REPAIR` / `B`.  Clicking a
  friendly `Repair` Facility (`type 13`) with a damaged vehicle
  (`1 <= movementType <= 3`) drives and docks it visibly on the center bay pad
  `(ax+1, ay+1)` (`O_FLAGS` bit 3, `S_STATE=2`, `S_LINKED=slot+1`), heals
  `+14 HP/tick` for `(buildCredits * 2 + 80) >> 8` credits (`<=` MD rule,
  holding in the bay when out of credits), and ejects cleanly via `FIND_PARK`
  at full HP, via modal `EJECT UNIT` / `B` over the bay, or on facility
  destruction.  **Palace superweapons (M6-3, M8–M9)**: `Palace` (`type 2`)
  recharges on the exact 60-tick palace cadence (`S_COUNTDN` seeded via
  `PAL_INIT_ST` to cartridge `specialDelay + specialCountDown`: Harkonnen
  `700`, Atreides `230`, Ordos `365`), marks `S_STATE = 1` (`specialReady`)
  and appends `READY` on status-bar row 2 (`HOV_FL = 2`).  Pressing `A` on a
  ready player Palace opens its Mode B modal; confirming `LAUNCH` activates
  the house weapon: **Atreides** spawns up to 2 allied Fremen
  `Troopers` (`type 3`, `O_HOUSE = 3`, `HOUSE_SIDE` allied with Atreides,
  Atreides blue sprite slot, `220 HP` double health, `ACT_HUNT`, Mega Drive
  `×4` = 32 damage); **Ordos** spawns a `Saboteur` (`type 6`, `40 HP`, fast
  demolition unit detonating for `500` blast damage on structure attack or
  death); **Harkonnen** enters `PAL_TGT` target-pick mode (crosshair cursor,
  `B` cancels keeping Palace ready) and launches a `Death Hand` missile
  (`type 18`, flies over terrain/buildings with cartridge scatter) detonating
  in the cartridge 17-blast cluster (`200 dmg`, reach 32, clipped to map
  bounds to fix the cartridge off-map bug).
  Cross-checked against `tools/s6_model.py`.
- **Enemy AI (S7 / M3)**: compiled native MACRO-11 handlers (`src/ai.mac`)
  replacing a heavy EMC VM - implements `UNIT.EMC`'s order state machines
  (`Attack`, `Move`, `Retreat`, `Guard`, `AreaGuard`, `Ambush`, `Hunt`,
  with `Harvest`/`Return`/`Die` already native) in existing free record
  bytes (0 extra pool RAM).  `FIND_TARGET` supports modes `0` (Hunt whole
  map), `1` (Guard `fireRange`), and `2` (AreaGuard `2*fireRange` of
  `U_ORIGIN`).  Spotting an enemy via unfog or enemy fire runs
  `UNIT_SEEN_BY_HOUSE` (sets `U_SEEN`, wakes `HF_ACTIVE` on both houses,
  flips `Ambush` to `Hunt`).  `UNIT_DAMAGE` runs S7 retaliation
  (`byScenario` Guard -> `Hunt`, out-of-range `Hunt` or a unit shooting at a
  building -> retarget cause).
  Teams stay inert (cartridge-faithful).  Cross-checked against
  `tools/s7_model.py`.
- **Map & Fog of War (S8)**: permanent, player-only tile-granular fog
  (`MAP_FOG`, `512 B` = 1 bit/cell for 64×64 in `P0_STAGE` slack, 0 extra CPU
  RAM).  `UNFOG_RADIUS` unveils the cartridge's exact packed-distance circle
  around player units (spawn + cell entry), player structures (`pos +
  LAY_CENTRE`), and enemy shooters (radius 2 on fire).  Fogged squares
  render tile 0 (black), hide enemy units and enemy structure knobs, and
  block player click-targeting and auto-targeting.  Destroyed structures
  immediately stamp cartridge rubble icons (`353–356` / `347–352`, or generic
  passable rubble `RUBBLE_BASE+6` for 1×1 Turrets/Palaces/Starports,
  landscape 13 = passable and buildable) into `MAP_ICON`.  Cross-checked
  against `tools/s8_model.py`.
- **Campaign win/loss, rank & replay (S9)**: `MISSION_CHECK` runs every 300
  ticks (`src/mission.mac`), checking `game_is_level_finished` /
  `game_is_level_won` across all 27 missions: player loses when all player
  structures are destroyed (`SCORE /= 10`) and wins when the rolling credits
  counter `HUD_VAL` reaches `H_QUOTA` (quota missions) or all enemy structures
  are destroyed (`ST_OT == 0`).  Sets `LEVEL_OVER` (`1` won / `2` lost),
  pauses simulation, and loads 2-block `ov_end.bin` (`MISSION ACCOMPLISHED` /
  `CAMPAIGN COMPLETE!` / `MISSION FAILED`, credits, score, 9-step `RANK:`
  ladder, next-mission password, `A:NEXT  B:TITLE` on M1–M8 win or
  `A:REPLAY  B:TITLE` on defeat / M9) preserving the bottom status bar; `A`
  advances to the next mission or replays via `MAIN_RESTART`, `B` returns to
  Title, and `STOP` returns to RT-11.
- **HUD credits & warning blink (S10)**: the faithful rolling counter on
  the status bar (step a quarter of the gap, shown value an eighth of the
  step, fixed point exactly at the balance) at row 12 col 1, plus the
  low-credits warning blink (`HU_WARN`: armed once `HUD_VAL >= 50`, blinks
  a red `'!'` at row 12 col 7 while `< 50` on a 90/90/60 cadence, clears
  immediately at `>= 50`).  Cross-checked against `tools/hud_model.py`.
  Status bar row 2 (`HU_HOVER`) displays the hovered unveiled unit or
  structure name (white for player, red for enemy/Sandworm) and `HP/MAX`
  (yellow `>= 50%`, red `< 50%`), scanning immediately on cell move and
  refreshing every 8 passes while stationary.
- **Verification**: `make test` - 10 static campaign/budget/LZ/disk-layout
  checks + 16 `test_emu.py` emulator checks (incl. Kakave+ mouse protocol) +
  116 live `verify_build.py` checks (incl. Options `MOUSE: OFF/ON` and `MAX_STRUCT == 73`) + 40 live
  `verify_battle.py` battle-rule checks (24 parallel `--strict-hw` scenarios
  on real M5/M9 maps, incl. `mouse_control_and_radar`, `182` checks total): M4 Front End overlay flow (Title -> Options
  music toggle, live `COLOR: GRB / RGB` palette toggle, & Redefine Keys live
  `UP->W` + reset -> House Select -> Mentat Briefing + Advice -> Campaign Map
  -> Launch Mission 1 -> Return to Title via B), logo/planet/briefing/`VERSION`
  ink checks, Battle Pause text-modal (`ENTER`, sim freeze, Music toggle, clean
  resume), `RESTARTS=0`, `AY_FOUND=3` (Aberrant 3×AY probe), spawn counts,
  cursor/selection/move/attack, the S3/S4/S5/S6/S7/S8/S9/S10 model
  cross-checks (including Mission 1 Concrete `Slab` build + Slab-on-Slab
  rejection + Slab base connectivity, 2-step ready-building placement exit
  via `B` -> waiting `READY` -> `A` resume on ConYard -> `B` cancel with 100%
  refund, status-bar row-2 hover health readout for structures/units/damage/fog,
  dead `SELECTED` deselection & destroyed Refinery cleanup of `GHOST_ON`/docked
  Harvester/`H_BUILT`, 2nd Refinery parking & 506/506 pixel-exact visible docked
  Harvester on Refinery bottom-right pad, S5 power balance + damaged Windtrap +
  900-tick power-to-health decay + bar readout, S10 low-credits warning blink,
  S9 quota victory & 0-structure defeat modals with score/10 and FIRE replay,
  playfield build modal with 0 plane-0 bleed and intact bottom bar,
  simultaneous multi-builder status bar slots, 152/152 pixel-exact Harvester
  harvesting dust animation, Refinery temporary Carryall delivery + exit, owned
  Carryall full spice↔Refinery ferry round-trip, live Mission 1 Hunt march,
  Ambush wake-on-sight, AreaGuard leash/return-home, S7 retaliation, 1024-bit
  initial fog, permanent movement/Refinery unfog, fog blocking auto-target, 2×2
  ConstYard rubble stamping, live `STORAGE_RECOUNT` refine, strict placement
  rejections and area-cursor pixel checks, round bottom-left owner-knob pixel
  checks, goal-behind-obstacle, >16-square pathfinding, ground-unit collision
  detour/occupied-goal stop, multi-Harvester spice spread, 8-px scroll +
  off-screen double-buffered `TRY_HSHIFT` with zero back-kick and zero per-band
  flash at 100.00% pixel match, and multi-direction firing), M4b-1 Atreides M2
  (`SCENA002`) + Barracks modal + Ordos AI factory + Spice Bloom pop &
  `ST_OT==0` victory, Harkonnen M1 (`SCENH001`) + `Quad`/`Trooper`, M4b-2
  Atreides M9 (`SCENA009`) 64×64 stream load + lower-right quadrant (`(43,43)`,
  28 units, 33 structs, 11 `REINF`), scrollable ConYard modal (`>6` items) &
  HeavyFactory `Tank` build, Rocket Turret auto-fire, timed `REINF` spawn,
  Sandworm swallow, 64×64 Carryall flight past `x=31`, M9 Concrete 2×2 (`Slab4`)
  4-tile stamp / 0-slot / overlap-reject check, `MAX_STRUCT==73` full-cap
  placement (slot 38 Refinery + 73rd structure in slot 72 & clean 74th refusal) on crowded M9 base, M6-1 MCV deployment
  (sand refusal, disconnected 2×2 rock deploy -> ConYard type 8 / 800 HP /
  4-tile stamp / modal open), M6-2 in-place structure repair (modal-only
  `REPAIR` row in damaged Refinery and ConYard modals — no 1-click silent
  repair, `+14 HP/tick`, exact MD credit cost, `HOV_FL` readout) & Repair Facility vehicle
  dock/heal/eject (`Tank` 175->200 HP, -4 cr, center bay pad `(48,51)`),
  M6-3 Palace superweapons (Atreides 60-tick recharge + `READY` hover + 2
  allied Fremen Troopers at 220 HP with `×4` 32 dmg; Ordos Saboteur 40 HP
  spawn + `-500 HP` demolition blast; Harkonnen target-pick crosshair / `B`
  cancel + Death Hand 17-blast cluster clipped to map bounds), M6-4 Starport
  CHOAM market & Frigate delivery (8 offers loaded on `SCENA009` with 60–160%
  prices, modal order deducting credits/stock, 10-step countdown, `FRIG_BUSY`
  lock while Frigate flies from nearest edge, and `Trike` dropped on `ACT_GUARD`
  adjacent to Starport), M6-5 enemy base AI completion (destroyed enemy
  `Windtrap` queued in `AI_REB_TAB`, rebuilt and replaced at original anchor by
  surviving enemy `ConYard`, automatic AI structure repair below 50% HP, and
  enemy Harkonnen Palace auto-launching Death Hand at player base), **M7-1
  fixed bottom-HUD tactical radar/minimap** (`MM_VRAM = BAR_BASE + 32`, cols
  `32..39`: auto-off without Outpost, online yellow border + terrain/fog +
  white player structs + red enemy units + viewport box with Outpost & power,
  no-Outpost / low-power offline mode (red border, black square, white player
  buildings & yellow viewport frame, still supporting mouse click-to-jump
  navigation), and Battle Pause `RADAR: ON/OFF` toggle),
  **M7-2 special unit behaviours**
  (Double Fire quick 2nd shot + `<=50%` HP single-shot fallback, Sonic Tank
  piercing wave across multiple units + `sonicProtection` immunity + structure
  damage, Deviator structure skip + 2-square gas conversion + Fremen/Saboteur
  immunity + 60-tick wear + hit-revert to `U_OHOUSE`), **M7-3 game-finalizing
  mechanics** (tracked `mt=1` & Harvester `mt=2` infantry crushing with
  wheeled/allied protection; partial `Slab4` "what fits" 2×2 paving; exact
  cartridge slab-based initial building HP scaling `0->200`, `2/4->300`,
  `4/4->400`; Outpost-gated structure upgrades at 50% cost unlocking `Thopter`
  and morphing `LightFactory -> HeavyFactory`; Carryall auto-ferrying `<50%`
  HP guarding vehicles to Repair Facility & back; autonomous `Ornithopter`
  strafe with `MiniRocket` `56`-dmg `firesTwice`, break-off, and anti-air-only
  targeting/retaliation; `A`-only follow/convoy unit chaining `A<-B<-C` with
  automatic leader-death clear; and 900-tick `house_ensure_harvester` Carryall
  free Harvester replacement with no duplicates while in flight), M9 Campaign
  Complete + Rank 8
  victory modal, M5 PPU-resident 3×AY 4 streamed songs (*Virgin Intro* /
  *Chosen Destiny* / *Command Post* / *The Lego Tune*, AY1+AY2) + 3-channel SFX
  (AY3) live WAV (`peak 29862`) & unpaused battle Music/Sounds mute (`mute WAV
  peak 0`), the gap2 window-tile dump vs `tiles_win.bin` (11,853 words, 0
  mismatched), terrain ink, pixel snapshots vs host composite (A 100.00%,
  B 100.00%, C 100.00%), targeted edge-case checks (`Y=0` hover safety, Build
  modal prices, Turret rubble, Sandworm vs Death Hand, muted-launch Pause
  Music-ON battle-song resume, North Bullet hit & `MUZZLE_OFF`, H-flipped West
  sprite Planes 1+2, click ignores projectile, Thopter map-edge exit, clipped
  READY badge, `RAM0`-cached `ov_menu` zero-`.READW` / zero-music-pause Repair
  Bay Eject & Factory Cancel, Redefine Keys ghost-free redraw, Password
  right-border integrity, multi-enemy alliance, Windtrap low-power repair,
  edge-clamped Rocket burst, Carryall close-range arrival, `CA_A_PR` Trap-4 /
  dead bay / boxed-in Repair `S_STATE 3->2` recovery, Deviator movement speed /
  pre-crush wear / lethal `O_HOUSE` revert, slot-0 Sandworm + diagonal Saboteur
  vs 3×3 Palace, walled-in `AI_PURSUE`/`WORM_TICK` backoff, duplicate Palace
  guard + `HOV_OWN` refresh + boxed-in flyer spawn, Devastator death AoE,
  Harvester spice spill, AI refund clamp, Fremen 6-unit cap, Sandworm ambush &
  `LAND_OF=255` guard, projectile `U_ORIGIN` scrub, `SF_UPG > SF_REPAIR`,
  Starport Thopter drop, and fog & enemy-slab
  placement checks), and loop rate (**36.9 ticks/s** M1 idle, **41.0 Hz** M9
  with radar ON; gate `>= 20 Hz` / `>= 14 Hz`).
- **Sound (M5)**: PPU-resident Aberrant 3×AY driver (`PP_SND_TICK` in
  `src/ppu.mac` + ~150 B CPU mailbox/streamer in `src/sound.mac` +
  `tools/sound_gen.py` at real Aberrant `1.7734 MHz`).  `AY_DETECT` probes
  `@#177360`/`62`/`64` under a PPU trap-4 guard (`AY_FOUND = 0..3`) and
  mutes on STOP exit.  `snd_static.bin` (`288 B` inside the `356 B` slot whose
  tail holds `PP_AY_SH` at `+288` and `PP_SFX_CH` at `+324`) loads once at boot
  into PPU bank word `4720`; four Mega Drive Dune II songs stream from
  `DUNE.DAT` into PPU bank word `4898` (`1,116 B` cap) on screen transitions
  (`song_virgin.bin` `1,086 B` *Virgin Intro* on opening splash,
  `song_title.bin` `796 B` *Chosen Destiny* on Title/House/Options/Password,
  `song_brief.bin` `944 B` *Command Post* on Mentat Briefing/Campaign,
  `song_battle.bin` `1,092 B` *The Lego Tune* in Battle), freeing ~2.3 KB of
  CPU RAM and all CPU 50 Hz audio cycles.  AY1 + AY2 play 6-track ABC stereo
  music; AY3 drives 3 independent SFX channels (`CLICK`, `SELECT`, `ERROR`,
  `PLACE`, `RIFLE`, `CANNON`, `ROCKET`, `SONIC`, `EXPLODE`, `WORM`,
  `VICTORY`, `DEFEAT`).  Live `FE_OPT_MUS`/`FE_OPT_SND` muting; clean
  pause/true-resume (`PP_MUS_CMD = 3`) across disk loads; silent fallback if
  no card is present (`docs/sound.md`).

## RAM budget

- `DUNE.SAV` on disk is truncated at `RT_BOOT_END = 117734₈` (**80 SAV
  blocks**, `40,960 B`) so RT-11 KMON can load it on untouched HDDs with
  `SET USR NOSWAP` + `SET SL ON` / `SET AC ON`; runtime working RAM ends at
  `PP_START = 135760₈` (`48,112 B`, **16 bytes free under `PROG_TOP =
  136000₈`**) with **all active battle simulation logic 100% resident** and
  `ov_menu.bin` (`1,494 / 1,536 B`) **boot-cached in PPU `RAM0`** (zero floppy
  I/O and zero music pause when opening/closing any building modal mid-battle;
  only `ov_intro.bin` `2,336 / 2,560 B`, `frontend.bin` `6,602 / 6,656 B` (13 blk),
  `ov_boot.bin` `490 / 512 B`, `ov_mis.bin` `1,212 / 1,536 B`, `ov_end.bin`
  `1,008 / 1,024 B` (2 blk), and `ov_tut.bin` `1,500 / 1,536 B` (3 blk) stream on demand from
  `DUNE.DAT`, plus Front End `fe_data.bin` `2,560 / 2,764 B` @ `P0_STAGE+1536`,
  48 blocks of streamed 8-colour Virgin/Mentat/Campaign art, and 99 blocks of
  Tutorial Demo data).
  `PF_STRIDE = 44.` opens `37,824 B` of gap2 on Planes 1+2
  (`WIN_TILE_BASE = 133040..162377₈` = `24,000 B` holding all 194 universal
  tiles optimal-DP tiny-LZ compressed in `23,706 B` with `294 B` free;
  `WIN_SPR_BASE = 162400..176777₈` =
  `12,800 B` holding `spr_cpu` sprites, fetched into `TILE_SCRATCH` + 128 B
  `SPR_MSCRATCH`; `WIN_MM_BASE = 177000..177777₈` = `1,024 B` holding the
  minimap terrain cache) and `18,400 B` of PPU `RAM0` gap2 (`P0_TILE_BASE =
  133040..173037₈` holding all 128 unique universal tile P0 halves in
  `16,384 B`, followed by `P0_OVU_BASE = 173040..176037₈` holding `ov_menu.bin`
  in `1,536 B`, stopping `480 B` strictly below PPU I/O page `177000₈`,
  accessed solely via `@#177010/@#177012`).  Universal tile streams, `spr_cpu`, and all
  music/SFX data take **0 bytes** of CPU RAM, alongside the 64×64
  `BATTLE_ARENA` (`5,958 B`, overlaid together with `TILES_UNI + move.bin +
  cmb.bin` `1,588 B` by `frontend.bin` `6,602 / 6,656 B`, `54 B` free,
  restored by `ov_boot.bin` on mission launch) and the `4,300 B` `P0_STAGE`
  object pool (`36×56` units + `73×22` structures + `6×18` houses = `3,730 B`
  + `58 B` FX/counters + `512 B` 64×64 `MAP_FOG`, with intra-tick `CB_VARS`
  aliased to `TILE_SCRATCH+28..83`; also serving as 512 B briefing
  scratch + 1,536 B `BANK_STREAM` staging + 2,560 B `fe_data.bin` at `+1536`
  during Front End).  Mission build tables are compact (`MIS_YARD` `58 B`,
  `MIS_FACT` `70 B`, `MIS_BSTAMP` `166 B`; houses head the streamed spawn
  data, no `MIS_HOUSES`).  `MIS_DIR` (27-mission directory) lives in block
  204 of `DUNE.DAT` (0 permanent CPU RAM); `ppu.mac` (`7,540 / 7,546 B`, `6 B`
  free, staged via free `BATTLE_ARENA` at boot, including the full 3×AY
  sequencer + synchronous pre-load `PP_IO_MUTE`, dynamic keymap + raw-key sync + lossless
  press-edge latch, 50 Hz Trap-4-guarded Kakave+ mouse poller `@#177400`, atomic
  `@#332=340` K1 masking with 50 Hz dropped-K1 recovery, single-write
  double-BTO-safe `AY_DETECT`, ring-wrapping `COMMAND_12` band-adjust,
  `P0_BAND_CPY` + partial-row `COMMAND_13`, `COMMAND_14` S3 pathfinder with
  preloaded `PFB_ML` terrain-first check, Brent cycle detection, 32-step side
  / 64-step total budget, CW branch-and-bound pruning and 64-word `PFB_OCC` cap, `COMMAND_15` fixed-HUD dirty-row / byte-span
  tactical radar, `COMMAND_16` `RAM0` `ov_menu` instant swap, transparent
  K1/V100 `.READW` passthrough, ROM cursor-blink guard during `.READW`, and
  16-entry 4×-unrolled tile-P0 cache) streams from blocks `0..14` of
  `DUNE.DAT`.  `build_dune.py` truncates `DUNE.SAV` at `RT_BOOT_END` and
  asserts `PP_START <= 136000₈` (`test_all.py` also guards `sav_sz <= 130000₈`).
- Stack: RT-11's standard **96-word** user stack (`SP = RT_OLDSP = 001000`,
  growing down through `000776..000500`, peak measured `33/96` words on HDD
  `WD.SYS`, 0 bytes of `DUNE.SAV` above `001000`).
- With tile P0 + `ov_menu.bin` in `RAM0` gap2, direct PPU 3-plane minimap rendering, and joint
  CPU+PPU H/V-flip sprite deduplication (`SPRPASS_FL` in `ppu.mac` +
  independent unflipped P0 & mask dedup in `sprite_gen.py`), the PPU bank is
  **`OV_BANK_W = 6638.` words (13.0 KB)**: `4,720 w` sprite P0 + `178 w` static
  sound/SFX, `PP_AY_SH` & `PP_SFX_CH` + `558 w` active song + `112 w` `PF_SCR_DST` scratch + `1,040 w`
  16-entry low-RAM tile-P0 cache & tags + `30 w` `PP_VOICES` (`20.3 KB` / `20,786 B` total PPU RAM,
  `~1.8 KB` free on floppy / `~1.3 KB` free with `WDR.SAV` on HDD).  All 6 merged `(pl_house, en_line)`
  sprite packs fit comfortably inside all caps (`3,440..4,554 / 4,720 w` PPU
  bank, `12,058..12,650 / 12,800 B` gap2, `74..81 / 82` `SPR_POOL`).
  `DUNE.DAT` is **892 blocks** (~457 KB, `366` blocks free), phase-clustered for monotonic
  Boot+Intro → Front End → Battle → Tutorial floppy streaming on the 800 KB RT-11 floppy.
  See `ram.md`, `overlays.md`, and `platform.md`.

## Known limitations

- All 27 campaign missions (3 Houses × Missions 1–9, 32×32 and 64×64), all
  27 Mentat briefings with 8-colour House Mentat portraits and Arrakis
  10-territory campaign maps, Boot Intro (Russian/English credits + falling
  snowflakes + Virgin/Westwood opening), PPU-resident Aberrant 3×AY music
  (4 streamed songs: *Virgin Intro*, *Chosen Destiny*, *Command Post*,
  *The Lego Tune*) + 3-channel SFX, the
  full M6 late-campaign mechanics suite (MCV deploy, structure & Repair
  Facility repair, Palace superweapons, Starport CHOAM & Frigate delivery,
  enemy base AI rebuild/repair/Palace auto-fire), **M7-1 fixed bottom-HUD
  tactical radar/minimap**, **M7-2 special unit behaviours
  (Double Fire, Sonic Tank blasts, Deviator gas)**, and **M7-3 game-finalizing
  mechanics (infantry crushing, partial Slab4, slab-based building HP,
  structure upgrades, Carryall repair ferrying, Ornithopters, and `A`-only
  follow/convoy chaining)** run from a single 800 KB RT-11 floppy (or RT-11
  HDD/CF/SD).  Deliberate cartridge scope differences (such as inert cartridge
  team AI and 56 KB CPU simplifications) are documented in `gamedesign.md`.
