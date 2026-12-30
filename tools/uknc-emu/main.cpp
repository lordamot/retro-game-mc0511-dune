/*  main.cpp -- Entry point for uknc-emu (unified headless CLI, REPL,
    control-socket daemon, MCP stdio server, and SDL2 + Dear ImGui GUI). */
#include "commands.h"
#include "control.h"
#include "emu_core.h"
#include "gui_sdl.h"
#include "palette.h"
#include "pdp11_asm.h"

#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <string>
#include <unistd.h>
#include <vector>

using namespace uknc;

static volatile sig_atomic_t g_stopSignal = 0;

static void OnStopSignal(int /*sig*/)
{
    g_stopSignal = 1;
}

namespace uknc {
bool StopRequested() { return g_stopSignal != 0; }
} // namespace uknc

static void PrintUsage(const char* argv0)
{
    fprintf(stderr,
        "Usage: %s [options]\n"
        "Modes:\n"
        "  --headless              Headless CLI / script / REPL / daemon mode\n"
        "  --gui                   Windowed SDL2 + Dear ImGui mode (with menus)\n"
        "  --no-menu               Start GUI in clean play mode (F1 toggles menus)\n"
        "  --debugger              Open standalone Debugger window on GUI start\n"
        "  --disasm                Open standalone Disassembler & Patcher window on GUI start\n"
        "  --mcp                   Run as MCP JSON-RPC 2.0 server over stdin/stdout\n"
        "  --mcp-trace             Log MCP JSON-RPC traffic to stderr\n"
        "  --control-sock PATH     Open Unix domain control socket (works in headless & GUI)\n"
        "  --selftest              Run built-in emulator/debugger self-tests and exit\n"
        "Machine & Media:\n"
        "  --rom PATH              32 KB UKNC system ROM (default: uknc_rom.bin)\n"
        "  --disk PATH             Attach floppy image to drive 1 (alias for --disk1)\n"
        "  --disk1..4 PATH         Attach floppy image to drive 1..4\n"
        "  --hdd1..2 PATH          Attach hard drive image to slot 1..2\n"
        "  --cart1..2 PATH         Attach 24 KB ROM cartridge to slot 1..2\n"
        "  --state PATH            Load VM state snapshot (.uknc) after boot\n"
        "  --symbols PATH          Load MACRO-11 .lst symbol table\n"
        "  --palette grb|rgb       Physical colour wiring (default: grb)\n"
        "  --no-ay                 Disable Aberrant 3xAY module (raises Q-bus Trap 4 on 177360/62/64)\n"
        "  --no-sound              Disable audio output\n"
        "  --mouse                 Enable Kakave+ mouse on PPU port 177400 (default: off)\n"
        "  --no-mouse              Disable Kakave+ mouse (177400 raises Q-bus Trap 4)\n"
        "  --strict-hw             Real MS-0511 checks (RAM0>=120000 ROM reads, 177054 cart contention, double-BTO HALT, odd words, 0xA5 RAM)\n"
        "  --dirty-ram             Initialize RAM planes to 0xA5 on reset (implied by --strict-hw)\n"
        "  --drop-k1 N             Fault-inject: drop every N-th K1 CPU->PPU VIRQ (0 = off)\n"
        "  --drop-k1-vp120         Re-arm K1 VIRQ on 177066 write (Tang FPGA vp1_120.v model)\n"
        "  --jitter SEED           Deterministic async CPU/PPU EVNT phase & step jitter (0 = off)\n"
        "  --autoboot              Auto-select floppy boot in ROM menu (GUI mode)\n"
        "  --no-autoboot           Do not auto-boot in GUI mode\n"
        "  --stopped               Start paused at instruction 0\n"
        "  --speed X|max           Emulation speed multiplier (default: 1)\n"
        "  --size WxH|full         Initial GUI window size: 1920x1440 (default/full), 1280x960, 960x720\n"
        "  --filter sharp|nearest  Scaling filter for non-1920x1440 sizes (default: sharp bilinear)\n"
        "  --scale 1|2|3           Preset GUI size: 1=960x720, 2=1280x960, 3=1920x1440 (default: 3)\n"
        "  --script PATH           Execute command script file (headless)\n"
        "  --json                  Emit structured JSON responses (headless)\n",
        argv0);
}

static int RunSelfTest(UkncCore& core, CommandInterpreter& interp)
{
    auto fail = [](const char* msg) {
        fprintf(stderr, "SELFTEST FAIL: %s\n", msg);
        return 1;
    };

    // 1. Run 30 frames & verify PPU advances
    auto rr = core.RunFrames(30);
    if (rr.framesRun != 30) return fail("RunFrames(30) did not run 30 frames");
    if (core.TotalFrames() < 30) return fail("TotalFrames < 30");

    // 2. Peek/Poke CPU RAM + Plane RAM round-trip
    if (!core.WriteWord(MemSpace::CPU, 002000, 0123456)) return fail("CPU WriteWord failed");
    if (core.ReadWord(MemSpace::CPU, 002000) != 0123456) return fail("CPU ReadWord mismatch");
    if (!core.WriteWord(MemSpace::Plane0, 004000, 0054321)) return fail("Plane0 WriteWord failed");
    if (core.ReadWord(MemSpace::Plane0, 004000) != 0054321) return fail("Plane0 ReadWord mismatch");

    // 3. History ring buffer
    core.SetHistoryEnabled(true);
    core.RunFrames(2);
    auto ppuHist = core.GetHistory(ProcTarget::PPU, 16);
    if (ppuHist.empty()) return fail("PPU history ring empty");
    core.SetHistoryEnabled(false);

    // 4. PPU Breakpoint hit
    uint16_t bpAddr = ppuHist.back().pc;
    core.AddBreakpoint(ProcTarget::PPU, bpAddr);
    auto bpr = core.RunFrames(20);
    core.ClearAllBreakpoints();
    if (bpr.reason != StopReason::PpuBreakpoint || bpr.stopPc != bpAddr)
        return fail("PPU breakpoint did not fire at expected PC");

    // 5. Watchpoint real trigger + TrapBreak real trigger + ROM/Cart OOB bounds safety
    const char* tmpDir = getenv("TMPDIR");
    if (!tmpDir || !tmpDir[0]) tmpDir = "/tmp";
    std::string tmpState = std::string(tmpDir) + "/uknc_emu_selftest_" + std::to_string((long)getpid()) + ".uknc";
    struct TmpGuard {
        std::string path;
        ~TmpGuard() { if (!path.empty()) unlink(path.c_str()); }
    } tmpGuard{tmpState};

    // Snapshot before running 3 frames to find a live changing Plane0 address for watchpoint trigger
    if (!core.SaveState(tmpState)) return fail("SaveState (watchpoint probe) failed");
    std::vector<uint16_t> p0Before(16384);
    for (uint32_t a = 0; a < 32768; a += 2) p0Before[a / 2] = core.ReadWord(MemSpace::Plane0, (uint16_t)a);
    core.RunFrames(3);
    int watchTarget = -1;
    for (uint32_t a = 0; a < 32768; a += 2) {
        if (core.ReadWord(MemSpace::Plane0, (uint16_t)a) != p0Before[a / 2]) {
            watchTarget = (int)a;
            break;
        }
    }
    if (watchTarget < 0) {
        unlink(tmpState.c_str());
        return fail("could not find changing Plane0 word for watchpoint test");
    }
    if (!core.LoadState(tmpState)) {
        unlink(tmpState.c_str());
        return fail("LoadState (watchpoint probe) failed");
    }
    int wid = core.AddWatchpoint(MemSpace::Plane0, (uint16_t)watchTarget, false);
    if (wid <= 0) { unlink(tmpState.c_str()); return fail("AddWatchpoint failed"); }
    auto wr = core.RunFrames(5);
    core.RemoveWatchpoint(wid);
    if (wr.reason != StopReason::Watchpoint || wr.watchId != wid || wr.watchOld == wr.watchNew) {
        unlink(tmpState.c_str());
        return fail("Watchpoint did not trigger on live PPU memory write");
    }

    // Real TrapBreak test: execute PPU absent-AY probe (TST @#177360) and verify TrapBreak stops on vec 4
    if (!core.SaveState(tmpState)) return fail("SaveState (trapbreak probe) failed");
    core.SetSoundAY(false);
    core.WriteWord(MemSpace::PPU, 004000, 0005737); // TST @#177360
    core.WriteWord(MemSpace::PPU, 004002, 0177360);
    core.WriteWord(MemSpace::PPU, 004004, 0000240); // NOP
    core.WriteWord(MemSpace::PPU, 004006, 0000777); // BR .
    core.Board()->GetPPU()->SetPC(004000);
    core.SetTrapBreak(true, 4);
    auto tr = core.RunFrames(1);
    core.SetTrapBreak(false);
    core.SetSoundAY(true);
    if (!core.LoadState(tmpState)) {
        unlink(tmpState.c_str());
        return fail("LoadState (trapbreak restore) failed");
    }
    if (tr.reason != StopReason::TrapBreak || (tr.trapVector & 0377) != 4 || tr.stopIsCpu) {
        unlink(tmpState.c_str());
        return fail("TrapBreak did not trigger on PPU Trap 4");
    }

    // ROM / Cart1 / Cart2 safe indexing & OOB bounds checks
    if (core.ReadWord(MemSpace::Cart1, 0) != 0177777 ||
        core.ReadWord(MemSpace::Cart2, 0) != 0177777 ||
        core.ReadWord(MemSpace::Cart1, 0177776) != 0177777 ||
        core.ReadWord(MemSpace::Cart2, 0177776) != 0177777 ||
        core.ReadWord(MemSpace::ROM, 0177776) != 0177777) {
        unlink(tmpState.c_str());
        return fail("ROM/Cart bounds check mismatch");
    }

    // 6. State save / load round-trip
    if (!core.WriteWord(MemSpace::CPU, 002000, 0123456)) { unlink(tmpState.c_str()); return fail("CPU WriteWord failed"); }
    if (!core.SaveState(tmpState)) return fail("SaveState failed");
    core.WriteWord(MemSpace::CPU, 002000, 0000000);
    if (!core.LoadState(tmpState)) { unlink(tmpState.c_str()); return fail("LoadState failed"); }
    unlink(tmpState.c_str());
    if (core.ReadWord(MemSpace::CPU, 002000) != 0123456) return fail("LoadState did not restore CPU RAM");

    // 7. In-memory colour PNG screenshot & KOI8-R OCR
    auto png = core.CaptureScreenshotPNGBytes();
    if (png.size() < 100 || png[0] != 0x89 || png[1] != 'P') return fail("CaptureScreenshotPNGBytes invalid");
    std::string txt = core.ScreenToTextUTF8();
    if (txt.empty()) return fail("ScreenToTextUTF8 empty");

    // 8. Display list & JSON status
    auto dl = core.DecodeDisplayList(32);
    if (dl.size() != 32) return fail("DecodeDisplayList size mismatch");
    std::string js = interp.BuildStatusJson();
    if (js.find("\"ok\":true") == std::string::npos) return fail("BuildStatusJson invalid");

    // 9. AY toggle & Kakave+ mouse (177400) toggle / protocol / motion
    core.SetSoundAY(false);
    if (core.SoundAYEnabled()) return fail("AY disable failed");
    core.SetSoundAY(true);

    // 9b. Kakave+ mouse off (Trap 4) vs on (v3.6 cmds + +-63 motion/buttons/Y-up)
    if (!core.SaveState(tmpState)) return fail("SaveState (mouse probe) failed");
    bool prevMouse = core.MouseEnabled();
    core.SetMouse(false);
    core.WriteWord(MemSpace::PPU, 004000, 0005737); // TST @#177400
    core.WriteWord(MemSpace::PPU, 004002, 0177400);
    core.WriteWord(MemSpace::PPU, 004004, 0000240); // NOP
    core.WriteWord(MemSpace::PPU, 004006, 0000777); // BR .
    core.Board()->GetPPU()->SetPC(004000);
    core.SetTrapBreak(true, 4);
    auto mtr = core.RunFrames(1);
    core.SetTrapBreak(false);
    if (mtr.reason != StopReason::TrapBreak || (mtr.trapVector & 0377) != 4 || mtr.stopIsCpu) {
        core.SetMouse(prevMouse);
        core.LoadState(tmpState);
        unlink(tmpState.c_str());
        return fail("Absent mouse @177400 did not raise PPU Trap 4");
    }
    core.SetMouse(true);
    CMemoryController* ppuMem = core.Board()->GetPPUMemoryController();
    // Cmd 7 -> 0x3336 ("3.6"), then motion clear; Cmd 1 (byte) -> 0x00AA; Cmd 0 -> 0x0000; echo
    ppuMem->SetWord(0177400, false, 7);
    core.MouseMove(5, -3, true, false); // right 5, up 3 (USB dy=-3 -> PS/2 dy=+3), LMB
    if (ppuMem->GetWord(0177400, false, false) != 0x3336) {
        core.SetMouse(prevMouse); core.LoadState(tmpState); unlink(tmpState.c_str());
        return fail("Kakave+ mouse cmd 7 version mismatch");
    }
    // Motion arrived while cmd was pending must survive for the read after
    if (ppuMem->GetWord(0177400, false, false) != 0x070A) { // (3<<9)|(1<<8)|(5<<1)|0
        core.SetMouse(prevMouse); core.LoadState(tmpState); unlink(tmpState.c_str());
        return fail("Kakave+ mouse motion/LMB/Y-up mismatch");
    }
    if (ppuMem->GetWord(0177400, false, false) != 0x0100) { // cleared deltas, LMB still held
        core.SetMouse(prevMouse); core.LoadState(tmpState); unlink(tmpState.c_str());
        return fail("Kakave+ mouse did not clear deltas on read");
    }
    ppuMem->SetByte(0177400, false, 1);
    if (ppuMem->GetWord(0177400, false, false) != 0x00AA) {
        core.SetMouse(prevMouse); core.LoadState(tmpState); unlink(tmpState.c_str());
        return fail("Kakave+ mouse cmd 1 device ID mismatch");
    }
    ppuMem->SetWord(0177400, false, 0);
    if (ppuMem->GetWord(0177400, false, false) != 0x0000) {
        core.SetMouse(prevMouse); core.LoadState(tmpState); unlink(tmpState.c_str());
        return fail("Kakave+ mouse cmd 0 RTC flag mismatch");
    }
    ppuMem->SetWord(0177400, false, 012345);
    if (ppuMem->GetWord(0177400, false, false) != 012345) {
        core.SetMouse(prevMouse); core.LoadState(tmpState); unlink(tmpState.c_str());
        return fail("Kakave+ mouse echo command mismatch");
    }
    // Saturation to +-63 (including -128 negation) & odd-byte read @177401
    core.MouseMove(-128, -128, false, true); // dx=-63, dy=+63, RMB
    uint16_t satW = ppuMem->GetWord(0177400, false, false);
    if (satW != (uint16_t)((63u << 9) | (((uint16_t)(-63) & 127u) << 1) | 1u)) {
        core.SetMouse(prevMouse); core.LoadState(tmpState); unlink(tmpState.c_str());
        return fail("Kakave+ mouse +-63 saturation mismatch");
    }
    if (ppuMem->GetWord(0177400, false, false) != 0x0001) { // no leftover past +-63
        core.SetMouse(prevMouse); core.LoadState(tmpState); unlink(tmpState.c_str());
        return fail("Kakave+ mouse saturation leaked leftover delta");
    }
    core.MouseMove(0, 1, true, false); // down 1 -> dy=-1 (0x7F<<1|1 = 0xFF in high byte)
    if (ppuMem->GetByte(0177401, false) != 0xFF) {
        core.SetMouse(prevMouse); core.LoadState(tmpState); unlink(tmpState.c_str());
        return fail("Kakave+ mouse odd-byte 177401 read mismatch");
    }
    core.SetMouse(prevMouse);
    if (!core.LoadState(tmpState)) { unlink(tmpState.c_str()); return fail("LoadState (mouse restore) failed"); }
    unlink(tmpState.c_str());

    // 10. KM1801VM2 / PDP-11 inline assembler round-trip + region export
    const char* asmSamples[] = {
        "MOV #1234, R0",
        "ADD 10(R1), @#176640",
        "BNE 002020",
        "CALL 003000",
        "SOB R2, 002000",
        "NOP",
        "RET",
    };
    uint16_t aAddr = 002010;
    for (const char* s : asmSamples) {
        AsmResult ar = AssemblePdp11(s, aAddr);
        if (!ar.ok || ar.wordCount < 1) return fail("AssemblePdp11 failed on sample");
        for (int w = 0; w < ar.wordCount; w++)
            core.WriteWord(MemSpace::CPU, (uint16_t)(aAddr + w * 2), ar.words[w]);
        std::string di, da; uint16_t dw[3];
        uint16_t dlen = core.DisasmOne(ProcTarget::CPU, aAddr, di, da, dw);
        if (dlen != (uint16_t)ar.wordCount) return fail("DisasmOne wordCount mismatch after AssemblePdp11");
        aAddr = (uint16_t)(aAddr + ar.wordCount * 2);
    }
    std::string macTxt = FormatDisasmRegion(core, ProcTarget::CPU, 002010, aAddr, DisasmExportFormat::Macro11);
    if (macTxt.find(".ASECT") == std::string::npos || macTxt.find("MOV") == std::string::npos)
        return fail("FormatDisasmRegion Macro11 output invalid");

    printf("SELFTEST OK: frames=%llu png=%zuB dlist=%zu hist=%zu asm=%d\n",
           (unsigned long long)core.TotalFrames(), png.size(), dl.size(), ppuHist.size(), 7);
    return 0;
}

static bool BaseNameIs(const char* path, const char* name)
{
    const char* slash = strrchr(path, '/');
    const char* base = slash ? slash + 1 : path;
    return strcmp(base, name) == 0;
}

int main(int argc, char* argv[])
{
    signal(SIGPIPE, SIG_IGN);
    struct sigaction sa{};
    sa.sa_handler = OnStopSignal;
    sigemptyset(&sa.sa_mask);
    sa.sa_flags = 0; // no SA_RESTART so blocking stdin/poll calls wake immediately
    sigaction(SIGINT, &sa, nullptr);
    sigaction(SIGTERM, &sa, nullptr);

    bool modeGui = BaseNameIs(argv[0], "uknc-play");
    bool modeMcp = false;
    bool mcpTrace = false;
    bool selfTest = false;
    bool jsonMode = false;
    bool noAy = false;
    bool noSound = false;
    bool mouseEn = false;
    RealHwConfig realHwCfg{};
    bool startStopped = false;
    bool autoboot = BaseNameIs(argv[0], "uknc-play");
    bool showMenus = !BaseNameIs(argv[0], "uknc-play");
    bool openDebugger = false;
    bool openDisasm = false;
    int winW = 1920;
    int winH = 1440;
    bool sharpFilter = true;
    float speed = 1.0f;

    std::string romPath;
    std::string floppies[4];
    std::string hdds[2];
    std::string carts[2];
    std::string statePath;
    std::string symbolsPath;
    std::string scriptPath;
    std::string sockPath;

    for (int i = 1; i < argc; i++) {
        const char* a = argv[i];
        auto needArg = [&](const char* opt) -> const char* {
            if (i + 1 >= argc) { fprintf(stderr, "missing argument for %s\n", opt); exit(2); }
            return argv[++i];
        };
        if (!strcmp(a, "-h") || !strcmp(a, "--help")) { PrintUsage(argv[0]); return 0; }
        else if (!strcmp(a, "--headless")) { modeGui = false; }
        else if (!strcmp(a, "--gui")) { modeGui = true; }
        else if (!strcmp(a, "--no-menu")) { showMenus = false; }
        else if (!strcmp(a, "--debugger")) { openDebugger = true; showMenus = true; }
        else if (!strcmp(a, "--disasm")) { openDisasm = true; showMenus = true; }
        else if (!strcmp(a, "--mcp")) { modeMcp = true; modeGui = false; }
        else if (!strcmp(a, "--mcp-trace")) { mcpTrace = true; }
        else if (!strcmp(a, "--selftest")) { selfTest = true; modeGui = false; }
        else if (!strcmp(a, "--json")) { jsonMode = true; }
        else if (!strcmp(a, "--no-ay")) { noAy = true; }
        else if (!strcmp(a, "--no-sound")) { noSound = true; }
        else if (!strcmp(a, "--mouse")) { mouseEn = true; }
        else if (!strcmp(a, "--no-mouse")) { mouseEn = false; }
        else if (!strcmp(a, "--strict-hw")) {
            realHwCfg.strictRam0Rom = true;
            realHwCfg.strictDoubleBto = true;
            realHwCfg.strictOddAccess = true;
            realHwCfg.strictCartContention = true;
            realHwCfg.dirtyRam = true;
        }
        else if (!strcmp(a, "--dirty-ram")) { realHwCfg.dirtyRam = true; }
        else if (!strcmp(a, "--drop-k1")) {
            int n = atoi(needArg(a));
            if (n < 0) { fprintf(stderr, "--drop-k1 must be >= 0\n"); return 2; }
            realHwCfg.dropK1Every = (uint32_t)n;
        }
        else if (!strcmp(a, "--drop-k1-vp120")) { realHwCfg.dropK1Vp120 = true; }
        else if (!strcmp(a, "--jitter")) {
            int s = atoi(needArg(a));
            if (s < 0) { fprintf(stderr, "--jitter must be >= 0\n"); return 2; }
            realHwCfg.jitterSeed = (uint32_t)s;
        }
        else if (!strcmp(a, "--stopped")) { startStopped = true; }
        else if (!strcmp(a, "--autoboot")) { autoboot = true; }
        else if (!strcmp(a, "--no-autoboot")) { autoboot = false; }
        else if (!strcmp(a, "--rom")) { romPath = needArg(a); }
        else if (!strcmp(a, "--disk") || !strcmp(a, "--disk1")) { floppies[0] = needArg(a); }
        else if (!strcmp(a, "--disk2")) { floppies[1] = needArg(a); }
        else if (!strcmp(a, "--disk3")) { floppies[2] = needArg(a); }
        else if (!strcmp(a, "--disk4")) { floppies[3] = needArg(a); }
        else if (!strcmp(a, "--hdd") || !strcmp(a, "--hdd1")) { hdds[0] = needArg(a); }
        else if (!strcmp(a, "--hdd2")) { hdds[1] = needArg(a); }
        else if (!strcmp(a, "--cart1")) { carts[0] = needArg(a); }
        else if (!strcmp(a, "--cart2")) { carts[1] = needArg(a); }
        else if (!strcmp(a, "--state")) { statePath = needArg(a); }
        else if (!strcmp(a, "--symbols")) { symbolsPath = needArg(a); }
        else if (!strcmp(a, "--script")) { scriptPath = needArg(a); }
        else if (!strcmp(a, "--control-sock")) { sockPath = needArg(a); }
        else if (!strcmp(a, "--scale")) {
            int sc = atoi(needArg(a));
            if (sc <= 1)      { winW = 960;  winH = 720; }
            else if (sc == 2) { winW = 1280; winH = 960; }
            else              { winW = 1920; winH = 1440; }
        }
        else if (!strcmp(a, "--size")) {
            const char* sv = needArg(a);
            if (!strcasecmp(sv, "full")) {
                winW = 1920; winH = 1440;
            } else {
                int w = 0, h = 0;
                if (sscanf(sv, "%dx%d", &w, &h) != 2 && sscanf(sv, "%dX%d", &w, &h) != 2) {
                    fprintf(stderr, "--size must be WxH (e.g. 1920x1440, 1280x960, 960x720) or full\n");
                    return 2;
                }
                if (w < 320 || h < 240) {
                    fprintf(stderr, "--size dimensions too small (min 320x240)\n");
                    return 2;
                }
                winW = w; winH = h;
            }
        }
        else if (!strcmp(a, "--filter")) {
            const char* fv = needArg(a);
            if (!strcasecmp(fv, "sharp") || !strcasecmp(fv, "sharp-bilinear")) {
                sharpFilter = true;
            } else if (!strcasecmp(fv, "nearest") || !strcasecmp(fv, "none")) {
                sharpFilter = false;
            } else {
                fprintf(stderr, "--filter must be sharp or nearest\n");
                return 2;
            }
        }
        else if (!strcmp(a, "--speed")) {
            std::string sv = needArg(a);
            speed = (strcasecmp(sv.c_str(), "max") == 0) ? 0.0f : (float)atof(sv.c_str());
        }
        else if (!strcmp(a, "--palette")) {
            if (!SetPaletteLayout(needArg(a))) {
                fprintf(stderr, "--palette must be grb or rgb\n");
                return 2;
            }
        }
        else {
            fprintf(stderr, "unknown option: %s\n", a);
            return 2;
        }
    }

    // Default ROM discovery if --rom omitted
    if (romPath.empty()) {
        std::vector<std::string> candidates = {
            "uknc_rom.bin",
            "bin/ukncbtl/uknc_rom.bin",
        };
        // Also check next to argv[0]
        std::string self = argv[0];
        auto slash = self.rfind('/');
        if (slash != std::string::npos)
            candidates.insert(candidates.begin(), self.substr(0, slash + 1) + "uknc_rom.bin");
        for (const auto& c : candidates) {
            if (access(c.c_str(), R_OK) == 0) { romPath = c; break; }
        }
    }
    if (romPath.empty()) {
        fprintf(stderr, "--rom is required (uknc_rom.bin, 32768 bytes)\n");
        return 1;
    }

    UkncCore core;
    core.SetSoundAY(!noAy);
    core.SetSoundEnabled(!noSound);
    core.SetMouse(mouseEn);
    core.SetRealHwConfig(realHwCfg);
    core.SetSpeed(speed);

    if (!core.Init(romPath)) {
        fprintf(stderr, "cannot open or load ROM: %s\n", romPath.c_str());
        return 1;
    }

    for (int s = 0; s < 4; s++) {
        if (!floppies[s].empty() && !core.AttachFloppy(s, floppies[s])) {
            fprintf(stderr, "cannot attach disk%d: %s\n", s + 1, floppies[s].c_str());
            return 1;
        }
    }
    for (int s = 0; s < 2; s++) {
        if (!hdds[s].empty() && !core.AttachHard(s, hdds[s])) {
            fprintf(stderr, "cannot attach hdd%d: %s\n", s + 1, hdds[s].c_str());
            return 1;
        }
        if (!carts[s].empty() && !core.AttachCart(s, carts[s])) {
            fprintf(stderr, "cannot attach cart%d: %s\n", s + 1, carts[s].c_str());
            return 1;
        }
    }
    if (!symbolsPath.empty()) {
        if (!core.Symbols().LoadMacro11List(symbolsPath))
            fprintf(stderr, "warning: could not load symbols from %s\n", symbolsPath.c_str());
    }
    if (!statePath.empty()) {
        if (!core.LoadState(statePath)) {
            fprintf(stderr, "cannot load state snapshot: %s\n", statePath.c_str());
            return 1;
        }
    }

    CommandInterpreter interp(core);
    interp.SetJsonMode(jsonMode);

    if (selfTest) {
        return RunSelfTest(core, interp);
    }

    ControlSocketServer sock;
    if (!sockPath.empty()) {
        if (!sock.Start(sockPath)) {
            fprintf(stderr, "cannot bind control socket: %s\n", sockPath.c_str());
            return 1;
        }
    }

    if (modeMcp) {
        return RunMcpStdioServer(interp, core, mcpTrace);
    }

    if (modeGui) {
        GuiOptions gopt;
        gopt.showMenus = showMenus;
        gopt.openDebugger = openDebugger;
        gopt.openDisasm = openDisasm;
        gopt.autoboot = autoboot;
        gopt.noSound = noSound;
        gopt.startStopped = startStopped;
        gopt.winW = winW;
        gopt.winH = winH;
        gopt.sharpFilter = sharpFilter;
        return RunGuiSdl(core, interp, sock, gopt);
    }

    // Headless daemon mode (control socket only, no script, non-TTY or explicit daemon)
    if (sock.Active() && scriptPath.empty()) {
        core.SetRunning(!startStopped);
        while (!g_stopSignal) {
            float spd = core.Speed();
            int pollMs = !core.IsRunning() ? 20
                       : (spd <= 0.0f ? 0
                       : (spd < 1.0f ? std::max(1, (int)(20.0f / spd)) : 20));
            if (sock.Poll(interp, core, pollMs))
                break;
            if (core.IsRunning()) {
                int steps = (spd <= 0.0f) ? 4 : (spd >= 1.0f ? std::min(8, (int)spd) : 1);
                auto rr = core.RunFrames(steps);
                if (rr.reason != StopReason::FramesDone)
                    core.SetRunning(false);
            }
        }
        return 0;
    }

    // Headless script or interactive REPL mode
    FILE* in = stdin;
    if (!scriptPath.empty()) {
        in = fopen(scriptPath.c_str(), "r");
        if (!in) {
            fprintf(stderr, "cannot open script: %s\n", scriptPath.c_str());
            return 1;
        }
    }

    bool interactive = (in == stdin && isatty(STDIN_FILENO));
    if (interactive) {
        printf("uknc-emu unified debugger (type 'h' for help, 'quit' to exit)\n");
    }

    char line[2048];
    int rc = 0;
    while (!g_stopSignal) {
        if (sock.Active() && sock.Poll(interp, core, 0)) break;
        if (interactive) {
            printf("%s", interp.Prompt().c_str());
            fflush(stdout);
        }
        if (!fgets(line, sizeof(line), in)) break;
        CommandResult cr = interp.ExecuteLine(line);
        if (!cr.output.empty()) {
            fwrite(cr.output.data(), 1, cr.output.size(), stdout);
            fflush(stdout);
        }
        if (!cr.ok) {
            if (!jsonMode) fprintf(stderr, "%s\n", cr.error.c_str());
            rc = 1;
        }
        if (cr.shouldQuit) break;
    }

    if (in != stdin) fclose(in);
    if (core.WavActive()) core.WavStop();
    return rc;
}
