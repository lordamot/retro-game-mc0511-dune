---
name: RAM Budget
description: Measuring and reclaiming engine RAM on the UKNC's 56 KB CPU - the PROG_TOP ceiling ritual (why the build log's "high" lies, how to measure the true engine end from build/dune.lst, why tail.mac's pad is not a check), the stack-depth rule, and the reclamation ladder this port has used (record compaction, compact tables, pool caps, staging reuse, slack overlay, dead-data removal, gap2 window residency, ring trim, per-mission loads). Use it whenever you add code, data, tables or pools to src/ and need to know "will it fit?", when a build overflows or links oddly, or when verify's FX/stack checks trip.
---

# RAM budget

The engine lives between RT-11's load address (001000 octal) and
`PROG_TOP = 136000₈` — the exact 94-block SAV ceiling under the probed
`.SETTO` grant (`136556₈`), above which lies RT-11 monitor scratch
(rewritten during gameplay).  There is no more RAM to be had: gap1 is
boot-phase firmware garbage, and gap2 — the only clean free region — is
already hosting the compressed universal tile atlas, active sprites and
minimap cache.  The engine currently ends at `PP_START = 135664₈` with
**76 B free**, so every byte added to `src/` must be measured and reclaimed
from the ladder when it doesn't fit.

## The ceiling, and why the build log lies

- `PROG_TOP` (defs.mac) is the RT-11 grant; `build_dune.py`'s `PROG_SIZE`
  must stay synced with it (AGENTS.md trap).
- `tail.mac` pads with `.BLKB PROG_TOP-.` — when the engine already
  overflowed, that is a NEGATIVE count: it reserves nothing and reports
  nothing.  An overflowed engine still assembles clean.  The pad is not a
  check.
- The build log's `high` (savlink) tracks TXT records only.  `.BLKB`
  reservations — tile art, pools, tables, stack — emit no text, so `high`
  sits far below the true end.  It has lied by 5 KB before ("the S5 5 KB
  spare" was this illusion; the engine had ~370 B).
- The true end: the LAST ADDRESS in `build/dune.lst` — the `.BLKB
  PROG_TOP-.` pad line carries the address where the engine actually ends,
  whether that is under or over PROG_TOP.  Compare it against PROG_TOP.
  `tools/symaddr.py` resolves symbols from the same listing when you need
  names.
- Machine-checked backstops in `build_dune.py`: the image-size guard
  (`len(sav) > PROG_SIZE` fails the build) and the `P0_STAGE` size
  assertion.  They catch outright overflow — never the illusion of spare
  room, which only the measurement catches.

Read the current numbers from the sources, not from memory: defs.mac
(`PROG_TOP`, `PF_STRIDE = 44.`, `WIN_TILE_BASE = 133200`, `WIN_SPR_BASE =
162400`), objects.mac (`MAX_UNIT`/`U_CAP`, caps 36/44/6, `P0_STAGE_SZ` =
4384, `H_STRIDE = 24.`), `rt11.mac`/`sync.mac` (RT-11 stack).  As of
writing `ppu.bin` (`7,584 / 7,596 B`, 12 B free, incl. PPU-resident 3×AY
sequencer & dynamic keymap), `MIS_DIR` (1 block), `frontend.bin` (`7,480 /
7,596 B`, 116 B free) plus Front End `fe_data.bin` (`2,436 / 2,848 B` at
`P0_STAGE+1536`, 412 B free), `briefings.bin` (27 blocks), PPU sound data
(9 blocks: `snd_static.bin` + 3 streamed songs), universal 194-tile atlas
(83 blocks, `TILE_SPLIT = 0`), 12 shared sprite packs, and all 27 mission
payloads stream from `DUNE.DAT` (1,134 blocks) into the fixed `BATTLE_ARENA`
(`5,966 B`) + `TILES_UNI` (`608 B`).  The engine ends at `PP_START =
135664₈`: **76 B free under** the 94-block
`136000₈` real-UKNC ceiling, with 0 bytes of music/SFX data in CPU RAM;
`P0_STAGE` is 4,384 B (36 unit slots / 44 structures / 6 houses + 120 B FX/CB +
512 B 64×64 `MAP_FOG`, also 512 B briefing scratch + 1,536 B `BANK_STREAM`
staging + `fe_data.bin` at `+1536` in Front End); universal tile P0
(`16,384 / 17,920 B` = 140-slot block-padded cap) lives
in PPU `RAM0` gap2 (`133200..176777₈`), universal tiny-LZ tile p1+p2
(`23,754 / 23,808 B`) in Planes 1+2 `WIN_TILE_BASE`, active sprite CPU
(`6,584..12,452 / 12,800 B`) in Planes 1+2 `WIN_SPR_BASE`, and active
sprite P0 (`2,292..4,488 / 4,736 w`) + static sound/SFX (`192 w` / 384 B
cap) + active streamed song (`640 w` / 1,280 B cap) + tile cache (`1,040 w`)
share the **12.9 KB** PPU bank (`OV_BANK_W = 6608.`).  `font8.mac` uses
472 B (ASCII 32..90); `TILES_UNI` holds only `RES_OFF` 388 B +
26 B tile constants + `LAND_OF` 194 B; `TILE_P0_IDX`, the constant battle
tables and the one-shot startup code (`rt11boot.mac`) sit in the 1,536 B
overlay slot at `SPR_POOL`.

## The stack

- The game runs on RT-11's standard **96-word user stack** (`SP = RT_OLDSP
  = 001000 octal`, growing down through `000776..000500`); `rt11.mac` saves
  it at entry, `RT_EXIT` and `TRAP4_ERROR` restore it.  There is no separate
  `STACK_BOT` reservation in gamevars — do not carve another stack.
- `verify_build.py` gates the measured peak (`33/96` words on HDD `WD.SYS`);
  keep enough margin for deep `.READW` firmware handlers + the 8-word
  interrupt frame.  An overflow underflows into the RT-11 vector page /
  monitor state, not a game-owned canary.
- To re-measure: run the deepest scenarios through the headless emulator and
  inspect `stack`/`SP`; do not lower SP below `000500`.

## The reclamation ladder (cheapest first)

The unlocks this port has actually used, in the order they paid off:

1. **Compact the records** — the S4 unlock: U_STRIDE 140->72->66, S_STRIDE
   98->32->28, H_STRIDE 70->36->24, cartridge offsets remapped and noted in
   brackets (objects.mac).  Words stay even-aligned.
2. **Compact the tables** — full cartridge records do not fit; the
   generators emit only the fields the slice needs (`move_gen.py` ->
   build/move.bin, `combat_gen.py` -> build/cmb.bin are resident; the full
   build/tables.bin stays out of the image; `TILES_UNI` keeps only offsets
   and tile/landscape indices).
3. **Shrink pool caps to the mission's need** — e.g. `MAX_STRUCT` 48 -> 44
   (M8/M9 peak 34 structures, 10–11 free slots) and `H_STRIDE` 36 -> 24;
   mission 1 spawns 18 units + 1 struct + bullet slots.
4. **Reuse the staging** — P0_STAGE is plane-0 streaming staging that
   becomes the object pool; size it to what the 3-block (1,536 B) chunks +
   pool need (`4,384 B` as of writing) and let the pool live in it.  The
   build asserts the size against what the streams need; Front End streams
   `fe_data.bin` at `P0_STAGE+1536` above the 1,536 B chunk staging.
5. **Overlay the slack** — combat scratch/FX/counters run above OBJ_END in
   the staging slack (COMBAT_INIT clears them), and `fe_data.bin` overlays
   the upper P0_STAGE only in Front End; the sprite descriptor pool + index
   replaced full per-entry tables.
6. **Retire dead data** — demo art, the fully-revealed MAP_FOG array (1 KB),
   the retired sound sequencer and unused IX tiles: anything not drawn or
   read leaves.
7. **Move all tile bitmaps to gap2** — `TILE_SPLIT = 0`: the universal
   tile atlas p1+p2 tiny-LZ streams live in Planes 1+2 `WIN_TILE_BASE`
   (`23,754 / 23,808 B`), universal Plane-0 halves in PPU `RAM0`
   `P0_TILE_BASE` (`16,384 / 17,920 B` build cap), active sprite CPU bytes
   in `WIN_SPR_BASE` (`<= 12,452 / 12,800 B`), and the minimap cache in
   `WIN_MM_BASE` (`1,024 B`).  CPU keeps only `TILES_UNI` (776 B).
8. **Tiny-LZ compress the tile halves** — `WIN_TILE_BASE` holds the
   compressed p1+p2 streams; `DRAW_TILE`/`LZ_UNPACK_WIN` expands one tile
   into a 256 B `TILE_SCRATCH` at draw time (`TCACHE` amortises it across a
   repaint).  Keep PPU bank halves EXPANDED — compressing them unpacks per
   entry in the PPU paint loop (AGENTS.md trap).  See the `art-pipeline`
   skill.
 9. **Trim the async ring** — QRING/QN (16 -> 4) frees bytes AND tightens
   CPU/PPU coupling; both wrap masks must follow (AGENTS.md traps).
10. **Per-mission disk loads** (M4) — the last resort and the real unlock
   for the campaign: stream mission payloads like the art is streamed,
   instead of holding everything resident.

## After reclaiming

Re-measure the last symbol in `build/dune.lst`, then run the
`build-verify` loop (two consecutive greens).  If you touched the stack,
re-run the FX snapshot scenario — it is the overflow canary.