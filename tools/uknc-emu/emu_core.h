/*  emu_core.h -- Core UKNC (MS-0511) emulator & debugger engine wrapping
    latest nzeemin/ukncbtl/emulator/emubase/. */
#pragma once

#include "stdafx.h"
#include "Emubase.h"
#include "palette.h"
#include "symbols.h"

#include <array>
#include <cstdint>
#include <functional>
#include <string>
#include <vector>

namespace uknc {

bool StopRequested();

enum class ProcTarget { CPU = 0, PPU = 1 };

enum class StopReason {
    None = 0,
    FramesDone,
    StepDone,
    CpuBreakpoint,
    PpuBreakpoint,
    Watchpoint,
    TrapBreak,
    Stalled,
    Timeout,
    Paused,
};

const char* StopReasonName(StopReason r);

enum class MemSpace {
    CPU = 0,
    PPU = 1,
    Plane0 = 2,
    Plane1 = 3,
    Plane2 = 4,
    ROM = 5,
    Cart1 = 6,
    Cart2 = 7,
};

struct HistoryEntry {
    uint16_t pc = 0;
    uint16_t opcode = 0;
    uint16_t sp = 0;
    uint16_t psw = 0;
    uint32_t seq = 0;
};

struct TrapEvent {
    bool isCpu = true;
    uint16_t oldPc = 0;
    uint16_t vector = 0;
    uint16_t handlerPc = 0;
    uint32_t seq = 0;
};

struct Watchpoint {
    int id = 0;
    MemSpace space = MemSpace::CPU;
    uint16_t addr = 0;
    uint16_t lastVal = 0;
    bool isByte = false;
    bool enabled = true;
};

struct DisplayLineEntry {
    int scanline = 0;
    uint16_t tagAddr = 0;
    uint16_t bitsAddr = 0;
    uint16_t nextWord = 0;
    int scale = 1;
    uint32_t palette = 0;
    bool hasPaletteTag = false;
    bool hasParamsTag = false;
    bool cursorToggle = false;
};

struct RunResult {
    StopReason reason = StopReason::None;
    int framesRun = 0;
    uint16_t stopPc = 0;
    bool stopIsCpu = true;
    int watchId = 0;
    uint16_t watchOld = 0;
    uint16_t watchNew = 0;
    uint16_t trapVector = 0;
    std::string detail;
};

class UkncCore {
public:
    static constexpr size_t kMaxBreakpoints = 256;
    static constexpr size_t kHistorySize = 256;

    UkncCore();
    ~UkncCore();

    bool Init(const std::string& romPath);
    void Shutdown();
    bool IsInitialized() const { return m_board != nullptr; }

    CMotherboard* Board() { return m_board; }
    const CMotherboard* Board() const { return m_board; }
    static CMotherboard* ActiveBoard() { return s_instance ? s_instance->m_board : nullptr; }

    // Active debugger target (CPU or PPU)
    ProcTarget ActiveProc() const { return m_activeProc; }
    void SetActiveProc(ProcTarget p) { m_activeProc = p; }
    void ToggleActiveProc() { m_activeProc = (m_activeProc == ProcTarget::CPU) ? ProcTarget::PPU : ProcTarget::CPU; }

    // Running / Paused state (used by GUI & daemon)
    bool IsRunning() const { return m_running; }
    void SetRunning(bool r) { m_running = r; }
    bool BreakpointsActive() const { return m_bpEnabled; }
    void SetBreakpointsActive(bool en);
    float Speed() const { return m_speed; }
    void SetSpeed(float s) { m_speed = s; } // <=0 means max speed

    // Reset & ROM
    void Reset();
    bool LoadROM(const std::string& path);
    const std::string& RomPath() const { return m_romPath; }

    // Execution (whole-machine synchronized)
    RunResult RunFrames(int count);
    RunResult ContinueUntil(ProcTarget proc, uint16_t addr, int maxFrames = 5000);
    RunResult ContinueFree(int maxFrames = 5000);
    RunResult StepInto(ProcTarget proc, int count = 1);
    RunResult StepOver(ProcTarget proc, int maxFrames = 500);
    RunResult StepOut(ProcTarget proc, int maxFrames = 500);
    void Tick50();

    // Update change-diff snapshots (regs)
    void CaptureSnapshotForDiff();
    bool IsRegChanged(ProcTarget proc, int idx) const; // 0..7=R0..R7, 8=PSW

    // Breakpoints (CPU & PPU)
    bool AddBreakpoint(ProcTarget proc, uint16_t addr);
    bool RemoveBreakpoint(ProcTarget proc, uint16_t addr);
    void ClearBreakpoints(ProcTarget proc);
    void ClearAllBreakpoints();
    bool HasBreakpoint(ProcTarget proc, uint16_t addr) const;
    const std::vector<uint16_t>& Breakpoints(ProcTarget proc) const {
        return proc == ProcTarget::CPU ? m_cpuBps : m_ppuBps;
    }

    // Watchpoints
    int AddWatchpoint(MemSpace space, uint16_t addr, bool isByte = false);
    bool RemoveWatchpoint(int id);
    void ClearWatchpoints();
    const std::vector<Watchpoint>& Watchpoints() const { return m_watches; }

    // Trap/IRQ break (e.g. vector 4 = bus error / odd PC)
    void SetTrapBreak(bool enable, uint16_t vector = 4);
    bool TrapBreakEnabled() const { return m_trapBreakEnable; }
    uint16_t TrapBreakVector() const { return m_trapBreakVec; }

    // History ring buffer (256 entries per processor)
    void SetHistoryEnabled(bool en);
    bool HistoryEnabled() const { return m_historyEnabled; }
    std::vector<HistoryEntry> GetHistory(ProcTarget proc, size_t maxCount = kHistorySize) const;
    std::vector<TrapEvent> GetTrapHistory(size_t maxCount = 64) const;
    void ClearHistory();

    // Memory access helpers across all spaces
    uint16_t ReadWord(MemSpace space, uint16_t addr, int* outAddrType = nullptr) const;
    uint8_t  ReadByte(MemSpace space, uint16_t addr) const;
    bool     WriteWord(MemSpace space, uint16_t addr, uint16_t val, bool allowIO = false);
    bool     WriteByte(MemSpace space, uint16_t addr, uint8_t val, bool allowIO = false);
    std::string DescribeAddressOwner(MemSpace space, uint16_t addr) const;

    // Peripherals
    bool AttachFloppy(int slot, const std::string& path); // slot 0..3
    void DetachFloppy(int slot);
    const std::string& FloppyPath(int slot) const { return m_floppyPaths[slot & 3]; }

    bool AttachHard(int slot, const std::string& path); // slot 0..1
    void DetachHard(int slot);
    const std::string& HardPath(int slot) const { return m_hardPaths[slot & 1]; }

    bool AttachCart(int slot, const std::string& path); // slot 0..1 (24 KB)
    void DetachCart(int slot);
    const std::string& CartPath(int slot) const { return m_cartPaths[slot & 1]; }

    void SetSoundAY(bool on);
    bool SoundAYEnabled() const { return m_ayEnabled; }
    void SetSoundEnabled(bool on);
    bool SoundEnabled() const { return m_soundEnabled; }
    void SetSoundCovox(bool on);
    bool SoundCovoxEnabled() const { return m_covoxEnabled; }
    void SetMouse(bool on);
    bool MouseEnabled() const { return m_mouseEnabled; }

    // Real MS-0511 / KM1801VM2 strictness & fault-injection hooks
    void SetRealHwConfig(const RealHwConfig& cfg);
    const RealHwConfig& GetRealHwConfig() const { return m_realHwCfg; }
    RealHwStats GetRealHwStats() const;
    void ResetRealHwStats();

    // Audio callback hook (GUI player can install a live audio consumer)
    using AudioHook = std::function<void(uint16_t, uint16_t)>;
    void SetAudioHook(AudioHook hook);

    // WAV capture (DC-blocked mono 22050 Hz s16)
    bool WavStart(const std::string& path);
    bool WavStop();
    bool WavActive() const { return m_wavActive; }

    // Keyboard & Mouse
    void KeyEvent(uint8_t scancode, bool pressed);
    void PressKey(uint8_t scancode, int holdFrames = 5, int releaseFrames = 3);
    void PressKeyWithMod(uint8_t modScan, uint8_t keyScan, int holdFrames = 6);
    void MouseMove(int16_t dx, int16_t dy, bool btnL, bool btnR);

    // State snapshots
    bool SaveState(const std::string& path);
    bool LoadState(const std::string& path);

    // Screen, Screenshots (BMP & PNG, file or in-memory), OCR, Display List
    void RenderScreenRGB32(uint32_t* dst640x288) const;
    bool SaveScreenshotBMP(const std::string& path) const;
    bool SaveScreenshotPNG(const std::string& path) const;
    std::vector<uint8_t> CaptureScreenshotPNGBytes() const;
    std::string ScreenToTextUTF8() const;
    std::vector<DisplayLineEntry> DecodeDisplayList(int maxLines = 307) const;

    // Disassembly helper
    uint16_t DisasmOne(ProcTarget proc, uint16_t addr, std::string& outInstr,
                       std::string& outArgs, uint16_t outWords[3], int* outJumpDelta = nullptr) const;

    // Symbols
    SymbolTable& Symbols() { return m_symbols; }
    const SymbolTable& Symbols() const { return m_symbols; }

    // Timing / Uptime
    uint64_t TotalFrames() const { return m_totalFrames; }
    double UptimeSeconds() const { return (double)m_totalFrames / (double)FRAMERATE; }

    // Last run result (for GUI status badge & status queries)
    const RunResult& LastResult() const { return m_lastResult; }

private:
    // Audio / WAV
    void RefreshSoundCallback();
    void RefreshBoardCallbacks();
    void SyncBoardBreakpoints(bool withTemp = false, ProcTarget tempProc = ProcTarget::CPU, uint16_t tempAddr = 0);
    bool CheckWatchpoints(bool isCpu, uint16_t pc);
    void OnInstruction(const CProcessor* pProc, uint16_t addr, uint16_t opcode);
    void OnPostInstruction(const CProcessor* pProc, uint16_t addr, uint16_t opcode);
    void OnInterrupt(const CProcessor* pProc, uint16_t oldPc, uint16_t vector);
    void OnSoundSample(uint16_t l, uint16_t r);

    static void CALLBACK StaticInstructionCB(const CProcessor* pProc, uint16_t addr, uint16_t opcode);
    static void CALLBACK StaticPostInstructionCB(const CProcessor* pProc, uint16_t addr, uint16_t opcode);
    static void CALLBACK StaticInterruptCB(const CProcessor* pProc, uint16_t oldPc, uint16_t vector);
    static void CALLBACK StaticSoundCB(unsigned short l, unsigned short r);

    static UkncCore* s_instance;

    CMotherboard* m_board = nullptr;
    std::string m_romPath;
    std::array<std::string, 4> m_floppyPaths;
    std::array<std::string, 2> m_hardPaths;
    std::array<std::string, 2> m_cartPaths;

    ProcTarget m_activeProc = ProcTarget::CPU;
    bool m_running = false;
    bool m_bpEnabled = true;
    float m_speed = 1.0f;
    bool m_ayEnabled = true;
    bool m_soundEnabled = true;
    bool m_covoxEnabled = false;
    bool m_mouseEnabled = false;
    RealHwConfig m_realHwCfg{};
    uint64_t m_totalFrames = 0;

    // Breakpoints (null/0177777 terminated copies for CMotherboard)
    std::vector<uint16_t> m_cpuBps;
    std::vector<uint16_t> m_ppuBps;
    std::vector<uint16_t> m_cpuBpBuf;
    std::vector<uint16_t> m_ppuBpBuf;

    // Watchpoints
    std::vector<Watchpoint> m_watches;
    int m_nextWatchId = 1;
    bool m_watchTriggered = false;
    int m_watchHitId = 0;
    uint16_t m_watchHitOld = 0, m_watchHitNew = 0;
    uint16_t m_watchHitPc = 0;
    bool m_watchHitIsCpu = true;

    // Trap break
    bool m_trapBreakEnable = false;
    uint16_t m_trapBreakVec = 4;
    bool m_trapTriggered = false;
    TrapEvent m_lastTrap{};

    // One-shot WAIT-pump step break (0=off, 1=CPU, 2=PPU)
    int m_stepBreakTarget = 0;
    bool m_stepBreakHit = false;

    // History ring buffers
    bool m_historyEnabled = false;
    std::array<HistoryEntry, kHistorySize> m_cpuHist{};
    std::array<HistoryEntry, kHistorySize> m_ppuHist{};
    size_t m_cpuHistPos = 0, m_cpuHistCount = 0;
    size_t m_ppuHistPos = 0, m_ppuHistCount = 0;
    uint32_t m_histSeq = 0;
    std::array<TrapEvent, 64> m_trapHist{};
    size_t m_trapHistPos = 0, m_trapHistCount = 0;

    // Change-diff snapshots
    uint16_t m_prevCpuRegs[9]{};
    uint16_t m_prevPpuRegs[9]{};
    bool m_diffValid = false;

    // Audio / WAV
    AudioHook m_audioHook;
    bool m_wavActive = false;
    std::string m_wavPath;
    std::vector<int16_t> m_wavSamples;
    int m_wavDc = 0;

    SymbolTable m_symbols;
    RunResult m_lastResult;
};

} // namespace uknc
