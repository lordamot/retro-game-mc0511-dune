# RAM map: where every byte lives

All addresses are OCTAL (the machine's radix); sizes are decimal bytes
unless marked otherwise.  Verified against `build/dune.lst` (symbol
addresses) and live headless boots (`make test`); access paths follow the
emulator's memory model (`Memory.cpp`) and real MS-0511 / Tang FPGA hardware
(`../tang-uknc/tang/src/ppu.v`).  This document is the single authoritative
byte and address map for the port.

The УКНЦ has three address spaces.  The game's picture is formed from the
middle one, written by both processors through two different windows.

```
        CPU (central processor)                       PPU (peripheral processor)
  ┌───────────────────────────────┐            ┌───────────────────────────────┐
  │ CPU RAM, 56 KB                │            │ PPU RAM, 32 KB                │
  │ 000000-0157777                │            │ 000000-0077777                │
  │                               │            │                               │
  │ RT-11 stack (96w), resident   │            │ firmware + vectors, video     │
  │ engine, P0_STAGE object pool, │            │ line table, 13.0 KB PPU bank  │
  │ BATTLE_ARENA (64x64 map +     │            │ (sprites, sound, 16-entry     │
  │ overlays), tables, font/text  │            │ tile cache), 7.3 KB PPU program │
  └───────────────────────────────┘            └───────────────────────────────┘
        │                                            │
        │ @#176640 latch + @#176642 data             │ @#177010 latch, @#177012
        │ word = plane1[V] | plane2[V]<<8            │ (plane 0) / @#177014
        │ (planes 1+2 only)                          │ (planes 1+2), graphics
        ▼                                            │ unit @#177016/24/26
  ┌─────────────────────────────────────────────┐    │ (plane 0) + RAM0 writes
  │ PLANE SPACE, 64 KB  (video byte address V)  │◄───┘
  │                                             │
  │ display reads plane0[V] + plane1[V] +       │
  │ plane2[V] per byte -> 3-bit index -> 8-slot │
  │ YRGB palette -> 320x288 screen (mode 27)    │
  │                                             │
  │ 000000-067777  CPU RAM mirror (p1+p2)       │
  │ 070000-077777  gap1: firmware garbage       │
  │ 100000-125777  scrolling canvas (44 B/row)  │
  │ 126000-132777  64-line HUD & 64x64 radar    │
  │ 133040-177777  gap2: universal tiles,       │
  │                active sprites & minimap     │
  └─────────────────────────────────────────────┘
```

The CPU can never touch PPU RAM directly, and the PPU reaches CPU RAM only
through its `@#177010/@#177014` window.  Plane 0 is PPU-owned; the CPU's
window writes Planes 1+2.  The two processors paint tiles and sprites from
opposite sides (see `graphics.md`).

## CPU RAM (56 KB, 000000–0157777)

Flat, no paging.  RT-11 SJ loads `DUNE.SAV` (**80 blocks**, truncated at
`RT_BOOT_END = 117734₈`, `HI = 117733₈` — well below `130320₈..131704₈` on
HDD systems that boot with `SET USR NOSWAP` + `SET SL ON` / `SET AC ON`) at
`001000₈` (`RT_ENTRY`).  `RT_ENTRY` clears `CONFG2` `EXNSWP`, requests
`.SETTO #PROG_TOP` (`136000₈`, leaving `16 B` free above `PP_START = 135760₈`
plus `366 B` extra RT-11 user-RAM margin on `RT11BASE.DSK`), and if the first
`.SETTO` falls short (resident `USR`), automatically clears `CONFIG`
`USRNOSWP`, unlocks `USR` (`.UNLOC`), and retries `.SETTO #PROG_TOP` so
`DUNE.SAV` + `DUNE.DAT` run out of the box when copied onto any RT-11SJ HDD.

```
000000-000777   vector page & RT-11 user stack (512 B)
                RT-11/monitor vectors (@#4 TRAP4_ERROR, @#100 INTERR_MAIN
                hooked during gameplay and restored on STOP exit).
                SP stays at RT-11's standard 96-word stack (RT_OLDSP =
                001000, growing down through 000776..000500; peak measured
                33/96 words on HDD WD.SYS, 0 B of DUNE.SAV above 001000).

001000-001447   rt11.mac - RT-11 disk I/O & exit (RT_ENTRY jumps to RT_BOOT)
                RT_LOAD_SPAN whole-block .READW transfers (saving/restoring
                @#4 and @#100 + synchronous AY mute & RT_IOBUSY=1 for
                floppy/HDD/CF/SD driver passthrough), RT_EXIT clean return.

001450-014667   core platform & co-renderer (5,776 B)
                main.mac (boot, overlay loaders, BATTLE_LOOP, BS_TAB, mouse
                camera/cursor/radar click-to-jump), input.mac, sound.mac (CPU
                mailbox/streamer), rnd.mac, sync.mac (INTERR_MAIN, TRAP4_ERROR,
                VSYNC), ppucomm.mac (K2/K1/SEND_PP_R0, PP_BUSY), render.mac
                (co-renderer, LZ_UNPACK_WIN, TRY_HSHIFT, deferred HS_YPART,
                DIRTY_MAX=5, TILE_SCRATCH, TCACHE, SPR_MSCRATCH).

014670-025203   P0_STAGE = object pool (4,300 B) - DUAL USE
                Boot / Front End: streams assets from DUNE.DAT (8-block
                4,096 B chunks at boot/mission load) and holds the 512 B
                active Mentat briefing text (FE_BRIEF_BUF) and BANK_STREAM's
                1,536 B staging chunk at +0, plus the 2,560 B fe_data.bin
                (logo/planet/intro/stars/key-table/password tables) at +1,536 = 017670..024667
                (204 B free under the 2,764 B cap through 025203).
                Battle (cleared by ov_mis.bin on mission start):
                  UNITS     014670   36 x 56 B = 2,016 B  (nibble-packed U_ROUTE, byte U_GOALX/Y)
                  STRUCTS   020630   73 x 22 B = 1,606 B  (full cartridge 73-struct cap; byte S_UPG/STATE/FLAGS2/OBJTYPE/BCREM)
                  HOUSES    023736    6 x 18 B =   108 B
                  FX_POOL + SCORE/KILLED counters =  58 B
                  MAP_FOG   024204   64x64 bits  =   512 B
                  Total = 4,300 B exact (intra-tick CB_VARS alias TILE_SCRATCH+28..83;
                  phase-disjoint PROGBUF aliases TILE_SCRATCH+80..99).

025204-025207   POOL_BASE (025204) + FE_DATA_DST (025206) - runtime words
                for modules emitted before the forward EQU chain.

025210-115251   resident battle engine + gamevars (~28.0 KB / 28,706 B)
                objects, fog, mission, sprites, move, path, economy,
                carryall, combat, ai, production, hud (incl. XOR Plane-1 HUD/
                radar mouse crosshair HCUR_DRAW/HCUR_ERASE), menu (resident
                modal helpers; UI, FACT_ITEM_OK, MENU_BASE_CNT & MENU_ITEM_CNT
                live in paused 3-blk RAM0-cached overlay ov_menu.bin), minimap,
                gamevars (COLORWORD1-4, TILESET/CLR/OVU blocks,
                TQ_N/TQUEUE [TQ_MAX=6], PP_KEYS_EDGE/PP_KEYS_DATA/PP_KEYCODE/
                PP_VSYNC_READY, PP_MOU_X/Y, MOU_X/Y, HCUR_X/Y, FE_OPT_MOU, sound
                mailbox PP_MUS_CMD/PP_SFX_Q, pathfinder/minimap mailboxes,
                MIS_CPU_BLK/W/MIS_OVL_BLK, LAST_SPR_PACK, RESTARTS/TRAP_PC/FRAME_CNT).

115252-117165   static font, strings, text & arena constants (972 B)
                  115252  SFX_CH_CPU (12 B, sound_gen channel table)
                  115266  FONT8 (472 B, ASCII 32..90)
                  116224  strings.mac (298 B, 41 strings)
                  116672  text.mac (172 B, TEXT_OUT at 116724)
                  117146  arena.mac constants (16 B: SONG_BLKS/SONG_WS)

117166-117733   rt11boot.mac (358 B, one-shot startup, over SPR_POOL)
                RT_BOOT: automatic USR/EXIT swap + .SETTO #PROG_TOP,
                DK:DUNE.DAT open with SY:DUNE.DAT fallback, safe .DSTAT /
                .FETCH at PROG_TOP when handler fits <= USRLOC (RMON+266),
                and initial PPU bank allocation; gone once MAIN_START loads
                the first overlay.
                --- End of DUNE.SAV on disk (80 blocks, HI = 117733₈) ---

117166-132673   BATTLE_ARENA (5,958 B, uninitialized BSS) - DUAL USE
                Battle layout (OVL_SLOT shared per sprite pack; mission tail
                MIS_SPN_BLK..MAP_ICON loaded per mission):
                  117166-122165  SPR_POOL..READY_DESC (exact 1,536 B / 3 blk
                                 after 5-dir + V-flip sprite symmetry:
                                 SPR_POOL 826 B, worst pack 81 x 10 = 810 B;
                                 + TILE_P0_IDX 194 B + CUR/KNOB/PLACE/HARV/
                                 READY_DESC + constant battle tables SIN_Q,
                                 PAL_CD, PAL_WPN, DH_OFFS, REV4, REV4_HI,
                                 150 B; shared slot for paused/init overlays
                                 ov_mis, ov_end [2 blk], ov_menu [RAM0])
                  122166-122673  MIS_SPN_BLK..MIS_BSTAMP (326 B mission meta)
                  122674-132673  MAP_ICON (4,096 B, fixed 64-stride grid)
                Boot / Front End / Tutorial:
                  Boot stages ppu.bin (7,540 B), ov_boot.bin (490 B), and
                  ov_intro.bin (2,336 B) here.
                  Front End overlays BATTLE_ARENA + TILES_UNI + move + cmb
                  (7,546 B span) with frontend.bin (6,602 / 6,656 B, 13 blocks,
                  54 B free); fe_data.bin (2,560 B) streams separately into
                  P0_STAGE+1536.
                  Tutorial loads ov_tut.bin (1,500 / 1,536 B, 3 blocks) at +0..1535 and
                  the active segment LZ stream (<= 4,557 / 5,120 B) at +1536..FE_OVL_END.

132674-135757   CPU tables + runtime scratch (1,588 B streamed from DUNE.DAT)
                  TILES_UNI (608 B: RES_OFF 388 B, tile constants 26 B
                  MIS_NTILES..MIS_CY_IC, LAND_OF 194 B), MOV_UNIT (27x8 = 216 B) + MOV_LAND (15x8 =
                  120 B), CMB_UNIT (27x12 = 324 B, incl. buildTime at +11) + CMB_STRUCT (19x14 =
                  266 B) + FX/layout tables (total cmb.bin = 644 B).
                (Restored from DUNE.DAT by ov_boot.bin on mission launch.)

135760          FE_OVL_END / PP_START — end of runtime working RAM (48,112 B,
                16 B free under PROG_TOP = 136000₈).
                ppu.mac (7,540 B) is extracted into DUNE.DAT blocks 0..14;
                DUNE.SAV itself is truncated earlier at RT_BOOT_END (80 blk).

136000-157777   RT-11 monitor + scratch (~9 KB) — UNUSABLE.
                (Probed .SETTO grant on RT11BASE.DSK is 136556; keeping
                PROG_TOP = 136000 preserves 366 B extra RT-11 headroom.)

160000-177777   CPU I/O (1 KB pages alias on adr[9:1]):
                176640/2  plane 1+2 window (address latch / data word)
                176664/6  channel K1 (CPU -> PPU command byte)
                176674/6  channel K2 (CPU <-> PPU memory/FDD service)
                177560/2  terminal CSR/RBUF
```

## Plane space (64 KB, video byte addresses)

The display walks a linked list of per-line descriptors (the **line table**
in PPU RAM) and reads `plane0[V]`, `plane1[V]`, `plane2[V]` → 3-bit colour
index → 8-slot YRGB palette.  `PF_STRIDE = 44.` bytes (11 tiles = 352 px,
with 4 bytes = 32 px horizontal slack and 256-line 8-tile-row power-of-2
vertical ring) plus a fixed 64-line bottom HUD (`BAR_BASE = 126000₈`, housing
status/credits/3 builder slots on cols `0..31` and the `64×64` tactical radar
at `MM_VRAM = 126040₈`, cols `32..39`) keeps the active display compact
(`VRAM_END = 133000₈`, 64 B below gap2 `WIN_TILE_BASE`) and opens **37,824 B** of clean gap2
on Planes 1+2 and **18,400 B** of clean gap2 on Plane 0 (`RAM0`, `133040..176777₈`):

```
000000-067777   CPU RAM mirror (planes 1+2 only; window word V = CPU 2V).
070000-077777   gap1 (4,096 B) — firmware garbage, rewritten at runtime. UNUSABLE.
100000-125777   scrolling playfield canvas (PF_BASE, 256 x 44 = 11,264 B, 8-row ring).
126000-132777   fixed bottom HUD (BAR_BASE, 64 x 40 = 2,560 B: cols 0..31 status/build,
                cols 32..39 MM_VRAM = 126040 fixed 64x64 tactical radar).
                VRAM_END = 133000 (CLS_320 clears PF_BASE..VRAM_END only; 64 B guard).

133040-177777   gap2 (clean, verified zero across boot & gameplay):
  Planes 1+2 (CPU @#176640/2 window, 37,824 B total):
    133040-162377  WIN_TILE_BASE (24,000 B cap; 23,706 B used)
                   Universal 194-tile atlas optimal-DP tiny-LZ p1+p2 streams
                   (tile 0 fog skipped; uploaded once at boot by ov_boot.bin
                   in 8-block chunks; 294 B free).
    162400-176777  WIN_SPR_BASE (12,800 B cap; 12,058..12,650 B used)
                   Active mission's shared sprite pack CPU bytes (6 merged packs,
                   fetched into TILE_SCRATCH + 128 B SPR_MSCRATCH).
    177000-177777  WIN_MM_BASE (1,024 B)
                   Minimap terrain colour cache (rebuilt on mission load /
                   bloom / structure stamp; read by PPU COMMAND_15).

  Plane 0 (PPU RAM0, strictly below PPU I/O page 177000):
    133040-173037  P0_TILE_BASE (16,384 B = 128 tiles; 64 B guard above VRAM_END)
                   128 unique universal tile Plane-0 halves (128 x 128 B),
                   uploaded once at boot via @#177010/@#177012 and fetched
                   on demand into the 16-entry low-RAM PPU tile cache.
    173040-176037  P0_OVU_BASE (1,536 B cap / 1,494 B used; 480 B below 177000)
                   Boot-cached ov_menu.bin (unified Structure / Build /
                   Factory / CHOAM modal + FACT_ITEM_OK + MENU_BASE/ITEM_CNT),
                   swapped in-place with BATTLE_ARENA[0..1535] via PPU
                   COMMAND_16 (~4 ms, 0 floppy reads, 0 music pause).
```

Plane 0 has two halves: low 32 KB (`000000–077777₈`) is executable PPU RAM
(firmware, line table, bank, program); high 32 KB (`100000–177777₈`) is
video/gap2 `RAM0` (direct writes to blocks 0–1 under atomic
`BIC #377,R0 / BIS #60,R0 / MOV R0,@#177054` — clearing ROM0 bit 0 and
cartridge bits 1–3 while preserving timer bits 8–9 — and **reads strictly via
`@#177010/@#177012`** for real MS-0511 / Tang FPGA hardware compatibility).

## PPU RAM (32 KB, 000000–077777)

The CPU allocates the bank and program block via K2 request `1` (`K2WAIT`)
and uploads the program via K2 request `20` (`K2SEND`) + starts it via `30`.

```
000000-023657   PPU firmware, vectors (@#100 PP_V100, @#300 PP_KEYB,
                @#330 K1_PP), video line table (~0.9 KB), stack/workspace.

PPU bank        OV_BANK_W = 6,638 words (13,276 B = 13.0 KB):
  words    0..4719  (4,720 w)  Active mission sprite P0 halves (3,440..4,554 w
                               across all 6 merged sprite packs, with joint
                               CPU+PPU H/V-flip dedup in SPRPASS_FL and
                               independent unflipped P0 dedup).
  words 4720..4897  (  178 w)  SND_STAT_DST (356 B total: 288 B snd_static.bin
                               [252/270 B 1.7734 MHz pitch table, 16 melodic
                               low-noise envelopes, 12 AY3 SFX scripts + 18 B
                               PSH_* lookup tables @ +270] + 36 B PP_AY_SH
                               shadow regs @ +288 + 30 B PP_SFX_CH @ +324 + 2 B pad).
  words 4898..5455  (  558 w)  SND_SONG_DST (1,116 B cap): active streamed
                               song (title 796 B / brief 944 B / battle
                               1,092 B / virgin 1,086 B).
  words 5456..5567  (  112 w)  PF_SCR_DST (224 B): COMMAND_14/15 scratch
                               block (PPF_BLK + 32 B ROM tables copied once
                               at boot; freed 224 B from ppu.bin).
  words 5568..6607  (1,040 w)  TC_DST: 16-entry direct-mapped low-RAM tile-P0
                               cache (16 x 64 w = 1,024 w + 16-word tags).
  words 6608..6637  (   30 w)  PP_VOI_BASE: 60 B runtime 6-voice music state
                               (PP_VOICES, 6 x 10 B; moved out of ppu.bin).

PPU program     ppu.bin: 7,540 / 7,546 B (6 B free, 15 blocks in DUNE.DAT).
                Contains single-write double-BTO-safe AY_DETECT, 3xAY 50 Hz
                sequencer (PP_SND_TICK) + synchronous pre-load PP_IO_MUTE,
                dynamic keymap (PP_KMAP/PP_KSYNC) + raw-key sync (PK_RAW) +
                lossless press-edge latch (PK_LATCH -> PP_KEYS_EDGE), 50 Hz
                Trap-4-guarded Kakave+ mouse poller (PP_MOU_POLL @#177400),
                periodic 64-word IRQ yields in COMMAND_7, ring-wrapping
                COMMAND_12, P0_BAND_CPY, COMMAND_13 (cached tiles + SPRPASS/
                SPRPASS_FL), COMMAND_14 (S3 obstacle pathfinder with preloaded
                PFB_ML terrain-first check, Brent cycle detection, 32-step side /
                64-step total budget, CW branch-and-bound prune + 64-word
                PFB_OCC cap), COMMAND_15 (fixed-HUD dirty-row + bulk-read
                MAP_ICON row + byte-span 3-plane tactical radar), COMMAND_16
                (in-place BATTLE_ARENA <-> RAM0 ov_menu swap via 177010/12/14),
                atomic @#332=340 K1 masking with 50 Hz V100 dropped-K1 recovery,
                top-strip 175700..177777 clear on COMMAND_1 exit, and
                transparent K1/V100 .READW driver passthrough.

Free PPU RAM    ~1.8 KB free in the K2 allocator on floppy (~1.3 KB with
                WDR.SAV on HDD; total game allocation 13,276 + 7,540 =
                20,816 B = 20.3 KB).
```

## Disk image (`build/dune.dsk`, 800 KB RT-11 floppy)

| File | Blocks | Bytes | Contents |
|---|---:|---:|---|
| RT-11 system | 262 | 134,144 | `RT11SJ.SYS`, `SWAP.SYS`, `STARTS.COM` (`USR SWAP` / `EXIT SWAP` / `R DUNE`) |
| `DUNE.SAV` | 80 | 40,960 | Resident engine (`001000..117733₈`, truncated at `RT_BOOT_END` for HDD `SET USR NOSWAP` + `SET SL ON` compatibility; runtime BSS extends to `PP_START = 135760₈`, `16 B` free under `136000₈`) |
| `DUNE.DAT` | 892 | 456,704 | Phase-clustered Boot+Intro -> Front End -> Battle -> Tutorial payload: `ppu.bin` (15), `ov_boot.bin` (1), universal tile atlas (79 + 4 CPU tabs), sound static + 4 songs (11), boot-cached `ov_menu.bin` (3), `ov_intro.bin` (5), `frontend.bin` (13), `fe_data.bin` (5), 27 briefings (27), 8-colour Virgin/Mentat/Campaign art (48), `mis_dir.bin` (1), 6 merged sprite packs (each incl. deduplicated 3-blk `OVL_SLOT`), 27 mission `(cpu_tail + spawn_bin)` payloads, battle-centered `ov_mis.bin` (3) / `ov_end.bin` (2), and Tutorial Demo `ov_tut.bin` (3) + `tut_data.bin` (99) (`366` blocks free on floppy) |

## Headroom summary

| Region | Used / Cap | Free | Guarded by |
|---|---:|---:|---|
| `DUNE.SAV` file (`RT_BOOT_END`) | `40,960 / 45,056 B` (`80 / 88 blk`, `117734 / 130000₈`) | **4,096 B** under HDD ceiling | `build_dune.py`, `test_all.py` |
| CPU runtime RAM (`PP_START`) | `48,112 / 48,128 B` (`135760 / 136000₈`) | **16 B** | `build_dune.py`, `test_all.py` |
| PPU program (`ppu.bin`) | `7,540 / 7,546 B` | **6 B** | `build_dune.py`, `test_all.py` |
| PPU bank (`OV_BANK_W`) | `6,638 w` (`13.0 KB`) | ~1.8 KB K2 free (~1.3 KB w/ WDR) | `build_dune.py`, `test_all.py` |
| `ov_intro.bin` | `2,336 / 2,560 B` | **224 B** | `build_dune.py`, `test_all.py` |
| `frontend.bin` | `6,602 / 6,656 B` | **54 B** (13 blk) | `build_dune.py`, `test_all.py` |
| `fe_data.bin` (`P0_STAGE+1536`) | `2,560 / 2,764 B` | **204 B** | `build_dune.py` |
| `ov_tut.bin` | `1,500 / 1,536 B` | **36 B** (3 blk) | `build_dune.py`, `test_all.py` |
| `ov_boot.bin` | `490 / 512 B` | **22 B** | `build_dune.py`, `test_all.py` |
| `ov_mis.bin` | `1,212 / 1,536 B` | **324 B** | `build_dune.py`, `test_all.py` |
| `ov_end.bin` | `1,008 / 1,024 B` | **16 B** (2 blk) | `build_dune.py`, `test_all.py` |
| `ov_menu.bin` (`RAM0` cached) | `1,494 / 1,536 B` | **42 B** | `build_dune.py`, `test_all.py` |
| `SPR_POOL` (worst packs `(0,3)`/`(1,3)`/`(2,1)`) | `810 / 826 B` | **16 B** | `sprite_gen.py`, `build_dune.py`, `test_all.py` |
| Gap2 `WIN_TILE_BASE` | `23,706 / 24,000 B` | **294 B** | `art_bake.py`, `test_all.py` |
| Gap2 `WIN_SPR_BASE` | `<= 12,650 / 12,800 B` | **>= 150 B** | `sprite_gen.py`, `test_all.py` |
| RAM0 `P0_TILE_BASE + P0_OVU_BASE` | `16,384 + 1,536 / 18,400 B` | **480 B** below `177000₈` | `build_dune.py`, `test_all.py` |
| RT-11 stack | peak `33 / 96` words | **63 words** | `verify_build.py` |

## Cross-references

- `overlays.md` — overlay entry vectors, slot sharing, and zero mid-battle disk I/O.
- `platform.md` — hardware registers, I/O maps, and plane-space probes.
- `graphics.md` — co-renderer, line-table ring scrolling, and tile cache.
- `sound.md` — Aberrant 3×AY PPU bank layout and streamed songs.
- `src/defs.mac`, `src/objects.mac`, `build/dune.lst` — live symbols.
