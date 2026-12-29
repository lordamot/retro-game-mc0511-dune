#!/usr/bin/env python3
"""lint_mac.py - PDP-11 / MACRO-11 listing peephole linter.

Python reimplementation of the 41 peephole rules from ParseMacroListing
(RULES.md #1..#41), adapted to handle both modern `macro11` listings
(`build/*.lst`, with `'` PC-relative target addresses, continuation lines,
macro expansions, and concatenated module headers) and RT-11 MACRO.SAV /
pdp11asm listings.

Usage:
    python3 tools/lint_mac.py                     # lint all 8 build/*.lst
    python3 tools/lint_mac.py build/dune.lst      # lint specific listing(s)
    python3 tools/lint_mac.py --summary           # counts by rule & module
    python3 tools/lint_mac.py --rule R01,R03      # filter to specific rules
    python3 tools/lint_mac.py --ignore R15        # skip specific rules
    python3 tools/lint_mac.py --list-rules        # print the 41-rule table
    python3 tools/lint_mac.py --fail              # exit 1 if any issues found
    python3 tools/lint_mac.py --json              # emit JSON report
"""

import argparse
from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_LISTINGS = (
    "dune.lst",
    "fe.lst",
    "ov_boot.lst",
    "ov_mis.lst",
    "ov_end.lst",
    "ov_menu.lst",
    "ov_intro.lst",
    "ov_tut.lst",
)

# All 41 rules matching bin/linter/RULES.md (#1..#41).
RULES = {
    "R01": "CALL followed by RETURN -> JMP",
    "R02": "JMP points right after itself -> remove",
    "R03": "JMP within BR range -> BR",
    "R04": "JMP points to BR -> direct JMP/BR",
    "R05": "JMP points to JMP -> direct JMP",
    "R06": "JMP points to RETURN -> RETURN",
    "R07": "BR points right after itself -> remove",
    "R08": "Bxx skips over BR -> inverted Bxx",
    "R09": "BR points to BR (in range) -> direct BR",
    "R10": "BR points to JMP (in range) -> direct BR",
    "R11": "BR points to RETURN -> RETURN",
    "R12": "Bxx points to itself (dead loop)",
    "R13": "Bxx points to next instruction (useless)",
    "R14": "Bxx points to BR (in range) -> direct Bxx",
    "R15": "INC Rx / BNE backward (in SOB range) -> SOB Rx",
    "R16": "DEC Rx / BNE backward (in SOB range) -> SOB Rx",
    "R17": "CLR Rx / MOV #n,Rx -> dead CLR",
    "R18": "TST Rx after flag-setting instr on same Rx -> redundant TST",
    "R19": "MOV/MOVB #0,Rx -> CLR Rx",
    "R20": "MOV/MOVB #0,addr -> CLR/CLRB addr",
    "R21": "CMP/CMPB #0,Rx -> TST/TSTB Rx",
    "R22": "BIS/BISB #0,Rx -> no-op",
    "R23": "ADD #0,Rx -> no-op",
    "R24": "SUB #0,Rx -> no-op",
    "R25": "ADD #1,Rx -> INC Rx",
    "R26": "SUB #1,Rx -> DEC Rx",
    "R27": "MOVB addr,Rx / BIC #177400,Rx -> CLR Rx / BISB addr,Rx",
    "R28": "BIC #000377,Rx -> CLRB Rx",
    "R29": "BIC #177777,Rx -> CLR/CLRB Rx",
    "R30": "ASH #0,Rx -> no-op",
    "R31": "ASHC #0,Rx -> no-op",
    "R32": "ASH #1,Rx -> ASL Rx",
    "R33": "ASH #2,Rx -> ASL Rx / ASL Rx",
    "R34": "ASH #-1,Rx -> ASR Rx",
    "R35": "ASH #-2,Rx -> ASR Rx / ASR Rx",
    "R36": "XOR Rn,Rn -> CLR Rn",
    "R37": "CALL points to BR -> direct CALL",
    "R38": "CALL points to JMP -> direct CALL",
    "R39": "INC/DEC Rx + ADD/SUB #n,Rx -> single arithmetic op",
    "R40": "ADD/SUB #n,Rx + ADD/SUB #m,Rx -> single arithmetic op",
    "R41": "INC Rx + DEC Rx (or DEC + INC) -> cancel out",
}

DATA_DIRECTIVES = frozenset({
    ".WORD", ".BYTE", ".BLKW", ".BLKB",
    ".ASCII", ".ASCIZ", ".RAD50", ".FLT2", ".FLT4",
})

NON_CODE_DIRECTIVES = frozenset({
    ".ASECT", ".PSECT", ".CSECT", ".TITLE", ".SBTTL", ".IDENT",
    ".EVEN", ".ODD", ".END", ".ENDC", ".ENDM", ".ENDR",
    ".IF", ".IFF", ".IFT", ".IFTF", ".IIF", ".NTYPE",
    ".MCALL", ".MACRO", ".REPT", ".IRP", ".IRPC", ".MEXIT",
    ".LIST", ".NLIST", ".ENABL", ".DSABL", ".PAGE", ".LIMIT",
    ".GLOBL", ".WEAK", ".LOCAL", ".INCLUDE", ".LIBRARY",
})

MODULE_HDR_RE = re.compile(r";\s*-+\s+(\S+)\s+-+\s*$")
EQU_RE = re.compile(r"^[A-Za-z_.$][A-Za-z0-9_.$]*\s*==?\s*")
LOC_RE = re.compile(r"^\.\s*=")
LABEL_PREFIX_RE = re.compile(r"^(?:[A-Za-z_.$][A-Za-z0-9_.$]*|\d+\$)::?(\s*|$)")
LINT_OK_RE = re.compile(r";.*\blint-ok\b(?:\s*:\s*([A-Za-z0-9_, ]+))?", re.I)

# Word-instruction listing line:
#   <lineno> <octal_addr>[:] <word1>['] [<word2>['] [<word3>[']]] <source>
# Supports:
#   - macro11:     "   167 001000 000167  117152'         RT_ENTRY: JMP RT_BOOT"
#   - RT-11 MACRO: "    10\t001012\t004767 \t000026 \t\t\tCALL\tPPLOAD"
#   - pdp11asm:    "    29 0000300: 0012706 0000272       A00300: MOV #000272, SP"
WORD_LINE_RE = re.compile(
    r"^[ ]+(\d+)[ \t]+([0-7]{4,7}):?[ \t]+"
    r"([0-7]{6,7}[']?)(?:[ \t]+([0-7]{6,7}[']?))?(?:[ \t]+([0-7]{6,7}[']?))?"
    r"[ \t]+(.+)$"
)

# Byte-data listing line (e.g. .BYTE / .ASCIZ):
BYTE_LINE_RE = re.compile(
    r"^[ ]+(\d+)[ \t]+([0-7]{4,7}):?[ \t]+"
    r"([0-7]{3,4}(?:[ \t]+[0-7]{3,4}){0,4})[ \t]+(.+)$"
)

# Address-only listing line (standalone label, EQU, .=, .BLKB/.BLKW, etc.):
ADDR_ONLY_RE = re.compile(
    r"^[ ]+(\d+)[ \t]+([0-7]{4,7}):?[ \t]+(.+)$"
)

# Line with line number and source text, no address column (standalone label in macro11, comment, etc.):
NO_ADDR_RE = re.compile(
    r"^[ ]+(\d+)[ \t]{2,}(.+)$"
)

# Continuation line: whitespace followed directly by an octal address and words/bytes, no line number.
CONT_LINE_RE = re.compile(
    r"^[ ]{6,}[0-7]{4,7}:?[ \t]+(?:[0-7]{3,7}[']?[ \t]*)+$"
)


@dataclass
class LineInfo:
    line_no: int
    address: int
    values: tuple
    val_rel: tuple
    text: str
    raw: str
    is_data: bool = False
    is_macro: bool = False
    has_label: bool = False
    src_file: str = ""
    src_line: int = 0
    ignore_rules: frozenset = frozenset()

    @property
    def opcode(self) -> int:
        return self.values[0] if self.values else 0

    @property
    def val2(self) -> int:
        return self.values[1] if len(self.values) > 1 else 0

    @property
    def val2_is_abs_target(self) -> bool:
        return self.val_rel[1] if len(self.val_rel) > 1 else False

    @property
    def end_address(self) -> int:
        return (self.address + 2 * len(self.values)) & 0xFFFF


@dataclass
class Issue:
    rule: str
    message: str
    line: LineInfo
    line2: object = None
    lst_file: str = ""


def _strip_labels(text: str):
    """Strip one or more leading labels from source text; return (has_label, rest)."""
    has_label = False
    s = text.lstrip()
    while True:
        m = LABEL_PREFIX_RE.match(s)
        if not m:
            break
        has_label = True
        s = s[m.end():].lstrip()
    return has_label, s


def _statement_token(rest: str) -> str:
    """Return the upper-cased first token of the statement (after labels)."""
    if not rest or rest.startswith(";"):
        return ""
    return rest.split(None, 1)[0].upper()


def _parse_ignore(text: str) -> frozenset:
    """Parse optional `; lint-ok` or `; lint-ok: R15,R20` comment."""
    m = LINT_OK_RE.search(text)
    if not m:
        return frozenset()
    spec = m.group(1)
    if not spec:
        return frozenset({"ALL"})
    return frozenset(tok.strip().upper() for tok in spec.split(",") if tok.strip())


def parse_listing(path: Path) -> list:
    """Parse a MACRO-11 / RT-11 listing file into a list of LineInfo items."""
    lines = []
    cur_file = path.name
    cur_src_line = 0
    in_concat = False
    max_top_line = 0
    pending_label = False

    with open(path, encoding="utf-8", errors="replace") as f:
        for raw_line in f:
            raw = raw_line.rstrip("\r\n")
            if not raw or raw.startswith("\x0c"):
                continue

            # Continuation lines carry no line number and no source text.
            if CONT_LINE_RE.match(raw):
                continue

            # Track module headers injected by tools/build_dune.py.
            mh = MODULE_HDR_RE.search(raw)
            if mh:
                m_ln = re.match(r"^[ ]+(\d+)[ \t]", raw)
                if m_ln:
                    n = int(m_ln.group(1))
                    if n > max_top_line:
                        max_top_line = n
                cur_file = mh.group(1)
                cur_src_line = 0
                in_concat = True
                pending_label = False
                continue

            # Detect line number and macro expansion depth:
            # macro11 resets the line number to 1, 2, ... inside macro bodies.
            def _track_lineno(ln_no: int) -> bool:
                nonlocal max_top_line, cur_src_line
                if ln_no < max_top_line:
                    return True
                if ln_no > max_top_line:
                    if in_concat:
                        cur_src_line += ln_no - max_top_line
                    else:
                        cur_src_line = ln_no
                    max_top_line = ln_no
                return False

            # 1. Word-emitting lines (instructions or .WORD data)
            m = WORD_LINE_RE.match(raw)
            if m:
                ln_no = int(m.group(1))
                is_macro = _track_lineno(ln_no)
                addr = int(m.group(2), 8) & 0xFFFF
                vals = []
                rels = []
                for g in (m.group(3), m.group(4), m.group(5)):
                    if g:
                        is_rel = g.endswith("'")
                        vals.append(int(g.rstrip("'"), 8) & 0xFFFF)
                        rels.append(is_rel)
                text = m.group(6)
                has_lbl, rest = _strip_labels(text)
                tok = _statement_token(rest)
                if not rest or rest.startswith(";"):
                    # Should not happen for real instructions; treat as data/non-code.
                    is_data = True
                elif tok in DATA_DIRECTIVES:
                    is_data = True
                elif tok in NON_CODE_DIRECTIVES:
                    continue
                else:
                    is_data = False
                lines.append(LineInfo(
                    line_no=ln_no,
                    address=addr,
                    values=tuple(vals),
                    val_rel=tuple(rels),
                    text=text,
                    raw=raw,
                    is_data=is_data,
                    is_macro=is_macro,
                    has_label=has_lbl or pending_label,
                    src_file=cur_file,
                    src_line=cur_src_line,
                    ignore_rules=_parse_ignore(text),
                ))
                pending_label = False
                continue

            # 2. Byte-data lines (.BYTE / .ASCIZ / .ASCII)
            m = BYTE_LINE_RE.match(raw)
            if m:
                ln_no = int(m.group(1))
                is_macro = _track_lineno(ln_no)
                addr = int(m.group(2), 8) & 0xFFFF
                text = m.group(4)
                has_lbl, _ = _strip_labels(text)
                lines.append(LineInfo(
                    line_no=ln_no,
                    address=addr,
                    values=(),
                    val_rel=(),
                    text=text,
                    raw=raw,
                    is_data=True,
                    is_macro=is_macro,
                    has_label=has_lbl or pending_label,
                    src_file=cur_file,
                    src_line=cur_src_line,
                ))
                pending_label = False
                continue

            # 3. Address-only lines (standalone label in MACRO.SAV, EQU, .=, .BLKB/.BLKW, .IF)
            m = ADDR_ONLY_RE.match(raw)
            if m:
                ln_no = int(m.group(1))
                is_macro = _track_lineno(ln_no)
                addr = int(m.group(2), 8) & 0xFFFF
                text = m.group(3)
                s = text.lstrip()
                # EQU assignment or location counter assignment: emits nothing, not a label.
                if EQU_RE.match(s) or LOC_RE.match(s):
                    continue
                has_lbl, rest = _strip_labels(text)
                tok = _statement_token(rest)
                if tok in DATA_DIRECTIVES:
                    lines.append(LineInfo(
                        line_no=ln_no,
                        address=addr,
                        values=(),
                        val_rel=(),
                        text=text,
                        raw=raw,
                        is_data=True,
                        is_macro=is_macro,
                        has_label=has_lbl or pending_label,
                        src_file=cur_file,
                        src_line=cur_src_line,
                    ))
                    pending_label = False
                elif has_lbl and (not rest or rest.startswith(";")):
                    pending_label = True
                continue

            # 4. Lines without an address column (standalone labels in macro11, comments, etc.)
            m = NO_ADDR_RE.match(raw)
            if m:
                ln_no = int(m.group(1))
                _track_lineno(ln_no)
                text = m.group(2)
                s = text.lstrip()
                if not s or s.startswith(";"):
                    continue
                if EQU_RE.match(s) or LOC_RE.match(s):
                    continue
                has_lbl, rest = _strip_labels(text)
                if has_lbl and (not rest or rest.startswith(";")):
                    pending_label = True
                continue

    return lines


# ---- PDP-11 opcode helpers -------------------------------------------------

def _s16(v: int) -> int:
    v &= 0xFFFF
    return v - 0x10000 if v >= 0x8000 else v


def _is_br(op: int) -> bool:
    return (op & 0xFF00) == 0x0100


def _br_offset(op: int) -> int:
    """Byte offset from the branch's own address to its target."""
    disp = op & 0xFF
    if disp >= 0x80:
        disp -= 0x100
    return disp * 2 + 2


def _is_valid_br_offset(offset: int) -> bool:
    """True iff `offset = dest - branch_addr` fits a PDP-11 BR/Bxx (-254..+256, even)."""
    return (offset & 1) == 0 and -254 <= offset <= 256


def _is_valid_sob_offset(sob_addr: int, dest_addr: int) -> bool:
    """True iff SOB at sob_addr can reach dest_addr (backward 0..63 words from sob_addr+2)."""
    delta = _s16(dest_addr - sob_addr)
    return (delta & 1) == 0 and -124 <= delta <= 0


def _is_jmp(op: int) -> bool:
    return op == 0x0077  # 000167 JMP PC-rel


def _is_return(op: int) -> bool:
    return op == 0x0087  # 000207 RTS PC (RETURN)


def _is_call(op: int) -> bool:
    return op == 0x09F7  # 004767 JSR PC, PC-rel (CALL)


def _is_clr(op: int) -> bool:
    return (op & 0x7FF8) == 0x0A00  # 00500x CLR / 10500x CLRB Rx


def _is_mov_imm(op: int) -> bool:
    return (op & 0x7FF8) == 0x15C0  # 01270x MOV / 11270x MOVB #n,Rx


def _is_tst(op: int) -> bool:
    return (op & 0x7FF8) == 0x0BC0  # 00570x TST / 10570x TSTB Rx


def _is_inc(op: int) -> bool:
    return (op & 0x7FF8) == 0x0A80  # 00520x INC / 10520x INCB Rx


def _is_dec(op: int) -> bool:
    return (op & 0x7FF8) == 0x0AC0  # 00530x DEC / 10530x DECB Rx


def _is_add_imm(op: int) -> bool:
    return (op & 0xFFF8) == 0x65C0  # 06270x ADD #n,Rx


def _is_sub_imm(op: int) -> bool:
    return (op & 0xFFF8) == 0xE5C0  # 16270x SUB #n,Rx


def _is_bic_imm(op: int) -> bool:
    return (op & 0x7FF8) == 0x45C0  # 04270x BIC / 14270x BICB #n,Rx


def _is_bis_imm(op: int) -> bool:
    return (op & 0x7FF8) == 0x55C0  # 05270x BIS / 15270x BISB #n,Rx


_COND_HI = frozenset({
    0x0200, 0x0300,  # BNE, BEQ
    0x0400, 0x0500, 0x0600, 0x0700,  # BGE, BLT, BGT, BLE
    0x8000, 0x8100,  # BPL, BMI
    0x8200, 0x8300,  # BHI, BLOS
    0x8400, 0x8500,  # BVC, BVS
    0x8600, 0x8700,  # BCC/BHIS, BCS/BLO
})


def _is_cond_branch(op: int) -> bool:
    return (op & 0xFF00) in _COND_HI


def _rel_target(line: LineInfo) -> int:
    """Resolve destination address of a 000167 JMP or 004767 CALL."""
    if line.val2_is_abs_target:
        return line.val2
    return (line.address + line.val2 + 4) & 0xFFFF


def _reg_delta(line: LineInfo):
    """Return (delta, is_inc_dec) for word INC/DEC Rx or ADD/SUB #n,Rx, else None."""
    op = line.opcode
    if (op & 0xFFF8) == 0x0A80:
        return (1, True)
    if (op & 0xFFF8) == 0x0AC0:
        return (-1, True)
    if len(line.values) >= 2:
        if _is_add_imm(op):
            return (_s16(line.val2), False)
        if _is_sub_imm(op):
            return (-_s16(line.val2), False)
    return None


def _sets_flags_for_tst(prev_op: int, tst_op: int) -> bool:
    """True iff prev_op already set N/Z flags matching tst_op (TST vs TSTB) on same Rx."""
    if not (_is_clr(prev_op) or _is_mov_imm(prev_op) or _is_inc(prev_op)
            or _is_dec(prev_op) or _is_add_imm(prev_op) or _is_sub_imm(prev_op)
            or _is_bic_imm(prev_op) or _is_bis_imm(prev_op)):
        return False
    prev_is_byte = bool(prev_op & 0x8000) and not _is_sub_imm(prev_op)
    tst_is_byte = bool(tst_op & 0x8000)
    if prev_is_byte == tst_is_byte:
        return True
    # Word CLR sets both bytes to 0, so a following TSTB is also redundant.
    if prev_op & 0xFFF8 == 0x0A00 and tst_is_byte:
        return True
    # MOVB #n,Rx sign-extends into all 16 bits, so word N/Z == byte N/Z.
    if (prev_op & 0xFFF8) == 0x95C0 and not tst_is_byte:
        return True
    return False


def _movb_src_uses_reg(prev_op: int, reg: int) -> bool:
    """True if the source operand of MOVB src,Rx references register `reg`."""
    src_field = (prev_op >> 6) & 0o77
    src_reg = src_field & 7
    # PC-relative / immediate / absolute modes (reg 7, modes 2/3/6/7) never depend on R0..R6.
    if src_reg == 7 and (src_field >> 3) in (2, 3, 6, 7):
        return False
    return src_reg == reg


# ---- Rule engine -----------------------------------------------------------

def lint_lines(lines: list, lst_file: str = "", *,
               include_macros: bool = False,
               respect_ignore: bool = True,
               only_rules: set = None,
               skip_rules: set = None) -> list:
    """Run all 41 peephole rules on parsed listing lines."""
    # O(1) lookup from address to the first code instruction at that address.
    addr_map = {}
    for ln in lines:
        if not ln.is_data and ln.values and ln.address not in addr_map:
            addr_map[ln.address] = ln

    issues = []

    def emit(rule: str, msg: str, line: LineInfo, line2: LineInfo = None):
        if only_rules and rule not in only_rules:
            return
        if skip_rules and rule in skip_rules:
            return
        if not include_macros:
            if line.is_macro or (line2 is not None and line2.is_macro):
                return
        if respect_ignore:
            if "ALL" in line.ignore_rules or rule in line.ignore_rules:
                return
            if line2 is not None and ("ALL" in line2.ignore_rules or rule in line2.ignore_rules):
                return
        issues.append(Issue(rule=rule, message=msg, line=line, line2=line2, lst_file=lst_file))

    for idx, line in enumerate(lines):
        if line.is_data or not line.values:
            continue

        prev = lines[idx - 1] if idx > 0 else None
        prev_adj = (prev is not None and not prev.is_data and bool(prev.values)
                    and prev.end_address == line.address)
        prev_op = prev.opcode if prev_adj else 0
        op = line.opcode
        has_val2 = len(line.values) >= 2

        # ---- Control-flow rules (R01..R16, R37..R38) ----
        if _is_return(op):
            if prev_adj and _is_call(prev_op):
                note = " (keep labelled RETURN)" if line.has_label else ""
                emit("R01", f"CALL / RETURN, could be replaced with JMP{note}", prev, line)
                continue

        elif _is_call(op) and has_val2:
            dest_addr = _rel_target(line)
            dest = addr_map.get(dest_addr)
            if dest is not None:
                if _is_br(dest.opcode):
                    emit("R37", "CALL points to BR, could be replaced with direct CALL", line, dest)
                    continue
                if _is_jmp(dest.opcode):
                    emit("R38", "CALL points to JMP, could be replaced with direct CALL", line, dest)
                    continue

        elif _is_jmp(op) and has_val2:
            dest_addr = _rel_target(line)
            offset = _s16(dest_addr - line.address)

            if dest_addr == ((line.address + 4) & 0xFFFF):
                emit("R02", "JMP points after itself, could be removed", line)
                continue

            if _is_valid_br_offset(offset):
                emit("R03", "JMP on short distance, could be replaced with BR", line)
                continue

            dest = addr_map.get(dest_addr)
            if dest is not None:
                if _is_br(dest.opcode):
                    emit("R04", "JMP points to BR, could be replaced with direct JMP", line, dest)
                    continue
                if _is_jmp(dest.opcode):
                    emit("R05", "JMP points to JMP, could be replaced with direct JMP", line, dest)
                    continue
                if _is_return(dest.opcode):
                    emit("R06", "JMP points to RETURN, could be replaced with RETURN", line, dest)
                    continue

        elif _is_br(op):
            offset = _br_offset(op)
            dest_addr = (line.address + offset) & 0xFFFF

            if offset == 2:
                emit("R07", "BR points after itself, could be removed", line)
                continue

            # R08: Bxx skips right over BR -> inverted condition
            if prev_adj and not line.has_label and _is_cond_branch(prev_op) and (prev_op & 0xFF) == 1:
                emit("R08", "Condition Bxx steps over BR, could be replaced with inverted condition", prev, line)
                continue

            dest = addr_map.get(dest_addr)
            if dest is not None:
                if _is_br(dest.opcode):
                    dest2 = (dest.address + _br_offset(dest.opcode)) & 0xFFFF
                    if _is_valid_br_offset(_s16(dest2 - line.address)):
                        emit("R09", "BR points to BR, could be replaced with direct BR", line, dest)
                    continue
                if _is_jmp(dest.opcode):
                    dest2 = _rel_target(dest)
                    if _is_valid_br_offset(_s16(dest2 - line.address)):
                        emit("R10", "BR points to JMP, could be replaced with direct BR", line, dest)
                    continue
                if _is_return(dest.opcode):
                    emit("R11", "BR points to RETURN, could be replaced with RETURN", line, dest)
                    continue

        elif _is_cond_branch(op):
            offset = _br_offset(op)
            if offset == 0:
                emit("R12", "Condition Bxx points to itself (dead cycle)", line)
                continue
            if offset == 2:
                emit("R13", "Condition Bxx points right after it (useless)", line)
                continue

            dest_addr = (line.address + offset) & 0xFFFF
            dest = addr_map.get(dest_addr)
            if dest is not None and _is_br(dest.opcode):
                dest2 = (dest.address + _br_offset(dest.opcode)) & 0xFFFF
                if _is_valid_br_offset(_s16(dest2 - line.address)):
                    emit("R14", "Condition Bxx points to BR, could be replaced with direct Bxx", line, dest)
                    continue

            # R15 / R16: INC/DEC Rx + backward BNE -> SOB Rx
            if prev_adj and not line.has_label and (op & 0xFF00) == 0x0200:
                reg = prev_op & 7
                if reg < 6 and _is_valid_sob_offset(prev.address, dest_addr):
                    if (prev_op & 0xFFF8) == 0x0A80:
                        emit("R15", f"INC R{reg} + BNE could be replaced with SOB R{reg}", prev, line)
                        continue
                    if (prev_op & 0xFFF8) == 0x0AC0:
                        emit("R16", f"DEC R{reg} + BNE could be replaced with SOB R{reg}", prev, line)
                        continue

        # ---- Register arithmetic pair rules (R39..R41) ----
        if prev_adj and not line.has_label and (prev_op & 7) == (op & 7):
            d_prev = _reg_delta(prev)
            d_cur = _reg_delta(line)
            if d_prev is not None and d_cur is not None:
                pv, p_id = d_prev
                cv, c_id = d_cur
                if p_id and c_id and pv + cv == 0:
                    emit("R41",
                         "INC Rx / DEC Rx cancel out, could be removed "
                         "(or replaced with TST Rx if the flags are needed)",
                         prev, line)
                    continue
                if not (p_id and c_id):
                    rule_id = "R39" if (p_id or c_id) else "R40"
                    label = ("INC/DEC Rx / ADD/SUB #n,Rx" if (p_id or c_id)
                             else "ADD/SUB #n,Rx / ADD/SUB #m,Rx")
                    net = _s16(pv + cv)
                    reg = f"R{op & 7}"
                    if net == 0:
                        repl = "nothing (net effect is zero, both could be removed)"
                    elif net == 1:
                        repl = f"INC {reg}"
                    elif net == -1:
                        repl = f"DEC {reg}"
                    elif net > 0:
                        repl = f"a single ADD #{net}.,{reg}"
                    else:
                        repl = f"a single SUB #{-net}.,{reg}"
                    emit(rule_id, f"{label}, could be replaced with {repl} (condition flags may differ)",
                         prev, line)
                    continue

        # ---- Dead CLR / redundant TST (R17..R18) ----
        if prev_adj and _is_clr(prev_op) and _is_mov_imm(op) and has_val2 and (prev_op & 7) == (op & 7):
            emit("R17", "CLR Rx / MOV #n,Rx, CLR is dead (overwritten), could be removed", prev, line)
            continue

        if (prev_adj and not line.has_label and _is_tst(op)
                and (prev_op & 7) == (op & 7) and _sets_flags_for_tst(prev_op, op)):
            emit("R18", "TST Rx is redundant, previous instruction already set the flags, could be removed",
                 prev, line)
            continue

        # ---- Single-instruction immediate simplifications (R19..R36) ----
        if (op & 0xFE00) == 0x7800 and (op & 0x0038) == 0 and ((op >> 6) & 7) == (op & 7):
            emit("R36", "XOR Rn,Rn, could be replaced with CLR Rn", line)
            continue

        if not has_val2:
            continue

        if (op & 0x7FF8) == 0x15C0 and line.val2 == 0:
            emit("R19", "MOV/MOVB #0,Rx, could be replaced with CLR Rx", line)
            continue

        if (op & 0x7FC0) == 0x15C0 and (op & 0x0038) != 0 and line.val2 == 0:
            emit("R20", "MOV/MOVB #0,addr, could be replaced with CLR/CLRB addr", line)
            continue

        if (op & 0x7FF8) == 0x25C0 and line.val2 == 0:
            repl = "TSTB Rx" if (op & 0x8000) else "TST Rx"
            emit("R21", f"CMP/CMPB #0,Rx, could be replaced with {repl}", line)
            continue

        if (op & 0x7FF8) == 0x55C0 and line.val2 == 0:
            emit("R22", "BIS/BISB #0,Rx is a no-op, could be removed", line)
            continue

        if (op & 0xFE3F) == 0x7417:  # 072R27 ASH #n,Rx
            if line.val2 == 0:
                emit("R30", "ASH #0,Rx is useless, could be removed", line)
                continue
            if line.val2 == 1:
                emit("R32", "ASH #1,Rx, could be replaced with ASL Rx", line)
                continue
            if line.val2 == 2:
                emit("R33", "ASH #2,Rx, could be replaced with ASL Rx / ASL Rx", line)
                continue
            if line.val2 == 0xFFFF:
                emit("R34", "ASH #-1,Rx, could be replaced with ASR Rx", line)
                continue
            if line.val2 == 0xFFFE:
                emit("R35", "ASH #-2,Rx, could be replaced with ASR Rx / ASR Rx", line)
                continue

        if (op & 0xFE3F) == 0x7617 and line.val2 == 0:  # 073R27 ASHC #0,Rx
            emit("R31", "ASHC #0,Rx is useless, could be removed", line)
            continue

        if (op & 0xFFF8) == 0x65C0 and line.val2 == 0:
            emit("R23", "ADD #0,Rx is a no-op, could be removed", line)
            continue

        if (op & 0xFFF8) == 0xE5C0 and line.val2 == 0:
            emit("R24", "SUB #0,Rx is a no-op, could be removed", line)
            continue

        if (op & 0xFFF8) == 0x65C0 and line.val2 == 1:
            emit("R25", "ADD #1,Rx, could be replaced with INC Rx", line)
            continue

        if (op & 0xFFF8) == 0xE5C0 and line.val2 == 1:
            emit("R26", "SUB #1,Rx, could be replaced with DEC Rx", line)
            continue

        # R27: MOVB src,Rx / BIC #177400,Rx -> CLR Rx / BISB src,Rx (only when src doesn't use Rx)
        if (prev_adj and not line.has_label
                and (prev_op & 0xF038) == 0x9000
                and (op & 0xFFF8) == 0x45C0 and line.val2 == 0xFF00
                and (prev_op & 7) == (op & 7)
                and not _movb_src_uses_reg(prev_op, op & 7)):
            emit("R27", "MOVB addr,Rx / BIC #177400,Rx, could be replaced with CLR Rx / BISB addr,Rx",
                 prev, line)
            continue

        if (op & 0xFFF8) == 0x45C0 and line.val2 == 0x00FF:
            emit("R28", "BIC #000377,Rx, could be replaced with CLRB Rx", line)
            continue

        if (op & 0x7FF8) == 0x45C0 and line.val2 == 0xFFFF:
            repl = "CLRB Rx" if (op & 0x8000) else "CLR Rx"
            emit("R29", f"BIC #177777,Rx, could be replaced with {repl}", line)
            continue

    return issues


def lint_file(path: Path, **kwargs) -> list:
    lines = parse_listing(path)
    return lint_lines(lines, lst_file=str(path), **kwargs)


def _loc(ln: LineInfo) -> str:
    return f"{ln.src_file}:{ln.src_line} ({ln.address:06o})"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("files", nargs="*", type=Path,
                    help="listing file(s) to check (default: build/*.lst)")
    ap.add_argument("--build-dir", type=Path, default=REPO_ROOT / "build",
                    help="build directory for default listings (default: build)")
    ap.add_argument("--rule", default="",
                    help="comma-separated rule IDs to run (e.g. R01,R03)")
    ap.add_argument("--ignore", default="",
                    help="comma-separated rule IDs to skip (e.g. R15,R27)")
    ap.add_argument("--include-macros", action="store_true",
                    help="also report issues inside macro expansions (SYSMAC.SML)")
    ap.add_argument("--no-ignore-comments", action="store_true",
                    help="ignore inline `; lint-ok` suppression comments")
    ap.add_argument("--summary", action="store_true",
                    help="print summary counts by rule and source file")
    ap.add_argument("--list-rules", action="store_true",
                    help="print all 41 implemented rules and exit")
    ap.add_argument("--json", action="store_true",
                    help="output issues as JSON")
    ap.add_argument("--fail", action="store_true",
                    help="exit with code 1 if any issues are found")
    args = ap.parse_args(argv)

    if args.list_rules:
        for rid, desc in RULES.items():
            print(f"{rid}  {desc}")
        return 0

    only_rules = {r.strip().upper() for r in args.rule.split(",") if r.strip()}
    skip_rules = {r.strip().upper() for r in args.ignore.split(",") if r.strip()}
    bad = (only_rules | skip_rules) - set(RULES)
    if bad:
        sys.exit(f"error: unknown rule ID(s): {', '.join(sorted(bad))}")

    if args.files:
        targets = args.files
    else:
        targets = [args.build_dir / name for name in DEFAULT_LISTINGS]

    missing = [p for p in targets if not p.exists()]
    if missing:
        sys.exit(f"error: listing file(s) not found: {', '.join(str(p) for p in missing)}")

    all_issues = []
    for p in targets:
        all_issues.extend(lint_file(
            p,
            include_macros=args.include_macros,
            respect_ignore=not args.no_ignore_comments,
            only_rules=only_rules or None,
            skip_rules=skip_rules or None,
        ))

    if args.json:
        payload = [
            {
                "rule": it.rule,
                "message": it.message,
                "lst_file": it.lst_file,
                "src_file": it.line.src_file,
                "src_line": it.line.src_line,
                "address": f"{it.line.address:06o}",
                "line": it.line.raw,
                "line2": it.line2.raw if it.line2 else None,
            }
            for it in all_issues
        ]
        print(json.dumps(payload, indent=2))
    elif args.summary:
        by_rule = Counter(it.rule for it in all_issues)
        by_src = Counter(it.line.src_file for it in all_issues)
        print(f"Total issues: {len(all_issues)} across {len(targets)} listing(s)")
        if by_rule:
            print("\nBy rule:")
            for rid, cnt in by_rule.most_common():
                print(f"  {rid}  {cnt:4d}  {RULES[rid]}")
            print("\nBy source:")
            for src, cnt in by_src.most_common():
                print(f"  {src:28s}  {cnt:4d}")
    else:
        for it in all_issues:
            print(f"[{it.rule}] {_loc(it.line)}: {it.message}")
            print(f"  {it.line.raw}")
            if it.line2 is not None:
                print(f"  {it.line2.raw}")
        print(f"DONE, {len(all_issues)} issue(s) found across {len(targets)} listing(s).")

    return 1 if (args.fail and all_issues) else 0


if __name__ == "__main__":
    raise SystemExit(main())
