/*  commands.cpp -- Unified command interpreter implementation. */
#include "commands.h"
#include "keymap.h"
#include "pdp11_asm.h"

#include <algorithm>
#include <cctype>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <sstream>

namespace uknc {

static std::string Lower(const std::string& s)
{
    std::string r = s;
    for (char& c : r) c = (char)tolower((unsigned char)c);
    return r;
}

static std::string FmtOct6(uint16_t v)
{
    char buf[16];
    snprintf(buf, sizeof(buf), "%06o", v);
    return buf;
}

static std::vector<std::string> Tokenize(const std::string& line, std::vector<bool>* wasQuoted = nullptr)
{
    std::vector<std::string> out;
    if (wasQuoted) wasQuoted->clear();
    size_t i = 0, n = line.size();
    while (i < n) {
        while (i < n && isspace((unsigned char)line[i])) i++;
        if (i >= n) break;
        // '#' starts a comment at start of line, or when followed by whitespace/EOL
        // (preserves PDP-11 immediate/absolute tokens like "#1234", "#SYM", "@#176640").
        if (line[i] == '#' && (out.empty() || i + 1 >= n || isspace((unsigned char)line[i + 1])))
            break;
        if (line[i] == '"') {
            i++;
            std::string tok;
            while (i < n && line[i] != '"') {
                if (line[i] == '\\' && i + 1 < n) { i++; tok.push_back(line[i++]); }
                else tok.push_back(line[i++]);
            }
            if (i < n && line[i] == '"') i++;
            out.push_back(tok);
            if (wasQuoted) wasQuoted->push_back(true);
        } else {
            size_t start = i;
            while (i < n && !isspace((unsigned char)line[i])) i++;
            out.push_back(line.substr(start, i - start));
            if (wasQuoted) wasQuoted->push_back(false);
        }
    }
    return out;
}

static bool EndsWithCI(const std::string& s, const char* suf)
{
    size_t sl = strlen(suf);
    if (s.size() < sl) return false;
    return strcasecmp(s.c_str() + s.size() - sl, suf) == 0;
}

static const char* MemSpaceName(MemSpace sp)
{
    switch (sp) {
        case MemSpace::CPU:    return "cpu";
        case MemSpace::PPU:    return "ppu";
        case MemSpace::Plane0: return "p0";
        case MemSpace::Plane1: return "p1";
        case MemSpace::Plane2: return "p2";
        case MemSpace::ROM:    return "rom";
        case MemSpace::Cart1:  return "cart1";
        case MemSpace::Cart2:  return "cart2";
    }
    return "?";
}

static uint32_t MemSpaceSize(MemSpace sp)
{
    switch (sp) {
        case MemSpace::ROM:   return 32768;
        case MemSpace::Cart1:
        case MemSpace::Cart2: return 24576;
        default:              return 65536;
    }
}

CommandInterpreter::CommandInterpreter(UkncCore& core) : m_core(core) {}

std::string CommandInterpreter::JsonEscape(const std::string& s)
{
    std::string o;
    o.reserve(s.size() + 8);
    for (unsigned char c : s) {
        switch (c) {
            case '"':  o += "\\\""; break;
            case '\\': o += "\\\\"; break;
            case '\n': o += "\\n";  break;
            case '\r': o += "\\r";  break;
            case '\t': o += "\\t";  break;
            default:
                if (c < 0x20) { char b[8]; snprintf(b, sizeof(b), "\\u%04x", c); o += b; }
                else o.push_back((char)c);
        }
    }
    return o;
}

bool CommandInterpreter::ParseAddr(const std::string& tok, uint16_t* out) const
{
    return ParseValueOrSymbol(tok, &m_core.Symbols(), out);
}

bool CommandInterpreter::ParseMemSpace(const std::string& tok, MemSpace* out) const
{
    std::string l = Lower(tok);
    if (l == "cpu") { *out = MemSpace::CPU; return true; }
    if (l == "ppu") { *out = MemSpace::PPU; return true; }
    if (l == "p0" || l == "plane0" || l == "ram0") { *out = MemSpace::Plane0; return true; }
    if (l == "p1" || l == "plane1" || l == "ram1") { *out = MemSpace::Plane1; return true; }
    if (l == "p2" || l == "plane2" || l == "ram2") { *out = MemSpace::Plane2; return true; }
    if (l == "rom") { *out = MemSpace::ROM; return true; }
    if (l == "cart1") { *out = MemSpace::Cart1; return true; }
    if (l == "cart2") { *out = MemSpace::Cart2; return true; }
    return false;
}

std::string CommandInterpreter::Prompt() const
{
    if (!m_core.IsInitialized()) return "UKNC> ";
    bool isCpu = (m_core.ActiveProc() == ProcTarget::CPU);
    uint16_t pc = isCpu ? m_core.Board()->GetCPU()->GetPC() : m_core.Board()->GetPPU()->GetPC();
    char buf[32];
    snprintf(buf, sizeof(buf), "%s:%06o> ", isCpu ? "CPU" : "PPU", pc);
    return buf;
}

std::string CommandInterpreter::FormatRegsJson(ProcTarget proc) const
{
    const CProcessor* p = (proc == ProcTarget::CPU) ? m_core.Board()->GetCPU() : m_core.Board()->GetPPU();
    char buf[512];
    snprintf(buf, sizeof(buf),
        "{\"pc\":\"%06o\",\"sp\":\"%06o\",\"psw\":\"%06o\","
        "\"r0\":\"%06o\",\"r1\":\"%06o\",\"r2\":\"%06o\",\"r3\":\"%06o\",\"r4\":\"%06o\",\"r5\":\"%06o\","
        "\"stopped\":%s,\"halt\":%s}",
        p->GetPC(), p->GetSP(), p->GetPSW(),
        p->GetReg(0), p->GetReg(1), p->GetReg(2),
        p->GetReg(3), p->GetReg(4), p->GetReg(5),
        p->IsStopped() ? "true" : "false",
        p->IsHaltMode() ? "true" : "false");
    return buf;
}

std::string CommandInterpreter::BuildStatusJson() const
{
    const auto& lr = m_core.LastResult();
    const auto& rhc = m_core.GetRealHwConfig();
    const auto rhs = m_core.GetRealHwStats();
    bool strictHw = rhc.strictRam0Rom || rhc.strictDoubleBto || rhc.strictOddAccess || rhc.strictCartContention;
    std::ostringstream os;
    os << "{\"ok\":true"
       << ",\"running\":" << (m_core.IsRunning() ? "true" : "false")
       << ",\"active_proc\":\"" << (m_core.ActiveProc() == ProcTarget::CPU ? "cpu" : "ppu") << "\""
       << ",\"frames\":" << m_core.TotalFrames()
       << ",\"uptime\":" << m_core.UptimeSeconds()
       << ",\"palette\":\"" << GetPaletteLayoutName() << "\""
       << ",\"ay\":" << (m_core.SoundAYEnabled() ? "true" : "false")
       << ",\"sound\":" << (m_core.SoundEnabled() ? "true" : "false")
       << ",\"mouse\":" << (m_core.MouseEnabled() ? "true" : "false")
       << ",\"strict_hw\":" << (strictHw ? "true" : "false")
       << ",\"realhw\":{\"ram0_rom\":" << rhs.ram0RomReads
       << ",\"double_bto\":" << rhs.doubleBtoHalts
       << ",\"odd\":" << rhs.oddAccesses
       << ",\"cart_contention\":" << rhs.cartContention
       << ",\"k1_dropped\":" << rhs.k1Dropped
       << ",\"drop_k1\":" << rhc.dropK1Every
       << ",\"jitter\":" << rhc.jitterSeed
       << ",\"dirty_ram\":" << (rhc.dirtyRam ? "true" : "false") << "}"
       << ",\"last_stop\":\"" << StopReasonName(lr.reason) << "\""
       << ",\"cpu\":" << FormatRegsJson(ProcTarget::CPU)
       << ",\"ppu\":" << FormatRegsJson(ProcTarget::PPU)
       << "}";
    return os.str();
}

std::string CommandInterpreter::FormatRunResult(const RunResult& r) const
{
    std::ostringstream os;
    if (r.reason == StopReason::CpuBreakpoint || r.reason == StopReason::PpuBreakpoint) {
        std::string sym = r.stopIsCpu ? m_core.Symbols().FormatAddr(r.stopPc) : "";
        os << "Stopped at " << (r.stopIsCpu ? "CPU" : "PPU") << " breakpoint " << FmtOct6(r.stopPc);
        if (!sym.empty()) os << " (" << sym << ")";
        os << " after " << r.framesRun << " frames\n";
    } else if (r.reason == StopReason::Watchpoint) {
        os << "Stopped at watchpoint #" << r.watchId << " (" << FmtOct6(r.watchOld)
           << " -> " << FmtOct6(r.watchNew) << ") by " << (r.stopIsCpu ? "CPU" : "PPU")
           << " PC=" << FmtOct6(r.stopPc) << "\n";
    } else if (r.reason == StopReason::TrapBreak) {
        os << "Stopped at " << (r.stopIsCpu ? "CPU" : "PPU") << " trap/IRQ vector "
           << FmtOct6(r.trapVector) << " from PC=" << FmtOct6(r.stopPc) << "\n";
    } else if (r.reason == StopReason::Stalled) {
        os << "[stalled] " << (r.stopIsCpu ? "CPU" : "PPU") << " PC=" << FmtOct6(r.stopPc)
           << " " << r.detail << "\n";
    } else if (r.reason == StopReason::Timeout) {
        os << "[timeout] " << (r.stopIsCpu ? "CPU" : "PPU") << " PC=" << FmtOct6(r.stopPc)
           << " after " << r.framesRun << " frames\n";
    }
    return os.str();
}

CommandResult CommandInterpreter::ExecuteBatch(const std::string& scriptText)
{
    CommandResult total;
    std::istringstream iss(scriptText);
    std::string line;
    std::ostringstream agg;
    while (std::getline(iss, line)) {
        auto r = ExecuteLine(line);
        if (!r.output.empty()) agg << r.output;
        if (!r.pngBytes.empty()) total.pngBytes = std::move(r.pngBytes);
        if (!r.ok) {
            total.ok = false;
            total.error = r.error;
            if (!r.error.empty()) agg << "error: " << r.error << "\n";
            break;
        }
        if (r.shouldQuit) {
            total.shouldQuit = true;
            break;
        }
    }
    total.output = agg.str();
    return total;
}

CommandResult CommandInterpreter::ExecuteLine(const std::string& rawLine)
{
    CommandResult res;
    std::vector<bool> tokQuoted;
    auto tok = Tokenize(rawLine, &tokQuoted);
    if (tok.empty()) return res;

    auto fail = [&](const std::string& msg) -> CommandResult {
        res.ok = false;
        res.error = msg;
        if (m_jsonMode)
            res.output = "{\"ok\":false,\"error\":\"" + JsonEscape(msg) + "\"}\n";
        return res;
    };

    std::string cmd = Lower(tok[0]);
    std::ostringstream out;
    CMotherboard* board = m_core.Board();

    // ---- Help -----------------------------------------------------------
    if (cmd == "h" || cmd == "help" || cmd == "?") {
        out << "UKNC-EMU unified debugger commands (default radix: octal; $hex, &oct, _dec, or SYM):\n"
            << "  Execution:   run/cf N | c [ADDR|SYM] | start/go | go-nobp | stop/pause | s/step [cpu|ppu] [N] | n/over | out | until ADDR | reset | evnt\n"
            << "  Processors:  p | cpu | ppu | regs [cpu|ppu|both|ext] | rN[=VAL] | rpc/rsp/rps[=VAL] | stack [N] | history [on|off|clear|cpu|ppu] [N]\n"
            << "  Breaks:      b [cpu|ppu] [ADDR|SYM] | bc [cpu|ppu] [ADDR|SYM] | watch [space] [ADDR] [byte] | watchc [ID] | trapbreak on|off [VEC]\n"
            << "  Memory:      d/disasm [cpu|ppu] [ADDR] [N] | asm [cpu|ppu] ADDR INSTR | disasm-export [cpu|ppu] START END FILE [mac|lst]\n"
            << "               m [ADDR] [bytes|hex|nochars] | ms ADDR=VAL [bytes] | find [space] ...\n"
            << "               peekcpu/pokecpu/dumpcpu/loadcpu | peekppu/pokeppu/dumpppu | peekw/pokew/dump | peekrom/dumprom | peekcart | ppuport | memsave\n"
            << "  Peripherals: disk1..4 attach|detach | hdd1..2 attach|detach | cart1..2 attach|detach | rom load FILE\n"
            << "               ay on|off | sound on|off | covox on|off | palette grb|rgb | realhw [reset] | wav FILE | wavclose | mouse [on|off | DX DY L R]\n"
            << "  Keyboard:    k/kd/ku KEY | k MOD+KEY | press OCTAL [HOLD] | keydown/keyup OCTAL\n"
            << "  Inspect:     screenshot/screen [FILE|-] | screentext [FILE] | dlist [START] [N] | chan | timer | i [floppy|hdd] | devices | describe DEV\n"
            << "  State/Meta:  statesave FILE | stateload FILE | sym load FILE | sym NAME|ADDR | t [FLAGS] | tc | json on|off | status | quit\n";
    }
    // ---- Quit -----------------------------------------------------------
    else if (cmd == "quit" || cmd == "q" || cmd == "exit") {
        res.shouldQuit = true;
    }
    // ---- Echo -----------------------------------------------------------
    else if (cmd == "echo") {
        for (size_t i = 1; i < tok.size(); i++) {
            if (i > 1) out << ' ';
            out << tok[i];
        }
        out << '\n';
    }
    // ---- JSON / Status --------------------------------------------------
    else if (cmd == "json") {
        if (tok.size() >= 2) {
            std::string v = Lower(tok[1]);
            m_jsonMode = (v == "on" || v == "1" || v == "true");
        }
        out << (m_jsonMode ? "{\"ok\":true,\"json\":true}\n" : "json: off\n");
    }
    else if (cmd == "status") {
        if (m_jsonMode) {
            out << BuildStatusJson() << "\n";
        } else {
            const auto& lr = m_core.LastResult();
            out << "state=" << (m_core.IsRunning() ? "running" : "paused")
                << " active=" << (m_core.ActiveProc() == ProcTarget::CPU ? "CPU" : "PPU")
                << " frames=" << m_core.TotalFrames()
                << " uptime=" << m_core.UptimeSeconds() << "s"
                << " palette=" << GetPaletteLayoutName()
                << " ay=" << (m_core.SoundAYEnabled() ? "on" : "off")
                << " mouse=" << (m_core.MouseEnabled() ? "on" : "off")
                << " last_stop=" << StopReasonName(lr.reason) << "\n";
        }
    }
    // ---- Processor switch -----------------------------------------------
    else if (cmd == "p") {
        m_core.ToggleActiveProc();
        out << "Active processor: " << (m_core.ActiveProc() == ProcTarget::CPU ? "CPU" : "PPU") << "\n";
    }
    else if (cmd == "cpu" && tok.size() == 1) {
        m_core.SetActiveProc(ProcTarget::CPU);
        out << "Active processor: CPU\n";
    }
    else if (cmd == "ppu" && tok.size() == 1) {
        m_core.SetActiveProc(ProcTarget::PPU);
        out << "Active processor: PPU\n";
    }
    // ---- Run / Continue / Pause / Start / Speed -------------------------
    else if (cmd == "run") {
        if (tok.size() < 2) return fail("usage: run N");
        int n = atoi(tok[1].c_str());
        if (n < 0) return fail("run count must be >= 0");
        auto rr = m_core.RunFrames(n);
        out << FormatRunResult(rr);
    }
    else if (cmd.size() > 2 && cmd.substr(0, 2) == "cf" && isdigit((unsigned char)cmd[2])) {
        int n = atoi(cmd.c_str() + 2);
        auto rr = m_core.RunFrames(n);
        out << FormatRunResult(rr);
    }
    else if (cmd == "cf" && tok.size() >= 2) {
        int n = atoi(tok[1].c_str());
        auto rr = m_core.RunFrames(n);
        out << FormatRunResult(rr);
    }
    else if ((cmd == "c" || cmd == "continue") && tok.size() >= 3 && Lower(tok[1]) == "frames") {
        int n = atoi(tok[2].c_str());
        auto rr = m_core.RunFrames(n);
        out << FormatRunResult(rr);
    }
    else if (cmd == "c" || cmd == "continue") {
        int maxF = 5000;
        if (tok.size() >= 2) {
            uint16_t addr = 0;
            if (!ParseAddr(tok[1], &addr)) return fail("bad address: " + tok[1]);
            if (tok.size() >= 3) maxF = atoi(tok[2].c_str());
            auto rr = m_core.ContinueUntil(m_core.ActiveProc(), addr, maxF);
            out << FormatRunResult(rr);
        } else {
            auto rr = m_core.ContinueFree(maxF);
            out << FormatRunResult(rr);
        }
    }
    else if (cmd.size() > 1 && cmd[0] == 'c' && isdigit((unsigned char)cmd[1])) {
        uint16_t addr = 0;
        if (!ParseAddr(cmd.substr(1), &addr)) return fail("bad address: " + cmd.substr(1));
        auto rr = m_core.ContinueUntil(m_core.ActiveProc(), addr, 5000);
        out << FormatRunResult(rr);
    }
    else if (cmd == "until" && tok.size() >= 2) {
        ProcTarget pt = m_core.ActiveProc();
        size_t idx = 1;
        if (Lower(tok[1]) == "cpu") { pt = ProcTarget::CPU; idx = 2; }
        else if (Lower(tok[1]) == "ppu") { pt = ProcTarget::PPU; idx = 2; }
        if (idx >= tok.size()) return fail("usage: until [cpu|ppu] ADDR|SYM [MAXFRAMES]");
        uint16_t addr = 0;
        if (!ParseAddr(tok[idx], &addr)) return fail("bad address: " + tok[idx]);
        int maxF = (idx + 1 < tok.size()) ? atoi(tok[idx + 1].c_str()) : 5000;
        auto rr = m_core.ContinueUntil(pt, addr, maxF);
        out << FormatRunResult(rr);
    }
    else if (cmd == "start" || cmd == "go") {
        m_core.SetBreakpointsActive(true);
        m_core.SetRunning(true);
        out << "running (breakpoints active)\n";
    }
    else if (cmd == "go-nobp") {
        m_core.SetBreakpointsActive(false);
        m_core.SetRunning(true);
        out << "running (breakpoints suspended)\n";
    }
    else if (cmd == "stop" || cmd == "pause") {
        m_core.SetRunning(false);
        out << "paused\n";
    }
    else if (cmd == "speed" && tok.size() >= 2) {
        std::string v = Lower(tok[1]);
        if (v == "max") m_core.SetSpeed(0.0f);
        else m_core.SetSpeed((float)atof(v.c_str()));
        out << "speed: " << tok[1] << "\n";
    }
    else if (cmd == "reset") {
        m_core.Reset();
        out << "reset\n";
    }
    else if (cmd == "evnt") {
        m_core.Tick50();
        out << "EVNT ticked\n";
    }
    // ---- Step / Step-over / Step-out ------------------------------------
    else if (cmd == "s" || cmd == "step") {
        ProcTarget pt = m_core.ActiveProc();
        int n = 1;
        size_t idx = 1;
        if (tok.size() >= 2 && (Lower(tok[1]) == "cpu" || Lower(tok[1]) == "ppu")) {
            pt = (Lower(tok[1]) == "cpu") ? ProcTarget::CPU : ProcTarget::PPU;
            idx = 2;
        }
        if (idx < tok.size()) n = std::max(1, atoi(tok[idx].c_str()));
        // Keep legacy `step N` concise output (PC SP PSW per step)
        CProcessor* p = (pt == ProcTarget::CPU) ? board->GetCPU() : board->GetPPU();
        for (int i = 0; i < n; i++) {
            auto rr = m_core.StepInto(pt, 1);
            if (rr.reason != StopReason::StepDone) {
                out << FormatRunResult(rr);
                break;
            }
            char line[64];
            snprintf(line, sizeof(line), "%06o %06o %06o\n", p->GetPC(), p->GetSP(), p->GetPSW());
            out << line;
        }
    }
    else if (cmd == "n" || cmd == "next" || cmd == "over") {
        auto rr = m_core.StepOver(m_core.ActiveProc(), 500);
        out << FormatRunResult(rr);
        CProcessor* p = (m_core.ActiveProc() == ProcTarget::CPU) ? board->GetCPU() : board->GetPPU();
        char line[64];
        snprintf(line, sizeof(line), "%s PC=%06o SP=%06o PSW=%06o\n",
                 m_core.ActiveProc() == ProcTarget::CPU ? "CPU" : "PPU",
                 p->GetPC(), p->GetSP(), p->GetPSW());
        out << line;
    }
    else if (cmd == "out" || cmd == "step-out") {
        auto rr = m_core.StepOut(m_core.ActiveProc(), 500);
        out << FormatRunResult(rr);
        CProcessor* p = (m_core.ActiveProc() == ProcTarget::CPU) ? board->GetCPU() : board->GetPPU();
        char line[64];
        snprintf(line, sizeof(line), "%s PC=%06o SP=%06o PSW=%06o\n",
                 m_core.ActiveProc() == ProcTarget::CPU ? "CPU" : "PPU",
                 p->GetPC(), p->GetSP(), p->GetPSW());
        out << line;
    }
    // ---- Registers ------------------------------------------------------
    else if (cmd == "regs" || cmd == "r") {
        std::string sub = tok.size() >= 2 ? Lower(tok[1]) : "both";
        if (sub == "ext") {
            auto* cm = board->GetCPUMemoryController();
            auto* pm = board->GetPPUMemoryController();
            char buf[512];
            snprintf(buf, sizeof(buf),
                "CPU ports: 176640=%06o 176642=%06o 176660=%06o 176662=%06o 176664=%06o 176666=%06o\n"
                "PPU ports: 177010=%06o 177012=%06o 177014=%06o 177016=%06o 177020=%06o 177022=%06o 177024=%06o 177026=%06o 177054=%06o\n",
                cm->GetPortView(0176640), cm->GetPortView(0176642),
                cm->GetPortView(0176660), cm->GetPortView(0176662),
                cm->GetPortView(0176664), cm->GetPortView(0176666),
                pm->GetPortView(0177010), pm->GetPortView(0177012), pm->GetPortView(0177014),
                pm->GetPortView(0177016), pm->GetPortView(0177020), pm->GetPortView(0177022),
                pm->GetPortView(0177024), pm->GetPortView(0177026), pm->GetPortView(0177054));
            out << buf;
        } else {
            CProcessor* cpu = board->GetCPU();
            CProcessor* ppu = board->GetPPU();
            char buf[256];
            if (sub == "both" || sub == "cpu") {
                snprintf(buf, sizeof(buf),
                    "CPU PC=%06o PSW=%06o SP=%06o R0=%06o R1=%06o R2=%06o R3=%06o R4=%06o R5=%06o\n",
                    cpu->GetPC(), cpu->GetPSW(), cpu->GetSP(),
                    cpu->GetReg(0), cpu->GetReg(1), cpu->GetReg(2),
                    cpu->GetReg(3), cpu->GetReg(4), cpu->GetReg(5));
                out << buf;
            }
            if (sub == "both" || sub == "ppu") {
                snprintf(buf, sizeof(buf),
                    "PPU PC=%06o PSW=%06o SP=%06o R0=%06o R1=%06o R2=%06o R3=%06o R4=%06o R5=%06o  CPUstopped=%d CPUhalt=%d PPUstopped=%d\n",
                    ppu->GetPC(), ppu->GetPSW(), ppu->GetSP(),
                    ppu->GetReg(0), ppu->GetReg(1), ppu->GetReg(2),
                    ppu->GetReg(3), ppu->GetReg(4), ppu->GetReg(5),
                    (int)cpu->IsStopped(), (int)cpu->IsHaltMode(), (int)ppu->IsStopped());
                out << buf;
            }
        }
    }
    // Single register read/write: r0..r7, rpc, rsp, rps, optionally =VAL
    else if (cmd.size() >= 2 && cmd[0] == 'r' &&
             (isdigit((unsigned char)cmd[1]) || cmd.rfind("rpc", 0) == 0 ||
              cmd.rfind("rsp", 0) == 0 || cmd.rfind("rps", 0) == 0)) {
        CProcessor* p = (m_core.ActiveProc() == ProcTarget::CPU) ? board->GetCPU() : board->GetPPU();
        auto eq = cmd.find('=');
        std::string regName = (eq == std::string::npos) ? cmd : cmd.substr(0, eq);
        bool isWrite = (eq != std::string::npos);
        uint16_t val = 0;
        if (isWrite && !ParseAddr(tok[0].substr(eq + 1), &val))
            return fail("bad register value: " + tok[0].substr(eq + 1));
        int regIdx = -1;
        if (regName == "rpc") regIdx = 7;
        else if (regName == "rsp") regIdx = 6;
        else if (regName == "rps") regIdx = 8;
        else if (regName.size() == 2 && regName[1] >= '0' && regName[1] <= '7') regIdx = regName[1] - '0';
        else return fail("unknown register: " + regName);

        if (isWrite) {
            if (regIdx == 8) p->SetPSW(val);
            else {
                p->SetReg(regIdx, val);
                if (regIdx == 7) p->ClearWaitMode();
            }
        }
        uint16_t cur = (regIdx == 8) ? p->GetPSW() : p->GetReg(regIdx);
        char bin[20]; PrintBinaryValue(bin, cur);
        char buf[96];
        snprintf(buf, sizeof(buf), "%s %s = %06o ($%04X, %s)\n",
                 m_core.ActiveProc() == ProcTarget::CPU ? "CPU" : "PPU",
                 regName.c_str(), cur, cur, bin);
        out << buf;
    }
    // ---- Breakpoints ----------------------------------------------------
    else if (cmd == "b" || (cmd.size() > 1 && cmd[0] == 'b' &&
             (isdigit((unsigned char)cmd[1]) || cmd[1] == '$' || cmd[1] == '&'))) {
        if (cmd == "b" && tok.size() == 1) {
            out << "CPU breakpoints (" << m_core.Breakpoints(ProcTarget::CPU).size() << "):";
            for (uint16_t a : m_core.Breakpoints(ProcTarget::CPU)) {
                out << " " << FmtOct6(a);
                auto s = m_core.Symbols().ExactName(a);
                if (!s.empty()) out << "(" << s << ")";
            }
            out << "\nPPU breakpoints (" << m_core.Breakpoints(ProcTarget::PPU).size() << "):";
            for (uint16_t a : m_core.Breakpoints(ProcTarget::PPU))
                out << " " << FmtOct6(a);
            out << "\n";
        } else {
            ProcTarget pt = m_core.ActiveProc();
            std::string addrTok;
            if (cmd.size() > 1) {
                addrTok = tok[0].substr(1);
            } else if (tok.size() >= 3 && (Lower(tok[1]) == "cpu" || Lower(tok[1]) == "ppu")) {
                pt = (Lower(tok[1]) == "cpu") ? ProcTarget::CPU : ProcTarget::PPU;
                addrTok = tok[2];
            } else {
                addrTok = tok[1];
            }
            uint16_t addr = 0;
            if (!ParseAddr(addrTok, &addr)) return fail("bad breakpoint address: " + addrTok);
            if (!m_core.AddBreakpoint(pt, addr)) return fail("breakpoint table full");
            out << "Breakpoint set: " << (pt == ProcTarget::CPU ? "CPU" : "PPU") << " " << FmtOct6(addr) << "\n";
        }
    }
    else if (cmd == "bc" || (cmd.size() > 2 && cmd.rfind("bc", 0) == 0 &&
             (isdigit((unsigned char)cmd[2]) || cmd[2] == '$' || cmd[2] == '&'))) {
        if (cmd.size() > 2) {
            uint16_t addr = 0;
            if (!ParseAddr(tok[0].substr(2), &addr)) return fail("bad address: " + tok[0].substr(2));
            m_core.RemoveBreakpoint(m_core.ActiveProc(), addr);
            out << "Breakpoint removed: " << FmtOct6(addr) << "\n";
        } else if (tok.size() == 1) {
            m_core.ClearAllBreakpoints();
            out << "All breakpoints cleared\n";
        } else if (tok.size() == 2 && (Lower(tok[1]) == "cpu" || Lower(tok[1]) == "ppu")) {
            ProcTarget pt = (Lower(tok[1]) == "cpu") ? ProcTarget::CPU : ProcTarget::PPU;
            m_core.ClearBreakpoints(pt);
            out << (pt == ProcTarget::CPU ? "CPU" : "PPU") << " breakpoints cleared\n";
        } else {
            ProcTarget pt = m_core.ActiveProc();
            std::string addrTok = tok[1];
            if (tok.size() >= 3 && (Lower(tok[1]) == "cpu" || Lower(tok[1]) == "ppu")) {
                pt = (Lower(tok[1]) == "cpu") ? ProcTarget::CPU : ProcTarget::PPU;
                addrTok = tok[2];
            }
            uint16_t addr = 0;
            if (!ParseAddr(addrTok, &addr)) return fail("bad address: " + addrTok);
            m_core.RemoveBreakpoint(pt, addr);
            out << "Breakpoint removed: " << (pt == ProcTarget::CPU ? "CPU" : "PPU") << " " << FmtOct6(addr) << "\n";
        }
    }
    // ---- Watchpoints & Trap Break ---------------------------------------
    else if (cmd == "watch") {
        if (tok.size() == 1) {
            out << "Watchpoints (" << m_core.Watchpoints().size() << "):\n";
            for (const auto& w : m_core.Watchpoints()) {
                out << "  #" << w.id << " " << MemSpaceName(w.space) << ":" << FmtOct6(w.addr)
                    << (w.isByte ? " (byte)" : " (word)") << " last=" << FmtOct6(w.lastVal) << "\n";
            }
        } else {
            MemSpace sp = (m_core.ActiveProc() == ProcTarget::CPU) ? MemSpace::CPU : MemSpace::PPU;
            size_t idx = 1;
            if (ParseMemSpace(tok[1], &sp)) idx = 2;
            if (idx >= tok.size()) return fail("usage: watch [cpu|ppu|p0|p1|p2] ADDR|SYM [byte]");
            uint16_t addr = 0;
            if (!ParseAddr(tok[idx], &addr)) return fail("bad watchpoint address: " + tok[idx]);
            bool isByte = (idx + 1 < tok.size() && Lower(tok[idx + 1]) == "byte");
            int id = m_core.AddWatchpoint(sp, addr, isByte);
            out << "Watchpoint #" << id << " set at " << FmtOct6(addr) << "\n";
        }
    }
    else if (cmd == "watchc") {
        if (tok.size() >= 2) {
            int id = atoi(tok[1].c_str());
            if (!m_core.RemoveWatchpoint(id)) return fail("no watchpoint #" + tok[1]);
            out << "Watchpoint #" << id << " removed\n";
        } else {
            m_core.ClearWatchpoints();
            out << "All watchpoints cleared\n";
        }
    }
    else if (cmd == "trapbreak") {
        if (tok.size() < 2) {
            out << "trapbreak: " << (m_core.TrapBreakEnabled() ? "on" : "off")
                << " vector=" << FmtOct6(m_core.TrapBreakVector()) << "\n";
        } else {
            std::string v = Lower(tok[1]);
            bool en = (v == "on" || v == "1" || v == "true");
            uint16_t vec = 4;
            if (tok.size() >= 3) {
                if (Lower(tok[2]) == "all") vec = 0177777;
                else if (!ParseAddr(tok[2], &vec)) return fail("bad vector: " + tok[2]);
            }
            m_core.SetTrapBreak(en, vec);
            out << "trapbreak: " << (en ? "on" : "off") << " vector=" << FmtOct6(vec) << "\n";
        }
    }
    // ---- History & Stack ------------------------------------------------
    else if (cmd == "history") {
        if (tok.size() >= 2 && Lower(tok[1]) == "on") {
            m_core.SetHistoryEnabled(true);
            out << "history: on\n";
        } else if (tok.size() >= 2 && Lower(tok[1]) == "off") {
            m_core.SetHistoryEnabled(false);
            out << "history: off\n";
        } else if (tok.size() >= 2 && Lower(tok[1]) == "clear") {
            m_core.ClearHistory();
            out << "history cleared\n";
        } else {
            ProcTarget pt = m_core.ActiveProc();
            size_t cnt = 32;
            size_t idx = 1;
            if (tok.size() >= 2 && (Lower(tok[1]) == "cpu" || Lower(tok[1]) == "ppu")) {
                pt = (Lower(tok[1]) == "cpu") ? ProcTarget::CPU : ProcTarget::PPU;
                idx = 2;
            }
            if (idx < tok.size()) cnt = (size_t)std::max(1, atoi(tok[idx].c_str()));
            auto hist = m_core.GetHistory(pt, cnt);
            out << (pt == ProcTarget::CPU ? "CPU" : "PPU") << " history (" << hist.size()
                << " entries, recording=" << (m_core.HistoryEnabled() ? "on" : "off") << "):\n";
            for (const auto& h : hist) {
                std::string sym = (pt == ProcTarget::CPU) ? m_core.Symbols().FormatAddr(h.pc) : "";
                char buf[96];
                snprintf(buf, sizeof(buf), "  %06o: %06o  SP=%06o PSW=%06o", h.pc, h.opcode, h.sp, h.psw);
                out << buf;
                if (!sym.empty()) out << "  <" << sym << ">";
                out << "\n";
            }
        }
    }
    else if (cmd == "traphist") {
        size_t cnt = tok.size() >= 2 ? (size_t)std::max(1, atoi(tok[1].c_str())) : 32;
        auto th = m_core.GetTrapHistory(cnt);
        out << "Trap/IRQ history (" << th.size() << "):\n";
        for (const auto& e : th) {
            char buf[96];
            snprintf(buf, sizeof(buf), "  %s vec=%06o oldPC=%06o -> handler=%06o\n",
                     e.isCpu ? "CPU" : "PPU", e.vector, e.oldPc, e.handlerPc);
            out << buf;
        }
    }
    else if (cmd == "stack") {
        ProcTarget pt = m_core.ActiveProc();
        int n = 12;
        size_t idx = 1;
        if (tok.size() >= 2 && (Lower(tok[1]) == "cpu" || Lower(tok[1]) == "ppu")) {
            pt = (Lower(tok[1]) == "cpu") ? ProcTarget::CPU : ProcTarget::PPU;
            idx = 2;
        }
        if (idx < tok.size()) n = std::clamp(atoi(tok[idx].c_str()), 1, 64);
        CProcessor* p = (pt == ProcTarget::CPU) ? board->GetCPU() : board->GetPPU();
        MemSpace sp = (pt == ProcTarget::CPU) ? MemSpace::CPU : MemSpace::PPU;
        uint16_t base = p->GetSP();
        for (int i = 0; i < n; i++) {
            uint16_t a = (uint16_t)(base + i * 2);
            uint16_t w = m_core.ReadWord(sp, a);
            std::string sym = (pt == ProcTarget::CPU) ? m_core.Symbols().FormatAddr(w) : "";
            char buf[64];
            snprintf(buf, sizeof(buf), "%s%06o: %06o", (i == 0 ? "SP->" : "    "), a, w);
            out << buf;
            if (!sym.empty()) out << "  <" << sym << ">";
            out << "\n";
        }
    }
    // ---- Disassembly ----------------------------------------------------
    else if (cmd == "d" || cmd == "disasm" || (cmd.size() > 1 && cmd[0] == 'd' && isdigit((unsigned char)cmd[1]))) {
        ProcTarget pt = m_core.ActiveProc();
        bool addrGiven = false;
        uint16_t addr = 0;
        int count = 10;
        if (cmd.size() > 1 && cmd != "disasm") {
            if (!ParseAddr(tok[0].substr(1), &addr)) return fail("bad address");
            addrGiven = true;
            if (tok.size() >= 2) count = atoi(tok[1].c_str());
        } else {
            size_t idx = 1;
            if (idx < tok.size() && (Lower(tok[idx]) == "cpu" || Lower(tok[idx]) == "ppu")) {
                pt = (Lower(tok[idx]) == "cpu") ? ProcTarget::CPU : ProcTarget::PPU;
                idx++;
            }
            if (idx < tok.size()) {
                uint16_t a = 0;
                if (ParseAddr(tok[idx], &a)) { addr = a; addrGiven = true; idx++; }
            }
            if (idx < tok.size()) count = atoi(tok[idx].c_str());
        }
        if (!addrGiven) {
            if (m_hasDisasmAddr && m_lastDisasmProc == pt) addr = m_lastDisasmAddr;
            else addr = (pt == ProcTarget::CPU) ? board->GetCPU()->GetPC() : board->GetPPU()->GetPC();
        }
        count = std::clamp(count, 1, 128);
        for (int i = 0; i < count; i++) {
            std::string instr, args;
            uint16_t words[3] = {};
            uint16_t len = m_core.DisasmOne(pt, addr, instr, args, words);
            std::string sym = (pt == ProcTarget::CPU) ? m_core.Symbols().ExactName(addr) : "";
            if (!sym.empty()) out << sym << ":\n";
            char buf[128];
            snprintf(buf, sizeof(buf), "%06o: %06o  %-8s %s\n", addr, words[0], instr.c_str(), args.c_str());
            out << buf;
            addr = (uint16_t)(addr + len * 2);
        }
        m_lastDisasmAddr = addr;
        m_lastDisasmProc = pt;
        m_hasDisasmAddr = true;
    }
    // ---- Inline Assembler (live code/operand patch) & Region Export -----
    else if (cmd == "asm") {
        if (tok.size() < 3) return fail("usage: asm [cpu|ppu] ADDR|SYM <instruction>");
        ProcTarget pt = m_core.ActiveProc();
        size_t idx = 1;
        if (Lower(tok[1]) == "cpu") { pt = ProcTarget::CPU; idx = 2; }
        else if (Lower(tok[1]) == "ppu") { pt = ProcTarget::PPU; idx = 2; }
        if (idx + 1 >= tok.size()) return fail("usage: asm [cpu|ppu] ADDR|SYM <instruction>");
        uint16_t addr = 0;
        if (!ParseAddr(tok[idx], &addr)) return fail("bad address: " + tok[idx]);
        addr &= ~1;
        // Reconstruct instruction text from remaining tokens
        std::string insText;
        for (size_t k = idx + 1; k < tok.size(); k++) {
            if (k > idx + 1) insText.push_back(' ');
            insText += tok[k];
        }
        AsmResult ar = AssemblePdp11(insText, addr, &m_core.Symbols());
        if (!ar.ok) return fail("asm: " + ar.error);
        MemSpace sp = (pt == ProcTarget::CPU) ? MemSpace::CPU : MemSpace::PPU;
        uint16_t saved[3] = {};
        for (int w = 0; w < ar.wordCount; w++) {
            uint16_t wa = (uint16_t)(addr + w * 2);
            saved[w] = m_core.ReadWord(sp, wa);
            if (!m_core.WriteWord(sp, wa, ar.words[w], false)) {
                for (int r = 0; r < w; r++)
                    m_core.WriteWord(sp, (uint16_t)(addr + r * 2), saved[r], false);
                return fail("asm write failed at " + FmtOct6(wa) + " (ROM/IO?)");
            }
        }
        std::string disI, disA; uint16_t dw[3];
        m_core.DisasmOne(pt, addr, disI, disA, dw);
        out << "asm " << (pt == ProcTarget::CPU ? "CPU" : "PPU") << " " << FmtOct6(addr) << ":";
        for (int w = 0; w < ar.wordCount; w++) out << " " << FmtOct6(ar.words[w]);
        out << "  -> " << disI << (disA.empty() ? "" : (" " + disA)) << "\n";
    }
    else if (cmd == "disasm-export" || cmd == "dexport") {
        if (tok.size() < 4) return fail("usage: disasm-export [cpu|ppu] START END FILE [mac|lst]");
        ProcTarget pt = m_core.ActiveProc();
        size_t idx = 1;
        if (Lower(tok[1]) == "cpu") { pt = ProcTarget::CPU; idx = 2; }
        else if (Lower(tok[1]) == "ppu") { pt = ProcTarget::PPU; idx = 2; }
        if (idx + 2 >= tok.size()) return fail("usage: disasm-export [cpu|ppu] START END FILE [mac|lst]");
        uint16_t sAddr = 0, eAddr = 0;
        if (!ParseAddr(tok[idx], &sAddr) || !ParseAddr(tok[idx + 1], &eAddr))
            return fail("bad START/END address");
        std::string path = tok[idx + 2];
        DisasmExportFormat fmt = EndsWithCI(path, ".mac") ? DisasmExportFormat::Macro11 : DisasmExportFormat::Listing;
        if (idx + 3 < tok.size()) {
            std::string f = Lower(tok[idx + 3]);
            if (f == "mac" || f == "macro11") fmt = DisasmExportFormat::Macro11;
            else if (f == "lst" || f == "txt" || f == "listing") fmt = DisasmExportFormat::Listing;
            else return fail("format must be mac or lst");
        }
        std::string err;
        if (!ExportDisasmRegionFile(m_core, pt, sAddr, eAddr, fmt, path, &err))
            return fail(err);
        out << "disasm-export: " << (pt == ProcTarget::CPU ? "CPU" : "PPU") << " "
            << FmtOct6(sAddr & ~1) << ".." << FmtOct6(eAddr & ~1)
            << " (" << (fmt == DisasmExportFormat::Macro11 ? "macro11" : "listing") << ") -> " << path << "\n";
    }
    // ---- Memory examine / modify / search -------------------------------
    else if (cmd == "m" || cmd == "memory" || (cmd.size() > 1 && cmd[0] == 'm' && isdigit((unsigned char)cmd[1]))) {
        MemSpace sp = (m_core.ActiveProc() == ProcTarget::CPU) ? MemSpace::CPU : MemSpace::PPU;
        bool addrGiven = false;
        uint16_t addr = 0;
        bool hex = false, bytes = false, nochars = false;
        int rows = 8;
        size_t idx = 1;
        if (cmd.size() > 1 && cmd != "memory") {
            if (!ParseAddr(tok[0].substr(1), &addr)) return fail("bad address");
            addrGiven = true;
        } else {
            if (idx < tok.size() && ParseMemSpace(tok[idx], &sp)) idx++;
            if (idx < tok.size()) {
                uint16_t a = 0;
                std::string l = Lower(tok[idx]);
                if (l != "hex" && l != "bytes" && l != "nochars" && ParseAddr(tok[idx], &a)) {
                    addr = a; addrGiven = true; idx++;
                }
            }
        }
        if (!addrGiven) {
            if (m_hasMemAddr && m_lastMemSpace == sp) addr = m_lastMemAddr;
            else addr = (m_core.ActiveProc() == ProcTarget::CPU) ? board->GetCPU()->GetPC() : board->GetPPU()->GetPC();
        }
        for (; idx < tok.size(); idx++) {
            std::string l = Lower(tok[idx]);
            if (l == "hex") hex = true;
            else if (l == "bytes") bytes = true;
            else if (l == "nochars") nochars = true;
            else if (isdigit((unsigned char)l[0])) rows = std::clamp(atoi(l.c_str()), 1, 64);
        }
        for (int r = 0; r < rows; r++) {
            uint16_t rowAddr = (uint16_t)(addr + r * 16);
            char hdr[16];
            snprintf(hdr, sizeof(hdr), hex ? "%04X: " : "%06o: ", rowAddr);
            out << hdr;
            std::string chars;
            if (bytes) {
                for (int c = 0; c < 16; c++) {
                    uint8_t b = m_core.ReadByte(sp, (uint16_t)(rowAddr + c));
                    char cell[8];
                    snprintf(cell, sizeof(cell), hex ? "%02X " : "%03o ", b);
                    out << cell;
                    chars.push_back((b >= 32 && b < 127) ? (char)b : '.');
                }
            } else {
                for (int c = 0; c < 16; c += 2) {
                    uint16_t w = m_core.ReadWord(sp, (uint16_t)(rowAddr + c));
                    char cell[12];
                    snprintf(cell, sizeof(cell), hex ? "%04X " : "%06o ", w);
                    out << cell;
                    uint8_t lo = w & 0xFF, hi = w >> 8;
                    chars.push_back((lo >= 32 && lo < 127) ? (char)lo : '.');
                    chars.push_back((hi >= 32 && hi < 127) ? (char)hi : '.');
                }
            }
            if (!nochars) out << " " << chars;
            out << "\n";
        }
        m_lastMemAddr = (uint16_t)(addr + rows * 16);
        m_lastMemSpace = sp;
        m_hasMemAddr = true;
    }
    else if (cmd == "ms" || cmd == "memset") {
        if (tok.size() < 2) return fail("usage: ms [space] ADDR=VAL [bytes]");
        MemSpace sp = (m_core.ActiveProc() == ProcTarget::CPU) ? MemSpace::CPU : MemSpace::PPU;
        size_t idx = 1;
        if (tok.size() >= 3 && ParseMemSpace(tok[1], &sp)) idx = 2;
        auto eq = tok[idx].find('=');
        if (eq == std::string::npos) return fail("usage: ms [space] ADDR=VAL [bytes]");
        uint16_t addr = 0, val = 0;
        if (!ParseAddr(tok[idx].substr(0, eq), &addr) || !ParseAddr(tok[idx].substr(eq + 1), &val))
            return fail("bad ADDR=VAL");
        bool isByte = (idx + 1 < tok.size() && Lower(tok[idx + 1]) == "bytes");
        bool ok = isByte ? m_core.WriteByte(sp, addr, (uint8_t)val, true)
                         : m_core.WriteWord(sp, addr, val, true);
        if (!ok) return fail("write failed (read-only space?)");
        out << "memset " << FmtOct6(addr) << " = " << FmtOct6(val) << "\n";
    }
    else if (cmd == "find") {
        if (tok.size() < 2) return fail("usage: find [space] <byte... | \"text\">");
        MemSpace sp = (m_core.ActiveProc() == ProcTarget::CPU) ? MemSpace::CPU : MemSpace::PPU;
        size_t idx = 1;
        if (tok.size() >= 3 && ParseMemSpace(tok[1], &sp)) idx = 2;
        std::vector<uint8_t> needle;
        bool textMode = (idx < tok.size() && tok.size() == idx + 1) &&
                        (tokQuoted[idx] || (!isdigit((unsigned char)tok[idx][0]) &&
                         tok[idx][0] != '$' && tok[idx][0] != '&' && tok[idx][0] != '_'));
        if (textMode) {
            for (unsigned char c : tok[idx]) needle.push_back(c);
        } else {
            for (; idx < tok.size(); idx++) {
                uint16_t v = 0;
                if (!ParseAddr(tok[idx], &v)) return fail("bad pattern token: " + tok[idx]);
                needle.push_back((uint8_t)(v & 0xFF));
            }
        }
        if (needle.empty()) return fail("empty search pattern");
        uint32_t limit = MemSpaceSize(sp);
        int found = 0;
        for (uint32_t a = 0; a + needle.size() <= limit && found < 32; a++) {
            bool match = true;
            for (size_t j = 0; j < needle.size(); j++) {
                if (m_core.ReadByte(sp, (uint16_t)(a + j)) != needle[j]) { match = false; break; }
            }
            if (match) {
                out << "match: " << FmtOct6((uint16_t)a) << "\n";
                found++;
            }
        }
        if (found == 0) out << "no matches\n";
    }
    // ---- Direct CPU/PPU/Plane/ROM/Cart peek/poke/dump/load --------------
    else if (cmd == "peekcpu") {
        if (tok.size() < 2) return fail("usage: peekcpu OCTAL-ADDR|SYM");
        uint16_t addr = 0;
        if (!ParseAddr(tok[1], &addr)) return fail("usage: peekcpu OCTAL-ADDR|SYM");
        uint16_t off = (uint16_t)(addr / 2);
        uint16_t w = (uint16_t)(board->GetRAMByte(1, off) | (board->GetRAMByte(2, off) << 8));
        char buf[80];
        snprintf(buf, sizeof(buf), "peekcpu %06o = %06o (%u)\n", addr, w, w);
        out << buf;
    }
    else if (cmd == "pokecpu" && tok.size() >= 3) {
        uint16_t addr = 0, val = 0;
        if (!ParseAddr(tok[1], &addr) || !ParseAddr(tok[2], &val))
            return fail("usage: pokecpu OCTAL-ADDR|SYM VALUE");
        uint16_t off = (uint16_t)(addr / 2);
        board->SetRAMByte(1, off, (uint8_t)(val & 0xFF));
        board->SetRAMByte(2, off, (uint8_t)(val >> 8));
        char buf[64];
        snprintf(buf, sizeof(buf), "pokecpu %06o = %06o\n", addr, val);
        out << buf;
    }
    else if (cmd == "dumpcpu" && tok.size() >= 4) {
        uint16_t addr = 0;
        if (!ParseAddr(tok[1], &addr)) return fail("usage: dumpcpu ADDR LEN FILE");
        int len = atoi(tok[2].c_str());
        if (len <= 0 || len > 65536) return fail("dumpcpu length must be 1..65536");
        std::vector<uint8_t> buf((size_t)len);
        for (int i = 0; i < len; i++) {
            uint16_t a = (uint16_t)(addr + i);
            buf[i] = board->GetRAMByte((a & 1) ? 2 : 1, (uint16_t)(a / 2));
        }
        FILE* f = fopen(tok[3].c_str(), "wb");
        if (!f) return fail("cannot write " + tok[3]);
        bool ok = (fwrite(buf.data(), 1, buf.size(), f) == buf.size());
        if (fclose(f) != 0) ok = false;
        if (!ok) return fail("write error: " + tok[3]);
        char msg[128];
        snprintf(msg, sizeof(msg), "dumpcpu: %d bytes from %06o to %s\n", len, addr, tok[3].c_str());
        out << msg;
    }
    else if (cmd == "loadcpu" && tok.size() >= 3) {
        uint16_t addr = 0;
        if (!ParseAddr(tok[1], &addr)) return fail("usage: loadcpu ADDR FILE");
        FILE* f = fopen(tok[2].c_str(), "rb");
        if (!f) return fail("cannot open " + tok[2]);
        int n = 0;
        int ch;
        while ((ch = fgetc(f)) != EOF && (unsigned)(addr + n) < 0160000) {
            m_core.WriteByte(MemSpace::CPU, (uint16_t)(addr + n), (uint8_t)ch, false);
            n++;
        }
        fclose(f);
        out << "loadcpu: " << n << " bytes to " << FmtOct6(addr) << "\n";
    }
    else if (cmd == "peekmapped" && tok.size() >= 2) {
        uint16_t addr = 0;
        if (!ParseAddr(tok[1], &addr)) return fail("usage: peekmapped OCTAL-ADDR");
        int at = 0;
        uint16_t w = board->GetCPUMemoryController()->GetWordView(
            addr & ~1, board->GetCPU()->IsHaltMode(), false, &at);
        char buf[80];
        snprintf(buf, sizeof(buf), "peekmapped %06o = %06o (type %d)\n", addr, w, at);
        out << buf;
    }
    else if (cmd == "peekppu" && tok.size() >= 2) {
        uint16_t addr = 0;
        if (!ParseAddr(tok[1], &addr)) return fail("usage: peekppu ADDR");
        int at = 0;
        uint16_t w = m_core.ReadWord(MemSpace::PPU, addr, &at);
        char buf[80];
        snprintf(buf, sizeof(buf), "peekppu %06o = %06o (%u, type %d)\n", addr, w, w, at);
        out << buf;
    }
    else if (cmd == "pokeppu" && tok.size() >= 3) {
        uint16_t addr = 0, val = 0;
        if (!ParseAddr(tok[1], &addr) || !ParseAddr(tok[2], &val))
            return fail("usage: pokeppu ADDR VAL");
        if (!m_core.WriteWord(MemSpace::PPU, addr, val, true))
            return fail("cannot write PPU address (ROM?)");
        out << "pokeppu " << FmtOct6(addr) << " = " << FmtOct6(val) << "\n";
    }
    else if (cmd == "dumpppu" && tok.size() >= 4) {
        uint16_t addr = 0;
        if (!ParseAddr(tok[1], &addr)) return fail("usage: dumpppu ADDR LEN FILE");
        int len = atoi(tok[2].c_str());
        if (len <= 0 || len > 65536) return fail("dumpppu length must be 1..65536");
        std::vector<uint8_t> buf((size_t)len);
        for (int i = 0; i < len; i++)
            buf[i] = m_core.ReadByte(MemSpace::PPU, (uint16_t)(addr + i));
        FILE* f = fopen(tok[3].c_str(), "wb");
        if (!f) return fail("cannot write " + tok[3]);
        bool ok = (fwrite(buf.data(), 1, buf.size(), f) == buf.size());
        if (fclose(f) != 0) ok = false;
        if (!ok) return fail("write error: " + tok[3]);
        out << "dumpppu: " << len << " bytes from " << FmtOct6(addr) << " to " << tok[3] << "\n";
    }
    else if (cmd == "ppuport" && tok.size() >= 2) {
        uint16_t addr = 0;
        if (!ParseAddr(tok[1], &addr)) return fail("usage: ppuport OCTAL-ADDR");
        uint16_t w = board->GetPPUMemoryController()->GetPortView(addr);
        char buf[64];
        snprintf(buf, sizeof(buf), "ppuport %06o = %06o\n", addr, w);
        out << buf;
    }
    else if (cmd == "peekw" && tok.size() >= 3) {
        int plan = atoi(tok[1].c_str());
        uint16_t addr = 0;
        if (plan < 0 || plan > 2 || !ParseAddr(tok[2], &addr))
            return fail("usage: peekw PLAN OCTAL-ADDR");
        uint16_t w = board->GetRAMWord(plan, addr);
        char buf[80];
        snprintf(buf, sizeof(buf), "peekw %d %06o = %06o (%u)\n", plan, addr, w, w);
        out << buf;
    }
    else if (cmd == "pokew" && tok.size() >= 4) {
        int plan = atoi(tok[1].c_str());
        uint16_t addr = 0, val = 0;
        if (plan < 0 || plan > 2 || !ParseAddr(tok[2], &addr) || !ParseAddr(tok[3], &val))
            return fail("usage: pokew PLAN OCTAL-ADDR VAL");
        board->SetRAMWord(plan, addr, val);
        char buf[64];
        snprintf(buf, sizeof(buf), "pokew %d %06o = %06o\n", plan, addr, val);
        out << buf;
    }
    else if (cmd == "dump" && tok.size() >= 5) {
        int plan = atoi(tok[1].c_str());
        uint16_t addr = 0;
        if (plan < 0 || plan > 2 || !ParseAddr(tok[2], &addr))
            return fail("usage: dump PLAN OCTAL-ADDR LEN FILE");
        int len = atoi(tok[3].c_str());
        if (len <= 0 || len > 65536) return fail("dump length must be 1..65536");
        std::vector<uint8_t> buf((size_t)len);
        for (int i = 0; i < len; i++)
            buf[i] = board->GetRAMByte(plan, (uint16_t)(addr + i));
        FILE* f = fopen(tok[4].c_str(), "wb");
        if (!f) return fail("cannot write " + tok[4]);
        bool ok = (fwrite(buf.data(), 1, buf.size(), f) == buf.size());
        if (fclose(f) != 0) ok = false;
        if (!ok) return fail("write error: " + tok[4]);
        char msg[128];
        snprintf(msg, sizeof(msg), "dump: %d bytes to %s\n", len, tok[4].c_str());
        out << msg;
    }
    else if (cmd == "memsave") {
        std::string path = tok.size() >= 2 ? tok[1] : "memdump.bin";
        std::vector<uint8_t> buf(3 * 65536);
        for (int p = 0; p < 3; p++)
            for (uint32_t a = 0; a < 65536; a++)
                buf[p * 65536 + a] = board->GetRAMByte(p, (uint16_t)a);
        FILE* f = fopen(path.c_str(), "wb");
        if (!f) return fail("cannot write " + path);
        bool ok = (fwrite(buf.data(), 1, buf.size(), f) == buf.size());
        if (fclose(f) != 0) ok = false;
        if (!ok) return fail("write error: " + path);
        out << "memsave: 196608 bytes (planes 0..2) to " << path << "\n";
    }
    else if (cmd == "peekrom" && tok.size() >= 2) {
        uint16_t addr = 0;
        if (!ParseAddr(tok[1], &addr)) return fail("usage: peekrom ADDR");
        if ((addr & ~1) >= 32768) return fail("ROM address out of range (< 100000)");
        uint16_t w = m_core.ReadWord(MemSpace::ROM, addr);
        out << "peekrom " << FmtOct6(addr) << " = " << FmtOct6(w) << "\n";
    }
    else if (cmd == "dumprom" && tok.size() >= 2) {
        std::vector<uint8_t> buf(32768);
        for (uint32_t a = 0; a < 32768; a++)
            buf[a] = board->GetROMByte((uint16_t)a);
        FILE* f = fopen(tok[1].c_str(), "wb");
        if (!f) return fail("cannot write " + tok[1]);
        bool ok = (fwrite(buf.data(), 1, buf.size(), f) == buf.size());
        if (fclose(f) != 0) ok = false;
        if (!ok) return fail("write error: " + tok[1]);
        out << "dumprom: 32768 bytes to " << tok[1] << "\n";
    }
    else if (cmd == "peekcart" && tok.size() >= 3) {
        int slot = atoi(tok[1].c_str());
        uint16_t addr = 0;
        if (slot < 1 || slot > 2 || !ParseAddr(tok[2], &addr))
            return fail("usage: peekcart 1|2 ADDR");
        if ((addr & ~1) >= 24576) return fail("cartridge address out of range (< 060000)");
        uint16_t w = m_core.ReadWord(slot == 1 ? MemSpace::Cart1 : MemSpace::Cart2, addr);
        out << "peekcart" << slot << " " << FmtOct6(addr) << " = " << FmtOct6(w) << "\n";
    }
    else if (cmd == "rom" && tok.size() >= 3 && Lower(tok[1]) == "load") {
        if (!m_core.LoadROM(tok[2])) return fail("cannot load ROM " + tok[2]);
        out << "loaded ROM: " << tok[2] << "\n";
    }
    // ---- Keyboard & Mouse -----------------------------------------------
    else if ((cmd == "press" || cmd == "keydown" || cmd == "keyup") && tok.size() >= 2) {
        // Legacy uknc-headless commands take raw octal scancodes first (e.g. "6" = 006 AR2),
        // falling back to named keys if not purely octal.
        uint8_t sc = 0;
        bool parsedOct = !tok[1].empty();
        unsigned ov = 0;
        for (char c : tok[1]) {
            if (c < '0' || c > '7') { parsedOct = false; break; }
            ov = (ov << 3) | (unsigned)(c - '0');
        }
        if (parsedOct && ov <= 0377) sc = (uint8_t)ov;
        else if (!FindNamedKey(tok[1], &sc)) return fail("bad key/scancode: " + tok[1]);

        if (cmd == "press") {
            int hold = tok.size() >= 3 ? atoi(tok[2].c_str()) : 5;
            m_core.PressKey(sc, hold, 3);
        } else if (cmd == "keydown") {
            m_core.KeyEvent(sc, true);
        } else {
            m_core.KeyEvent(sc, false);
        }
    }
    else if (cmd == "kd" && tok.size() >= 2) {
        uint8_t sc = 0;
        if (!FindNamedKey(tok[1], &sc)) return fail("bad key/scancode: " + tok[1]);
        m_core.KeyEvent(sc, true);
    }
    else if (cmd == "ku" && tok.size() >= 2) {
        uint8_t sc = 0;
        if (!FindNamedKey(tok[1], &sc)) return fail("bad key/scancode: " + tok[1]);
        m_core.KeyEvent(sc, false);
    }
    else if ((cmd == "k" || cmd == "key") && tok.size() >= 2) {
        std::string sub = Lower(tok[1]);
        if (sub == "down" && tok.size() >= 3) {
            uint8_t sc = 0;
            if (!FindNamedKey(tok[2], &sc)) return fail("bad key: " + tok[2]);
            m_core.KeyEvent(sc, true);
        } else if (sub == "up" && tok.size() >= 3) {
            uint8_t sc = 0;
            if (!FindNamedKey(tok[2], &sc)) return fail("bad key: " + tok[2]);
            m_core.KeyEvent(sc, false);
        } else {
            uint8_t sc = 0, mod = 0; bool hasMod = false;
            if (!ParseKeySpec(tok[1], &sc, &mod, &hasMod)) return fail("bad key spec: " + tok[1]);
            int hold = tok.size() >= 3 ? atoi(tok[2].c_str()) : 6;
            if (hasMod) m_core.PressKeyWithMod(mod, sc, hold);
            else m_core.PressKey(sc, hold, 3);
        }
    }
    else if (cmd == "mouse") {
        if (tok.size() == 1) {
            out << "mouse: " << (m_core.MouseEnabled() ? "on (kakave+ 177400)" : "off") << "\n";
        } else if (tok.size() == 2) {
            std::string v = Lower(tok[1]);
            if (v == "on" || v == "1" || v == "true") {
                m_core.SetMouse(true);
                out << "mouse: on (177400)\n";
            } else if (v == "off" || v == "0" || v == "false") {
                m_core.SetMouse(false);
                out << "mouse: off\n";
            } else {
                return fail("usage: mouse [on|off | DX DY L R]");
            }
        } else if (tok.size() >= 5) {
            m_core.MouseMove((int16_t)atoi(tok[1].c_str()), (int16_t)atoi(tok[2].c_str()),
                             atoi(tok[3].c_str()) != 0, atoi(tok[4].c_str()) != 0);
        } else {
            return fail("usage: mouse [on|off | DX DY L R]");
        }
    }
    // ---- Floppy, HDD, Cartridges ----------------------------------------
    else if (cmd.size() == 5 && cmd.rfind("disk", 0) == 0 && cmd[4] >= '1' && cmd[4] <= '4') {
        int slot = cmd[4] - '1';
        if (tok.size() < 2) return fail("usage: diskN attach FILE | detach");
        std::string op = Lower(tok[1]);
        if ((op == "attach" || op == "a") && tok.size() >= 3) {
            if (!m_core.AttachFloppy(slot, tok[2])) return fail("cannot attach floppy: " + tok[2]);
            out << "Attached disk" << (slot + 1) << ": " << tok[2] << "\n";
        } else if (op == "detach" || op == "d") {
            m_core.DetachFloppy(slot);
            out << "Detached disk" << (slot + 1) << "\n";
        } else return fail("usage: diskN attach FILE | detach");
    }
    else if (cmd.size() == 4 && cmd.rfind("hdd", 0) == 0 && (cmd[3] == '1' || cmd[3] == '2')) {
        int slot = cmd[3] - '1';
        if (tok.size() < 2) return fail("usage: hddN attach FILE | detach");
        std::string op = Lower(tok[1]);
        if ((op == "attach" || op == "a") && tok.size() >= 3) {
            if (!m_core.AttachHard(slot, tok[2])) return fail("cannot attach HDD: " + tok[2]);
            out << "Attached hdd" << (slot + 1) << ": " << tok[2] << "\n";
        } else if (op == "detach" || op == "d") {
            m_core.DetachHard(slot);
            out << "Detached hdd" << (slot + 1) << "\n";
        } else return fail("usage: hddN attach FILE | detach");
    }
    else if (cmd.size() == 5 && cmd.rfind("cart", 0) == 0 && (cmd[4] == '1' || cmd[4] == '2')) {
        int slot = cmd[4] - '1';
        if (tok.size() < 2) return fail("usage: cartN attach FILE | detach");
        std::string op = Lower(tok[1]);
        if ((op == "attach" || op == "a") && tok.size() >= 3) {
            if (!m_core.AttachCart(slot, tok[2])) return fail("cannot attach cartridge: " + tok[2]);
            out << "Attached cart" << (slot + 1) << ": " << tok[2] << "\n";
        } else if (op == "detach" || op == "d") {
            m_core.DetachCart(slot);
            out << "Detached cart" << (slot + 1) << "\n";
        } else return fail("usage: cartN attach FILE | detach");
    }
    // ---- Audio, Palette, WAV --------------------------------------------
    else if (cmd == "ay" && tok.size() >= 2) {
        std::string v = Lower(tok[1]);
        bool on = (v == "on" || v == "1" || v == "true");
        m_core.SetSoundAY(on);
        out << "ay: " << (on ? "on" : "off") << "\n";
    }
    else if (cmd == "sound" && tok.size() >= 2) {
        std::string v = Lower(tok[1]);
        bool on = (v == "on" || v == "1" || v == "true");
        m_core.SetSoundEnabled(on);
        out << "sound: " << (on ? "on" : "off") << "\n";
    }
    else if (cmd == "covox" && tok.size() >= 2) {
        std::string v = Lower(tok[1]);
        bool on = (v == "on" || v == "1" || v == "true");
        m_core.SetSoundCovox(on);
        out << "covox: " << (on ? "on" : "off") << "\n";
    }
    else if (cmd == "realhw") {
        if (tok.size() >= 2 && Lower(tok[1]) == "reset") {
            m_core.ResetRealHwStats();
            out << "realhw: stats reset\n";
        } else {
            const auto& c = m_core.GetRealHwConfig();
            const auto s = m_core.GetRealHwStats();
            out << "realhw: strict_ram0=" << (c.strictRam0Rom ? 1 : 0)
                << " double_bto_chk=" << (c.strictDoubleBto ? 1 : 0)
                << " odd_chk=" << (c.strictOddAccess ? 1 : 0)
                << " cart_chk=" << (c.strictCartContention ? 1 : 0)
                << " dirty_ram=" << (c.dirtyRam ? 1 : 0)
                << " drop_k1=" << c.dropK1Every
                << " vp120=" << (c.dropK1Vp120 ? 1 : 0)
                << " jitter=" << c.jitterSeed
                << " | ram0_rom=" << s.ram0RomReads
                << " double_bto=" << s.doubleBtoHalts
                << " odd=" << s.oddAccesses
                << " cart_contention=" << s.cartContention
                << " k1_dropped=" << s.k1Dropped << "\n";
        }
    }
    else if (cmd == "palette" && tok.size() >= 2) {
        if (!SetPaletteLayout(tok[1].c_str())) return fail("palette must be grb or rgb");
        out << "palette: " << GetPaletteLayoutName() << "\n";
    }
    else if (cmd == "wav" && tok.size() >= 2) {
        if (!m_core.WavStart(tok[1])) return fail("cannot open WAV: " + tok[1]);
        out << "wav: capturing to " << tok[1] << "\n";
    }
    else if (cmd == "wavclose") {
        if (!m_core.WavStop()) return fail("failed to finalize WAV");
        out << "wav: closed\n";
    }
    // ---- Screenshots & OCR ----------------------------------------------
    else if (cmd == "screenshot" || cmd == "screen") {
        std::string path = tok.size() >= 2 ? tok[1] : "screen.png";
        if (path == "-") {
            res.pngBytes = m_core.CaptureScreenshotPNGBytes();
            out << "screenshot: " << res.pngBytes.size() << " PNG bytes in memory\n";
        } else if (EndsWithCI(path, ".png")) {
            if (!m_core.SaveScreenshotPNG(path)) return fail("cannot write " + path);
            out << "screenshot: " << path << "\n";
        } else {
            if (!m_core.SaveScreenshotBMP(path)) return fail("cannot write " + path);
            out << "screenshot: " << path << "\n";
        }
    }
    else if (cmd == "screentext") {
        std::string txt = m_core.ScreenToTextUTF8();
        if (tok.size() >= 2) {
            std::ofstream f(tok[1], std::ios::binary | std::ios::trunc);
            if (!f.is_open()) return fail("cannot write " + tok[1]);
            f << txt;
            out << "screentext: wrote " << txt.size() << " bytes to " << tok[1] << "\n";
        } else {
            out << txt;
        }
    }
    // ---- State Snapshots ------------------------------------------------
    else if (cmd == "statesave" && tok.size() >= 2) {
        if (!m_core.SaveState(tok[1])) return fail("cannot save state to " + tok[1]);
        out << "statesave: " << tok[1] << "\n";
    }
    else if (cmd == "stateload" && tok.size() >= 2) {
        if (!m_core.LoadState(tok[1])) return fail("cannot load state from " + tok[1]);
        out << "stateload: " << tok[1] << "\n";
    }
    // ---- Display List, Channels, Timer, Info, Devices, Symbols ----------
    else if (cmd == "dlist") {
        auto dl = m_core.DecodeDisplayList(307);
        int maxN = (int)dl.size();
        int start = tok.size() >= 2 ? std::clamp(atoi(tok[1].c_str()), 0, maxN) : 0;
        int cnt = tok.size() >= 3 ? std::clamp(atoi(tok[2].c_str()), 0, maxN) : 24;
        int end = std::min(maxN, start + cnt);
        for (int i = start; i < end; i++) {
            const auto& e = dl[i];
            char buf[128];
            snprintf(buf, sizeof(buf), "y=%3d tag=%06o bits=%06o next=%06o scale=%d pal=%08X%s%s\n",
                     e.scanline, e.tagAddr, e.bitsAddr, e.nextWord, e.scale, e.palette,
                     e.hasPaletteTag ? " [PAL]" : "", e.hasParamsTag ? " [PAR]" : "");
            out << buf;
        }
    }
    else if (cmd == "chan") {
        for (int ch = 0; ch < 3; ch++) {
            auto ctx = board->GetChannelStruct(1, (unsigned char)ch, 1);
            auto prx = board->GetChannelStruct(0, (unsigned char)ch, 0);
            char buf[160];
            if (ch < 2) {
                auto crx = board->GetChannelStruct(1, (unsigned char)ch, 0);
                auto ptx = board->GetChannelStruct(0, (unsigned char)ch, 1);
                snprintf(buf, sizeof(buf),
                    "CH%d: CPU_TX(d=%03o rdy=%d irq=%d) CPU_RX(d=%03o rdy=%d irq=%d) "
                    "PPU_TX(d=%03o rdy=%d irq=%d) PPU_RX(d=%03o rdy=%d irq=%d)\n",
                    ch, ctx.data, ctx.ready, ctx.irq, crx.data, crx.ready, crx.irq,
                    ptx.data, ptx.ready, ptx.irq, prx.data, prx.ready, prx.irq);
            } else {
                snprintf(buf, sizeof(buf),
                    "CH%d: CPU_TX(d=%03o rdy=%d irq=%d) CPU_RX(N/A) "
                    "PPU_TX(N/A) PPU_RX(d=%03o rdy=%d irq=%d)\n",
                    ch, ctx.data, ctx.ready, ctx.irq, prx.data, prx.ready, prx.irq);
            }
            out << buf;
        }
    }
    else if (cmd == "timer") {
        char buf[96];
        snprintf(buf, sizeof(buf), "Timer: value=%06o reload=%06o state=%06o\n",
                 board->GetTimerValueView(), board->GetTimerReloadView(), board->GetTimerStateView());
        out << buf;
    }
    else if (cmd == "i" || cmd == "info") {
        std::string sub = tok.size() >= 2 ? Lower(tok[1]) : "all";
        if (sub == "all") {
            out << "Uptime: " << m_core.UptimeSeconds() << " s (" << m_core.TotalFrames() << " frames)\n";
        }
        if (sub == "all" || sub == "floppy") {
            out << "Floppy engine: " << (board->IsFloppyEngineOn() ? "ON" : "OFF") << "\n";
            for (int s = 0; s < 4; s++) {
                out << "  disk" << (s + 1) << ": ";
                if (board->IsFloppyImageAttached(s))
                    out << "attached" << (board->IsFloppyReadOnly(s) ? " (RO)" : " (RW)")
                        << " [" << m_core.FloppyPath(s) << "]\n";
                else out << "empty\n";
            }
        }
        if (sub == "all" || sub == "hdd") {
            for (int s = 0; s < 2; s++) {
                out << "  hdd" << (s + 1) << ": ";
                if (board->IsHardImageAttached(s + 1))
                    out << "attached" << (board->IsHardImageReadOnly(s + 1) ? " (RO)" : " (RW)")
                        << " [" << m_core.HardPath(s) << "]\n";
                else out << "empty\n";
            }
        }
        if (sub == "all") {
            for (int s = 0; s < 2; s++) {
                out << "  cart" << (s + 1) << ": "
                    << (board->IsROMCartridgeLoaded(s + 1) ? ("loaded [" + m_core.CartPath(s) + "]") : "empty") << "\n";
            }
            out << "  sound: " << (m_core.SoundEnabled() ? "on" : "off")
                << "  ay3: " << (m_core.SoundAYEnabled() ? "on" : "off")
                << "  mouse: " << (m_core.MouseEnabled() ? "on (177400)" : "off")
                << "  palette: " << GetPaletteLayoutName() << "\n";
        }
    }
    else if (cmd == "devices") {
        out << "cpu     KM1801VM2 central processor (56 KB RAM)\n"
            << "ppu     KM1801VM2 peripheral processor (32 KB RAM + 32 KB ROM)\n"
            << "fdd     MZ floppy controller (4 drives: disk1..disk4)\n"
            << "hdd     IDE/WD hard drive controller (2 drives: hdd1..hdd2)\n"
            << "cart    ROM cartridge slots (cart1..cart2, 24 KB each)\n"
            << "ay      Aberrant 3xAY-3-8910 sound module (177360/62/64)\n"
            << "mouse   Kakave+ PS/2 mouse adapter (PPU 177400)\n"
            << "chan    CPU<->PPU inter-processor channels (K0..K2)\n"
            << "timer   PPU programmable timer\n"
            << "video   3-plane 640x288 display processor (line table @ 000270)\n"
            << "kbd     MS-0511 keyboard controller\n";
    }
    else if (cmd == "describe") {
        if (tok.size() < 2) return fail("usage: describe <device> (use 'devices' to list)");
        std::string dev = Lower(tok[1]);
        if (dev == "cpu") return ExecuteLine("regs cpu");
        if (dev == "ppu") return ExecuteLine("regs ppu");
        if (dev == "fdd" || dev == "floppy") return ExecuteLine("i floppy");
        if (dev == "hdd") return ExecuteLine("i hdd");
        if (dev == "cart") {
            for (int s = 0; s < 2; s++) {
                out << "  cart" << (s + 1) << ": "
                    << (board->IsROMCartridgeLoaded(s + 1) ? ("loaded [" + m_core.CartPath(s) + "]") : "empty") << "\n";
            }
        } else if (dev == "chan") return ExecuteLine("chan");
        else if (dev == "timer") return ExecuteLine("timer");
        else if (dev == "video") return ExecuteLine("dlist 0 16");
        else if (dev == "ay") {
            out << "device=ay enabled=" << (m_core.SoundAYEnabled() ? "on" : "off")
                << " ports=177360,177362,177364 commands=[ay on|off]\n";
        } else if (dev == "mouse") {
            out << "device=mouse enabled=" << (m_core.MouseEnabled() ? "on" : "off")
                << " port=177400 protocol=kakave+v3.6 commands=[mouse on|off, mouse DX DY L R]\n";
        } else if (dev == "kbd") {
            char buf[64];
            snprintf(buf, sizeof(buf), "device=kbd scanned_key=%06o commands=[k, kd, ku, press]\n",
                     board->GetScannedKey());
            out << buf;
        } else {
            return fail("unknown device: " + tok[1] + " (use 'devices' to list)");
        }
    }
    else if (cmd == "sym") {
        if (tok.size() >= 3 && Lower(tok[1]) == "load") {
            if (!m_core.Symbols().LoadMacro11List(tok[2]))
                return fail("cannot load symbols from " + tok[2]);
            out << "Loaded " << m_core.Symbols().Size() << " symbols from " << tok[2] << "\n";
        } else if (tok.size() >= 2) {
            uint16_t a = 0;
            if (m_core.Symbols().Resolve(tok[1], &a)) {
                out << tok[1] << " = " << FmtOct6(a) << " (" << a << ")\n";
            } else if (ParseAddr(tok[1], &a)) {
                std::string s = m_core.Symbols().FormatAddr(a);
                out << FmtOct6(a) << " = " << (s.empty() ? "(no symbol)" : s) << "\n";
            } else {
                return fail("symbol not found: " + tok[1]);
            }
        } else {
            out << "Symbols loaded: " << m_core.Symbols().Size()
                << (m_core.Symbols().SourcePath().empty() ? "" : (" (" + m_core.Symbols().SourcePath() + ")")) << "\n";
        }
    }
    // ---- Tracing & legacy cputrace --------------------------------------
    else if (cmd == "tc") {
        DebugLogClear();
        out << "trace.log cleared\n";
    }
    else if (cmd == "t" || cmd == "trace") {
        if (tok.size() >= 2 && Lower(tok[1]) == "clear") {
            DebugLogClear();
            out << "trace.log cleared\n";
        } else if (tok.size() >= 2) {
            uint16_t fl = 0;
            if (!ParseAddr(tok[1], &fl)) return fail("bad trace flags: " + tok[1]);
            board->SetTrace(fl);
            out << "trace flags = " << FmtOct6(fl) << "\n";
        } else {
            uint32_t cur = board->GetTrace();
            board->SetTrace(cur ? TRACE_NONE : TRACE_ALL);
            out << "trace flags = " << FmtOct6((uint16_t)board->GetTrace()) << "\n";
        }
    }
    else if (cmd == "cputrace" && tok.size() >= 2) {
        int n = atoi(tok[1].c_str());
        CProcessor* cpu = board->GetCPU();
        uint16_t last = 0xFFFF;
        int printed = 0;
        for (int i = 0; i < n && printed < 200; i++) {
            board->DebugTicks();
            uint16_t pc = cpu->GetPC();
            if (pc != last) {
                char buf[16]; snprintf(buf, sizeof(buf), "%06o ", pc);
                out << buf;
                if (++printed % 10 == 0) out << "\n";
                last = pc;
            }
        }
        out << "\n";
    }
    else {
        return fail("unknown command: " + tok[0]);
    }

    if (m_jsonMode && cmd != "status" && cmd != "json") {
        std::ostringstream js;
        js << "{\"ok\":true,\"output\":\"" << JsonEscape(out.str()) << "\""
           << ",\"cpu\":" << FormatRegsJson(ProcTarget::CPU)
           << ",\"ppu\":" << FormatRegsJson(ProcTarget::PPU)
           << ",\"frames\":" << m_core.TotalFrames();
        if (!res.pngBytes.empty())
            js << ",\"png_bytes\":" << res.pngBytes.size();
        js << "}\n";
        res.output = js.str();
    } else {
        res.output = out.str();
    }
    return res;
}

} // namespace uknc
