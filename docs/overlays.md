# Overlays (`DUNE.DAT` Disk-Streamed Modules)

This document lists every disk-streamed CPU overlay packed into `DUNE.DAT`,
its exact memory slot, block range, size budget, entry vectors, and when it
streams from disk.

## How the overlay slot works

`DUNE.SAV` is truncated at `RT_BOOT_END = 117734₈` (**80 RT-11 blocks**,
`40,960 B`) so RT-11 KMON can load it on HDD images that boot with
`SET USR NOSWAP` + `SET SL ON` / `SET AC ON`; runtime working RAM (resident
code + `BATTLE_ARENA` + `TILES_UNI` + `move/cmb` BSS) ends at `PP_START =
135760₈` (`16 B` free under `PROG_TOP = 136000₈`).  The one-shot startup code (`src/rt11boot.mac`) ships in
`DUNE.SAV` on top of `SPR_POOL` and is overwritten by the first load.  **All active battle
gameplay logic is 100% resident** — there are zero mid-battle overlay swaps
and zero `CALL_OV_*` trampolines.  Moreover, the structure/build/CHOAM modal
overlay (`ov_menu.bin`) is **preloaded once at boot into PPU `RAM0`
(`P0_OVU_BASE = 173040₈`)** and swapped in/out mid-battle via PPU
`COMMAND_16` (`SWAP_OVU`, ~4 ms, **zero floppy reads, zero music pause**).
Disk-streamed overlays are therefore loaded from `DK:DUNE.DAT` (with
`SY:DUNE.DAT` fallback) strictly for boot intro, front-end screens, mission
initialization, and Pause (`ENTER`) / Victory / Defeat:

- **Boot intro overlay (`ov_intro.bin`, 5 blocks / `2,560 B` cap)**: loaded
  once at startup into `BATTLE_ARENA` before `MAIN_FE` — displays the 8-colour
  Virgin Interactive & Westwood Studios opening screen playing `SONG_VIRGIN`
  (Front Bank Song 0), streaming `virgin_img.bin` in 7-block chunks through
  `P0_STAGE` and `COMMAND_7`.  The Russian / English greetings & falling
  snowflakes splash (`OVI_SPLASH`, embedded 8×8 Cyrillic glyphs from
  `font8.txt`) is shown from `src/ov_intro.mac` before the Virgin/Westwood
  opening screen (`OI_SPL = 1`).
- **Full-arena overlay (`frontend.bin`, 13 blocks / `6,656 B` cap)**: loaded
  while no battle is active, covering `BATTLE_ARENA` (`5,958 B`) +
  `TILES_UNI + move.bin + cmb.bin` (`1,588 B`).  `MAIN_LOAD_MIS` restores all
  of them before entering battle.  Its 574 B text blob is inline; the
  `2,560 B` logo/planet/intro/stars/key-table/password tables (`fe_data.bin`, 5 blocks) are
  streamed separately by `MAIN_FE` into `P0_STAGE+1536` (`204 B` free under the
  `2,764 B` cap), leaving `P0_STAGE+0..511` for `FE_BRIEF_BUF` and
  `P0_STAGE+512..1535` (2 blocks) for streaming 8-colour Mentat portraits
  (`mentat_0/1/2.bin`) and the Arrakis 10-territory campaign map (`camp_map.bin`).
- **Tutorial Demo overlay (`ov_tut.bin`, 3 blocks / `1,536 B` cap +
  `tut_data.bin`, 99 blocks)**: launched from the Title Screen `TUTORIAL`
  option (`FE_STATE = 7`, returning cleanly to `MAIN_FE` on completion or
  `ФИКС`/`ENTER`).  Runs all 6 Mega Drive tutorial scripts (`0, 1, 3, 5, 6, 7`,
  composed from native in-game UKNC `terrain.bmp`/`buildings.bmp`/`units.bmp`
  art, `FONT8`, and 1-px yellow modal frames as one continuous 6-scene
  `(p12_lz + p0_lz + bc_lz)` 2 KB-window tiny-LZ stream at the tail of `DUNE.DAT`), using outside-battle
  scratch (`P0_STAGE` for 2 KB LZ ring + 2 KB disk chunk buffer,
  `BATTLE_ARENA+1536..FE_OVL_END` = `6,010 B` for the active segment LZ stream,
  `WIN_SPR_BASE` for `p12` tiles, and PPU `TQBANK` + `COMMAND_13` 1×8 cell
  blit for `p0` tiles — zero disk I/O during any scene's animation and zero
  battle RAM cost).
- **Boot/mission loader (`ov_boot.bin`, 1 block / `512 B` cap)**: loaded at
  `BATTLE_ARENA` before `frontend.bin` (at boot) and before `cpu_blob` (on
  mission launch).
- **3 paused-UI / init overlays (`ov_mis` & `ov_menu` 3 blocks / `1,536 B` cap;
  `ov_end` 2 blocks / `1,024 B` cap)**: share the first `1,536 B` (`768` words) of
  `BATTLE_ARENA`, which intentionally holds `SPR_POOL..READY_DESC` (exact `1,536 B`
  after 5-dir sprite symmetry).  Because `MIS_SPN_BLK..MIS_BSTAMP` and `MAP_ICON`
  sit *above* offset `1,536 B`, streaming any overlay never touches
  mission metadata or the map.
  - For disk-streamed `ov_mis` (3 blk) / `ov_end` (2 blk): `LOAD_OV_3` / `LOAD_OV_2`
    pauses music (`MUSIC_PAUSE`), streams 768 / 512 words via `RT_LOAD_SPAN`, and
    discards latched key edges; `RESTORE_ARENA_2` restores the overwritten
    `OVL_SLOT` prefix from the shared pack `MIS_OVL_BLK` after `ov_end` and resumes
    battle music at its exact paused bar/step (`MUSIC_RESUME`, `PP_MUS_CMD = 3`;
    `ov_mis` runs at mission start before `MAIN_BEGIN` reloads `MIS_OVL_BLK`).
  - For **`ov_menu.bin`**: `OVB_BOOT` uploads all 768 words once at boot into
    PPU `RAM0` at `P0_OVU_BASE = 173040₈` (480 B strictly below PPU I/O page
    `177000₈`).  Mid-battle `HU_MENU`/`HU_MCLS` calls `SWAP_OVU` (PPU
    `COMMAND_16`), swapping `BATTLE_ARENA[0..1535]` and `RAM0[P0_OVU_BASE]`
    in-place via `@#177010/@#177012/@#177014` in ~4 ms with **zero floppy I/O
    and zero music pause**; deferred post-close actions (`MENU_ACT`: Place,
    Cancel, Launch, Eject, Repair/Stop Repair) execute in resident
    `MENU_EXEC_ACT` right after the close swap restores `SPR_POOL..READY_DESC`.

### Hard constraints

1. **No overlay-to-overlay calls.**  An overlay may call resident routines,
   never load another overlay over itself in `BATTLE_ARENA`.
2. **Never read `SPR_POOL..READY_DESC` while a 2- or 3-block overlay is loaded.**
   Because `ov_mis` runs before the first frame and `ov_end`/`ov_menu` pause
   the battle clock (`VIEW_UPDATE` skipped while open), sprites are never
   rendered until after `RESTORE_ARENA_2` / `SWAP_OVU` returns.

## Overview table

`DUNE.DAT` (`892` blocks total) is **phase-clustered** for minimal real-floppy
head seeks: strictly monotonic **Phase 1 (Boot + Intro, incl. boot-cached
`ov_menu.bin`)** → **Phase 2 (Front End)** → **Phase 3 (Battle)** → **Phase 4
(Tutorial Demo)**, with `ov_mis`/`ov_end` centered in the middle of the mission
block range (`617..621`).

| Overlay | Source | `DUNE.DAT` blocks | Used / Cap (Free) | When loaded |
|---|---|---:|---:|---|
| `ov_boot.bin` | `src/ov_boot.mac` | `15` (1 blk) | `490 / 512 B` (`22 B`) | Once at boot; once per mission launch (skips sprites on `LAST_SPR_PACK` hit) |
| `ov_menu.bin` | `src/ov_menu.mac` | `96..98` (3 blk) | `1,494 / 1,536 B` (`42 B`) | **Once at boot → `RAM0` `173040₈`** (instant ~4 ms swap mid-battle, 0 disk) |
| `ov_intro.bin` | `src/ov_intro.mac` | `99..103` (5 blk) | `2,336 / 2,560 B` (`224 B`) | Once at boot (greetings splash, then Virgin/Westwood) |
| `frontend.bin` | `src/frontend.mac` | `121..133` (13 blk) | `6,602 / 6,656 B` (`54 B`) | Boot & return to Title / Briefing |
| `fe_data.bin` | `tools/fe_gen.py` | `134..138` (5 blk) | `2,560 / 2,764 B` (`204 B`) | Front End load, streamed to `P0_STAGE+1536` |
| `ov_mis.bin` | `src/ov_mis.mac` | `617..619` (3 blk) | `1,212 / 1,536 B` (`324 B`) | Mission start / replay init only |
| `ov_end.bin` | `src/ov_end.mac` | `620..621` (2 blk) | `1,008 / 1,024 B` (`16 B`) | Battle Pause (`ENTER`) & Victory / Defeat modals |
| `ov_tut.bin` | `src/ov_tut.mac` | `790..792` (3 blk) | `1,500 / 1,536 B` (`36 B`) | Title Screen `TUTORIAL` (`tut_data.bin` @ `793..891`, 99 blk) |

*(Phase 1 Boot+Intro: `0..14` `ppu.bin` (`7,540 / 7,546 B`, `6 B` free),
`15` `ov_boot.bin`, `16..47` `uni_tp0`, `48..94` `uni_win`, `95`
`snd_static.bin`, `96..98` `ov_menu.bin` (boot-cached in `RAM0`), `99..103`
`ov_intro.bin`, `104..106` `song_virgin.bin`, `107..120` `virgin_img.bin`.
Phase 2 Front End: `121..133` `frontend.bin`, `134..138` `fe_data.bin`,
`139..140` `song_title.bin`, `141..142` `song_brief.bin`, `143..169` 27
briefings, `170..195` 3 House Mentat portraits, `196..203` Arrakis campaign
map.  Phase 3 Battle: `204` `mis_dir.bin`, `205..208` `uni_cpu`, `209..211`
`song_battle.bin`, `212..616` 6 merged per-house-pair sprite packs (each with
deduplicated 3-blk `OVL_SLOT`) + missions `0..12`, `617..621`
`ov_mis`/`ov_end`, `622..789` missions `13..26`.  Phase 4 Tutorial:
`790..792` `ov_tut.bin`, `793..891` `tut_data.bin`; `DUNE.DAT = 892`
blocks total.)*

---

## Detailed contents by overlay

### 1. `ov_intro.bin` (`src/ov_intro.mac` — `2,336 / 2,560 B`)
- `+0` `OVI_ENTRY`: Runs once at startup (skipped when returning from battle):
  - Russian/English credits splash (`OVI_SPLASH`, `FE_STATE = -2`, enabled via `OI_SPL = 1`) with embedded 8×8 Cyrillic glyphs (`INTRO_CYR_FONT`), original Westwood/Virgin/Frank Herbert credits, animated text-safe falling snowflakes, and blinking `PRESS ANY KEY` (`STOP` exits to RT-11).
  - Virgin Interactive Entertainment & Westwood Studios opening screen (`FE_STATE = -1`), streaming 8-colour 3-plane `virgin_img.bin` (`240×198`) while playing `SONG_VIRGIN` (Front Bank Song 0).

### 2. `frontend.bin` (`src/frontend.mac` — `6,602 / 6,656 B`) + `fe_data.bin` (`2,560 / 2,750 B` @ `P0_STAGE+1536`)
- `+0` `FE_ENTRY`: Complete M4 Front End state machine (returns `R0 = 0` for Mission Launch, `R0 = 1` for Tutorial):
  - Title screen (cartridge logo, Arrakis planet, 4-item menu `START GAME`/`PASSWORD`/`OPTIONS`/`TUTORIAL`, baked `VERSION` string)
  - House Select (Harkonnen / Atreides / Ordos introductions & confirmation)
  - Mentat Briefing & Advice (streams 1-block 36-col mission briefing/advice from `briefings.bin` and the house's 8-colour 3-plane `128×120` Mentat portrait `mentat_0/1/2.bin`)
  - Campaign Territory Map (streams `camp_map.bin` to render the `256×108` 10-territory Arrakis continent map in house colours — Atreides Blue, Ordos Bright Green via `CAMP_PAL1`/`CAMP_PAL1_RGB`, Harkonnen Red, Neutral Sand — with white/red target highlight, black-outlined cartridge target arrow, async ping-pong Plane-0 uploads, and mission objectives for all 27 missions)
  - Options (Music/Sounds toggles, live `COLOR: GRB/RGB` switch, Kakave+ `MOUSE: OFF/ON` toggle, live Redefine Keys synced to PPU `PP_KMAP`, `AY_FOUND` readout)
  - 10-letter Password Entry (all 29 cartridge passwords incl. `SPLURGEOLA`)

### 3. `ov_boot.bin` (`src/ov_boot.mac` — `490 / 512 B`)
- `+0` `OVB_BOOT`: One-time boot setup — terminal silence & CPU `@#4`/`@#100` vector hooks, universal 194-tile P0 -> PPU `RAM0` (`133040₈`) and universal tiny-LZ p1+p2 -> gap2 `WIN_TILE_BASE` (in 8-block / `2,048 w` staging chunks), `snd_static.bin` -> PPU bank, and `ov_menu.bin` -> PPU `RAM0` (`P0_OVU_BASE = 173040₈`).
- `+4` `OVB_MIS`: Per-mission loader — reads `MIS_DIR`, restores `TILES_UNI` + `move.bin` + `cmb.bin`, streams shared sprite pack (`spr_p0` -> PPU bank, `spr_cpu` -> `WIN_SPR_BASE` in 8-block chunks; skipped on `LAST_SPR_PACK` same-pack hit), uploads `SONG_BATTLE`.

### 4. `ov_mis.bin` (`src/ov_mis.mac` — `1,212 / 1,536 B`)
Init-only (never loaded during active gameplay):
- `+0` `OVM_ENTRY`: Mission start & replay init (`COMBAT_INIT`, `HUD_INIT`, `CLS_320`, `SET_COLORS`, `MISSION_LOAD` streaming `OBJS`/`STAMPS`/`GENS`/`BLOOMS`/`REINF`/`CHOAM` with tile-centered unit & cursor coordinates + cartridge Palace initial charge & Sandworm 3-meal init, `ECON_INIT`, `PROD_INIT`, minimap & mouse pointer reset).

### 5. `ov_end.bin` (`src/ov_end.mac` — `1,008 / 1,024 B`, 2 blocks)
Loaded only when battle is paused (`PAUSE_OPEN`) or finished (`LEVEL_OVER`):
- `+0` `OVE_END_DRAW`: Victory / Defeat modal, next-mission password, M9 Campaign Complete, cartridge 9-step `RANK:` ladder.
- `+4` `OVE_PAUSE_OPEN`: Battle Pause modal frame & header (`ENTER` key).
- `+8` `OVE_PAUSE_DRAW`: Battle Pause 5-row menu redraw (Resume, Music, Sounds, `RADAR: ON/OFF`, Quit).
- `+12` `OVE_PAUSE_KEY`: Battle Pause key handler (`R0 = 1` quits to Title).

### 6. `ov_menu.bin` (`src/ov_menu.mac` — `1,494 / 1,536 B`, `RAM0`-cached)
Preloaded once at boot into PPU `RAM0` (`173040₈`) and swapped in-place with `BATTLE_ARENA[0..1535]` via `SWAP_OVU` (`COMMAND_16`, ~4 ms, zero floppy reads, zero audio pause) while the Structure / Build / Factory / CHOAM text modal is open (`MENU_OPEN`):
- `+0` `OVMN_OPEN`: Draws framed playfield modal with clicked structure name header (`NAME_TAB[O_TYPE]`) and footer (`A:OK     B:EXIT`).
- `+4` `OVMN_DRAW`: Scrollable 6-row menu redraw (including local `FACT_ITEM_OK`, `YARD_ITEM_OK`, `MENU_BASE_CNT`, and `MENU_ITEM_CNT`) — Mode A (idle ConYard / Unit Factories / Starport CHOAM + optional `UPGRADE` + `REPAIR`/`STOP REPAIR`) and Mode B (busy/ready/non-builder structures: `PLACE <NAME>`, `CANCEL <NAME>`, `LAUNCH`, `EJECT UNIT`, `REPAIR`/`STOP REPAIR`, `EXIT`).
- `+8` `OVMN_KEY`: Navigation, item start/purchase, or deferred `MENU_ACT` (`1..5`) executed in resident `MENU_EXEC_ACT` after `SWAP_OVU` restores `BATTLE_ARENA[0..1535]`.

### 7. `ov_tut.bin` (`src/ov_tut.mac` — `1,500 / 1,536 B`) + `tut_data.bin` (`99` blocks)
Loaded on demand when `TUTORIAL` is selected on the Title Screen (`FE_STATE = 7`), returning cleanly to `MAIN_FE` when finished or when `ФИКС` (B) / `ENTER` is pressed (`STOP` exits to RT-11):
- `+0` `OVT_ENTRY`: Plays all 6 original Mega Drive tutorial scripts (`0, 1, 3, 5, 6, 7`: Terrain & Units, Buildings, Constructing Buildings + native UKNC `CONYARD` Build Modal + Radar, Harvesting Spice, Attacking & Guarding, and *Your Battle Begins...*) rendered from native in-game `terrain.bmp`, `buildings.bmp`, `units.bmp`, `FONT8`, and 1-px yellow modal frames as 6 8-colour tilesets (`<= 719` 8×8 cells each) + 6 LZ segments (`<= 4,557 B`) packed into one continuous stream by `tools/tut_gen.py`.
- Uses outside-battle scratch (`WIN_SPR_BASE` for `p12` tiles, PPU `TQBANK` + `COMMAND_13` opaque 1×8 cell blit for `p0` tiles, `P0_STAGE` for 2 KB LZ sliding window + 2 KB disk chunk buffer, and `BATTLE_ARENA+1536..FE_OVL_END` for the active segment's 2 KB-window tiny-LZ stream) so each scene plays with zero mid-scene disk I/O and uninterrupted 3×AY music (`SONG_BRIEF`) + SFX, while displaying the 2-line instruction prompt and live UKNC directional / `SPACE(A)` control indicator in the 64-line bottom HUD bar (`SPACE`/Right skips a wait).

---

## Zero mid-battle simulation disk I/O

Every active gameplay action — building placement (`PLACE_AT_CURSOR`,
`FILL_STRUCT`, `Slab` / partial `Slab4` / `Wall`, slab-scaled HP, auto-upgrades
and LF→HF morphs), AI base rebuild (`AI_REB_PLACE`), MCV deployment
(`MCV_DEPLOY`), Palace superweapons & Death Hand clusters (`PAL_CLICK`,
`AI_PALACE_FIRE`, `PAL_LAUNCH_DH`, `DH_CLUSTER`), build cancellation
(`TRY_CANCEL`), timed reinforcements (`REINF_SPAWN`), CHOAM price re-rolls
(`CHOAM_ROLL`), factory spawns (`SPAWN_UNIT_FACT`), Starport Frigate launches
(`STARPORT_LAUNCH`), Carryall Harvester deliveries (`HOUSE_ENSURE`,
`CHECK_HARV`), structure upgrades (`UPGRADE_DONE`), structure death
(`STRUCT_DIE`), Spice Bloom pops (`BLOOM_POP`), Deviator gas (`DEV_AREA`), and
both repair systems (`PROD_REPAIR`, `PROD_REP_VEH`, `REP_RELEASE`), and
opening/closing any Structure / Build / Factory / CHOAM modal (`ov_menu.bin`
via `RAM0` instant swap) — runs with **zero mid-battle floppy reads or audio
pauses**.  Only Battle Pause (`ENTER`) and Victory/Defeat (`ov_end.bin`)
stream from `DUNE.DAT` while the battle clock is stopped and resume music
seamlessly at the exact bar/step.
