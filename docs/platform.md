# The machine: МС0511 (УКНЦ)

The **УКНЦ / Электроника МС-0511** (1987) is a two-processor
PDP-11-compatible machine.  Both processors are **К1801ВМ2** cores.  The
hardware truth here is read from `../tang-uknc` (the FPGA reimplementation,
`.claude/docs/platform.md` and `video.md`) and the proven platform layer in
`../mc0511-dune-demo`; where the FPGA's clocks differ from the real machine
both are given.

## The two processors

| | central processor (CPU) | peripheral processor (PPU) |
|---|---|---|
| clock | **8 MHz real / ≈4.18 MHz on the Tang FPGA** | 6.25 MHz real / ≈3.13 MHz FPGA |
| RAM | **56 KB**, `000000–0157777` octal, flat (no paging) | **32 KB** own, `000000–0077777` |
| job | the user program (the game) | screen plane 0, keyboard, floppy, AY, timer |

The PPU owns every peripheral.  The CPU reaches none directly: it talks to
the PPU over the **КР1801ВП1-120 channel** and reaches video planes 1+2
through a two-register window.  **The PPU boots the CPU** (it releases
DCLO via `R177716`).

## CPU address space

```
000000–0157777   RAM (56 KB), flat
0160000–0177777   I/O (decoded on adr[9:1] alone — 1 KB pages alias)
```

| address | role |
|---|---|
| `0176640` | video/RAM address latch (planes 1+2 window) |
| `0176642` | data word: low byte → plane 1, high byte → plane 2, 8 pixels |
| `0176664/6` | channel K1 status / data (CPU→PPU command byte) |
| `0176674/6` | channel K2 status / data (CPU↔PPU memory service) |
| `0177560` | keyboard interrupt disable (CPU side) |

The CPU's I/O decode is ten bits wide, so `0176640`, `0160640`, `0177640`
all hit the same register.

### Plane-space map: what is actually free

The full map of all three address spaces - CPU RAM, this plane space and
PPU RAM, with every game region and the free space - is `ram.md`.

CPU byte address A maps to plane byte A/2 (plane 1 low, plane 2 high), and
the `@#176640` latch addresses plane bytes directly: a window word at V is
`plane1[V] | plane2[V]<<8` — the same word format `tiles.bin` stores.  The
whole 64 KB plane space, mapped (probed empirically on the emulator):

```
000000–067777₈  CPU RAM mirror (planes 1+2, bytes 0–28671; CPU byte A ↔ plane A/2)
070000–077777₈  gap1 (window): firmware garbage from the boot phase,
                rewritten during gameplay — unusable.
100000–125777₈  scrolling playfield canvas (PF_BASE, 256 × 44 = 11,264 B)
126000–132777₈  status bar + bottom-right 64×64 radar (BAR_BASE, 64 × 40 = 2,560 B;
                VRAM_END = 133000₈)
133040–177777₈  gap2: verified ZERO after bare boot AND during gameplay — the
                only clean free video RAM in the machine:
                  Planes 1+2 (37,824 B): WIN_TILE_BASE (133040–162377₈,
                    24,000 B), WIN_SPR_BASE (162400–176777₈, 12,800 B),
                    WIN_MM_BASE (177000–177777₈, 1,024 B).
                  Plane 0 / RAM0 (18,400 B span, below PPU I/O 177000₈):
                    P0_TILE_BASE (133040–173037₈, 16,384 B, 128 unique tile P0 halves),
                    P0_OVU_BASE (173040–176037₈, 1,536 B, boot-cached ov_menu.bin).
above the RT-11 grant (136556₈): monitor scratch, ~3.4 KB rewritten during
                gameplay — unusable.  Raising .SETTO is a dead end.
```

`CLS_320` clears `PF_BASE..VRAM_END` (`100000..133000₈`), so gap2 survives
every screen clear.  Full region breakdown is in `ram.md`.

## PPU address space (the devices the PPU program drives)

```
000000–0077777   PPU RAM (32 KB)
0100000–0117777   overlay window (ROM / RAM / cartridge via R177054)
0120000–0176777   ROM
0177000–0177777   I/O
```

| address | role |
|---|---|
| `0177010` | video/RAM address latch |
| `0177012/14` | byte / word data at that address |
| `0177016` | plane select / colour (3 bits) |
| `0177020/22` | colour register low / high (background for drawing) |
| `0177024` | read: fetch plane data into 177020/22 |
| `0177026` | plane mask for readback/write (**bit SET = skip plane; 6 = plane 0 only**) |
| `0177054` | mapping / control (bit 9 gates the CPU timer) |
| `0177702` | keyboard scan code (bit 7 = release) |
| `0177710/12/14` | timer control / reload / count |
| `0177716` | system: bit 7 beeper, bit 4 HALT, bit 5 DCLO |
| `0177360/2/4` | **Aberrant AY1/AY2/AY3** (word write = latch reg no., byte write = data) |
| `0177372` | Covox DAC (not used by this port) |

## Video

**320×288**, mode word **27** (8 pixels/byte, 40 visible bytes/line; 640
mode = 7).  **Three bitplanes → 8 colours** from an 8-slot **YRGB** palette
(4 bits/entry: bright + R,G,B).  The display walks a **linked list of
per-line control words**, each carrying that line's start address, mode and
palette tag — so **scrolling and page-flip are table edits, not pixel
copies**; hardware can in principle swap palettes per line.  This port uses **one fixed 8-slot palette** loaded via `SET_COLORS`
(`COMMAND_4`): `COLORWORD2`/`COLORWORD4` boot to `PALWORD2` (`027572₈`, GRB
hardware wiring) and can be switched live in Options (`COLOR: GRB / RGB`) to
`PALWORD2_RGB` (`047574₈`).  The slot table and the CPU/PPU split of it are
in `graphics.md`.

- The **CPU** writes planes 1+2 via `@#176640/176642` (one word = 8 pixels
  on both planes).  It can only produce EVEN palette slots (0,2,4,6).
- **Plane 0** is PPU RAM; the **PPU** paints it with its graphics unit.
  Odd slots (1,3,5,7) need this pass.

See `graphics.md` for the co-renderer and the scrolling canvas.

## Sound: the Aberrant module

**Three AY-3-8912** chips at PPU `@#177360/2/4`, mixed **ABC stereo** (each
chip's A→L, C→R, B→both).  A word write latches a register number; a byte
write sends data.  11 registers/chip → 33 shadow registers.  **Optional**:
a chip that is off (OSD switch, or a real machine without the module) gives
a **bus timeout**, so software probes under a trap-4 handler and runs
silent if absent.  The beeper (`R177716` bit 7) is a fallback.  See
`sound.md`.

## Floppy

**819200 bytes = 80 tracks × 2 sides × 10 sectors × 512.**  The boot
firmware loads LBA 0: on this port's volume that is the standard RT-11
boot (RT11SJ.SYS, then STARTS.COM → `R DUNE`).  The volume is a copy of
`orig/RT11BASE.DSK` carrying `DUNE.SAV` + `DUNE.DAT`; runtime file reads
go through RT-11 itself (`.LOOKU`/`.READW` on DK:DUNE.DAT, the K2 FDD
service underneath: command 10, device 2, track/sector 1-based, side into
bit 7 of the drive number).

The ROM loader's boot menu is **interactive**: a bare power-up leaves the
CPU in the firmware's menu loop; `030` selects "1 - диск" and ENTER
(`153`) confirms — only then does the volume load.  Any boot script must
send both (see the AGENTS.md trap; `verify_build.py`'s preamble does).

## Keyboard

No matrix scan in the FPGA: USB HID → УКНЦ scan code on the MCU, the byte
arrives in `R177702`.  The PPU keyboard ISR maps scan codes to a bitmap
published in CPU RAM (`PP_KEYS_DATA`) plus the raw last code
(`PP_KEYCODE`); the CPU only reads them.  Default scan codes: UP 154, DOWN 134,
LEFT 116, RIGHT 133, ВВОД/Enter 153 (Pause), SPACE 113 (A), ФИКС 107 (B),
SHIFT 105 (C), СТОП 004 (Exit).  The full PC-key ↔ scancode ↔ bitmap-bit chain is in
`keyboard.md`.

## Timing

50 Hz EVNT on both processors.  The CPU vsync ISR (`INTERR_MAIN`) steps the
RNG; the PPU 50 Hz timer ISR (`PP_V100`) applies pending scrolls at the frame
boundary, publishes the keyboard, runs the entire 3×AY music + SFX sequencer
(`PP_SND_TICK`), and commits the AY registers.  The simulation runs at a
fixed rate decoupled from render (`BATTLE_SCHED`), so unit speeds never
depend on how heavy a frame was.
