# Graphics: the planes, the co-renderer, the scrolling canvas

How this port forms a picture on the УКНЦ.  Hardware background (three
planes, YRGB palette, per-line control words) is in `platform.md`.  The
machinery is lifted from `../mc0511-dune-demo` (`src/render.mac`,
`src/ppu.mac`, `src/ppucomm.mac`) and adapted here to 32 px cartridge
tiles, the battle renderer and the co-rendered sprites.

## Eight colours, drawn by two processors

Every pixel is three bits, one from each plane, indexing an 8-slot palette
of YRGB nibbles.  The split of labour is fixed by the hardware:

- the **CPU** owns planes 1 and 2 via the `@#176640` (address) /
  `@#176642` (data word) window — a word write puts its low byte in plane 1
  and its high byte in plane 2 at the same address, covering 8 pixels;
- **plane 0** is PPU RAM.  The PPU writes `PF_BASE` (`100000..125777₈`) and the
  fixed HUD (`126000..132777₈`) via direct `RAM0` writes to blocks 0–1 under
  atomic `MOV @#177054,R0 / MOV R0,MAPSAV / BIC #377,R0 / BIS #60,R0 / MOV
  R0,@#177054` (clearing ROM0 bit 0 and cartridge bits 1–3 while preserving
  timer bits 8–9), while **all `RAM0` reads above `100000₈`** (tile-P0 cache
  misses from `P0_TILE_BASE = 133040..173037₈`, `ov_menu` swaps from
  `P0_OVU_BASE = 173040..176037₈`, and sprite RMW background reads from
  `PF_BASE`) go through the official hardware byte port `@#177010` /
  `@#177012` — real MS-0511 / Tang FPGA hardware hardwires direct reads from
  `120000..176777₈` to PPU ROM regardless of `177054`.  A 16-entry
  direct-mapped tile-P0 cache in low PPU RAM (`TC_DST = 5568.` in the PPU
  bank, `< 100000₈`) keeps cached tile
  blits at full word-move speed (`MOV (R1)+,(R2)+`) and fog (`slot 0`) clears
  directly via `CLR (R2)+`.  Full-screen clears use the graphics unit
  (`@#177010`/`177016`/`177024`/`177026`, mask bit SET = skip plane).

A pixel's three planes are the three bits of its slot index (plane 2 = bit
2, plane 1 = bit 1, plane 0 = bit 0 - see `artlib.plane_bytes`).  The CPU's
window reaches planes 1+2 only, so it can never set bit 0: it produces the
**even** slots (0,2,4,6) alone, and the PPU's plane-0 pass adds the odd
ones (1,3,5,7).  Both processors paint the same tile at the same time -
this is a per-*pixel* constraint, so any tile or sprite mixing even and odd
colours needs both sides.

The palette (`src/defs.mac`, `PALWORD1/2`).  Nibbles are YRGB (bit3 bright,
bit2 R, bit1 G, bit0 B), but the physical UKNC connector is **GRB**: the
emulator (`tools/uknc-emu/palette.h`, GRB by default, `--palette rgb`
to override) swaps R<->G on output.  The nibbles below carry R<->G
**pre-swapped** (slots 4/7 = 0xA/0x2, not 0xC/0x4) so the displayed colour
is the intended one and matches `map_view.PAL` (the host cross-check
reference).

| slot | nibble | colour | drawn by | used for |
|---|---|---|---|---|
| 0 | 0x0 | black | either | fog, outlines |
| 1 | 0x6 | olive | PPU | sand base, dune shadow |
| 2 | 0xE | yellow | CPU | sand highlight, text |
| 3 | 0x9 | blue | PPU | player house colour |
| 4 | 0xA | red | CPU | spice, damage, alerts |
| 5 | 0x7 | grey | PPU | rock, building metal |
| 6 | 0xF | white | CPU | text, UI, highlights |
| 7 | 0x2 | maroon | PPU | rock shadow, enemy house |

Sand is an ordered (Bayer) dither of olive under yellow, spice red under
olive — how an eight-colour machine gets a desert out of four hues.

**GRB / RGB wiring switch.**  `PALWORD1` (`117140₈`: black, olive, yellow,
blue) is R↔G symmetric and identical in both modes.  `COLORWORD2` and
`COLORWORD4` boot to `PALWORD2 = 027572₈` (GRB hardware wiring default: slots
4/7 = `0xA`/`0x2`) and can be switched live in **Options → `COLOR: GRB / RGB`**
to `PALWORD2_RGB = 047574₈` (RGB wiring: slots 4/7 = `0xC`/`0x4`), pushed
immediately via `SET_COLORS` (`COMMAND_4`) and preserved across all Front End
screens and Battles.  Per-house sprite colour sheets are baked into the 6
merged `(pl_house, en_line)` sprite packs (`make build`, nearest-colour
quantised in `tools/art_prebuild.py`).

## Scrolling is free: the canvas and the line table

The display walks a list of per-line descriptors, each carrying that line's
start address.  A scroll is a table edit, not a blit:

```
PF_BASE   = 0100000        playfield canvas base (video address space)
PF_STRIDE = 44 bytes       352 px wide (11 tiles), of which 40 bytes (320 px) show
PF_ROWS   = 256 lines      8 tile rows (power of 2), used as a RING
BAR_BASE  = PF_BASE+PF_SIZE   fixed 64-line bottom HUD (40 B/row: status + 64x64 radar)
```

- **8-px-stepped scroll**: both `CAM_X` and `CAM_Y` snap to 8-px multiples
  (`CUR_SPD = 8` normal / `24` fast with `C` held).
- **Horizontally** the viewport slides over 4 bytes of slack (`PF_SLACK = 4`,
  1 full tile = 32 px) in 8-px steps by adding a byte offset to every
  playfield line address.  Crossing a 32-px tile boundary runs `TRY_HSHIFT`
  (`src/render.mac`): each 32-line visible band is double-buffered into the
  off-screen 8th ring row (`RING_OFF`/`RING_Y`), copying its 40 visible bytes
  in Planes 1+2 (4× unrolled on CPU via `SPR_MSCRATCH`, keeping `TCACHE` warm)
  **in parallel** with
  PPU `P0_BAND_CPY` copying 32×40 Plane-0 bytes via `@#177010/@#177012` (so
  all sprites, owner knobs, and the cursor keep 100% of their Plane-0 pixels
  intact across every band swap), drawing only the 1 new edge tile, and then
  atomically swapping that band's 32 line-table pointers in PPU `COMMAND_12`
  (bit 15 of `CLR_Y` selects ring-wrapping band-adjust mode).  Because every
  band is completed completely off-screen with all 3 planes intact before its
  line-table pointers switch, crossing a 32-px boundary (including into Fog of
  War) has **zero visual back-kick**, **zero wrong-position double-draw flash**,
  and **zero sprite/knob Plane-0 flicker**; large jumps fall back to `RECENTRE`
  + `VIEW_FILL`.
- **Vertically** the 256 canvas lines are an 8-row power-of-2 ring: map row R
  lands on canvas row `R & 7` (avoiding `DIV`), so the row leaving the top is
  the slot the row entering the bottom needs.  Vertical scroll is unlimited
  in 8-px steps and repaints only newly exposed tile rows.

Full scroll updates rewrite the line table via PPU `COMMAND_12`; band-adjust
updates individual tile bands synchronously during `TRY_HSHIFT`.  The engine
does not page-flip: sprites composite over the background in one pass so
nothing blinks.

## Drawing a tile

A tile is drawn by BOTH processors: `DRAW_TILE` writes planes 1+2
immediately and appends `(video address, p0 index)` to `TQUEUE`; one PPU
command 13 (`TQ_SEND`) then paints plane 0 for the whole queue **while the CPU
runs the game**.  The 128 deduplicated plane-0 halves are uploaded once at boot
by `ov_boot.mac` (`OVB_BOOT` -> `P0_STREAM` via `COMMAND_7`) into PPU `RAM0`
(`P0_TILE_BASE = 133040..173037₈`) and fetched on demand through
`@#177010/@#177012` into the 16-entry expanded low-RAM cache (`TC_DST = 5568.`),
so command 13 blits cached tiles straight without decompressing.
`VIEW_UPDATE` keeps the painted rectangle current and fills only
the difference, so a one-tile scroll costs one row/column, not a
screenful.

Tiles are **32 px cells** matching the cartridge's 32×32 map icons; the
viewport is 10×7 cells (320×224) + a fixed 64-line bottom HUD (320×64:
status/credits/3 builder slots on the left 256×64, `64×64` tactical radar at
`MM_VRAM = BAR_BASE + 32` on the right).

**Universal gap2 tile atlas (RAM-unlock).**  All 194 universal tiles (shared
across all 27 missions) live in undisplayed video gap2 above the HUD
(`PF_STRIDE = 44.` -> `VRAM_END = 133000₈`, 64 B below `133040₈`), taking
**0 bytes** of CPU RAM for tile bitmaps:
- Planes 1+2 (`WIN_TILE_BASE = 133040..162377₈`, `24,000 B` cap): tiny-LZ
  compressed streams (`23,706 B`, indexed by `RES_OFF` in `TILES_UNI`).
  Non-player `GEN` Slab/Wall pseudo-icons (`1126`/`1034`) occupy two alias
  universal slots sharing the base art/landscape with icons `126`/`34`, so
  `CHECK_TOUCH` can let only player-own slabs/walls extend connectivity.
  `DRAW_TILE` unpacks into a 256 B `TILE_SCRATCH` via `LZ_UNPACK_WIN` (skipped
  when `TCACHE` already holds that tile, with a zero-unpack fast path for Fog
  tile 0) and blits directly to `PF_BASE`.
- Plane 0 (`P0_TILE_BASE = 133040..173037₈` in PPU `RAM0`, `16,384 B` = 128-tile cap): all
  128 unique Plane-0 halves (`16,384 B`, indexed by `TILE_P0_IDX`), uploaded
  once at boot and fetched on demand via `@#177010/@#177012` into a 16-entry
  direct-mapped cache in low PPU RAM (`TC_DST = 5568.` in the PPU bank),
  followed by boot-cached `ov_menu.bin` at `P0_OVU_BASE = 173040..176037₈`.
- Active mission sprites (`spr_cpu` <= `12,800 B`) stream into Planes 1+2
  `WIN_SPR_BASE = 162400..176777₈`; their Plane-0 halves (`spr_p0` <= `4,720 w`)
  stream into the start of the PPU bank with joint CPU+PPU H/V-flip
  deduplication (`SPRPASS_FL`).  `WIN_MM_BASE = 177000..177777₈` (`1,024 B`)
  caches minimap terrain colours for PPU `COMMAND_15`.  See `ram.md`.

## Text

The 8×8 text renderer (`src/text.mac`: `FONT8` ASCII `32..90` = 59 glyphs /
`472 B`, bit 0 = leftmost pixel, `TEXT_ON_MAP`/`TEXT_ON_BAR`/`TEXT_AT`/
`TEXT_ERASE`/`NUM_STR`, even-slot `TXT_SAND`/`TXT_RED`/`TXT_WHITE`) is
resident and shared by the Front End overlay (`src/frontend.mac`), centered
playfield modals (build menu, pause menu, victory/defeat), and the 64-line
bottom HUD (rolling credits, power readout, up to 3 simultaneous builder
progress slots, and row-2 hover health).

## Rules a renderer change must respect

- Anything that moves marks the tiles it leaves dirty; the renderer
  repaints them and puts sprites back on top — nothing is "erased", nothing
  blinks.
- The frame order is fixed: `VIEW_UPDATE` pipelines terrain tiles
  (`TQ_BEGIN`/`TQ_SEND`), waits (`TQ_BEGIN` -> `PP_WAIT`), draws CPU
  markers/sprites + flushes their Plane-0 entries via `TQ_SEND`, then applies
  `SCROLL_SET` and async `MM_FRAME`.  The `AGENTS.md` traps carry the details.
- A masked sprite blit is read-modify-write: repair the FULL old footprint
  (every cell it touched), not just the anchor cell.
- A tile draw zeroes the PPU background registers first; a sprite pass
  leaves the real screen in them (the classic sprite-trail bug).
