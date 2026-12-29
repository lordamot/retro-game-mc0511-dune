"""hud_model.py - host transcription of the S10 credits counter (ui_draw_credits).

Mirrors src/hud.mac so verify_build can cross-check the machine:
  * the roll: every pass the shown value crd_value moves towards the real
    balance crd_credits by an eighth of an accumulated step crd_step; the
    step grows by a quarter of the gap (at least 1 in magnitude), a
    negative step with nothing left to pay zeroes, and the step keeps only
    its low-3-bit remainder each pass (sign-extended when negative).
  * the digits: crd_value rendered decimal, no leading zeros, into the
    6-column status-bar field (a column past the last digit is blank).
  * the field bytes: each digit column is its 8x8 glyph from DIGFONT (the
    digits-only subset of FONT8); the word written carries the glyph byte in
    BOTH planes (TXT_WHITE 401 = 0o401 = 0x101), so plane 1 and plane 2 each
    hold the glyph byte.

16-bit semantics match the assembly exactly: ASH is an arithmetic shift
(Python >> on a negative int is the same floor shift), ADD wraps to a signed
word, and the comparison branches read the signed value.
"""

# DIGFONT: the ten digit glyphs ('0'..'9'), 8 bytes each, bit 0 = leftmost
# pixel.  A digits-only subset of build/font8.mac (codes 48..57); kept in
# sync with src/hud.mac DIGFONT.
DIGFONT = [
    [0o036, 0o061, 0o051, 0o045, 0o043, 0o041, 0o036, 0o000],  # 0
    [0o004, 0o006, 0o004, 0o004, 0o004, 0o004, 0o016, 0o000],  # 1
    [0o036, 0o041, 0o040, 0o030, 0o004, 0o002, 0o077, 0o000],  # 2
    [0o036, 0o041, 0o040, 0o034, 0o040, 0o041, 0o036, 0o000],  # 3
    [0o020, 0o030, 0o024, 0o022, 0o077, 0o020, 0o020, 0o000],  # 4
    [0o077, 0o001, 0o037, 0o040, 0o040, 0o041, 0o036, 0o000],  # 5
    [0o036, 0o001, 0o001, 0o037, 0o041, 0o041, 0o036, 0o000],  # 6
    [0o077, 0o040, 0o020, 0o010, 0o004, 0o004, 0o004, 0o000],  # 7
    [0o036, 0o041, 0o041, 0o036, 0o041, 0o041, 0o036, 0o000],  # 8
    [0o036, 0o041, 0o041, 0o076, 0o040, 0o040, 0o036, 0o000],  # 9
]

FIELDS = 6          # byte columns in the credits field
ROWS = 8            # glyph rows


def _w16(x):
    """Wrap to a signed 16-bit word (the PDP-11 ADD/MOV result)."""
    x &= 0xFFFF
    return x - 0x10000 if x & 0x8000 else x


def roll_pass(value, step, credits):
    """One HUD_UPDATE pass: (value, step) -> (value, step).

    Exact transcription of src/hud.mac HU_ROLL.  credits is the real balance
    (the roll target); value/step are the rolling pair, both signed words.
    """
    credits = _w16(credits)
    value = _w16(value)
    step = _w16(step)
    d3 = _w16(credits - value)          # MOV R3,R0 / SUB HUD_VAL,R0
    if d3 == 0:                          # BNE 3$ fails: the step resets
        return (value, 0)
    d3 >>= 2                             # ASH #-2 (arithmetic)
    if d3 == 0:                          # BNE 4$ fails: at least 1
        d3 = 1
    step = _w16(step + d3)               # ADD R0,HUD_STEP
    if step < 0 and value == 0:          # BPL 5$ / TST HUD_VAL / BNE 5$
        step = 0
    eighth = step >> 3                   # ASH #-3
    if eighth < 0:                       # BPL 6$ / INC R0
        eighth += 1
    value = _w16(value + eighth)         # ADD R0,HUD_VAL
    if step < 0:                         # BMI 8$
        step = _w16(step | 0xFFF8)       # BIS #177770 (keep sign + low 3)
    else:
        step = step & 7                  # BIC #177770 (& 7; zero stays 0)
    return (value, step)


def run_roll(value, step, credits, passes):
    """Apply roll_pass `passes` times.  Returns the final (value, step)."""
    for _ in range(passes):
        value, step = roll_pass(value, step, credits)
    return (value, step)


def passes_to_settle(value, step, credits, limit=100000):
    """The first pass count at which (value, step) stops changing (the fixed
    point value == credits, step == 0), or None if it never settles."""
    prev = None
    for p in range(1, limit + 1):
        value, step = roll_pass(value, step, credits)
        cur = (value, step)
        if cur == prev:
            return p
        prev = cur
    return None


def digits(value):
    """HUD_NUM: the value rendered decimal into NSBUF, no leading zeros.
    value 0 renders as '0'.  Returns the character list (e.g. [2,5] for 25
    as digit VALUES 2 and 5)."""
    value = _w16(value)
    if value == 0:
        return [0]
    neg = value < 0                       # the counter never goes negative,
    if neg:                               # but HU_NUM would render the sign
        value = -value                    # bit as a digit; not a real case
    out = []
    while value:
        out.append(value % 10)
        value //= 10
    out.reverse()
    return out


def field_bytes(value):
    """The 6x8 field as the machine paints it: field[r][c] is the glyph byte
    in BOTH planes for row r, column c (0 for a blank column).  This is what
    `dump 1`/`dump 2` of the field region must read back, byte for byte."""
    ds = digits(value)
    out = []
    for r in range(ROWS):
        row = []
        for c in range(FIELDS):
            row.append(DIGFONT[ds[c]][r] if c < len(ds) else 0)
        out.append(row)
    return out


def field_words(value):
    """The same field as the video WORD written per cell (glyph | glyph<<8 =
    glyph * 0o401), for reference / a single-plane comparison."""
    ds = digits(value)
    return [[(DIGFONT[ds[c]][r] * 0o401) & 0xFFFF if c < len(ds) else 0
             for c in range(FIELDS)] for r in range(ROWS)]


def warning_blink_step(armed, first_done, cnt, on, value):
    """One HU_WARN pass: (armed, first_done, cnt, on) for shown credits `value`.

    Exact transcription of src/hud.mac HU_WARN (S10 low-credits blink):
      * value >= 50 arms the warning and resets (first_done, cnt, on) = (0,0,0)
      * while armed and value < 50: 90 passes ON, 90 OFF, 60 ON, 90 OFF, ...
    """
    if value >= 50:
        return (1, 0, 0, 0)
    if not armed:
        return (0, first_done, cnt, on)
    if cnt != 0:
        cnt -= 1
        if cnt != 0:
            return (armed, first_done, cnt, on)
    if not on:
        on = 1
        if not first_done:
            first_done = 1
            cnt = 90
        else:
            cnt = 60
    else:
        on = 0
        cnt = 90
    return (armed, first_done, cnt, on)