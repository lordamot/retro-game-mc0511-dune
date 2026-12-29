#!/usr/bin/env python3
"""sound_gen.py - M5 PPU-resident 3xAY music & SFX compiler (4 cartridge songs).

Songs (extracted from ../retro-game-zxevo-dune/orig/dune2.gen via sega_driver.py
into self-contained scores under src/res/music/):
  0. title.txt  - Game Song 9  ("Chosen Destiny", 6 tracks, Title/House/Opt/PW)
  1. brief.txt  - Game Song 3  ("Command Post",   6 tracks, Mentat Briefing/Camp)
  2. lego.txt   - Game Song 4  ("The Lego Tune",  6 tracks, Battle)
  3. virgin.txt - Front Song 0 ("Virgin Intro",   6 tracks, Virgin/Westwood intro)

Tuned for 3xAY musicality (less noise, more notes):
  * Quiet, crisp snare envelopes (vol 8/5/3, AY2 noise period 5) instead of
    loud sustained white noise;
  * Melodic pitched toms/timpani (flags=0, no harsh pitch-drop sweeps) and
    tight subtle kick (vol 10);
  * Soft-release melodic instruments ring into their natural AY decay instead
    of hard-cutting on 1-step key-off events;
  * Chosen Destiny enriches silent voices v4/v5 with harmonized shimmer/echo
    so all 6 AY1+AY2 tone channels sing.

Binary outputs in --out-dir (streamed into PPU bank via DUNE.DAT):
  snd_static.bin (288 B = 144 w in 356 B PPU slot before PP_AY_SH @ +288 & PP_SFX_CH @ +324, PPU word 4720):
    +0   AY_OCT1    12 words (24 B)  octave-1 periods C-1..B-1 at 1,773,400 Hz
    +24  SND_PROFS  16 x 4 B (64 B)  (atk, sus, dec_mask, flags)
    +88  SFX_OFF    12 words (24 B)  byte offset into SFX_DATA per SFX ID
    +112 SFX_DATA   variable         4-byte segments <HBB (per, vf, ticks), 0xFFFF end
    +270 PSH_TABS   18 B             PPU AY register-offset & mixer bit tables

  song_<name>.bin (<= 1,116 B each, streamed on screen change to PPU bank word 4898):
    +0   tempo      word   cartridge music-clock step per 50 Hz frame
    +2   nbars      word   loop length in 32-step bars
    +4   ord_off    word   byte offset to ORDERS (6 x nbars bytes; 254 = auto-echo bar)
    +6   poff_off   word   byte offset to PAT_OFF (n_pat words)
    +8   pats_off   word   byte offset to PATS bytecodes:
                             0..63    : wait (b+1) steps (1 step = 3 music ticks)
                             64..135  : note (b-64) + wait 2 steps
                             136..207 : note (b-136) + wait 1 step
                             208      : note off + wait 1 step
                             209..224 : set profile (b-209), 0 steps
                             255      : end of 32-step pattern

  music.mac: CPU constants (SFX_*, SONG_*, static/song PPU offsets) + 12 B SFX_CH.
"""

import argparse
import struct
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MUSIC_DIR = REPO_ROOT / "src/res/music"
DEFAULT_CLOCK = 1773400

NOTE_BASE = 12   # C-1
NOTE_COUNT = 72  # C-1..B-6 (notes 12..83)
NAMES = ["C-", "C#", "D-", "D#", "E-", "F-", "F#", "G-", "G#", "A-", "A#", "B-"]

# PPU bank layout (within OV_BANK_W = 6638, TC_DST = 5568):
#   0..4719    : sprite P0 pack (max ~4554 w -> +166 w+ margin)
#   4720..4897 : snd_static.bin (144 w = 288 B: <=270 B tables + 18 B PSH_* @ +270)
#                + 36 B PP_AY_SH (@ +288) + 30 B PP_SFX_CH (@ +324) + 2 B pad
#   4898..5455 : active song    (558 w = 1,116 B; max 1,092 B)
#   5456..5567 : PPF_BLK scratch(112 w = 224 B; COMMAND_14/15 scratch in bank!)
#   5568..6607 : TC_DST tile-P0 cache (1,040 w)
#   6608..6637 : PP_VOICES (30 w = 60 B)
SND_STAT_DST = 4720
SND_SONG_DST = 4898
PF_SCR_DST   = 5456
STAT_CODE_CAP   = 270                                # max static tables before 18 B PSH_*
SS_SH_RAM       = 288                                # PP_AY_SH (36 B) at PP_STAT_BASE+288
SS_SFXCH_RAM    = 324                                # PP_SFX_CH (30 B) at PP_STAT_BASE+324
STAT_SLOT_BYTES = (SND_SONG_DST - SND_STAT_DST) * 2  # 356 B total static+RAM slot
SONG_SLOT_BYTES = (PF_SCR_DST - SND_SONG_DST) * 2    # 1,116 B

# 18 B PPU sound lookup tables placed immediately before PP_AY_SH (PP_SH_BASE-18..-1):
#   PSH_SHP (-18): AY1/AY2 tone word offsets
#   PSH_SHV (-12): AY1/AY2 vol byte offsets
#   PSH_TB  ( -6): AY3 tone enable bits
#   PSH_NB  ( -3): AY3 noise enable bits
PSH_TABS = bytes([
    0, 4, 2, 14, 12, 16,
    8, 10, 9, 21, 20, 22,
    1, 2, 4,
    8, 16, 32,
])

# 16 musical profiles shared across all 4 songs: (id, name, atk, sus, dmask, flags)
# flags: 0 = pure tone, 1 = crisp snare (AY2 noise), 2 = tight kick (tone + gentle drop)
PROFILES = [
    (0,  "arp",     13,  4,   1,     0),  # plucked synth arp
    (1,  "arp_ec",   9,  2,   1,     0),  # soft echo of arp
    (2,  "pad",     12, 10,   3,     0),  # sustained strings / brass pad
    (3,  "synth",   13,  8,   1,     0),  # bright synth riff
    (4,  "harm",    12,  7,   1,     0),  # harmony / countermelody
    (5,  "bass_p",  14,  9,   1,     0),  # deep bass pulse
    (6,  "bass_d",  14, 11,   3,     0),  # driving synth bass
    (7,  "kick",    10,  0,   0,     2),  # tight subtle kick (less boom/sweep)
    (8,  "tom_hi",  12,  2,   0,     0),  # melodic pitched tom/timpani (pure tone!)
    (9,  "tom_md",   9,  1,   0,     0),  # melodic tom echo 1
    (10, "tom_lo",   6,  0,   0,     0),  # melodic tom echo 2 / crisp perc tick
    (11, "snr_hi",   8,  0,   0,     1),  # crisp quiet snare (low noise!)
    (12, "snr_md",   5,  0,   0,     1),  # soft snare echo
    (13, "snr_lo",   3,  0,   0,     1),  # ghost snare
    (14, "lead",    13, 10,   3,     0),  # PSG square / solo lead
    (15, "lead_ec",  9,  6,   3,     0),  # stereo lead echo
]
PROF_BY_NAME = {p[1]: p[0] for p in PROFILES}
PERC_PROFS = {"kick", "snr_hi", "snr_md", "snr_lo"}

# Map cartridge (bank, sid, inst_no, att) -> profile name
def map_profile(bank_name, sid, voice, inst_no, att):
    if bank_name == "front":
        if inst_no == 12:
            return "arp" if att <= 30 else "arp_ec"
        if inst_no in (16, 20, 13):
            return "pad" if att <= 36 else "arp_ec"
        if inst_no in (8, 19, 22, 23):
            return "synth" if att <= 30 else "harm"
        if inst_no in (9, 10, 11, 18):
            return "bass_d" if inst_no in (9, 18) else "bass_p"
        if inst_no == 4:
            return "lead" if att <= 30 else "lead_ec"
        if inst_no == 15:
            return "pad"
        # DAC percussion in front:0 -> subtle pitched/low-noise hits
        if inst_no in (40, 41, 43):
            return "kick" if att <= 40 else "tom_lo"
        if inst_no == 42:
            return "snr_md"
        if inst_no == 45:
            return "tom_lo"
        return "arp"

    # Game bank (Songs 3, 4, 9)
    if inst_no == 32:
        return "arp" if att <= 24 else "arp_ec"
    if inst_no in (1, 12, 14, 29, 35):
        return "pad" if att <= 28 else "arp_ec"
    if inst_no in (7, 24, 25, 26, 40):
        return "synth" if att <= 28 else "harm"
    if inst_no in (4, 8):
        return "harm"
    if inst_no in (9, 33):
        return "bass_p"
    if inst_no == 3:
        return "bass_d"
    if inst_no == 22:
        # In Chosen Destiny (sid=9), inst 22 is a dramatic low bass/timpani hit
        return "bass_p" if sid == 9 else "kick"
    if inst_no == 23:
        if att <= 12:
            return "tom_hi"
        return "tom_md" if att <= 26 else "tom_lo"
    if inst_no == 38:
        if att <= 16:
            return "snr_hi"
        return "snr_md" if att <= 45 else "snr_lo"
    if inst_no == 19:
        return "lead"
    if inst_no == 15:
        return "lead_ec"
    return "arp"


# Cartridge FM carrier MUL octave shifts so AY pitches match YM2612 octaves
GAME_OCT_SHIFT = {
    1: +12, 4: +12, 8: +12, 9: -12, 14: -12, 22: -12,
    23: +12, 24: +12, 26: +12, 33: -12,
}
FRONT_OCT_SHIFT = {
    9: -12, 10: +12, 11: -12, 13: +12, 18: -12,
}

SONGS = [
    ("title",  "game",  9, "Chosen Destiny", "Title / House Select / Options / Password"),
    ("brief",  "game",  3, "Command Post",   "Mentat Briefing / Campaign Map"),
    ("battle", "game",  4, "The Lego Tune",  "Battle"),
    ("virgin", "front", 0, "Virgin Intro",   "Virgin & Westwood Opening"),
]


def note_name(n):
    return f"{NAMES[n % 12]}{n // 12}"


def parse_note_idx(tok):
    name = tok[0].upper() + ("#" if tok[1] == "#" else "-")
    octv = int(tok[2])
    n = octv * 12 + NAMES.index(name)
    idx = n - NOTE_BASE
    if not (0 <= idx < NOTE_COUNT):
        sys.exit(f"error: note {tok!r} (midi {n}) outside {NOTE_BASE}..{NOTE_BASE+NOTE_COUNT-1}")
    return idx


def freq_to_period(freq, clock):
    return max(1, min(4095, round(clock / 16.0 / freq)))


def clamp_note(n):
    while n < NOTE_BASE:
        n += 12
    while n >= NOTE_BASE + NOTE_COUNT:
        n -= 12
    return n


def encode_timeline(tl, nbars, tempo, header_lines, out_path):
    """Deduplicate 32-step patterns with auto-echo detection and emit .txt score."""
    grid_len = nbars * 32

    # Clean up harsh 1-step OFF cuts on melodic notes so notes ring musically;
    # keep OFF on percussion or when a sustained pad was held >= 4 steps before
    # a long rest (short-gate FM/PSG notes have long release tails on Mega Drive).
    for v in range(6):
        last_prof = None
        last_on = -99
        for s in range(grid_len):
            ev = tl[v][s]
            if ev is None:
                continue
            if ev[0] == "on":
                last_prof = ev[2]
                last_on = s
            elif ev[0] == "off":
                if last_prof in PERC_PROFS:
                    continue
                nxt = s + 1
                while nxt < grid_len and tl[v][nxt] is None:
                    nxt += 1
                gap = nxt - s
                held = s - last_on
                if last_prof != "pad" or held < 4 or gap < 10:
                    tl[v][s] = None

    # Detect pure echo bars: v1 mirroring v0 delayed 2 steps, v5 mirroring v4 delayed 3 steps
    echo_bars = {1: set(), 5: set()}
    for v, src, sh in ((1, 0, 2), (5, 4, 3)):
        for bar in range(nbars):
            b = bar * 32
            v_ons = [(i, tl[v][b + i][1]) for i in range(32)
                     if tl[v][b + i] and tl[v][b + i][0] == "on"]
            if len(v_ons) < 3:
                continue
            matches = 0
            for i, note in v_ons:
                s_src = b + i - sh
                if (0 <= s_src < grid_len and tl[src][s_src]
                        and tl[src][s_src][0] == "on"
                        and tl[src][s_src][1] == note):
                    matches += 1
            if matches == len(v_ons):
                echo_bars[v].add(bar)

    pats = {}
    pat_list = []
    orders = []
    for v in range(6):
        ord_v = []
        for bar in range(nbars):
            if v in echo_bars and bar in echo_bars[v]:
                ord_v.append(254)
                continue
            chunk = tl[v][bar * 32:(bar + 1) * 32]
            toks = []
            cur_p = None
            i = 0
            while i < 32:
                ev = chunk[i]
                if ev is None:
                    j = i
                    while j < 32 and chunk[j] is None:
                        j += 1
                    toks.append(f"W{j - i}")
                    i = j
                elif ev[0] == "off":
                    toks.append("OFF")
                    i += 1
                else:
                    _, n, pname = ev
                    if pname != cur_p:
                        toks.append(f"@{pname}")
                        cur_p = pname
                    if i + 1 < 32 and chunk[i + 1] is None:
                        toks.append(f"{note_name(n)}:2")
                        i += 2
                    else:
                        toks.append(f"{note_name(n)}:1")
                        i += 1
            key = tuple(toks)
            if key not in pats:
                pats[key] = len(pat_list)
                pat_list.append(toks)
            ord_v.append(pats[key])
        orders.append(ord_v)

    lines = list(header_lines) + [f"tempo {tempo}", f"bars {nbars}", ""]
    for v, o in enumerate(orders):
        lines.append(f"order {v} " + " ".join(str(x) for x in o))
    lines.append("")
    for pid, toks in enumerate(pat_list):
        lines.append(f"pat {pid:02d} " + " ".join(toks))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    n_notes = sum(1 for v in range(6) for ev in tl[v] if ev and ev[0] == "on")
    n_noise = sum(1 for v in range(6) for ev in tl[v]
                  if ev and ev[0] == "on" and ev[2].startswith("snr_"))
    print(f"extracted {out_path.name}: tempo={tempo}, {nbars} bars, {len(pat_list)} pats, "
          f"{n_notes} notes ({n_noise} quiet snares), "
          f"echo=(v1:{len(echo_bars[1])}, v5:{len(echo_bars[5])})")


def extract_game_song(bank, slug, sid, title, role, out_path):
    from sega_driver import play
    drv = play(bank, sid)
    tcs = drv.tempo_changes
    tempo = tcs[1][2] if len(tcs) >= 2 else (tcs[0][2] if tcs else 204)
    loop_t = tcs[2][1] if len(tcs) >= 3 and tcs[2][1] > 0 else 3072
    total_steps = (loop_t + 2) // 3
    nbars = (total_steps + 31) // 32
    grid_len = nbars * 32

    tl = [[None] * grid_len for _ in range(6)]
    for e in drv.events:
        if e.tick is None or e.tick >= loop_t:
            continue
        s = (e.tick - 1) // 3
        if not (0 <= s < grid_len):
            continue
        v = e.voice
        if v >= 6:
            continue
        if e.kind == "on":
            n = clamp_note(e.note + GAME_OCT_SHIFT.get(e.inst_no, 0))
            tl[v][s] = ("on", n, map_profile("game", sid, v, e.inst_no, e.att))
        elif e.kind == "off":
            if tl[v][s] is None:
                tl[v][s] = ("off",)

    # Chosen Destiny (sid=9) only uses v0..v3 in the cartridge; enrich silent
    # AY2 channels v4 & v5 with a lush melodic shimmer/echo from v3 & v2!
    if sid == 9:
        for s in range(grid_len):
            # v4: gentle 2-step delayed echo of v3 melody/arps
            if s >= 2 and tl[3][s - 2] and tl[3][s - 2][0] == "on":
                _, n, _p = tl[3][s - 2]
                tl[4][s] = ("on", clamp_note(n), "arp_ec")
            # v5: soft octave-shimmer harmony from v2 (delayed 4 steps)
            if s >= 4 and tl[2][s - 4] and tl[2][s - 4][0] == "on":
                _, n, _p = tl[2][s - 4]
                n_hi = clamp_note(n + 12 if n < 60 else n - 12)
                tl[5][s] = ("on", n_hi, "lead_ec")

    hdr = [
        f"# Dune II (Mega Drive) - Game Song {sid}: '{title}' ({role})",
        f"# Extracted from orig/dune2.gen via sega_driver.py (game bank, song {sid}).",
    ]
    encode_timeline(tl, nbars, tempo, hdr, out_path)


def extract_virgin_song(bank, out_path):
    """Extract front bank Song 0 (Virgin/Westwood/Title opening theme).

    Bars 0..7 (ticks 0..768) play at tempo 204 (the hypnotic Dune ostinato +
    rising cosmic strings).  At tick 768 the cartridge halves the tempo to
    105..122 for the grand fanfare (ticks 768..1536).  Mapping ticks 0..768 at
    1 step = 3 ticks (8 bars) and ticks 768..1536 at 2 steps = 3 ticks (16 bars)
    preserves the exact half-time drop at constant tempo 204 (24 bars, ~38 s)!
    """
    from sega_driver import play
    drv = play(bank, 0)
    tempo = 204
    nbars = 24  # 8 intro bars + 16 fanfare bars
    grid_len = nbars * 32
    tl = [[None] * grid_len for _ in range(6)]

    for e in drv.events:
        if e.tick is None or e.tick >= 1536:
            continue
        v = e.voice
        if v >= 6:
            continue
        if e.tick <= 768:
            s = (e.tick - 1) // 3
        else:
            # Stretch ticks 768..1535 2x so tempo 204 plays at effective ~102..115
            s = 256 + ((e.tick - 769) // 3) * 2
        if not (0 <= s < grid_len):
            continue
        if e.kind == "on":
            n = e.note + FRONT_OCT_SHIFT.get(e.inst_no, 0)
            # Lift v5 harmony an octave in the grand fanfare (bars 12..15) so
            # v4+v5 form a soaring octave choir instead of unison doubling
            if v == 5 and e.tick >= 1152 and e.inst_no == 4:
                n += 12
            # Give DAC hits musical pitches (low timpani / crisp perc tick)
            if e.inst_no in (40, 41, 43):
                n = 26  # D-2 punchy low timpani/kick
            elif e.inst_no == 45:
                n = 62  # D-5 crisp high perc tick
            elif e.inst_no == 42:
                n = 38  # D-3 quiet snare
            n = clamp_note(n)
            tl[v][s] = ("on", n, map_profile("front", 0, v, e.inst_no, e.att))
        elif e.kind == "off":
            if tl[v][s] is None:
                tl[v][s] = ("off",)

    hdr = [
        "# Dune II (Mega Drive) - Front Bank Song 0: 'Virgin Intro' (Virgin & Westwood Opening)",
        "# Extracted from orig/dune2.gen via sega_driver.py (front bank $0D0252, song 0).",
    ]
    encode_timeline(tl, nbars, tempo, hdr, out_path)


def extract_all():
    sega_dir = (REPO_ROOT / "../retro-game-zxevo-dune/tools/sega").resolve()
    rom_path = (REPO_ROOT / "../retro-game-zxevo-dune/orig/dune2.gen").resolve()
    if not rom_path.exists():
        sys.exit(f"error: cartridge ROM not found at {rom_path}")
    sys.path.insert(0, str(sega_dir))
    from sega_driver import Bank
    rom = rom_path.read_bytes()
    game_bank = Bank(rom, 0x0FE25A, 0x0FE129, 0x0F6307, 0x0D0663)
    front_bank = Bank(rom, 0x0D0252, 0x0D01F5, 0x0CF914, 0x0C8104)
    for slug, bname, sid, title, role in SONGS:
        fname = "lego.txt" if slug == "battle" else f"{slug}.txt"
        if bname == "front":
            extract_virgin_song(front_bank, MUSIC_DIR / fname)
        else:
            extract_game_song(game_bank, slug, sid, title, role, MUSIC_DIR / fname)


def build_sfx_scripts(clock):
    F_NOISE = 0x10
    F_BOTH  = 0x20
    F_DROP  = 0x40
    F_DECAY = 0x80

    def seg_tone(hz, vol, ticks, flags=0):
        return (freq_to_period(hz, clock), (vol & 15) | flags, ticks)

    def seg_noise(per, vol, ticks, flags=0):
        return (per & 31, (vol & 15) | F_NOISE | flags, ticks)

    return [
        ("CLICK",   0, [seg_tone(1100, 11, 2, F_DECAY)]),
        ("SELECT",  0, [seg_tone(660, 12, 2), seg_tone(990, 13, 4, F_DECAY)]),
        ("ERROR",   0, [seg_tone(185, 13, 4), (0, 0, 1), seg_tone(145, 13, 8, F_DECAY)]),
        ("PLACE",   0, [seg_noise(18, 13, 3, F_DECAY),
                        seg_tone(240, 13, 5, F_DROP | F_DECAY),
                        seg_tone(520, 11, 3, F_DECAY)]),
        ("RIFLE",   2, [seg_noise(6, 13, 3, F_DECAY), seg_noise(11, 8, 2, F_DECAY)]),
        ("CANNON",  1, [seg_tone(260, 15, 5, F_BOTH | F_DROP | F_DECAY),
                        seg_noise(22, 11, 6, F_DECAY)]),
        ("ROCKET",  2, [seg_noise(15, 13, 4), seg_noise(10, 13, 5, F_DECAY),
                        seg_noise(7, 9, 5, F_DECAY)]),
        ("SONIC",   2, [seg_tone(920, 14, 7, F_DROP | F_DECAY),
                        seg_tone(420, 12, 6, F_DROP | F_DECAY)]),
        ("EXPLODE", 1, [seg_noise(24, 15, 6), seg_noise(29, 13, 14, F_DECAY)]),
        ("WORM",    1, [seg_tone(140, 14, 10, F_BOTH | F_DROP | F_DECAY),
                        seg_noise(31, 11, 12, F_DECAY)]),
        ("VICTORY", 0, [seg_tone(440, 13, 5), seg_tone(554, 13, 5),
                        seg_tone(659, 13, 5), seg_tone(880, 14, 18, F_DECAY)]),
        ("DEFEAT",  0, [seg_tone(392, 13, 8), seg_tone(349, 12, 8),
                        seg_tone(293, 12, 20, F_DECAY)]),
    ]


def compile_song_bin(score_path):
    tempo = 204
    nbars = 32
    orders = {}
    pats = {}
    for ln, raw in enumerate(score_path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if parts[0] == "tempo":
            tempo = int(parts[1])
        elif parts[0] == "bars":
            nbars = int(parts[1])
        elif parts[0] == "order":
            v = int(parts[1])
            orders[v] = [int(x) for x in parts[2:]]
            assert len(orders[v]) == nbars, f"{score_path.name}:{ln}: order len {len(orders[v])} != {nbars}"
        elif parts[0] == "pat":
            pid = int(parts[1])
            buf = bytearray()
            steps = 0
            for tok in parts[2:]:
                if tok.startswith("W"):
                    w = int(tok[1:])
                    assert 1 <= w <= 64
                    buf.append(w - 1)
                    steps += w
                elif tok == "OFF":
                    buf.append(208)
                    steps += 1
                elif tok.startswith("@"):
                    p = PROF_BY_NAME[tok[1:]]
                    buf.append(209 + p)
                elif ":" in tok:
                    nt, ds = tok.split(":")
                    idx = parse_note_idx(nt)
                    d = int(ds)
                    if d == 2:
                        buf.append(64 + idx)
                        steps += 2
                    elif d == 1:
                        buf.append(136 + idx)
                        steps += 1
                    else:
                        sys.exit(f"error: {score_path.name}:{ln}: bad duration {d}")
                else:
                    sys.exit(f"error: {score_path.name}:{ln}: unknown token {tok!r}")
            assert steps == 32, f"{score_path.name}: pat {pid} has {steps} steps != 32"
            buf.append(255)
            pats[pid] = bytes(buf)
        else:
            sys.exit(f"error: {score_path.name}:{ln}: bad directive {parts[0]!r}")

    assert set(orders.keys()) == set(range(6))
    n_pat = len(pats)
    assert set(pats.keys()) == set(range(n_pat))
    assert n_pat < 254, f"{score_path.name}: {n_pat} patterns (254 reserved)"

    ord_bin = bytearray()
    for v in range(6):
        ord_bin += bytes(orders[v])
    if len(ord_bin) % 2:
        ord_bin.append(0)

    pat_off = bytearray()
    pat_data = bytearray()
    for pid in range(n_pat):
        pat_off += struct.pack("<H", len(pat_data))
        pat_data += pats[pid]
    if len(pat_data) % 2:
        pat_data.append(0)

    hdr_sz = 10  # tempo, nbars, ord_off, poff_off, pats_off
    ord_off = hdr_sz
    poff_off = ord_off + len(ord_bin)
    pats_off = poff_off + len(pat_off)
    hdr = struct.pack("<5H", tempo, nbars, ord_off, poff_off, pats_off)
    blob = hdr + bytes(ord_bin) + bytes(pat_off) + bytes(pat_data)
    if len(blob) > SONG_SLOT_BYTES:
        raise SystemExit(f"error: {score_path.name}: {len(blob)} B exceeds {SONG_SLOT_BYTES} B PPU song slot")
    return blob, tempo, nbars, n_pat


def compile_all(out_dir, clock):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Static sound bank (AY_OCT1 + SND_PROFS + SFX_OFF + SFX_DATA <= STAT_CODE_CAP,
    #    padded to STAT_CODE_CAP + 18 B PSH_* lookup tables = 288 B = 144 w)
    notes_bin = bytearray()
    for i in range(12):
        hz = 440.0 * (2.0 ** ((NOTE_BASE + i - 57) / 12.0))
        notes_bin += struct.pack("<H", freq_to_period(hz, clock))
    profs_bin = bytearray()
    for _pid, _nm, atk, sus, dmask, fl in PROFILES:
        profs_bin += struct.pack("<BBBB", atk, sus, dmask, fl)
    sfx_list = build_sfx_scripts(clock)
    ss_oct1 = 0
    ss_profs = len(notes_bin)
    ss_sfxof = ss_profs + len(profs_bin)
    ss_sfxdt = ss_sfxof + len(sfx_list) * 2
    sfx_ch = bytearray()
    sfx_off = bytearray()
    sfx_data = bytearray()
    for _nm, ch, steps_l in sfx_list:
        sfx_ch.append(ch)
        sfx_off += struct.pack("<H", ss_sfxdt + len(sfx_data))  # baked from PP_STAT_BASE!
        for per, vf, ticks in steps_l:
            sfx_data += struct.pack("<HBB", per, vf, ticks)
        sfx_data += struct.pack("<H", 0xFFFF)
    if len(sfx_data) % 2:
        sfx_data.append(0)
    if (ss_oct1 | ss_profs | ss_sfxof | ss_sfxdt) & 1:
        raise SystemExit(f"error: sound static table offsets not even: "
                         f"{ss_oct1},{ss_profs},{ss_sfxof},{ss_sfxdt}")
    # PPU never reads sfx_ch (CPU sends channel via SFX_CH_CPU); keep snd_static compact.
    static_core = bytes(notes_bin) + bytes(profs_bin) + bytes(sfx_off) + bytes(sfx_data)
    if len(static_core) > STAT_CODE_CAP:
        raise SystemExit(f"error: snd_static core {len(static_core)} B > {STAT_CODE_CAP} B PPU static cap")
    static_blob = static_core + bytes(STAT_CODE_CAP - len(static_core)) + PSH_TABS
    assert len(static_blob) == SS_SH_RAM and (len(static_blob) & 1) == 0
    (out_dir / "snd_static.bin").write_bytes(static_blob)

    # 2. All 4 songs -> song_<slug>.bin (streamed from DUNE.DAT into PPU song slot)
    info = []
    for slug, _bname, _sid, title, _role in SONGS:
        fname = "lego.txt" if slug == "battle" else f"{slug}.txt"
        blob, tempo, nbars, npat = compile_song_bin(MUSIC_DIR / fname)
        (out_dir / f"song_{slug}.bin").write_bytes(blob)
        info.append(f"{slug}={len(blob)}B({nbars}b/{npat}p)")

    # 3. Tiny CPU constants header (build/music.mac — only 12 bytes of CPU data!)
    mac = [
        "; Generated by tools/sound_gen.py - M5 PPU-resident 3xAY sound constants.",
        f"; AY clock {clock} Hz (real Aberrant hardware). Static/song binaries stream via DUNE.DAT.",
        "",
        "SONG_TITLE  = 0.",
        "SONG_BRIEF  = 1.",
        "SONG_BATTLE = 2.",
        "SONG_VIRGIN = 3.",
        f"SND_STAT_DST = {SND_STAT_DST}.\t\t; PPU bank word offset for snd_static.bin ({len(static_blob)} B + PP_AY_SH + PP_SFX_CH)",
        f"SND_SONG_DST = {SND_SONG_DST}.\t\t; PPU bank word offset for active song (<= {SONG_SLOT_BYTES} B)",
        f"SND_STAT_W   = {len(static_blob) // 2}.",
        f"SS_OCT1      = {ss_oct1}.",
        f"SS_PROFS     = {ss_profs}.",
        f"SS_SFXOF     = {ss_sfxof}.",
        f"SS_SFXDT     = {ss_sfxdt}.",
        f"SS_SH_RAM    = {SS_SH_RAM}.",
        f"SS_SFXCH_RAM = {SS_SFXCH_RAM}.",
        "",
    ]
    for sid, (nm, _ch, _sl) in enumerate(sfx_list):
        mac.append(f"SFX_{nm} = {sid}.")
    if len(sfx_ch) & 1:
        sfx_ch.append(0)
    mac.append("\t.EVEN")
    mac.append("SFX_CH_CPU:\t.BYTE\t" + ",".join(f"{c}." for c in sfx_ch))
    mac.append("\t.EVEN")
    (out_dir / "music.mac").write_text("\n".join(mac) + "\n", encoding="utf-8")
    print(f"sound_gen: static {len(static_core)}/{STAT_CODE_CAP}B (+18B PSH = {len(static_blob)}B), songs {', '.join(info)}, clock {clock} Hz")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--extract", action="store_true",
                    help="extract virgin/title/brief/lego .txt from ../retro-game-zxevo-dune/orig/dune2.gen")
    ap.add_argument("--out-dir", default="build")
    ap.add_argument("--clock", type=int, default=DEFAULT_CLOCK)
    args = ap.parse_args(argv)
    if args.extract:
        extract_all()
        return
    compile_all(args.out_dir, args.clock)


if __name__ == "__main__":
    raise SystemExit(main())
