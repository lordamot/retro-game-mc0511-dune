# Tools

Every CLI under `tools/`.  Python scripts are standalone and reusable; the
emulator frontends are C/C++ built into `bin/`.  The host models
(`s*_model.py`, `hud_model.py`) are transcriptions of the cartridge rules
that `verify_build.py` cross-checks the machine against.

## Build

- **build_dune.py** `[OUT.dsk] [--build-dir build] [--force]` — the whole
  pipeline: generators → concatenate `src/dune.list` → macro11 (SYSMAC.SML,
  zero undefined `G` relocs) → savlink → extract `ppu.bin` +
  truncate `DUNE.SAV` at `RT_BOOT_END`, check `PP_START <= PROG_TOP`
  → assemble/link 7 overlays in parallel (`fe`, `ov_boot`, `ov_mis`, `ov_end`,
  `ov_menu`, `ov_intro`, `ov_tut`) →
  pack `DUNE.DAT` (892 blocks, asserted against `rt11.mac`'s `DAT_BLOCKS`) →
  build RT-11 volume `build/dune.dsk`.  See `build.md`.
- **build_toolchain.py** `[--only macro11|emu|headless]` — (re)build
  macro11 and the unified UKNC emulator (`bin/ukncbtl/uknc-emu` +
  `uknc-headless`/`uknc-play` symlinks) into `bin/` (compiles under `tmp/`,
  clones canonical `nzeemin/ukncbtl` + `ocornut/imgui`).
- **font_gen.py** `FONT.txt --ascii --out font8.mac [--force]` — 8×8
  text-bitmap font (`char X` + 8 rows of `#`/`.`, `alias X Y`) → `FONT8`
  (`59` ASCII glyphs `32..90`, `472 B`, bit 0 = leftmost).
- **text_gen.py** `strings.txt [--max-code 90] --out strings.mac [--force]` —
  `label|text` UTF-8 → `S_<LABEL>` byte arrays (0-terminated, with optional
  glyph-range validation).
- **fe_gen.py** `--out-dir build` — compiles Front End title logo & planet
  RLE (from local `src/res/art/ui/`), house introductions, 29 cartridge
  passwords, and all 27 Mentat briefings (`briefings.bin`, `27 × 512 B`),
  validating all emitted ASCII and Cyrillic text against `font8.txt`.  Splits the data into
  streamed `fe_data.bin` (`2,560 B` logo/planet/tables/stars/key-table/passwords, loaded at
  `P0_STAGE+1536` by `MAIN_FE`) and a 574 B inline intro text blob emitted in
  `fe_data.mac`.
- **tut_gen.py** `--out-dir build` — compiles all 6 Mega Drive tutorial
  scripts using native in-game `terrain.bmp`/`buildings.bmp`/`units.bmp`,
  `font8.txt`, and 1-px yellow modal frames into a single continuous 6-scene
  2 KB-window tiny-LZ stream (`build/tut_data.bin`, `99` blocks) plus
  `build/tut_dir.mac` (included inside `ov_tut.mac`).
- **data_gen.py** — shared cartridge resource parser (`src/res/data/*.txt`)
  used by `move_gen.py`, `combat_gen.py`, `mission_gen.py`, and `tut_gen.py`.
- **sound_gen.py** `[--extract] [--out-dir build] [--clock 1773400]` —
  compiles `src/res/music/{title,brief,lego,virgin}.txt` + 12 AY3 SFX scripts at real
  Aberrant `1.7734 MHz` into `build/snd_static.bin` (`288 B`),
  `build/song_title.bin` (`796 B`), `build/song_brief.bin` (`944 B`),
  `build/song_battle.bin` (`1,092 B`), `build/song_virgin.bin` (`1,086 B`, cap `1,116 B`), and `build/music.mac`.
- **test_all.py** — full `make test` runner (**176 checks**): 10 static
  campaign/pack/tile/briefing/password/sound/tool/lint/model/budget checks (caps derived from
  `build_dune.py` & built listings), 15 `test_emu.py` checks, and the 151 live
  checks of `verify_live.py` (`114` `verify_build.py` + `37` `verify_battle.py`).
- **lint_mac.py** `[FILES...] [--summary] [--rule R01,...] [--ignore R15,...]
  [--list-rules] [--json] [--fail]` — standalone 41-rule PDP-11 / MACRO-11
  listing peephole linter (`make lint`, Python port of `ParseMacroListing`
  rules `R01..R41`).  Defaults to all 8 Dune listings in `build/`; supports
  both `macro11` (`'` PC-relative target addresses, continuation lines,
  concatenated module attribution, macro-expansion filtering) and RT-11
  `MACRO.SAV` / `pdp11asm` listings, plus `; lint-ok[: Rxx]` suppressions.
- **art_prebuild.py** `[--out-dir src/res/tiles]
  [--only terrain,buildings,other,units]` — the `make art` pre-build step
  (NOT part of `make build`): cartridge PNG → the hand-editable 24-bit
  BMP tilesets + paired `.txt`.  Tiles (`terrain`/`buildings`/`other`)
  are family-coherent-quantised to the 8-slot palette in framed 32×32
  cells: a colour within `map_view.SOLID_CUTOFF` (9000, ~39 RGB units)
  of a slot snaps solid, an in-between one dithers as a parity
  checkerboard of two same-family slots, then a 3×3 majority vote
  (`map_view.majority`) drops the cartridge's isolated texture dots.
  The solid cutoff + vote keep the tiles tiny-LZ-friendly (sub-byte
  dither and salt-and-pepper dots hurt compression).  The sprite
  atlas (`units`) is nearest-colour-quantised source frames shelf-packed
  with 3 px gutters.  Each `.txt` carries the transparent colour, every
  cell's name/coords/size, and reference swatches (a transparent-marker
  tile + one solid tile per palette colour used); the three map tilesets
  also tag each real tile `usage=plain` (a conversion-mode hook, see
  artlib).  OVERWRITES the committed tilesets — run only when the
  cartridge art changes, and pass `--only` to regenerate a subset and
  keep a hand-redrawn tileset (e.g. `--only terrain` when buildings.bmp
  carries hand edits).
- **art_bake.py** `[--cache-dir build] [--force]` — bakes the universal
  194-tile atlas from committed BMPs + `.txt` in `src/res/tiles/` (mtime-cached
  in `build/uni_tiles.cache`): `16,384 / 16,384 B` deduplicated Plane-0 halves
  for PPU `RAM0` gap2, `23,706 / 24,000 B` tiny-LZ Planes 1+2 streams for
  `WIN_TILE_BASE`, and `RES_OFF`/`TILE_P0_IDX`/`LAND_OF`.  Pixels must be
  machine palette colours or the transparent marker (off-palette = hard error).
- **artlib.py** — shared tile/atlas utilities: icon→landscape
  reader, slot-row → plane-byte encoder, tiny-LZ codec (`lz_compress` /
  `lz_decompress`, round-trip verified on every tile), and `.txt` atlas parser
  (`read_atlas_txt`).
- **sprite_gen.py** `--out-dir build [--bank0 0] [--force]` — compiles `src/res/tiles/units.bmp`
  + `units.txt` + local `src/res/art/sprites.txt` into the 6 merged
  `(pl_house, en_line)` sprite packs (`spr_p0 <= 4,720 w` PPU bank,
  `spr_cpu <= 12,800 B` gap2 `WIN_SPR_BASE`) with 5-direction symmetry and
  joint CPU+PPU H/V-flip deduplication.  Off-palette, non-marker pixels are a
  hard error.
- **mission_gen.py** — compiles all 27 cartridge missions (`SCENH001..009`,
  `SCENA001..009`, `SCENO001..009` + local `src/res/art/structanims.txt`) into
  `cpu_blob` + `spawn_bin` payloads and `mis_dir.bin`.
- **move_gen.py** — compact cartridge-faithful S3 movement tables
  (`MOV_UNIT` 27×8, `MOV_LAND` 15×8; words at even offsets).
- **combat_gen.py** — compact cartridge-faithful S4 combat tables
  (`CMB_UNIT` 27×12 incl. `+11 buildTime`, `CMB_STRUCT` 19×14, `LAY_CENTRE`,
  `FX_SEQ`; exports Python `LAY_DIM` for host models/tests).
- **savlink.py** `IN.obj OUT.sav [--stack ADDR]` — MACRO-11 OBJ → RT-11
  .SAV (single-`.ASECT` validation, TXT+RLD bounds & `T_ENDMOD` checks,
  displaced internal relocs, header words 40/42/50 + bitmap).  Lifted from
  darkroom.
- **rt11fs.py** `ls|get|put|rm|new` — RT-11 volume tool (lifted from
  darkroom); `Volume` class used by build_dune.py.  Boot/system files stay
  at their original blocks.
- **samples_tank.py** — shared sprite-quantisation and plane-splitting helper
  imported by `art_prebuild.py` and `sprite_gen.py`.

## Host models (verify cross-checks)

- **map_view.py** `[MAPNUM] [--out DIR]` — render a cartridge battlefield
  in the machine's exact 8-colour palette; its quantiser is what
  `make art` runs to GENERATE the committed tilesets.  Verify's host
  composite itself reads the committed tilesets, so a hand redraw moves
  the reference with the game.
- **s3_model.py** — S3 ground movement + path finder, frame by frame.
- **s4_model.py** — S4 combat: target choice, fire tests, bullet flight,
  explosions, damage/death.
- **s5_model.py** — S5 economy: harvest calls, refine sequence.
- **s6_model.py** — S6 production: build countdown, payments, onHold,
  manual-anchor placement or the cartridge ring scan, stamped `MAP_ICON`.
- **s7_model.py** — S7 AI order state machines (`Guard`, `AreaGuard`,
  `Ambush`, `Hunt`, retaliation).
- **s8_model.py** — S8 fog-of-war radius unveiling and structure rubble
  stamping.
- **hud_model.py** — S10 credits counter: the roll per pass, fixed points,
  low-credits warning state.

## Emulator control and verification

- **uknc_emu.py** `start|stop|boot-snap|cmd|status|regs|run|shot|ocr|bp` —
  persistent CLI & Python client (`UkncClient`) driving `bin/ukncbtl/uknc-emu`
  over `--control-sock` (works in both `--headless` and `--gui` modes), with
  auto-loaded `build/dune.lst` symbols and cached `tmp/dune_booted.uknc`
  instant boot snapshots.  See `docs/emulator.md`.
- **test_emu.py** — regression test suite for `uknc-emu` covering
  `--selftest`, CPU/PPU breakpoints, watchpoints, 256-entry history ring,
  trapbreak, state snapshots, `--no-ay` (`AY_FOUND==0`), colour PNG &
  KOI8-R OCR, control-socket daemon, MCP JSON-RPC stdio server, and
  SDL2+Dear ImGui GUI smoke test.
- **uknc_control.py** `boot|play|script|keys [--disk build/dune.dsk]
  [--wait N] [--shot PNG] [--stay-intro]` — legacy one-shot wrapper over
  `bin/ukncbtl/uknc-headless` (dismisses Boot Intro to Title by default;
  used by `make shot`).
- **verify_live.py** — `make verify`: runs `verify_build.py` and
  `verify_battle.py` side by side.
- **verify_battle.py** `[--build DIR]` — 37 battle-rule checks (23 parallel
  `--strict-hw` scenarios) on the real M5/M9 maps, each scenario in its own
  emulator; `--build` points it at another build tree.
- **verify_build.py** — the 114-check live battle & campaign
  suite (Front End, `RESTARTS`, input/orders, S3–S10 model cross-checks,
  M1/M2/Harkonnen M1/64×64 M9, M6–M7 mechanics, M5 3×AY WAV, gap2 dump,
  pixel snapshots A/B/C, and `>= 20 Hz` loop-rate gate).
- **symaddr.py** `SYM... | --json` — resolve engine symbols from
  `build/dune.lst` (labels + `NAME = value` assignments) for peeks.

## The emulator (bin/ukncbtl)

- **uknc-emu** — unified C++17 UKNC emulator & debugger built from
  `tools/uknc-emu/` on canonical `nzeemin/ukncbtl/emulator/emubase/` +
  runtime SDL2 (`dlopen`) + Dear ImGui.  Supports `--headless` (batch,
  REPL, `--control-sock` daemon), `--mcp` (JSON-RPC 2.0 stdio),
  `--gui --no-menu` (clean play window), `--gui --debugger` (menus,
  virtual UKNC keyboard, live CPU/PPU debugger UI), and `--selftest`.
  Full reference in `docs/emulator.md`.
- **uknc-headless** / **uknc-play** — backward-compatible symlinks to
  `uknc-emu` (`argv[0]` dispatch).