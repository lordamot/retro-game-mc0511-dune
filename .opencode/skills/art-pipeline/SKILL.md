---
name: Cartridge Art Pipeline
description: Adding or changing any cartridge-derived graphics - map tiles, structure icons (structicons), unit sprites, cursors, front-end pictures - through the generators (art_prebuild.py, art_bake.py, artlib.py, sprite_gen.py, map_view.py): the editable BMP tilesets in src/res/tiles (the hand-editable pixel source for map tiles and sprites), the universal gap2 tiny-LZ tile atlas & RAM0 plane-0 split, the DUNE.DAT block layout, post-link packing, the family-coherent palette quantisation, and the verify hooks that gate art changes. Use it whenever art, tiles, sprites or icons are involved, even for "just add one sprite".
---

# Cartridge art pipeline

Map-tile art has an editable middle layer: `art_prebuild.py` (`make art`)
quantises the cartridge PNGs into committed 24-bit BMP tilesets under
`src/res/tiles/` (terrain / buildings / other + paired `.txt`), and those
BMPs - not the cartridge - are the pixel source `art_bake.py` bakes at
build time.  So a tile tweak is: open the BMP, paint a pixel (within the
8-colour palette or the transparent marker), `make build`.  Regenerate
the BMPs from the cartridge (`make art`) only when the cartridge art
itself changes - that overwrites hand edits.  Sprite art goes through the
same atlas: `art_prebuild.py` packs the cartridge sprite sheets into
`units.bmp` and `sprite_gen.py` bakes that atlas (the cartridge
`sprites.txt` still supplies the structural anchors).  Everything ends up
as raw binaries, which macro11 reserves space for and `build_dune.py`
injects post-link.  The chain and its invariants:

```
        make art (art_prebuild.py)            cartridge data tables
cartridge PNGs + sprite sheets                       |
        |                                      data_gen / move_gen /
        v                                      combat_gen / mission_gen
src/res/tiles/*.bmp + .txt                           |
(committed, HAND-EDITABLE: terrain/buildings/        |
 other tiles + units sprite frames)                  |
        |                                      build/*.mac
   make build:                                 (compact tables)
   art_bake.py          sprite_gen.py                 |
   (tiles + structicons)  (units.bmp +               |
                           sprites.txt anchors)      |
        |                    |                       |
   tiles.bin,            sprites.bin +               |
   tiles_win.bin         descriptor tables +         |
        |               sprite_sections.json         |
        +-------------------+------------------------+
                            |
         macro11 assembles (data stays BINARY + .BLKB reservations -
         large inline .WORD/.BYTE lists make macro11 pass-loop for minutes)
                            |
         build_dune.py injects binaries at file offset = symbol address
         (SAV image base 0; descriptor tables up to SPR_END; leftover
         bytes = build error)  and computes the DUNE.DAT layout
```

## The generators

- **`tools/art_prebuild.py`** (`make art`, the pre-build step) -
  cartridge PNG + sprite sheets → the editable BMP tilesets
  `src/res/tiles/{terrain,buildings,other,units}.bmp` + paired `.txt`.
  Tiles sit in fixed 32×32 cells (38 px grid, 3 px black frame); the
  sprite atlas `units` shelf-packs variable-size SOURCE frames (3 px
  gutters) - one cell per frame sprite_gen consumes (a unit facing on a
  house palette line, or a fixed-sheet bullet/explosion/cursor).  The
  `.txt` carries the transparent colour and every cell's name (tile:
  cartridge icon number or `fog`; sprite: frame id or `<id>@<line>`),
  coords and size, plus reference swatches (a transparent-marker tile +
  one solid tile per palette colour used).  The three map tilesets tag
  each real tile `usage=plain` - a conversion-mode hook (units omit it).
  Tile quantise is
  FAMILY-COHERENT, not nearest-mean: warm colours (R>B) dither only
  within yellow/olive/red/maroon, neutrals within grey/white/black -
  otherwise rock grey lands in sand.  A colour within `SOLID_CUTOFF`
  (9000) of a slot snaps solid (no dither) and a 3x3 majority vote
  (`map_view.majority`) drops the cartridge's isolated texture dots -
  both make the art tiny-LZ-friendly (sub-byte dither and salt-and-pepper
  dots hurt compression).  Sprites are nearest-colour.  The machine palette is the
  emulator's `g_colors` (a channel is 128 without the bright bit, 255
  with it).  Cartridge alpha-0 pixels become the marker colour.  The
  sprite frame list comes from `sprite_gen.needed_frames()` (cannot
  drift).  OVERWRITES the tilesets - run only when the cartridge art
  changes, and pass `--only terrain` to keep a hand-redrawn tileset.
- **`tools/art_bake.py`** (build time) - BMP tilesets + `.txt` →
  universal 194-tile atlas (`build/uni_tiles.cache`): deduplicated
  Plane-0 halves (`16,384 B` for PPU `RAM0` `P0_TILE_BASE`), optimal-DP
  tiny-LZ Planes 1+2 streams (`tiles_win.bin`, `23,706 / 24,000 B` for
  Planes 1+2 `WIN_TILE_BASE`), and CPU lookup tables (`RES_OFF`,
  `TILE_P0_IDX`, `LAND_OF`).  Pixel rule: every
  pixel must be a machine palette colour (exact match -> that slot) or
  the tileset's transparent marker (-> slot 0); anything else is a hard
  error naming the tile and pixel.
- **`tools/artlib.py`** - shared structure + encoding: the inventory /
  icon→landscape table reader, the slot-row → plane-byte encoder, the
  tiny-LZ codec (`lz_compress`/`lz_decompress`, round-trip verified on
  every tile at bake time), and the atlas `.txt` format parser
  (`read_atlas_txt`, shared by art_bake and sprite_gen).
  The parser also validates the per-tile `usage=<opt>` keyword against
  `USAGE_OPTIONS` (today just `plain` = baked straight to plane data).
- **`tools/sprite_gen.py`** - masked sprites.  The pixel source is the
  committed atlas `src/res/tiles/units.bmp` + `units.txt` (the quantised
  source frames art_prebuild packed); it rebuilds each frame as RGBA
  (marker → alpha 0, palette colour → alpha 255), so `sprite_planes`'
  `st.nearest` is idempotent and the output is byte-identical to reading
  the cartridge PNGs.  An off-palette, non-marker pixel is a hard error.
  The cartridge `sprites.txt` is still read for the structural anchors
  (dx, dy).  Emits CPU mask/data halves + PPU plane-0 halves + descriptor
  tables (`SPR_POOL`/`CUR_DESC`/`FX_DESC`, `NPOOL`, `SPR_END` tail
  marker) + `sprite_sections.json`.  `UNIT_DEFS` picks each type's
  frames: 8-direction units take 8 consecutive frames, 16-direction
  units (e.g. Trike) take every second frame (dirs 0,2,...14).  Mask
  words are `(mw, mw)` - the high byte is never 0.  Quantise against
  `map_view.PAL` (the `samples_tank.PAL` route swaps slots 3/7 - tank
  shadows came out blue).  `needed_frames()` is the canonical frame list
  art_prebuild packs.
- **`tools/map_view.py`** - the host reference: renders a cartridge
  battlefield in the machine's exact palette; its quantiser GENERATES the
  committed tilesets (`make art`).  Verify's host composite composes the
  committed tilesets themselves (terrain + buildings cells, marker =
  black), so a hand redraw moves the reference with the game instead of
  desyncing the snapshots.  Its `PAL` IS the reference the machine must
  match.

## Tile residency: universal gap2 atlas

- All 194 universal tiles live in gap2 (0 bytes of CPU RAM): Planes 1+2
  optimal-DP tiny-LZ streams sit in `WIN_TILE_BASE` (`133040–162377₈`,
  `24,000 B` cap), unpacked on demand into `TILE_SCRATCH` by `LZ_UNPACK_WIN`
  (skipped when `TCACHE` hits, with a fast-path for Fog tile 0).
- All 128 deduplicated Plane-0 tile halves sit expanded in PPU `RAM0` gap2
  (`P0_TILE_BASE = 133040–173037₈`, `16,384 B`) and are cached into a
  16-entry low-RAM PPU cache (`TC_DST = 5568.`) on demand by `TC_LOAD` via
  `@#177010/@#177012` (never direct reads from `100000..176777₈` on real
  MS-0511 hardware).
- A window word read/write at the `@#176640` latch V is `plane1[V] |
  plane2[V]<<8`, and the latch holds ONE address (no auto-increment):
  `WIN_TILE_BASE` unpacks sequentially to `TILE_SCRATCH` first, then blits
  to `PF_BASE`.
- Sprite Plane-0 halves sit expanded in the PPU bank (`OV_BANK_W = 6638.`
  words, `4,720 w` sprite P0 cap); sprite CPU mask/data halves sit in gap2
  `WIN_SPR_BASE` (`162400–176777₈`, `12,800 B`).  See `docs/ram.md` and
  `docs/overlays.md` for the complete `DUNE.DAT` layout.

## Palette rules

- Nibbles are YRGB but the wire is GRB: `PALWORD1/2` carry R<->G
  PRE-SWAPPED nibbles so the displayed colour matches `map_view.PAL`.
  Changing the palette means swapping bit2<->bit1 of each nibble (slots
  with R==G are unchanged).
- Even slots (0,2,4,6) are CPU-drawable (planes 1+2 only); odd slots need
  the PPU plane-0 pass.  Text/HUD live on even slots.
- House colours are the reserved palette slots 3 (`PAL_HOUSE`) / 7
  (`PAL_DARK`).  Re-loading them per battle from the chosen houses (one
  sprite sheet for every house) is planned for the campaign front end, NOT
  current - M1 runs one fixed palette; `sprite_gen` bakes a sheet per house
  (`HOUSE_SLOT` picks the sheet).
- The tileset transparent marker (default `ff00ff`) must stay OUT of the
  machine palette, or a real colour becomes ambiguous with it.

## Verifying an art change

- The standing gates: the gap2 dump vs `tiles_win.bin` (byte-exact, a
  permanent verify check) and the pixel snapshots A/B/C vs the host
  composite.  The composite composes the committed tilesets, so a
  hand-drawn redraw moves the reference with the game - no re-baselining;
  what the snapshots catch is renderer/ghost bugs, not the art itself.
  A hand-edited BMP goes through the same gates as regenerated art.
- `map_view.py [MAPNUM]` gives the host-side picture to compare against.
- `peekw 0 <bank>` reads the PPU bank back to confirm an upload landed.
- Labels: put a label and its `.BLKB` on ONE line (symaddr misses a
  label on its own line before `.BLKB`); a label on a no-op `.EVEN` gets
  no listing address at all - use a value assignment (`SPR_END =
  FX_DESC+42.`).

## Pointers

- `docs/tools.md` - every generator's CLI.
- `docs/build.md` - "Art sources: the editable tilesets".
- `docs/graphics.md` - planes, the co-renderer, the canvas.
- AGENTS.md traps - macro11 pass-loops, PPU bank sizing, the window
  latch, GRB, symaddr label placement.
- `game-slice` skill - when the art arrives with a rule slice.
