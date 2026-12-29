/*  pdp11_asm.cpp -- KM1801VM2 / PDP-11 inline assembler & region exporter. */
#include "pdp11_asm.h"

#include <algorithm>
#include <cctype>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <set>
#include <sstream>
#include <unordered_map>

namespace uknc {

namespace {

std::string Trim(const std::string& s)
{
    size_t a = 0, b = s.size();
    while (a < b && isspace((unsigned char)s[a])) a++;
    while (b > a && isspace((unsigned char)s[b - 1])) b--;
    return s.substr(a, b - a);
}

std::string Upper(const std::string& s)
{
    std::string r = s;
    for (char& c : r) c = (char)toupper((unsigned char)c);
    return r;
}

bool ParseReg(const std::string& s, int* regOut)
{
    std::string u = Upper(Trim(s));
    if (u == "SP") { *regOut = 6; return true; }
    if (u == "PC") { *regOut = 7; return true; }
    if (u.size() == 2 && u[0] == 'R' && u[1] >= '0' && u[1] <= '7') {
        *regOut = u[1] - '0';
        return true;
    }
    return false;
}

bool ParseSignedOrExpr(const std::string& raw, const SymbolTable* syms, uint16_t* outVal)
{
    std::string s = Trim(raw);
    if (s.empty()) return false;
    // Parse left-to-right sum/difference of signed terms so "-10+2" == -6, not -(10+2).
    uint16_t acc = 0;
    size_t i = 0, n = s.size();
    while (i < n) {
        int sign = 1;
        while (i < n && (s[i] == '+' || s[i] == '-' || isspace((unsigned char)s[i]))) {
            if (s[i] == '-') sign = -sign;
            i++;
        }
        size_t start = i;
        while (i < n && s[i] != '+' && s[i] != '-' && !isspace((unsigned char)s[i])) i++;
        if (i == start) return false;
        uint16_t term = 0;
        if (!ParseValueOrSymbol(s.substr(start, i - start), syms, &term)) return false;
        acc = (sign < 0) ? (uint16_t)(acc - term) : (uint16_t)(acc + term);
        while (i < n && isspace((unsigned char)s[i])) i++;
        if (i < n && s[i] != '+' && s[i] != '-') return false;
    }
    *outVal = acc;
    return true;
}

struct OperandEnc {
    uint16_t modeReg = 0; // 6-bit (mode<<3 | reg)
    bool hasExt = false;
    uint16_t extWord = 0;
    bool isPcRel = false; // extWord is target address, needs (target - (pcAfterExt))
};

// Parse one PDP-11 operand into 6-bit mode/reg + optional extension word.
bool ParseOperand(const std::string& raw, const SymbolTable* syms, OperandEnc* out, std::string& err)
{
    std::string s = Trim(raw);
    if (s.empty()) { err = "empty operand"; return false; }

    bool deferred = false;
    if (s[0] == '@') {
        deferred = true;
        s = Trim(s.substr(1));
    }

    // Immediate: #expr  (mode 2, reg 7) or Absolute: @#expr (mode 3, reg 7)
    if (!s.empty() && s[0] == '#') {
        uint16_t val = 0;
        if (!ParseSignedOrExpr(s.substr(1), syms, &val)) {
            err = "bad immediate/absolute value: " + s;
            return false;
        }
        out->modeReg = (uint16_t)((deferred ? 030 : 020) | 7);
        out->hasExt = true;
        out->extWord = val;
        out->isPcRel = false;
        return true;
    }

    // Register direct: Rn (mode 0) or @Rn (mode 1)
    int r = -1;
    if (ParseReg(s, &r)) {
        out->modeReg = (uint16_t)((deferred ? 010 : 000) | r);
        out->hasExt = false;
        return true;
    }

    // Autodecrement: -(Rn) (mode 4) or @-(Rn) (mode 5)
    if (s.size() >= 5 && s[0] == '-' && s[1] == '(' && s.back() == ')') {
        if (ParseReg(s.substr(2, s.size() - 3), &r)) {
            out->modeReg = (uint16_t)((deferred ? 050 : 040) | r);
            out->hasExt = false;
            return true;
        }
    }

    // Autoincrement: (Rn)+ (mode 2) or @(Rn)+ (mode 3)
    if (s.size() >= 5 && s[0] == '(' && s.size() >= 2 && s[s.size() - 2] == ')' && s.back() == '+') {
        if (ParseReg(s.substr(1, s.size() - 3), &r)) {
            out->modeReg = (uint16_t)((deferred ? 030 : 020) | r);
            out->hasExt = false;
            return true;
        }
    }

    // Register deferred: (Rn) (mode 1) or @(Rn) (mode 7 with index 0)
    if (s.size() >= 4 && s[0] == '(' && s.back() == ')') {
        if (ParseReg(s.substr(1, s.size() - 2), &r)) {
            if (!deferred) {
                out->modeReg = (uint16_t)(010 | r);
                out->hasExt = false;
                return true;
            } else {
                out->modeReg = (uint16_t)(070 | r);
                out->hasExt = true;
                out->extWord = 0;
                out->isPcRel = false;
                return true;
            }
        }
    }

    // Indexed: expr(Rn) (mode 6) or @expr(Rn) (mode 7)
    auto lp = s.rfind('(');
    if (lp != std::string::npos && s.back() == ')' && lp > 0) {
        std::string regPart = s.substr(lp + 1, s.size() - lp - 2);
        if (ParseReg(regPart, &r)) {
            uint16_t disp = 0;
            if (!ParseSignedOrExpr(s.substr(0, lp), syms, &disp)) {
                err = "bad index displacement: " + s.substr(0, lp);
                return false;
            }
            out->modeReg = (uint16_t)((deferred ? 070 : 060) | r);
            out->hasExt = true;
            out->extWord = disp;
            out->isPcRel = false;
            return true;
        }
    }

    // PC-relative: addr (mode 6, reg 7) or @addr (mode 7, reg 7)
    uint16_t target = 0;
    if (ParseSignedOrExpr(s, syms, &target)) {
        out->modeReg = (uint16_t)((deferred ? 070 : 060) | 7);
        out->hasExt = true;
        out->extWord = target;
        out->isPcRel = true;
        return true;
    }

    err = "cannot parse operand: " + raw;
    return false;
}

enum class OpKind {
    NoOp,
    SingleOp,
    DoubleOp,
    Branch,
    RegDst,     // JSR, XOR: op | (reg<<6) | dst
    RegSrc,     // MUL, DIV, ASH, ASHC: op | (reg<<6) | src
    Sob,        // SOB reg, target
    Rts,        // RTS reg
    Fis,        // FADD/FSUB/FMUL/FDIV reg
    Trap8,      // EMT/TRAP n (0..255)
    Mark6,      // MARK n (0..63)
    Spl3,       // SPL n (0..7)
    CallAlias,  // CALL dst -> JSR PC, dst
    RetAlias,   // RET -> RTS PC
};

struct OpDesc {
    const char* name;
    OpKind kind;
    uint16_t base;
};

static const OpDesc kOpTable[] = {
    // 0-operand (incl. KM1801VM2 HALT-mode opcodes)
    {"HALT",  OpKind::NoOp, 0000000},
    {"WAIT",  OpKind::NoOp, 0000001},
    {"RTI",   OpKind::NoOp, 0000002},
    {"BPT",   OpKind::NoOp, 0000003},
    {"IOT",   OpKind::NoOp, 0000004},
    {"RESET", OpKind::NoOp, 0000005},
    {"RTT",   OpKind::NoOp, 0000006},
    {"MFPT",  OpKind::NoOp, 0000007},
    {"START", OpKind::NoOp, 0000012},
    {"STEP",  OpKind::NoOp, 0000016},
    {"RSEL",  OpKind::NoOp, 0000020},
    {"MFUS",  OpKind::NoOp, 0000021},
    {"RCPC",  OpKind::NoOp, 0000022},
    {"RCPS",  OpKind::NoOp, 0000024},
    {"MTUS",  OpKind::NoOp, 0000031},
    {"WCPC",  OpKind::NoOp, 0000032},
    {"WCPS",  OpKind::NoOp, 0000034},
    {"NOP",   OpKind::NoOp, 0000240},
    {"CLC",   OpKind::NoOp, 0000241},
    {"CLV",   OpKind::NoOp, 0000242},
    {"CLVC",  OpKind::NoOp, 0000243},
    {"CLZ",   OpKind::NoOp, 0000244},
    {"CLZC",  OpKind::NoOp, 0000245},
    {"CLZV",  OpKind::NoOp, 0000246},
    {"CLZVC", OpKind::NoOp, 0000247},
    {"CLN",   OpKind::NoOp, 0000250},
    {"CLNC",  OpKind::NoOp, 0000251},
    {"CLNV",  OpKind::NoOp, 0000252},
    {"CLNVC", OpKind::NoOp, 0000253},
    {"CLNZ",  OpKind::NoOp, 0000254},
    {"CLNZC", OpKind::NoOp, 0000255},
    {"CLNZV", OpKind::NoOp, 0000256},
    {"CCC",   OpKind::NoOp, 0000257},
    {"NOP260",OpKind::NoOp, 0000260},
    {"SEC",   OpKind::NoOp, 0000261},
    {"SEV",   OpKind::NoOp, 0000262},
    {"SEVC",  OpKind::NoOp, 0000263},
    {"SEZ",   OpKind::NoOp, 0000264},
    {"SEZC",  OpKind::NoOp, 0000265},
    {"SEZV",  OpKind::NoOp, 0000266},
    {"SEZVC", OpKind::NoOp, 0000267},
    {"SEN",   OpKind::NoOp, 0000270},
    {"SENC",  OpKind::NoOp, 0000271},
    {"SENV",  OpKind::NoOp, 0000272},
    {"SENVC", OpKind::NoOp, 0000273},
    {"SENZ",  OpKind::NoOp, 0000274},
    {"SENZC", OpKind::NoOp, 0000275},
    {"SENZV", OpKind::NoOp, 0000276},
    {"SCC",   OpKind::NoOp, 0000277},
    {"RETURN",OpKind::RetAlias, 0000207},
    {"RET",   OpKind::RetAlias, 0000207},
    // Single-operand
    {"JMP",   OpKind::SingleOp, 0000100},
    {"SWAB",  OpKind::SingleOp, 0000300},
    {"CLR",   OpKind::SingleOp, 0005000}, {"CLRB", OpKind::SingleOp, 0105000},
    {"COM",   OpKind::SingleOp, 0005100}, {"COMB", OpKind::SingleOp, 0105100},
    {"INC",   OpKind::SingleOp, 0005200}, {"INCB", OpKind::SingleOp, 0105200},
    {"DEC",   OpKind::SingleOp, 0005300}, {"DECB", OpKind::SingleOp, 0105300},
    {"NEG",   OpKind::SingleOp, 0005400}, {"NEGB", OpKind::SingleOp, 0105400},
    {"ADC",   OpKind::SingleOp, 0005500}, {"ADCB", OpKind::SingleOp, 0105500},
    {"SBC",   OpKind::SingleOp, 0005600}, {"SBCB", OpKind::SingleOp, 0105600},
    {"TST",   OpKind::SingleOp, 0005700}, {"TSTB", OpKind::SingleOp, 0105700},
    {"ROR",   OpKind::SingleOp, 0006000}, {"RORB", OpKind::SingleOp, 0106000},
    {"ROL",   OpKind::SingleOp, 0006100}, {"ROLB", OpKind::SingleOp, 0106100},
    {"ASR",   OpKind::SingleOp, 0006200}, {"ASRB", OpKind::SingleOp, 0106200},
    {"ASL",   OpKind::SingleOp, 0006300}, {"ASLB", OpKind::SingleOp, 0106300},
    {"SXT",   OpKind::SingleOp, 0006700},
    {"MTPS",  OpKind::SingleOp, 0106400},
    {"MFPS",  OpKind::SingleOp, 0106700},
    {"CALL",  OpKind::CallAlias, 0004700},
    // Double-operand
    {"MOV",   OpKind::DoubleOp, 0010000}, {"MOVB", OpKind::DoubleOp, 0110000},
    {"CMP",   OpKind::DoubleOp, 0020000}, {"CMPB", OpKind::DoubleOp, 0120000},
    {"BIT",   OpKind::DoubleOp, 0030000}, {"BITB", OpKind::DoubleOp, 0130000},
    {"BIC",   OpKind::DoubleOp, 0040000}, {"BICB", OpKind::DoubleOp, 0140000},
    {"BIS",   OpKind::DoubleOp, 0050000}, {"BISB", OpKind::DoubleOp, 0150000},
    {"ADD",   OpKind::DoubleOp, 0060000},
    {"SUB",   OpKind::DoubleOp, 0160000},
    // Branches
    {"BR",    OpKind::Branch, 0000400},
    {"BNE",   OpKind::Branch, 0001000},
    {"BEQ",   OpKind::Branch, 0001400},
    {"BGE",   OpKind::Branch, 0002000},
    {"BLT",   OpKind::Branch, 0002400},
    {"BGT",   OpKind::Branch, 0003000},
    {"BLE",   OpKind::Branch, 0003400},
    {"BPL",   OpKind::Branch, 0100000},
    {"BMI",   OpKind::Branch, 0100400},
    {"BHI",   OpKind::Branch, 0101000},
    {"BLOS",  OpKind::Branch, 0101400},
    {"BVC",   OpKind::Branch, 0102000},
    {"BVS",   OpKind::Branch, 0102400},
    {"BHIS",  OpKind::Branch, 0103000}, {"BCC", OpKind::Branch, 0103000},
    {"BLO",   OpKind::Branch, 0103400}, {"BCS", OpKind::Branch, 0103400},
    // Register + operand / misc
    {"JSR",   OpKind::RegDst, 0004000},
    {"XOR",   OpKind::RegDst, 0074000},
    {"MUL",   OpKind::RegSrc, 0070000},
    {"DIV",   OpKind::RegSrc, 0071000},
    {"ASH",   OpKind::RegSrc, 0072000},
    {"ASHC",  OpKind::RegSrc, 0073000},
    {"SOB",   OpKind::Sob,    0077000},
    {"RTS",   OpKind::Rts,    0000200},
    {"FADD",  OpKind::Fis,    0075000},
    {"FSUB",  OpKind::Fis,    0075010},
    {"FMUL",  OpKind::Fis,    0075020},
    {"FDIV",  OpKind::Fis,    0075030},
    {"EMT",   OpKind::Trap8,  0104000},
    {"TRAP",  OpKind::Trap8,  0104400},
    {"MARK",  OpKind::Mark6,  0006400},
    {"SPL",   OpKind::Spl3,   0000230},
};

bool SplitTwoArgs(const std::string& args, std::string& a, std::string& b)
{
    int depth = 0;
    for (size_t i = 0; i < args.size(); i++) {
        if (args[i] == '(') depth++;
        else if (args[i] == ')') depth--;
        else if (args[i] == ',' && depth == 0) {
            a = Trim(args.substr(0, i));
            b = Trim(args.substr(i + 1));
            return !a.empty() && !b.empty();
        }
    }
    return false;
}

} // namespace

AsmResult AssemblePdp11(const std::string& text, uint16_t addr, const SymbolTable* syms)
{
    AsmResult res;
    // Strip trailing comment starting with ';'
    std::string s = text;
    auto semi = s.find(';');
    if (semi != std::string::npos) s.resize(semi);
    s = Trim(s);
    if (s.empty()) { res.error = "empty instruction"; return res; }

    // Split mnemonic and rest
    size_t sp = 0;
    while (sp < s.size() && !isspace((unsigned char)s[sp])) sp++;
    std::string mnem = Upper(s.substr(0, sp));
    std::string rest = Trim(s.substr(sp));

    // Raw .WORD directive
    if (mnem == ".WORD" || mnem == "WORD") {
        uint16_t w = 0;
        if (!ParseSignedOrExpr(rest, syms, &w)) { res.error = "bad .WORD value: " + rest; return res; }
        res.ok = true; res.words[0] = w; res.wordCount = 1;
        return res;
    }

    const OpDesc* desc = nullptr;
    for (const auto& d : kOpTable) {
        if (mnem == d.name) { desc = &d; break; }
    }
    if (!desc) {
        res.error = "unknown mnemonic: " + mnem;
        return res;
    }

    uint16_t op = desc->base;
    int nw = 1;
    std::string err;

    switch (desc->kind) {
        case OpKind::NoOp:
        case OpKind::RetAlias:
            if (!rest.empty()) { res.error = mnem + " takes no operands"; return res; }
            break;

        case OpKind::SingleOp:
        case OpKind::CallAlias: {
            OperandEnc dst;
            if (!ParseOperand(rest, syms, &dst, err)) { res.error = err; return res; }
            if ((desc->kind == OpKind::CallAlias || desc->base == 0000100) && (dst.modeReg & 070) == 0) {
                res.error = mnem + " cannot take register-direct mode 0 operand";
                return res;
            }
            op |= dst.modeReg;
            if (dst.hasExt) {
                uint16_t pcAfter = (uint16_t)(addr + 4);
                res.words[nw++] = dst.isPcRel ? (uint16_t)(dst.extWord - pcAfter) : dst.extWord;
            }
            break;
        }

        case OpKind::DoubleOp: {
            std::string sa, sb;
            if (!SplitTwoArgs(rest, sa, sb)) { res.error = mnem + " needs two operands: src, dst"; return res; }
            OperandEnc src, dst;
            if (!ParseOperand(sa, syms, &src, err)) { res.error = err; return res; }
            if (!ParseOperand(sb, syms, &dst, err)) { res.error = err; return res; }
            op |= (uint16_t)((src.modeReg << 6) | dst.modeReg);
            if (src.hasExt) {
                uint16_t pcAfter = (uint16_t)(addr + (nw + 1) * 2);
                res.words[nw++] = src.isPcRel ? (uint16_t)(src.extWord - pcAfter) : src.extWord;
            }
            if (dst.hasExt) {
                uint16_t pcAfter = (uint16_t)(addr + (nw + 1) * 2);
                res.words[nw++] = dst.isPcRel ? (uint16_t)(dst.extWord - pcAfter) : dst.extWord;
            }
            break;
        }

        case OpKind::Branch: {
            uint16_t tgt = 0;
            if (!ParseSignedOrExpr(rest, syms, &tgt)) { res.error = "bad branch target: " + rest; return res; }
            int16_t diff = (int16_t)(tgt - (uint16_t)(addr + 2));
            if (diff & 1) { res.error = "branch target must be even"; return res; }
            int wordOff = diff / 2;
            if (wordOff < -128 || wordOff > 127) {
                res.error = "branch target out of range (-128..+127 words)";
                return res;
            }
            op |= (uint16_t)(wordOff & 0xFF);
            break;
        }

        case OpKind::RegDst: {
            std::string sa, sb;
            if (!SplitTwoArgs(rest, sa, sb)) { res.error = mnem + " needs reg, dst"; return res; }
            int r = -1;
            if (!ParseReg(sa, &r)) { res.error = "expected register: " + sa; return res; }
            OperandEnc dst;
            if (!ParseOperand(sb, syms, &dst, err)) { res.error = err; return res; }
            if (desc->base == 0004000 && (dst.modeReg & 070) == 0) {
                res.error = "JSR cannot take register-direct mode 0 operand";
                return res;
            }
            op |= (uint16_t)((r << 6) | dst.modeReg);
            if (dst.hasExt) {
                uint16_t pcAfter = (uint16_t)(addr + 4);
                res.words[nw++] = dst.isPcRel ? (uint16_t)(dst.extWord - pcAfter) : dst.extWord;
            }
            break;
        }

        case OpKind::RegSrc: {
            // Standard PDP-11 syntax: MUL src, reg (also accept reg, src if 2nd isn't a reg)
            std::string sa, sb;
            if (!SplitTwoArgs(rest, sa, sb)) { res.error = mnem + " needs src, reg"; return res; }
            int r = -1;
            OperandEnc src;
            if (ParseReg(sb, &r)) {
                if (!ParseOperand(sa, syms, &src, err)) { res.error = err; return res; }
            } else if (ParseReg(sa, &r)) {
                if (!ParseOperand(sb, syms, &src, err)) { res.error = err; return res; }
            } else {
                res.error = mnem + " requires a register operand";
                return res;
            }
            op |= (uint16_t)((r << 6) | src.modeReg);
            if (src.hasExt) {
                uint16_t pcAfter = (uint16_t)(addr + 4);
                res.words[nw++] = src.isPcRel ? (uint16_t)(src.extWord - pcAfter) : src.extWord;
            }
            break;
        }

        case OpKind::Sob: {
            std::string sa, sb;
            if (!SplitTwoArgs(rest, sa, sb)) { res.error = "SOB needs reg, target"; return res; }
            int r = -1;
            if (!ParseReg(sa, &r)) { res.error = "expected register: " + sa; return res; }
            uint16_t tgt = 0;
            if (!ParseSignedOrExpr(sb, syms, &tgt)) { res.error = "bad SOB target: " + sb; return res; }
            int16_t back = (int16_t)((uint16_t)(addr + 2) - tgt);
            if ((back & 1) || back < 0 || back > 126) {
                res.error = "SOB target must be 0..63 words behind PC+2";
                return res;
            }
            op |= (uint16_t)((r << 6) | ((back / 2) & 077));
            break;
        }

        case OpKind::Rts:
        case OpKind::Fis: {
            int r = -1;
            if (!ParseReg(rest, &r)) { res.error = "expected register: " + rest; return res; }
            op |= (uint16_t)r;
            break;
        }

        case OpKind::Trap8: {
            uint16_t v = 0;
            if (!rest.empty() && (!ParseSignedOrExpr(rest, syms, &v) || v > 0377)) {
                res.error = "EMT/TRAP operand 0..377";
                return res;
            }
            op |= (uint16_t)(v & 0377);
            break;
        }

        case OpKind::Mark6: {
            uint16_t v = 0;
            if (!ParseSignedOrExpr(rest, syms, &v) || v > 077) { res.error = "MARK operand 0..77"; return res; }
            op |= (uint16_t)(v & 077);
            break;
        }

        case OpKind::Spl3: {
            uint16_t v = 0;
            if (!ParseSignedOrExpr(rest, syms, &v) || v > 7) { res.error = "SPL operand 0..7"; return res; }
            op |= (uint16_t)(v & 7);
            break;
        }
    }

    res.ok = true;
    res.words[0] = op;
    res.wordCount = nw;
    return res;
}

std::string FormatDisasmRegion(const UkncCore& core, ProcTarget proc,
                               uint16_t startAddr, uint16_t endAddr,
                               DisasmExportFormat fmt, bool annotateSymbols)
{
    startAddr &= ~1;
    endAddr &= ~1;
    uint32_t endLim = endAddr;
    if (endLim <= startAddr) endLim = std::min<uint32_t>(0200000, (uint32_t)startAddr + 0100);
    endAddr = (uint16_t)std::min<uint32_t>(0177776, endLim);

    struct Line {
        uint16_t addr;
        uint16_t words[3];
        uint16_t len;
        int jumpDelta;
        uint16_t jumpTarget;
        std::string instr;
        std::string args;
    };

    std::vector<Line> lines;
    std::set<uint16_t> lineAddrs;
    std::set<uint16_t> internalTargets;
    uint32_t cur = startAddr;
    while (cur < endLim && lines.size() < 4096) {
        Line ln;
        ln.addr = (uint16_t)cur;
        ln.len = core.DisasmOne(proc, ln.addr, ln.instr, ln.args, ln.words, &ln.jumpDelta);
        ln.jumpTarget = 0;
        if (ln.jumpDelta != 0)
            ln.jumpTarget = (uint16_t)(ln.addr + ln.jumpDelta * 2);
        lineAddrs.insert(ln.addr);
        lines.push_back(ln);
        cur += (uint32_t)ln.len * 2;
    }
    for (const auto& ln : lines) {
        if (ln.jumpDelta != 0 && lineAddrs.count(ln.jumpTarget))
            internalTargets.insert(ln.jumpTarget);
    }

    auto labelFor = [&](uint16_t a) -> std::string {
        if (annotateSymbols && proc == ProcTarget::CPU) {
            std::string s = core.Symbols().ExactName(a);
            if (!s.empty()) return s;
        }
        if (internalTargets.count(a)) {
            char b[16];
            snprintf(b, sizeof(b), "L%06o", a);
            return b;
        }
        return {};
    };

    auto isNonMacro11Op = [](const std::string& m) -> bool {
        if (m == "NOP260" || m == "START" || m == "STEP" || m == "RSEL" ||
            m == "MFUS" || m == "RCPC" || m == "RCPS" || m == "MTUS" ||
            m == "WCPC" || m == "WCPS")
            return true;
        // Composite CC mnemonics (CLNZ, SEVC, etc.) are not built-ins in macro11;
        // check suffix strictly in {N,Z,V,C} so CLRB is never matched!
        return m.size() >= 4 && (m.rfind("CL", 0) == 0 || m.rfind("SE", 0) == 0)
               && m.find_first_not_of("NZVC", 2) == std::string::npos;
    };

    std::ostringstream body;
    std::set<std::string> seenEqus;
    std::vector<std::pair<std::string, uint16_t>> externalEqus;

    for (const auto& ln : lines) {
        std::string lbl = labelFor(ln.addr);
        std::string argsOut = ln.args;
        std::string comment;

        // Replace branch/call target address with symbolic or auto Lxxxxxx label
        if (ln.jumpDelta != 0) {
            std::string tgtLbl = labelFor(ln.jumpTarget);
            if (tgtLbl.empty() && annotateSymbols && proc == ProcTarget::CPU)
                tgtLbl = core.Symbols().FormatAddr(ln.jumpTarget, 040);
            if (!tgtLbl.empty()) {
                char oct[16];
                snprintf(oct, sizeof(oct), "%06o", ln.jumpTarget);
                auto pos = argsOut.find(oct);
                if (pos != std::string::npos && fmt == DisasmExportFormat::Macro11 &&
                    tgtLbl.find('+') == std::string::npos) {
                    argsOut.replace(pos, 6, tgtLbl);
                    if (!lineAddrs.count(ln.jumpTarget) && seenEqus.insert(tgtLbl).second)
                        externalEqus.push_back({tgtLbl, ln.jumpTarget});
                } else {
                    comment = "-> " + tgtLbl;
                }
            }
        }

        if (fmt == DisasmExportFormat::Macro11) {
            if (!lbl.empty()) body << lbl << ":\n";
            // Emit canonical MACRO-11 mnemonics so bin/macro11 assembles directly
            std::string mInstr = ln.instr;
            std::string mArgs = argsOut;
            if (mInstr == "CALL") { mInstr = "JSR"; mArgs = "PC, " + mArgs; }
            else if (mInstr == "RET" || mInstr == "RETURN") { mInstr = "RTS"; mArgs = "PC"; }
            else if (mInstr == "unknown" || isNonMacro11Op(mInstr)) {
                if (mInstr != "unknown")
                    comment = comment.empty() ? (mInstr + (mArgs.empty() ? "" : " " + mArgs))
                                              : (mInstr + " " + comment);
                mInstr = ".WORD";
                char wb[32];
                if (ln.len == 1)      snprintf(wb, sizeof(wb), "%06o", ln.words[0]);
                else if (ln.len == 2) snprintf(wb, sizeof(wb), "%06o, %06o", ln.words[0], ln.words[1]);
                else                  snprintf(wb, sizeof(wb), "%06o, %06o, %06o", ln.words[0], ln.words[1], ln.words[2]);
                mArgs = wb;
            }
            char wbuf[40];
            if (ln.len == 1)      snprintf(wbuf, sizeof(wbuf), "%06o: %06o", ln.addr, ln.words[0]);
            else if (ln.len == 2) snprintf(wbuf, sizeof(wbuf), "%06o: %06o %06o", ln.addr, ln.words[0], ln.words[1]);
            else                  snprintf(wbuf, sizeof(wbuf), "%06o: %06o %06o %06o", ln.addr, ln.words[0], ln.words[1], ln.words[2]);
            char row[160];
            snprintf(row, sizeof(row), "\t%-7s %-22s ; %s%s%s\n",
                     mInstr.c_str(), mArgs.c_str(), wbuf,
                     comment.empty() ? "" : " ", comment.c_str());
            body << row;
        } else {
            if (!lbl.empty()) body << lbl << ":\n";
            char wbuf[32];
            if (ln.len == 1)      snprintf(wbuf, sizeof(wbuf), "%06o              ", ln.words[0]);
            else if (ln.len == 2) snprintf(wbuf, sizeof(wbuf), "%06o %06o       ", ln.words[0], ln.words[1]);
            else                  snprintf(wbuf, sizeof(wbuf), "%06o %06o %06o", ln.words[0], ln.words[1], ln.words[2]);
            char row[160];
            snprintf(row, sizeof(row), "%06o: %s  %-7s %-20s%s%s\n",
                     ln.addr, wbuf, ln.instr.c_str(), argsOut.c_str(),
                     comment.empty() ? "" : " ; ", comment.c_str());
            body << row;
        }
    }

    std::ostringstream os;
    char hdr[128];
    if (fmt == DisasmExportFormat::Macro11) {
        snprintf(hdr, sizeof(hdr),
            "; Exported by uknc-emu (%s KM1801VM2 disassembly %06o..%06o)\n"
            "\t.ASECT\n",
            proc == ProcTarget::CPU ? "CPU" : "PPU", startAddr, endAddr);
        os << hdr;
        for (const auto& eq : externalEqus) {
            char eb[96];
            snprintf(eb, sizeof(eb), "%s = %06o\n", eq.first.c_str(), eq.second);
            os << eb;
        }
        snprintf(hdr, sizeof(hdr), "\t.=%06o\n\n", startAddr);
        os << hdr << body.str() << "\n\t.END\n";
    } else {
        snprintf(hdr, sizeof(hdr),
            "; UKNC %s Disassembly %06o..%06o (%zu instructions)\n",
            proc == ProcTarget::CPU ? "CPU" : "PPU", startAddr, endAddr, lines.size());
        os << hdr << body.str();
    }
    return os.str();
}

bool ExportDisasmRegionFile(const UkncCore& core, ProcTarget proc,
                            uint16_t startAddr, uint16_t endAddr,
                            DisasmExportFormat fmt, const std::string& path,
                            std::string* outError)
{
    std::string text = FormatDisasmRegion(core, proc, startAddr, endAddr, fmt, true);
    std::ofstream f(path, std::ios::binary | std::ios::trunc);
    if (!f.is_open()) {
        if (outError) *outError = "cannot open output file: " + path;
        return false;
    }
    f << text;
    if (!f.good()) {
        if (outError) *outError = "write failed: " + path;
        return false;
    }
    return true;
}

} // namespace uknc
