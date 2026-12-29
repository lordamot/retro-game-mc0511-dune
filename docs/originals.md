# Originals and data provenance

This port does not re-extract the cartridge.  The faithful Mega Drive Dune II
port `../retro-game-zxevo-dune` already did, byte-exact, and its extracted
resources are the source here.  `orig/` is reference material and never
edited; tools read it and the copied resources, and write machine data into
`build/`.

## The cartridge
- `../retro-game-zxevo-dune/orig/dune2.gen` — the Mega Drive ROM (reference).
- `../retro-game-zxevo-dune/orig/sega/` — the complete deconstruction:
  `spec/S1-S10` (behaviour specs, every claim cites a 68000 address, checked
  in the emulator), `res/data` (maps, missions, units, buildings, houses,
  actions, EMC functions), `res/text/strings.txt` (all 6558 strings with
  addresses), `res/art` (decompressed sprites/tiles/pictures, palettes),
  `res/sound` (driver command sequences, every song's notes, instruments,
  DAC samples), `res/names` (907 named routines), `rom.map`, `regions.txt`,
  `res/trace.txt` (runtime ground truth).  The rebuild is SHA-256 byte-exact.

## Cartridge-faithful resources (copied here as source, in `src/res/`)
From `../retro-game-zxevo-dune/src/res/`:
- `data/units.txt` (27 types, $06BC00), `structures.txt` (19, $06AFA6),
  `houses.txt` (6, $06C750), `landscape.txt` (15, $06CCAA), `actions.txt`
  (14 orders, $06CEF4), `tables.txt` (constants incl. `icon_landscape` 360).
  Format: `table NAME / rom $addr / count / size / field $OFF TYPE NAME` +
  records; types b/w/l/pos/str/ref/chr, **little-endian**; round-trip proven
  byte-exact by `port_data.py check`.
- `data/maps/map01–27.txt` — 27 battlefields, `scale 32`, one byte/square =
  ground icon, 32×32 rows top-first (of the 64×64 array, rows/cols 16–47).
- `data/missions/SCEN{A,H,O}001–009.txt` — 27 missions, tagged records
  (BASIC/MAP/HOUSE/CHOAM/TEAM/UNIT/GEN/STRUCT/REINF/END); encode back to the
  cartridge stream exactly.
- `data/scripts/{unit,team,build}.emc` — EMC AI bytecode disassembled
  (S7 is the VM reference); reassembles byte-exact.
- `data/text/` — briefings (111 mentat texts), ui, passwords (29), ranks (9),
  credits, charset, music_test, sound_test, score_houses.  (`port.txt` there
  is ZX-port-added, not cartridge.)
- `art/` — `icons.png` (360 map icons, 32×32), `sprites/` (5 house-palette
  sheets), `ui/` (Title/Virgin/Mentat/Campaign PNGs), fonts; RGBA in the Mega Drive's
  own colours (`v*255//7`), alpha 0 = transparent.  (The 6-script Tutorial Demo
  follows the cartridge's `ui_tutorial` sequences using our own committed
  `src/res/tiles/{terrain,buildings,units}.bmp` and `font8.txt` via
  `tools/tut_gen.py`.)  Re-quantised to the UKNC
  palette by `tools/art_prebuild.py` (tiles → the editable BMP
  tilesets) / `tools/sprite_gen.py` (sprites).
- Sound note data: `orig/sega/res/sound/music.txt` etc. for the M5 AY
  transcription.  (The ZX `src/res/prebuilt/*.mod` are General Sound-specific
  renderings — reusable as note/sample data, not as UKNC audio.)

## Platform layer (lifted, not cartridge)
From `../mc0511-dune-demo`: the boot loader, PPU program + co-renderer,
scrolling canvas, keyboard, AY driver, text renderer, RNG, sync, and the
toolchain frontends.  These descend from the OpenIT/OPEN60 MC0511 lineage and
are verified against UKNCBTL.  `src/res/font/font8.txt` is the port's 8×8
ASCII/Cyrillic font asset; `src/res/music/{title,brief,lego,virgin}.txt` hold
the cartridge-extracted AY transcriptions.

## Hardware truth
From `../tang-uknc/.claude/docs/{platform,video,soft}.md` and the RTL: the
register maps, video timing, the Aberrant module, the clocks.  Read-only.

## Credits and licences

*Dune II - The Battle for Arrakis* is Westwood Studios', published by
Virgin Interactive, 1992-1994.  The MS0511 (UKNC) hardware implementation
is `../tang-uknc` (Alexey Gurov).  The platform layer is
`../mc0511-dune-demo`.  The methodology and cartridge data are
`../retro-game-zxevo-dune`.  The assembler is **macro11** (Richard
Krehbiel / shattered).  The emulator is **UKNCBTL** (nzeemin, LGPL).
This repository is a port and a preservation effort; its own code is MIT
(`LICENSE`).
