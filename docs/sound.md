# Sound: the Aberrant 3×AY module

The **Aberrant** sound module puts **three AY-3-8912** chips on the PPU bus at
`@#177360` (AY1), `@#177362` (AY2), and `@#177364` (AY3), mixed **ABC stereo**
(each chip's A→L, C→R, B→center).  A **word write latches a register number;
a byte write sends data** to it (11 registers per chip, `1.7734 MHz` clock).
The module is **optional**: `AY_DETECT` in `src/ppu.mac` probes each chip
under a PPU trap-4 bus-timeout guard at boot, records the count (`0`, `1`, or
`3`) in `AY_FOUND`, and mutes all responding chips at boot and on STOP exit.
On a machine without the module (`AY_FOUND == 0`), `PP_V100` skips all AY
writes and the game runs silently without bus errors.

## Architecture (M5 PPU-resident 4-song driver)

All 3×AY music and SFX sequencing runs **on the PPU** at 50 Hz inside
`PP_V100` (`PP_SND_TICK` in `src/ppu.mac`), reading directly from local PPU
RAM so the CPU 50 Hz ISR (`src/sync.mac`) does zero audio work and `DUNE.SAV`
carries zero music/SFX data:

- **PPU bank sound regions** (inside the `13.0 KB` PPU bank `OV_BANK_W = 6638.` words, after the `4,720`-word sprite P0 region and before the `112`-word `PF_SCR_DST = 5456.` pathfinder/minimap scratch, `1,040`-word tile-P0 cache at `TC_DST = 5568.`, and `30`-word `PP_VOICES` at `6608.`):
  - `SND_STAT_DST = 4720.` (`178` words / `356 B` total: `288 B` static `snd_static.bin` [270 B tables/scripts + 18 B `PSH_*` shadow tables] + `36 B` `PP_AY_SH` AY register shadow at `+288` + `30 B` `PP_SFX_CH` runtime AY3 SFX channel state at `+324` + `2 B` pad), uploaded once at boot by `ov_boot.bin` (`OVB_BOOT`) — holds the 12-word octave-1 period table (`AY_OCT1` at `1,773,400 Hz`), 16 melodic low-noise envelope profiles (`SND_PROFS`: quiet crisp snares vol `8/5/3` with AY2 noise period `5`, melodic pitched toms with `flags=0`, subtle kick vol `10`), and all 12 AY3 SFX scripts (`SFX_OFF`, `SFX_DATA`; CPU holds `SFX_CH_CPU`).
  - `SND_SONG_DST = 4898.` (`558` words / `1,116 B` cap): the active streamed song binary (`song_*.bin`), streamed screen-to-screen from `DK:DUNE.DAT` through `P0_STAGE` by `SONG_LOAD` / `SONG_PRELOAD` in `src/sound.mac`.
- **Four disk-streamed Mega Drive Dune II songs** (extracted from `orig/dune2.gen` via `sega_driver.py` into `src/res/music/{title,brief,lego,virgin}.txt` and compiled by `tools/sound_gen.py`, tuned for richer 6-voice melodic playback and minimal noise):
  1. **`SONG_TITLE = 0`** (*Chosen Destiny*, Game Song 9 — `song_title.bin`, `796 B`, tempo `143`, `20` bars, 0% noise, 6-voice shimmer): Title, House Select, Options, and Password screens.
  2. **`SONG_BRIEF = 1`** (*Command Post*, Game Song 3 — `song_brief.bin`, `944 B`, tempo `187`, `28` bars): Mentat Briefing and Campaign Map screens.
  3. **`SONG_BATTLE = 2`** (*The Lego Tune*, Game Song 4 — `song_battle.bin`, `1,092 B`, tempo `204`, `32` bars): in-battle soundtrack (replays resume from PPU RAM with zero disk I/O).
  4. **`SONG_VIRGIN = 3`** (*Virgin Intro*, Front Bank Song 0 — `song_virgin.bin`, `1,086 B`, tempo `204`, `24` bars): Virgin Interactive & Westwood Studios opening screen.
- **6-voice music layout on AY1 (`177360`) + AY2 (`177362`)**:
  - Exact cartridge tempo per song via fractional phase accumulator (`PP_TEMPO/256` ticks per 50 Hz frame, 3 ticks/step, 32 steps/bar, variable `PP_NBARS` loop).
  - ABC stereo channels: AY1 A (L) v0, AY1 B (C) v2 bass, AY1 C (R) v1 (with 2-step auto-echo bar support); AY2 A (L) v4 lead, AY2 B (C) v3 drums (pitch-dropping kick/tom + AY2 noise snare), AY2 C (R) v5 (with 3-step auto-echo bar support).
- **3 independent SFX channels on AY3 (`177364`)**: SFX never interrupt music voices.
  - Ch A (L): UI & campaign cues (`SFX_CLICK`, `SFX_SELECT`, `SFX_ERROR`, `SFX_PLACE`, `SFX_VICTORY`, `SFX_DEFEAT`)
  - Ch B (C): heavy weapons & hazards (`SFX_CANNON`, `SFX_EXPLODE`, `SFX_WORM`)
  - Ch C (R): light/special weapons (`SFX_RIFLE`, `SFX_ROCKET`, `SFX_SONIC`)
- **CPU↔PPU mailbox** (`src/gamevars.mac` + `src/sound.mac`, ~150 B of CPU code):
  - `FE_OPT_SND` / `FE_OPT_MUS`: live Options ON/OFF toggles read every 50 Hz tick by the PPU.
  - `PP_MUS_CMD`: `0` = run, `1` = parse uploaded song header & start from bar 0, `2` = pause & mute (`MUSIC_PAUSE` + `AY_IO_ARM` in `RT_READ_TO` use a synchronous `RT_IOBUSY = 2 -> 1` handshake with `PP_V100`/`PP_IO_MUTE` to hardware-mute all three chips AY1+AY2+AY3, clear `PP_SFX_Q`/`PP_SFX_CH`, and zero `SND_VOL1..3` before any `.READW`, so floppy loads never leave stuck music or SFX notes), `3` = true resume (`MUSIC_RESUME`, continues from exact paused bar/step across paused-UI overlay swaps).
  - `PP_SFX_Q[0..2]`: lock-free 3-slot trigger queue (`sfx_id + 1`); `SFX_PLAY` writes a single word, `PP_SND_TICK` consumes and clears it back to `0`.
  - PPU publishes `SND_BAR`, `SND_STEP`, `SND_TEMPO`, `SND_VOL1..3` to CPU RAM every tick for verification.

## Traps
- **AY clock**: real Aberrant hardware and Tang FPGA run at `1,773,400 Hz`
  (`tools/sound_gen.py --clock 1773400`, default).  UKNCBTL's built-in
  `CSoundAY` uses a fixed `STEP=2` divider (~705.6 kHz effective), so pitches
  sound ~1.3 octaves lower in UKNCBTL than on real hardware.
- **Word write = register select, byte write = data** — swapping them silences
  the chip.
- **An absent module is a bus timeout, not zero** — probe under trap-4, never
  assume presence.
