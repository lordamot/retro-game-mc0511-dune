# Dune II: The Battle for Arrakis — МС0511 (УКНЦ)

A native **MACRO-11** port of Sega Mega Drive **Dune II: The Battle for Arrakis** for the Soviet **Elektronika MS 0511 (UKNC)** — a dual PDP-11-compatible computer (К1801ВМ2 CPU + PPU, 56 KB flat CPU RAM, 32 KB PPU RAM, 8-colour planar video) with optional **Aberrant 3×AY-3-8912** stereo sound.

Everything — all **27 campaign missions** (Atreides, Ordos, and Harkonnen × Missions 1–9), all **27 cartridge Mentat briefings**, true **64×64 maps**, full tech tree, native AI, and three disk-streamed Frank Klepacki Mega Drive songs (***Chosen Destiny***, ***Command Post***, ***The Lego Tune***) + 3-channel SFX running on the PPU — boots and runs from a **single 800 KB RT-11 floppy image** (`build/dune.dsk`).

| Title Screen | House Select | Mentat Briefing |
|---|---|---|
| ![Title](samples/fe-01-title.png) | ![House Select](samples/fe-02-house.png) | ![Mentat Briefing](samples/fe-03-brief.png) |

| Mission 1 Battlefield | Playfield Build Modal | Mission 9 (64×64) |
|---|---|---|
| ![Battlefield](samples/battle-01.png) | ![Build Modal](samples/battle-04-modal.png) | ![Mission 9 64x64](samples/battle-05-m9-64x64.png) |

## Features

- **Full 27-Mission Campaign**: House Atreides, House Ordos, and House Harkonnen across Missions 1–9 (32×32 for M1–M2, true 64×64 for M3–M9), streamed on demand from `DK:DUNE.DAT` on a standard RT-11 volume (`DUNE.SAV` + `DUNE.DAT`).
- **Front End Overlay**: Title screen with cartridge logo, Arrakis planet, and version string (baked from `VERSION`), House Select with house introductions and confirmation, Mentat Briefings + Advice for all 27 missions, Campaign Map, Options (Music/Sounds toggles, live **COLOR: GRB / RGB** palette switch, **Redefine Keys** for all 8 controls synced live to the PPU, and live Aberrant `3XAY / 1XAY / NONE` hardware readout), and 10-letter Password Entry supporting all 29 cartridge passwords (including `SPLURGEOLA`).
- **CPU+PPU 8-Colour Co-Renderer**: 320×256 scrolling battlefield (`PF_STRIDE = 44.`, hardware line-table ring scrolling, off-screen double-buffered `TRY_HSHIFT` with zero flicker) + 32-line status bar + bottom-right 64×64 solid 7-colour tactical radar. All 196 universal tiles load once at boot into hardware video gap2 (`16 KB` tile plane-0 in PPU `RAM0`, `23.2 KB` / `23,754 B` tiny-LZ plane-1+2 streams in Planes 1+2); active mission sprites live in gap2 + a `12.9 KB` PPU bank with 5-dir symmetry and joint CPU+PPU H/V-flip deduplication. All active battle logic and the Build/Factory/CHOAM modal are 100% resident (zero mid-battle disk I/O).
- **Faithful Cartridge Rules (S1–S10)**:
  - **Movement & Pathfinding (S3)**: terrain speeds, hull turning, obstacle contour routing, long-range (>16 square) re-planning.
  - **Combat (S4)**: 256-direction aiming, explosions with falloff, Gun & Rocket Turret auto-fire, Sandworm predator hunting and swallowing ground units on sand/spice.
  - **Economy (S5)**: spice harvesting with 3-frame dust animation, square depletion, Carryall delivery & automatic spice↔Refinery ferrying, multi-Refinery parking with visible docked Harvester, Spice Blooms, power balance & 900-tick `POWER_TO_HEALTH` decay.
  - **Production (S6)**: scrollable centered playfield modal (`>6` ConYard items), multi-builder status bar, live hover health readout (`NAME HP/MAX`) on status bar row 2, 32-bit prerequisites, full M1–M9 tech tree (including Concrete `Slab` from Mission 1, `HeavyFactory`, `HiTech`, `Repair`, `Palace`, `Wall`, `Turret`, `RTurret`), per-cell yellow/red placement cursor enforcing terrain, overlap, Slab-on-Slab rejection, and base/Slab connectivity.
  - **AI, Fog & Campaign Finish (S7–S10)**: compiled native MACRO-11 AI (`Guard`, `AreaGuard`, `Ambush`, `Hunt`, retaliation, enemy factory production, timed `REINF` waves), permanent tile-granular fog-of-war, 2×2/3×2 structure rubble, rolling credits counter + low-credits warning blink, and Victory/Defeat modals with next-mission passwords and the cartridge 9-step Rank ladder (`SAND SNAKE` → `RULER OF ARRAKIS`).
- **PPU-Resident Aberrant 3×AY Stereo Sound**: probes `@#177360`, `@#177362`, `@#177364` under a PPU trap-4 guard (runs silent safely when absent). The entire 50 Hz sequencer and data live in PPU RAM (0 bytes of song/SFX data in CPU RAM); AY1+AY2 stream 3 Mega Drive Dune II songs screen-to-screen from disk (*Chosen Destiny* on Title/Menus, *Command Post* on Mentat Briefing/Campaign, *The Lego Tune* in Battle) in ABC stereo at real `1.7734 MHz` pitch, while AY3 drives 3 independent SFX channels so weapons, explosions, Sandworms, and UI cues never cut music voices.

## Quick Start

Nothing needs to be installed globally; the repository builds its own `macro11` assembler and headless/SDL2 UKNC emulator into `bin/`.

```bash
make toolchain   # build bin/macro11 and bin/ukncbtl (uknc-headless + uknc-play)
make build       # assemble & pack build/dune.dsk (800 KB RT-11 floppy)
make run         # boot and play in SDL2 window (uknc-play)
make test        # run all static 27-mission invariants + emulator tests + 103 live checks (118 total)
make verify      # run the 103-check headless emulator verification suite
make shot        # boot headless to the Title screen -> tmp/run-title.png
```

### Real Hardware / Tang Nano UKNC

Copy `build/dune.dsk` onto your SD card or Gotek floppy image (`FDD0:`), reset the UKNC, and select floppy boot (`1` + `ENTER`). RT-11 auto-starts `R DUNE`; pressing `STOP` cleanly mutes the AY chips, restores vectors/video, and returns to the RT-11 monitor.

## Controls

| Action | UKNC Key | `uknc-play` (PC Keyboard) |
|---|---|---|
| Move cursor / menu | Arrows (`↑ ↓ ← →`) | Arrow keys |
| **A** — Select / Order / Open Build Menu / Place / Confirm | `ФИКС` (or `ВВОД` in menus) | `Space` or `Left Ctrl` (`Enter` in menus) |
| **B** — Cancel / Deselect / Close Menu / Back | `АР2` | `Tab` |
| **C** — Fast scroll (hold) | `доп. ВВОД` | `Right Ctrl` or `Numpad Enter` |
| **Pause** — In-game Pause text modal (Resume / Music / Sounds / Quit) | `ВВОД` | `Enter` |
| Exit to RT-11 monitor | `СТОП` | `Esc` |

All 8 gameplay keys (except `СТОП`) can be rebound live in **Options → Redefine Keys**.

## Documentation

- [docs/ram.md](docs/ram.md) — authoritative CPU, plane-space, PPU, and disk memory map
- [docs/overlays.md](docs/overlays.md) — disk-streamed overlay slots and entry vectors
- [docs/port.md](docs/port.md) — memory budget, disk layout, record formats, module order
- [docs/platform.md](docs/platform.md) — UKNC (МС0511) CPU/PPU architecture and hardware maps
- [docs/graphics.md](docs/graphics.md) — 3-plane co-renderer, line-table ring scrolling, gap2 atlas
- [docs/sound.md](docs/sound.md) — Aberrant 3×AY music & SFX architecture
- [docs/gamedesign.md](docs/gamedesign.md) — cartridge fidelity and documented adaptations
- [docs/build.md](docs/build.md) — build pipeline and editable BMP tilesets
- [docs/keyboard.md](docs/keyboard.md) — PPU keyboard matrix and scancode chain
- [docs/tools.md](docs/tools.md) — build/art/sound/verification CLI reference
- [docs/progress.md](docs/progress.md) — current state, RAM budget, and verification summary
