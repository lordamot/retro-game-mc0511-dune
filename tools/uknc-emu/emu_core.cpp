/*  emu_core.cpp -- Core UKNC emulator & debugger engine implementation. */
#include "emu_core.h"

#include <algorithm>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <mutex>
#include <sstream>

// =========================================================================
// Global helper functions required by unpatched nzeemin/ukncbtl emubase
// =========================================================================

const TCHAR* REGISTER_NAME[] = { _T("R0"), _T("R1"), _T("R2"), _T("R3"), _T("R4"), _T("R5"), _T("SP"), _T("PC") };

static FILE* g_traceLogFile = nullptr;

namespace uknc { CMotherboard* GetActiveTraceBoard(); }

void DebugLogCloseFile()
{
    if (g_traceLogFile) {
        fclose(g_traceLogFile);
        g_traceLogFile = nullptr;
    }
}

void DebugLogClear()
{
    DebugLogCloseFile();
    FILE* f = fopen("trace.log", "wb");
    if (f) fclose(f);
}

void DebugLog(LPCTSTR message)
{
    if (!message) return;
    CMotherboard* b = uknc::GetActiveTraceBoard();
    if (!b || b->GetTrace() == TRACE_NONE) return;
    if (!g_traceLogFile)
        g_traceLogFile = fopen("trace.log", "ab");
    if (g_traceLogFile) {
        fputs(message, g_traceLogFile);
        fflush(g_traceLogFile);
    }
}

void DebugLogFormat(LPCTSTR pszFormat, ...)
{
    char buf[512];
    va_list ap;
    va_start(ap, pszFormat);
    vsnprintf(buf, sizeof(buf), pszFormat, ap);
    va_end(ap);
    DebugLog(buf);
}

void DebugPrint(LPCTSTR message) { (void)message; }
void DebugPrintFormat(LPCTSTR pszFormat, ...) { (void)pszFormat; }

void PrintOctalValue(TCHAR* buffer, uint16_t value)
{
    for (int p = 0; p < 6; p++) {
        int digit = value & 7;
        buffer[5 - p] = (char)('0' + digit);
        value >>= 3;
    }
    buffer[6] = 0;
}

void PrintHexValue(TCHAR* buffer, uint16_t value)
{
    static const char* hex = "0123456789ABCDEF";
    for (int p = 0; p < 4; p++) {
        buffer[3 - p] = hex[value & 0xF];
        value >>= 4;
    }
    buffer[4] = 0;
}

void PrintBinaryValue(TCHAR* buffer, uint16_t value)
{
    for (int b = 0; b < 16; b++)
        buffer[b] = ((value >> (15 - b)) & 1) ? '1' : '0';
    buffer[16] = 0;
}

// UKNC KOI8-R byte -> Unicode codepoint (from ukncbtl Common.cpp)
static const uint16_t kKoi8rHigh[128] = {
    0x2500, 0x2502, 0x250C, 0x2510, 0x2514, 0x2518, 0x251C, 0x2524,
    0x252C, 0x2534, 0x253C, 0x2580, 0x2584, 0x2588, 0x258C, 0x2590,
    0x2591, 0x2592, 0x2593, 0x2320, 0x25A0, 0x2219, 0x221A, 0x2248,
    0x2264, 0x2265, 0x00A0, 0x2321, 0x00B0, 0x00B2, 0x00B7, 0x00F7,
    0x2550, 0x2551, 0x2552, 0x0451, 0x2553, 0x2554, 0x2555, 0x2556,
    0x2557, 0x2558, 0x2559, 0x255A, 0x255B, 0x255C, 0x255D, 0x255E,
    0x255F, 0x2560, 0x2561, 0x0401, 0x2562, 0x2563, 0x2564, 0x2565,
    0x2566, 0x2567, 0x2568, 0x2569, 0x256A, 0x256B, 0x256C, 0x00A9,
    0x044E, 0x0430, 0x0431, 0x0446, 0x0434, 0x0435, 0x0444, 0x0433,
    0x0445, 0x0438, 0x0439, 0x043A, 0x043B, 0x043C, 0x043D, 0x043E,
    0x043F, 0x044F, 0x0440, 0x0441, 0x0442, 0x0443, 0x0436, 0x0432,
    0x044C, 0x044B, 0x0437, 0x0448, 0x044D, 0x0449, 0x0447, 0x044A,
    0x042E, 0x0410, 0x0411, 0x0426, 0x0414, 0x0415, 0x0424, 0x0413,
    0x0425, 0x0418, 0x0419, 0x041A, 0x041B, 0x041C, 0x041D, 0x041E,
    0x041F, 0x042F, 0x0420, 0x0421, 0x0422, 0x0423, 0x0416, 0x0412,
    0x042C, 0x042B, 0x0417, 0x0428, 0x042D, 0x0429, 0x0427, 0x042A,
};

uint16_t Translate_KOI8R(uint8_t ch)
{
    if (ch < 0x20) return ' ';
    if (ch < 0x80) return ch;
    return kKoi8rHigh[ch - 0x80];
}

static void AppendUtf8(std::string& out, uint16_t cp)
{
    if (cp < 0x80) {
        out.push_back((char)cp);
    } else if (cp < 0x800) {
        out.push_back((char)(0xC0 | (cp >> 6)));
        out.push_back((char)(0x80 | (cp & 0x3F)));
    } else {
        out.push_back((char)(0xE0 | (cp >> 12)));
        out.push_back((char)(0x80 | ((cp >> 6) & 0x3F)));
        out.push_back((char)(0x80 | (cp & 0x3F)));
    }
}

// =========================================================================
// Self-contained CRC32 + Adler32 + Uncompressed 24-bit RGB PNG encoder
// (zero external dependencies, supports arbitrary colour screenshots)
// =========================================================================

namespace {

uint32_t Crc32(const uint8_t* buf, size_t len)
{
    static uint32_t table[256];
    static bool init = false;
    if (!init) {
        for (uint32_t n = 0; n < 256; n++) {
            uint32_t c = n;
            for (int k = 0; k < 8; k++)
                c = (c & 1) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
            table[n] = c;
        }
        init = true;
    }
    uint32_t c = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; i++)
        c = table[(c ^ buf[i]) & 0xFF] ^ (c >> 8);
    return c ^ 0xFFFFFFFFu;
}

uint32_t Adler32(const uint8_t* buf, size_t len)
{
    constexpr uint32_t kMod = 65521u;
    constexpr size_t kNmax = 5552; // max bytes before s2 can overflow uint32_t
    uint32_t s1 = 1, s2 = 0;
    while (len > 0) {
        size_t chunk = (len < kNmax) ? len : kNmax;
        len -= chunk;
        for (size_t i = 0; i < chunk; i++) {
            s1 += *buf++;
            s2 += s1;
        }
        s1 %= kMod;
        s2 %= kMod;
    }
    return (s2 << 16) | s1;
}

void PushBE32(std::vector<uint8_t>& out, uint32_t v)
{
    out.push_back((uint8_t)(v >> 24));
    out.push_back((uint8_t)(v >> 16));
    out.push_back((uint8_t)(v >> 8));
    out.push_back((uint8_t)v);
}

void PushChunk(std::vector<uint8_t>& out, const char type[4], const uint8_t* data, size_t len)
{
    PushBE32(out, (uint32_t)len);
    size_t start = out.size();
    out.insert(out.end(), type, type + 4);
    if (len) out.insert(out.end(), data, data + len);
    uint32_t crc = Crc32(out.data() + start, 4 + len);
    PushBE32(out, crc);
}

std::vector<uint8_t> EncodePNG_RGB24(const uint32_t* argb, int w, int h)
{
    // Build raw filtered scanlines: [filter=0, R, G, B, ...] per row
    size_t rowBytes = 1 + (size_t)w * 3;
    std::vector<uint8_t> raw(rowBytes * (size_t)h);
    for (int y = 0; y < h; y++) {
        uint8_t* dst = raw.data() + (size_t)y * rowBytes;
        *dst++ = 0; // filter None
        const uint32_t* src = argb + (size_t)y * w;
        for (int x = 0; x < w; x++) {
            uint32_t p = src[x];
            *dst++ = (uint8_t)((p >> 16) & 0xFF);
            *dst++ = (uint8_t)((p >> 8) & 0xFF);
            *dst++ = (uint8_t)(p & 0xFF);
        }
    }

    // Wrap raw scanlines in valid zlib stored blocks (max 65535 B per block)
    std::vector<uint8_t> zlib;
    zlib.reserve(raw.size() + 64);
    zlib.push_back(0x78);
    zlib.push_back(0x01);
    size_t off = 0;
    while (off < raw.size()) {
        size_t chunk = std::min<size_t>(65535, raw.size() - off);
        bool last = (off + chunk == raw.size());
        zlib.push_back(last ? 0x01 : 0x00);
        uint16_t len = (uint16_t)chunk;
        uint16_t nlen = (uint16_t)(~len);
        zlib.push_back((uint8_t)(len & 0xFF));
        zlib.push_back((uint8_t)(len >> 8));
        zlib.push_back((uint8_t)(nlen & 0xFF));
        zlib.push_back((uint8_t)(nlen >> 8));
        zlib.insert(zlib.end(), raw.begin() + off, raw.begin() + off + chunk);
        off += chunk;
    }
    PushBE32(zlib, Adler32(raw.data(), raw.size()));

    std::vector<uint8_t> png;
    static const uint8_t sig[8] = {0x89, 'P', 'N', 'G', 0x0D, 0x0A, 0x1A, 0x0A};
    png.insert(png.end(), sig, sig + 8);

    uint8_t ihdr[13] = {};
    ihdr[0] = (uint8_t)(w >> 24); ihdr[1] = (uint8_t)(w >> 16);
    ihdr[2] = (uint8_t)(w >> 8);  ihdr[3] = (uint8_t)w;
    ihdr[4] = (uint8_t)(h >> 24); ihdr[5] = (uint8_t)(h >> 16);
    ihdr[6] = (uint8_t)(h >> 8);  ihdr[7] = (uint8_t)h;
    ihdr[8] = 8; // bit depth
    ihdr[9] = 2; // RGB truecolor
    PushChunk(png, "IHDR", ihdr, 13);
    PushChunk(png, "IDAT", zlib.data(), zlib.size());
    PushChunk(png, "IEND", nullptr, 0);
    return png;
}

} // namespace

// =========================================================================
// UkncCore implementation
// =========================================================================

namespace uknc {

UkncCore* UkncCore::s_instance = nullptr;

CMotherboard* GetActiveTraceBoard()
{
    return UkncCore::ActiveBoard();
}

const char* StopReasonName(StopReason r)
{
    switch (r) {
        case StopReason::None:          return "none";
        case StopReason::FramesDone:    return "frames";
        case StopReason::StepDone:      return "step";
        case StopReason::CpuBreakpoint: return "cpu_breakpoint";
        case StopReason::PpuBreakpoint: return "ppu_breakpoint";
        case StopReason::Watchpoint:    return "watchpoint";
        case StopReason::TrapBreak:     return "trap";
        case StopReason::Stalled:       return "stalled";
        case StopReason::Timeout:       return "timeout";
        case StopReason::Paused:        return "paused";
    }
    return "unknown";
}

UkncCore::UkncCore() = default;

UkncCore::~UkncCore()
{
    Shutdown();
}

bool UkncCore::Init(const std::string& romPath)
{
    Shutdown();

    static std::once_flag s_procInitOnce;
    std::call_once(s_procInitOnce, []() {
        CProcessor::Init();
        atexit(CProcessor::Done);
    });
    m_board = new CMotherboard();
    s_instance = this;

    m_board->SetSoundAY(m_ayEnabled);
    m_board->SetSoundCovox(m_covoxEnabled);
    m_board->SetMouse(m_mouseEnabled);
    m_board->SetRealHwConfig(m_realHwCfg);
    RefreshSoundCallback();

    if (!LoadROM(romPath)) {
        Shutdown();
        return false;
    }

    m_board->Reset();
    m_totalFrames = 0;
    m_diffValid = false;
    ClearHistory();
    RefreshBoardCallbacks();
    CaptureSnapshotForDiff();
    return true;
}

void UkncCore::Shutdown()
{
    if (m_wavActive) WavStop();
    DebugLogCloseFile();
    if (m_board) {
        m_board->SetInstructionCallback(nullptr);
        m_board->SetPostInstructionCallback(nullptr);
        m_board->SetInterruptCallback(nullptr);
        m_board->SetSoundGenCallback(nullptr);
        delete m_board;
        m_board = nullptr;
    }
    if (s_instance == this) s_instance = nullptr;
}

bool UkncCore::LoadROM(const std::string& path)
{
    if (!m_board) return false;
    FILE* f = fopen(path.c_str(), "rb");
    if (!f) return false;
    uint8_t rom[32768];
    memset(rom, 0, sizeof(rom));
    size_t n = fread(rom, 1, sizeof(rom), f);
    fclose(f);
    if (n < 16384) return false;
    m_board->LoadROM(rom);
    m_romPath = path;
    return true;
}

void UkncCore::Reset()
{
    if (!m_board) return;
    m_board->Reset();
    m_totalFrames = 0;
    ClearHistory();
    CaptureSnapshotForDiff();
    m_lastResult = {};
}

void UkncCore::SetBreakpointsActive(bool en)
{
    m_bpEnabled = en;
    SyncBoardBreakpoints();
}

void UkncCore::RefreshSoundCallback()
{
    if (!m_board) return;
    bool need = m_wavActive || (m_soundEnabled && (bool)m_audioHook);
    m_board->SetSoundGenCallback(need ? StaticSoundCB : nullptr);
}

void UkncCore::RefreshBoardCallbacks()
{
    if (!m_board) return;
    bool needPost = !m_watches.empty() || m_stepBreakTarget != 0;
    bool needIrq = m_historyEnabled || m_trapBreakEnable || m_stepBreakTarget != 0;
    m_board->SetInstructionCallback(m_historyEnabled ? StaticInstructionCB : nullptr);
    m_board->SetPostInstructionCallback(needPost ? StaticPostInstructionCB : nullptr);
    m_board->SetInterruptCallback(needIrq ? StaticInterruptCB : nullptr);
}

void UkncCore::SyncBoardBreakpoints(bool withTemp, ProcTarget tempProc, uint16_t tempAddr)
{
    if (!m_board) return;
    m_cpuBpBuf.clear();
    m_ppuBpBuf.clear();

    if (m_bpEnabled) {
        m_cpuBpBuf = m_cpuBps;
        m_ppuBpBuf = m_ppuBps;
    }
    if (withTemp) {
        auto& dst = (tempProc == ProcTarget::CPU) ? m_cpuBpBuf : m_ppuBpBuf;
        if (std::find(dst.begin(), dst.end(), tempAddr) == dst.end())
            dst.push_back(tempAddr);
    }

    if (!m_cpuBpBuf.empty()) {
        m_cpuBpBuf.push_back(0177777);
        m_board->SetCPUBreakpoints(m_cpuBpBuf.data());
    } else {
        m_board->SetCPUBreakpoints(nullptr);
    }

    if (!m_ppuBpBuf.empty()) {
        m_ppuBpBuf.push_back(0177777);
        m_board->SetPPUBreakpoints(m_ppuBpBuf.data());
    } else {
        m_board->SetPPUBreakpoints(nullptr);
    }
}

void UkncCore::StaticInstructionCB(const CProcessor* pProc, uint16_t addr, uint16_t opcode)
{
    if (s_instance) s_instance->OnInstruction(pProc, addr, opcode);
}

void UkncCore::StaticPostInstructionCB(const CProcessor* pProc, uint16_t addr, uint16_t opcode)
{
    if (s_instance) s_instance->OnPostInstruction(pProc, addr, opcode);
}

void UkncCore::StaticInterruptCB(const CProcessor* pProc, uint16_t oldPc, uint16_t vector)
{
    if (s_instance) s_instance->OnInterrupt(pProc, oldPc, vector);
}

void UkncCore::StaticSoundCB(unsigned short l, unsigned short r)
{
    if (s_instance) s_instance->OnSoundSample(l, r);
}

void UkncCore::OnInstruction(const CProcessor* pProc, uint16_t addr, uint16_t opcode)
{
    bool isCpu = (pProc == m_board->GetCPU());
    if (m_historyEnabled) {
        HistoryEntry e;
        e.pc = addr;
        e.opcode = opcode;
        e.sp = pProc->GetSP();
        e.psw = pProc->GetPSW();
        e.seq = ++m_histSeq;
        if (isCpu) {
            m_cpuHist[m_cpuHistPos] = e;
            m_cpuHistPos = (m_cpuHistPos + 1) % kHistorySize;
            if (m_cpuHistCount < kHistorySize) m_cpuHistCount++;
        } else {
            m_ppuHist[m_ppuHistPos] = e;
            m_ppuHistPos = (m_ppuHistPos + 1) % kHistorySize;
            if (m_ppuHistCount < kHistorySize) m_ppuHistCount++;
        }
    }
}

void UkncCore::OnPostInstruction(const CProcessor* pProc, uint16_t addr, uint16_t /*opcode*/)
{
    bool isCpu = (pProc == m_board->GetCPU());
    if (!m_watches.empty() && !m_watchTriggered) {
        if (CheckWatchpoints(isCpu, addr)) {
            m_board->RequestBreak();
        }
    }
    if (m_stepBreakTarget != 0 && ((m_stepBreakTarget == 1) == isCpu)) {
        m_stepBreakHit = true;
        m_board->RequestBreak();
    }
}

void UkncCore::OnInterrupt(const CProcessor* pProc, uint16_t oldPc, uint16_t vector)
{
    bool isCpu = (pProc == m_board->GetCPU());
    TrapEvent ev;
    ev.isCpu = isCpu;
    ev.oldPc = oldPc;
    ev.vector = vector;
    ev.handlerPc = pProc->GetPC();
    ev.seq = ++m_histSeq;
    m_trapHist[m_trapHistPos] = ev;
    m_trapHistPos = (m_trapHistPos + 1) % m_trapHist.size();
    if (m_trapHistCount < m_trapHist.size()) m_trapHistCount++;

    if (m_trapBreakEnable && !m_trapTriggered) {
        if (m_trapBreakVec == 0177777 || vector == m_trapBreakVec ||
            (m_trapBreakVec < 0400 && (vector & 0777) == m_trapBreakVec)) {
            m_trapTriggered = true;
            m_lastTrap = ev;
            m_board->RequestBreak();
        }
    }
    if (m_stepBreakTarget != 0 && ((m_stepBreakTarget == 1) == isCpu)) {
        m_stepBreakHit = true;
        m_board->RequestBreak();
    }
}

bool UkncCore::CheckWatchpoints(bool isCpu, uint16_t pc)
{
    for (auto& w : m_watches) {
        if (!w.enabled) continue;
        uint16_t cur = w.isByte ? (uint16_t)ReadByte(w.space, w.addr) : ReadWord(w.space, w.addr);
        if (cur != w.lastVal) {
            m_watchTriggered = true;
            m_watchHitId = w.id;
            m_watchHitOld = w.lastVal;
            m_watchHitNew = cur;
            m_watchHitPc = pc;
            m_watchHitIsCpu = isCpu;
            w.lastVal = cur;
            return true;
        }
    }
    return false;
}

void UkncCore::OnSoundSample(uint16_t l, uint16_t r)
{
    if (m_wavActive) {
        int raw = (int)((l >> 1) + (r >> 1));
        m_wavDc += (raw - m_wavDc) >> 12;
        int v = raw - m_wavDc;
        if (v > 32767) v = 32767;
        if (v < -32768) v = -32768;
        m_wavSamples.push_back((int16_t)v);
    }
    if (m_soundEnabled && m_audioHook) {
        m_audioHook(l, r);
    }
}

void UkncCore::CaptureSnapshotForDiff()
{
    if (!m_board) return;
    CProcessor* cpu = m_board->GetCPU();
    CProcessor* ppu = m_board->GetPPU();
    for (int r = 0; r < 8; r++) {
        m_prevCpuRegs[r] = cpu->GetReg(r);
        m_prevPpuRegs[r] = ppu->GetReg(r);
    }
    m_prevCpuRegs[8] = cpu->GetPSW();
    m_prevPpuRegs[8] = ppu->GetPSW();
    m_diffValid = true;
}

bool UkncCore::IsRegChanged(ProcTarget proc, int idx) const
{
    if (!m_diffValid || !m_board || idx < 0 || idx > 8) return false;
    const CProcessor* p = (proc == ProcTarget::CPU) ? m_board->GetCPU() : m_board->GetPPU();
    uint16_t cur = (idx < 8) ? p->GetReg(idx) : p->GetPSW();
    uint16_t prev = (proc == ProcTarget::CPU) ? m_prevCpuRegs[idx] : m_prevPpuRegs[idx];
    return cur != prev;
}

RunResult UkncCore::RunFrames(int count)
{
    RunResult res;
    if (!m_board) return res;
    m_watchTriggered = false;
    m_trapTriggered = false;
    m_board->ClearBreakRequest();
    SyncBoardBreakpoints();

    // Refresh watchpoint baselines before running
    for (auto& w : m_watches) {
        w.lastVal = w.isByte ? (uint16_t)ReadByte(w.space, w.addr) : ReadWord(w.space, w.addr);
    }

    for (int i = 0; i < count; i++) {
        bool ok = m_board->SystemFrame();
        if (!ok) {
            m_board->ClearBreakRequest();
            SyncBoardBreakpoints();
            if (m_watchTriggered) {
                res.reason = StopReason::Watchpoint;
                res.watchId = m_watchHitId;
                res.watchOld = m_watchHitOld;
                res.watchNew = m_watchHitNew;
                res.stopPc = m_watchHitPc;
                res.stopIsCpu = m_watchHitIsCpu;
                m_running = false;
                m_lastResult = res;
                return res;
            }
            if (m_trapTriggered) {
                res.reason = StopReason::TrapBreak;
                res.trapVector = m_lastTrap.vector;
                res.stopPc = m_lastTrap.oldPc;
                res.stopIsCpu = m_lastTrap.isCpu;
                m_running = false;
                m_lastResult = res;
                return res;
            }
            uint16_t cpc = m_board->GetCPU()->GetPC();
            uint16_t ppc = m_board->GetPPU()->GetPC();
            int hit = m_board->GetBpHitTarget();
            m_board->ClearBpHitTarget();
            if (hit == 1 || (hit == 0 && HasBreakpoint(ProcTarget::CPU, cpc))) {
                res.reason = StopReason::CpuBreakpoint;
                res.stopPc = cpc;
                res.stopIsCpu = true;
            } else {
                res.reason = StopReason::PpuBreakpoint;
                res.stopPc = ppc;
                res.stopIsCpu = false;
            }
            m_running = false;
            m_lastResult = res;
            return res;
        }
        res.framesRun++;
        m_totalFrames++;
    }

    res.reason = StopReason::FramesDone;
    res.stopIsCpu = (m_activeProc == ProcTarget::CPU);
    res.stopPc = res.stopIsCpu ? m_board->GetCPU()->GetPC() : m_board->GetPPU()->GetPC();
    m_lastResult = res;
    return res;
}

RunResult UkncCore::ContinueUntil(ProcTarget proc, uint16_t addr, int maxFrames)
{
    RunResult res;
    if (!m_board) return res;
    CaptureSnapshotForDiff();
    m_watchTriggered = false;
    m_trapTriggered = false;
    m_board->ClearBreakRequest();
    for (auto& w : m_watches)
        w.lastVal = w.isByte ? (uint16_t)ReadByte(w.space, w.addr) : ReadWord(w.space, w.addr);

    SyncBoardBreakpoints(true, proc, addr);

    for (int i = 0; i < maxFrames; i++) {
        bool ok = m_board->SystemFrame();
        if (!ok) {
            m_board->ClearBreakRequest();
            SyncBoardBreakpoints();
            if (m_watchTriggered) {
                res.reason = StopReason::Watchpoint;
                res.watchId = m_watchHitId;
                res.watchOld = m_watchHitOld;
                res.watchNew = m_watchHitNew;
                res.stopPc = m_watchHitPc;
                res.stopIsCpu = m_watchHitIsCpu;
                m_running = false;
                m_lastResult = res;
                return res;
            }
            if (m_trapTriggered) {
                res.reason = StopReason::TrapBreak;
                res.trapVector = m_lastTrap.vector;
                res.stopPc = m_lastTrap.oldPc;
                res.stopIsCpu = m_lastTrap.isCpu;
                m_running = false;
                m_lastResult = res;
                return res;
            }
            uint16_t cpc = m_board->GetCPU()->GetPC();
            uint16_t ppc = m_board->GetPPU()->GetPC();
            int hit = m_board->GetBpHitTarget();
            m_board->ClearBpHitTarget();
            if (hit == 1) {
                res.reason = StopReason::CpuBreakpoint;
                res.stopPc = cpc;
                res.stopIsCpu = true;
            } else if (hit == 2) {
                res.reason = StopReason::PpuBreakpoint;
                res.stopPc = ppc;
                res.stopIsCpu = false;
            } else if (proc == ProcTarget::CPU && cpc == addr) {
                res.reason = StopReason::CpuBreakpoint;
                res.stopPc = cpc;
                res.stopIsCpu = true;
            } else if (proc == ProcTarget::PPU && ppc == addr) {
                res.reason = StopReason::PpuBreakpoint;
                res.stopPc = ppc;
                res.stopIsCpu = false;
            } else if (HasBreakpoint(ProcTarget::CPU, cpc)) {
                res.reason = StopReason::CpuBreakpoint;
                res.stopPc = cpc;
                res.stopIsCpu = true;
            } else {
                res.reason = StopReason::PpuBreakpoint;
                res.stopPc = ppc;
                res.stopIsCpu = false;
            }
            m_running = false;
            m_lastResult = res;
            return res;
        }
        res.framesRun++;
        m_totalFrames++;
    }

    SyncBoardBreakpoints();
    res.reason = StopReason::Timeout;
    res.stopIsCpu = (proc == ProcTarget::CPU);
    res.stopPc = res.stopIsCpu ? m_board->GetCPU()->GetPC() : m_board->GetPPU()->GetPC();
    m_lastResult = res;
    return res;
}

RunResult UkncCore::ContinueFree(int maxFrames)
{
    CaptureSnapshotForDiff();
    return RunFrames(maxFrames);
}

RunResult UkncCore::StepInto(ProcTarget proc, int count)
{
    RunResult res;
    if (!m_board) return res;
    CaptureSnapshotForDiff();
    CProcessor* p = (proc == ProcTarget::CPU) ? m_board->GetCPU() : m_board->GetPPU();
    m_watchTriggered = false;
    m_trapTriggered = false;
    m_board->ClearBreakRequest();
    for (auto& w : m_watches)
        w.lastVal = w.isByte ? (uint16_t)ReadByte(w.space, w.addr) : ReadWord(w.space, w.addr);

    auto checkHooks = [&]() -> bool {
        if (m_watchTriggered) {
            m_board->ClearBreakRequest();
            res.reason = StopReason::Watchpoint;
            res.watchId = m_watchHitId;
            res.watchOld = m_watchHitOld;
            res.watchNew = m_watchHitNew;
            res.stopPc = m_watchHitPc;
            res.stopIsCpu = m_watchHitIsCpu;
            m_lastResult = res;
            return true;
        }
        if (m_trapTriggered) {
            m_board->ClearBreakRequest();
            res.reason = StopReason::TrapBreak;
            res.trapVector = m_lastTrap.vector;
            res.stopPc = m_lastTrap.oldPc;
            res.stopIsCpu = m_lastTrap.isCpu;
            m_lastResult = res;
            return true;
        }
        return false;
    };

    for (int step = 0; step < count; step++) {
        if (p->IsStopped()) {
            res.reason = StopReason::Stalled;
            res.stopIsCpu = (proc == ProcTarget::CPU);
            res.stopPc = p->GetPC();
            res.detail = "processor is stopped/halted";
            m_lastResult = res;
            return res;
        }
        uint16_t startPc = p->GetPC();
        bool advanced = false;
        // Normal step: run up to 4 DebugTicks (handles non-WAIT instructions in 1 tick)
        for (int tries = 0; tries < 4; tries++) {
            m_board->DebugTicks();
            if (checkHooks()) return res;
            if (p->GetPC() != startPc) { advanced = true; break; }
            if (!p->IsWaitMode() && !p->IsStopped()) {
                uint16_t w = ReadWord(proc == ProcTarget::CPU ? MemSpace::CPU : MemSpace::PPU, startPc);
                if (w != PI_WAIT && w != PI_HALT) { advanced = true; break; }
            }
        }
        // If processor is waiting (WAIT), run full SystemFrame() with a one-shot step break
        // so timers, EVNT, FDD, HDD, keyboard, and m_totalFrames all advance authentically.
        if (!advanced && p->IsWaitMode()) {
            m_stepBreakTarget = (proc == ProcTarget::CPU) ? 1 : 2;
            m_stepBreakHit = false;
            m_board->SetCPUBreakpoints(nullptr);
            m_board->SetPPUBreakpoints(nullptr);
            RefreshBoardCallbacks();
            for (int f = 0; f < 50; f++) {
                bool ok = m_board->SystemFrame();
                if (ok) m_totalFrames++;
                if (m_stepBreakHit || m_watchTriggered || m_trapTriggered || !p->IsWaitMode() || p->GetPC() != startPc) {
                    advanced = true;
                    break;
                }
            }
            m_stepBreakTarget = 0;
            m_stepBreakHit = false;
            m_board->ClearBreakRequest();
            RefreshBoardCallbacks();
            SyncBoardBreakpoints();
            if (checkHooks()) return res;
        }
        if (!advanced) {
            res.reason = StopReason::Stalled;
            res.stopIsCpu = (proc == ProcTarget::CPU);
            res.stopPc = p->GetPC();
            res.detail = "processor not executing instructions (WAIT/HLT > 1s)";
            m_lastResult = res;
            return res;
        }
    }

    m_board->ClearBreakRequest();
    res.reason = StopReason::StepDone;
    res.stopIsCpu = (proc == ProcTarget::CPU);
    res.stopPc = p->GetPC();
    m_lastResult = res;
    return res;
}

RunResult UkncCore::StepOver(ProcTarget proc, int maxFrames)
{
    if (!m_board) return {};
    CProcessor* p = (proc == ProcTarget::CPU) ? m_board->GetCPU() : m_board->GetPPU();
    uint16_t pc = p->GetPC();
    std::string instr, args;
    uint16_t words[3] = {};
    uint16_t len = DisasmOne(proc, pc, instr, args, words);
    uint16_t op = words[0];
    bool isCall = ((op & 0177000) == PI_JSR) ||
                  ((op & 0177400) == PI_EMT) ||
                  ((op & 0177400) == PI_TRAP) ||
                  (op == PI_IOT) || (op == PI_BPT);
    if (isCall) {
        uint16_t retAddr = (uint16_t)(pc + len * 2);
        return ContinueUntil(proc, retAddr, maxFrames);
    }
    return StepInto(proc, 1);
}

RunResult UkncCore::StepOut(ProcTarget proc, int maxFrames)
{
    if (!m_board) return {};
    CProcessor* p = (proc == ProcTarget::CPU) ? m_board->GetCPU() : m_board->GetPPU();
    // Read return address at top of stack [SP] (standard JSR PC, sub convention)
    uint16_t sp = p->GetSP();
    MemSpace spc = (proc == ProcTarget::CPU) ? MemSpace::CPU : MemSpace::PPU;
    uint16_t retAddr = ReadWord(spc, sp);
    if ((retAddr & 1) == 0 && retAddr != 0) {
        return ContinueUntil(proc, retAddr, maxFrames);
    }
    return StepInto(proc, 1);
}

void UkncCore::Tick50()
{
    if (m_board) m_board->Tick50();
}

// ---- Breakpoints --------------------------------------------------------

bool UkncCore::AddBreakpoint(ProcTarget proc, uint16_t addr)
{
    auto& list = (proc == ProcTarget::CPU) ? m_cpuBps : m_ppuBps;
    if (std::find(list.begin(), list.end(), addr) != list.end())
        return true;
    if (list.size() >= kMaxBreakpoints)
        return false;
    list.push_back(addr);
    SyncBoardBreakpoints();
    return true;
}

bool UkncCore::RemoveBreakpoint(ProcTarget proc, uint16_t addr)
{
    auto& list = (proc == ProcTarget::CPU) ? m_cpuBps : m_ppuBps;
    auto it = std::find(list.begin(), list.end(), addr);
    if (it == list.end()) return false;
    list.erase(it);
    SyncBoardBreakpoints();
    return true;
}

void UkncCore::ClearBreakpoints(ProcTarget proc)
{
    auto& list = (proc == ProcTarget::CPU) ? m_cpuBps : m_ppuBps;
    list.clear();
    SyncBoardBreakpoints();
}

void UkncCore::ClearAllBreakpoints()
{
    m_cpuBps.clear();
    m_ppuBps.clear();
    SyncBoardBreakpoints();
}

bool UkncCore::HasBreakpoint(ProcTarget proc, uint16_t addr) const
{
    const auto& list = (proc == ProcTarget::CPU) ? m_cpuBps : m_ppuBps;
    return std::find(list.begin(), list.end(), addr) != list.end();
}

// ---- Watchpoints & Trap Break -------------------------------------------

int UkncCore::AddWatchpoint(MemSpace space, uint16_t addr, bool isByte)
{
    Watchpoint w;
    w.id = m_nextWatchId++;
    w.space = space;
    w.addr = isByte ? addr : (uint16_t)(addr & ~1);
    w.isByte = isByte;
    w.lastVal = isByte ? (uint16_t)ReadByte(space, w.addr) : ReadWord(space, w.addr);
    w.enabled = true;
    m_watches.push_back(w);
    RefreshBoardCallbacks();
    return w.id;
}

bool UkncCore::RemoveWatchpoint(int id)
{
    auto it = std::find_if(m_watches.begin(), m_watches.end(),
        [id](const Watchpoint& w) { return w.id == id; });
    if (it == m_watches.end()) return false;
    m_watches.erase(it);
    RefreshBoardCallbacks();
    return true;
}

void UkncCore::ClearWatchpoints()
{
    m_watches.clear();
    RefreshBoardCallbacks();
}

void UkncCore::SetTrapBreak(bool enable, uint16_t vector)
{
    m_trapBreakEnable = enable;
    m_trapBreakVec = vector;
    RefreshBoardCallbacks();
}

// ---- History ring buffer ------------------------------------------------

void UkncCore::SetHistoryEnabled(bool en)
{
    m_historyEnabled = en;
    RefreshBoardCallbacks();
}

void UkncCore::ClearHistory()
{
    m_cpuHistPos = m_cpuHistCount = 0;
    m_ppuHistPos = m_ppuHistCount = 0;
    m_trapHistPos = m_trapHistCount = 0;
}

std::vector<HistoryEntry> UkncCore::GetHistory(ProcTarget proc, size_t maxCount) const
{
    const auto& buf = (proc == ProcTarget::CPU) ? m_cpuHist : m_ppuHist;
    size_t pos = (proc == ProcTarget::CPU) ? m_cpuHistPos : m_ppuHistPos;
    size_t cnt = (proc == ProcTarget::CPU) ? m_cpuHistCount : m_ppuHistCount;
    size_t n = std::min(cnt, maxCount);
    std::vector<HistoryEntry> out;
    out.reserve(n);
    size_t start = (pos + kHistorySize - n) % kHistorySize;
    for (size_t i = 0; i < n; i++)
        out.push_back(buf[(start + i) % kHistorySize]);
    return out;
}

std::vector<TrapEvent> UkncCore::GetTrapHistory(size_t maxCount) const
{
    size_t n = std::min(m_trapHistCount, maxCount);
    std::vector<TrapEvent> out;
    out.reserve(n);
    size_t start = (m_trapHistPos + m_trapHist.size() - n) % m_trapHist.size();
    for (size_t i = 0; i < n; i++)
        out.push_back(m_trapHist[(start + i) % m_trapHist.size()]);
    return out;
}

// ---- Memory Access ------------------------------------------------------

uint16_t UkncCore::ReadWord(MemSpace space, uint16_t addr, int* outAddrType) const
{
    if (!m_board) return 0;
    int dummy = 0;
    int* pt = outAddrType ? outAddrType : &dummy;
    switch (space) {
        case MemSpace::CPU:
            return m_board->GetCPUMemoryController()->GetWordView(addr & ~1,
                m_board->GetCPU()->IsHaltMode(), false, pt);
        case MemSpace::PPU:
            return m_board->GetPPUMemoryController()->GetWordView(addr & ~1,
                m_board->GetPPU()->IsHaltMode(), false, pt);
        case MemSpace::Plane0: *pt = ADDRTYPE_RAM0; return m_board->GetRAMWord(0, addr & ~1);
        case MemSpace::Plane1: *pt = ADDRTYPE_RAM1; return m_board->GetRAMWord(1, addr & ~1);
        case MemSpace::Plane2: *pt = ADDRTYPE_RAM2; return m_board->GetRAMWord(2, addr & ~1);
        case MemSpace::ROM:
            *pt = ADDRTYPE_ROM;
            return ((addr & ~1) < 32768) ? m_board->GetROMWord(addr & ~1) : 0177777;
        case MemSpace::Cart1:
            *pt = ADDRTYPE_ROMCART1;
            return ((addr & ~1) < 24576) ? m_board->GetROMCartWord(1, addr & ~1) : 0177777;
        case MemSpace::Cart2:
            *pt = ADDRTYPE_ROMCART2;
            return ((addr & ~1) < 24576) ? m_board->GetROMCartWord(2, addr & ~1) : 0177777;
    }
    return 0;
}

uint8_t UkncCore::ReadByte(MemSpace space, uint16_t addr) const
{
    if (!m_board) return 0;
    switch (space) {
        case MemSpace::Plane0: return m_board->GetRAMByte(0, addr);
        case MemSpace::Plane1: return m_board->GetRAMByte(1, addr);
        case MemSpace::Plane2: return m_board->GetRAMByte(2, addr);
        case MemSpace::ROM:    return (addr < 32768) ? m_board->GetROMByte(addr) : 0377;
        case MemSpace::Cart1:  return (addr < 24576) ? m_board->GetROMCartByte(1, addr) : 0377;
        case MemSpace::Cart2:  return (addr < 24576) ? m_board->GetROMCartByte(2, addr) : 0377;
        default: {
            uint16_t w = ReadWord(space, addr & ~1);
            return (addr & 1) ? (uint8_t)(w >> 8) : (uint8_t)(w & 0xFF);
        }
    }
}

bool UkncCore::WriteWord(MemSpace space, uint16_t addr, uint16_t val, bool allowIO)
{
    if (!m_board) return false;
    addr &= ~1;
    switch (space) {
        case MemSpace::CPU:
            if (addr >= 0160000) {
                if (!allowIO) return false;
                m_board->GetCPUMemoryController()->SetWord(addr, m_board->GetCPU()->IsHaltMode(), val);
                return true;
            }
            // CPU RAM: byte at A lives in plane1[A/2] (low) | plane2[A/2] (high)
            m_board->SetRAMByte(1, (uint16_t)(addr / 2), (uint8_t)(val & 0xFF));
            m_board->SetRAMByte(2, (uint16_t)(addr / 2), (uint8_t)(val >> 8));
            return true;
        case MemSpace::PPU:
            if (addr >= 0177000) {
                if (!allowIO) return false;
                m_board->GetPPUMemoryController()->SetWord(addr, m_board->GetPPU()->IsHaltMode(), val);
                return true;
            }
            if (addr < 0100000) {
                m_board->SetRAMWord(0, addr, val);
                return true;
            }
            return false; // ROM area in PPU space
        case MemSpace::Plane0: m_board->SetRAMWord(0, addr, val); return true;
        case MemSpace::Plane1: m_board->SetRAMWord(1, addr, val); return true;
        case MemSpace::Plane2: m_board->SetRAMWord(2, addr, val); return true;
        default: return false;
    }
}

bool UkncCore::WriteByte(MemSpace space, uint16_t addr, uint8_t val, bool allowIO)
{
    if (!m_board) return false;
    switch (space) {
        case MemSpace::CPU:
            if (addr >= 0160000) {
                if (!allowIO) return false;
                m_board->GetCPUMemoryController()->SetByte(addr, m_board->GetCPU()->IsHaltMode(), val);
                return true;
            }
            m_board->SetRAMByte((addr & 1) ? 2 : 1, (uint16_t)(addr / 2), val);
            return true;
        case MemSpace::PPU:
            if (addr >= 0177000) {
                if (!allowIO) return false;
                m_board->GetPPUMemoryController()->SetByte(addr, m_board->GetPPU()->IsHaltMode(), val);
                return true;
            }
            if (addr < 0100000) {
                m_board->SetRAMByte(0, addr, val);
                return true;
            }
            return false;
        case MemSpace::Plane0: m_board->SetRAMByte(0, addr, val); return true;
        case MemSpace::Plane1: m_board->SetRAMByte(1, addr, val); return true;
        case MemSpace::Plane2: m_board->SetRAMByte(2, addr, val); return true;
        default: return false;
    }
}

std::string UkncCore::DescribeAddressOwner(MemSpace space, uint16_t addr) const
{
    if (space == MemSpace::Plane0) {
        if (addr < 0100000) return "PPU RAM / Plane 0 low";
        return "Plane 0 video/gap (100000-177777)";
    }
    if (space == MemSpace::Plane1) return (addr < 0070000) ? "Plane 1 (CPU RAM even bytes)" : "Plane 1 video/gap";
    if (space == MemSpace::Plane2) return (addr < 0070000) ? "Plane 2 (CPU RAM odd bytes)" : "Plane 2 video/gap";
    if (space == MemSpace::ROM)    return "System ROM (32 KB)";
    if (space == MemSpace::Cart1)  return "ROM Cartridge 1 (24 KB)";
    if (space == MemSpace::Cart2)  return "ROM Cartridge 2 (24 KB)";

    if (space == MemSpace::CPU) {
        if (addr < 0001000) return "CPU Vectors / RT-11 Low RAM";
        if (addr < 0160000) return "CPU RAM (56 KB)";
        if (addr >= 0176640 && addr <= 0176643) return "CPU Video Window (176640 addr / 176642 data)";
        if (addr >= 0176660 && addr <= 0176677) return "CPU<->PPU Channels (K0..K2)";
        if (addr >= 0176560 && addr <= 0176567) return "CPU Console Terminal";
        if (addr >= 0177560 && addr <= 0177567) return "CPU Console / Keyboard";
        if (addr >= 0177000) return "CPU HALT / I/O Space";
        return "CPU I/O / Unmapped";
    }
    // PPU space
    if (addr < 0100000) return "PPU RAM (Plane 0, 32 KB)";
    if (addr < 0177000) return "PPU System ROM (32 KB)";
    if (addr >= 0177010 && addr <= 0177027) return "PPU Video/RAM Window & Graphics Unit (177010..177026)";
    if (addr >= 0177054 && addr <= 0177055) return "PPU Memory Map / Bank Reg (177054)";
    if (addr >= 0177060 && addr <= 0177077) return "PPU<->CPU Channels & Keyboard";
    if (addr >= 0177100 && addr <= 0177107) return "PPU PPI / Sound / Tape";
    if (addr >= 0177130 && addr <= 0177133) return "Floppy Controller (MZ)";
    if (addr >= 0177360 && addr <= 0177367) return "Aberrant 3xAY Sound Module (177360/62/64)";
    if (addr >= 0177400 && addr <= 0177401) return "Kakave+ Mouse Port (177400)";
    if (addr >= 0177700) return "PPU System Timer / CPU Regs";
    return "PPU I/O Page";
}

// ---- Peripherals --------------------------------------------------------

bool UkncCore::AttachFloppy(int slot, const std::string& path)
{
    if (!m_board || slot < 0 || slot > 3) return false;
    if (!m_board->AttachFloppyImage(slot, path.c_str())) return false;
    m_floppyPaths[slot] = path;
    return true;
}

void UkncCore::DetachFloppy(int slot)
{
    if (!m_board || slot < 0 || slot > 3) return;
    m_board->DetachFloppyImage(slot);
    m_floppyPaths[slot].clear();
}

bool UkncCore::AttachHard(int slot, const std::string& path)
{
    if (!m_board || slot < 0 || slot > 1) return false;
    if (!m_board->AttachHardImage(slot + 1, path.c_str())) return false;
    m_hardPaths[slot] = path;
    return true;
}

void UkncCore::DetachHard(int slot)
{
    if (!m_board || slot < 0 || slot > 1) return;
    m_board->DetachHardImage(slot + 1);
    m_hardPaths[slot].clear();
}

bool UkncCore::AttachCart(int slot, const std::string& path)
{
    if (!m_board || slot < 0 || slot > 1) return false;
    FILE* f = fopen(path.c_str(), "rb");
    if (!f) return false;
    uint8_t buf[24576];
    memset(buf, 0, sizeof(buf));
    size_t n = fread(buf, 1, sizeof(buf), f);
    fclose(f);
    if (n == 0) return false;
    m_board->LoadROMCartridge(slot + 1, buf);
    m_cartPaths[slot] = path;
    return true;
}

void UkncCore::DetachCart(int slot)
{
    if (!m_board || slot < 0 || slot > 1) return;
    m_board->UnloadROMCartridge(slot + 1);
    m_cartPaths[slot].clear();
}

void UkncCore::SetSoundAY(bool on)
{
    m_ayEnabled = on;
    if (m_board) m_board->SetSoundAY(on);
}

void UkncCore::SetSoundEnabled(bool on)
{
    m_soundEnabled = on;
    RefreshSoundCallback();
}

void UkncCore::SetSoundCovox(bool on)
{
    m_covoxEnabled = on;
    if (m_board) m_board->SetSoundCovox(on);
}

void UkncCore::SetMouse(bool on)
{
    m_mouseEnabled = on;
    if (m_board) m_board->SetMouse(on);
}

void UkncCore::SetRealHwConfig(const RealHwConfig& cfg)
{
    m_realHwCfg = cfg;
    if (m_board) m_board->SetRealHwConfig(cfg);
}

RealHwStats UkncCore::GetRealHwStats() const
{
    return m_board ? m_board->GetRealHwStats() : RealHwStats{};
}

void UkncCore::ResetRealHwStats()
{
    if (m_board) m_board->ResetRealHwStats();
}

void UkncCore::SetAudioHook(AudioHook hook)
{
    m_audioHook = std::move(hook);
    RefreshSoundCallback();
}

bool UkncCore::WavStart(const std::string& path)
{
    if (m_wavActive) WavStop();
    FILE* probe = fopen(path.c_str(), "wb");
    if (!probe) return false;
    fclose(probe);
    m_wavPath = path;
    m_wavSamples.clear();
    m_wavDc = 0;
    m_wavActive = true;
    RefreshSoundCallback();
    return true;
}

bool UkncCore::WavStop()
{
    if (!m_wavActive) return true;
    m_wavActive = false;
    RefreshSoundCallback();
    FILE* f = fopen(m_wavPath.c_str(), "wb");
    if (!f) {
        m_wavSamples.clear();
        return false;
    }
    uint32_t datasize = (uint32_t)(m_wavSamples.size() * 2);
    uint32_t rate = SAMPLERATE, byterate = rate * 2;
    uint8_t hdr[44] = {};
    memcpy(hdr, "RIFF", 4);
    uint32_t riffsize = 36 + datasize;
    memcpy(hdr + 4, &riffsize, 4);
    memcpy(hdr + 8, "WAVEfmt ", 8);
    uint32_t fmtsize = 16;
    memcpy(hdr + 16, &fmtsize, 4);
    uint16_t fmt = 1, chans = 1, align = 2, bits = 16;
    memcpy(hdr + 20, &fmt, 2);
    memcpy(hdr + 22, &chans, 2);
    memcpy(hdr + 24, &rate, 4);
    memcpy(hdr + 28, &byterate, 4);
    memcpy(hdr + 32, &align, 2);
    memcpy(hdr + 34, &bits, 2);
    memcpy(hdr + 36, "data", 4);
    memcpy(hdr + 40, &datasize, 4);
    bool ok = (fwrite(hdr, 1, 44, f) == 44);
    if (ok && !m_wavSamples.empty())
        ok = (fwrite(m_wavSamples.data(), 2, m_wavSamples.size(), f) == m_wavSamples.size());
    if (fclose(f) != 0) ok = false;
    m_wavSamples.clear();
    return ok;
}

// ---- Keyboard & Mouse ---------------------------------------------------

void UkncCore::KeyEvent(uint8_t scancode, bool pressed)
{
    if (m_board) m_board->KeyboardEvent(scancode, pressed);
}

void UkncCore::PressKey(uint8_t scancode, int holdFrames, int releaseFrames)
{
    if (!m_board) return;
    m_board->KeyboardEvent(scancode, true);
    RunFrames(holdFrames);
    m_board->KeyboardEvent(scancode, false);
    if (releaseFrames > 0) RunFrames(releaseFrames);
}

void UkncCore::PressKeyWithMod(uint8_t modScan, uint8_t keyScan, int holdFrames)
{
    if (!m_board) return;
    m_board->KeyboardEvent(modScan, true);
    RunFrames(3);
    m_board->KeyboardEvent(keyScan, true);
    RunFrames(holdFrames);
    m_board->KeyboardEvent(keyScan, false);
    RunFrames(3);
    m_board->KeyboardEvent(modScan, false);
    RunFrames(3);
}

void UkncCore::MouseMove(int16_t dx, int16_t dy, bool btnL, bool btnR)
{
    if (m_board) m_board->MouseMove(dx, dy, btnL, btnR);
}

// ---- State Snapshots ----------------------------------------------------

bool UkncCore::SaveState(const std::string& path)
{
    if (!m_board) return false;
    std::vector<uint8_t> img(UKNCIMAGE_SIZE, 0);
    uint32_t* hdr = reinterpret_cast<uint32_t*>(img.data());
    hdr[0] = UKNCIMAGE_HEADER1;
    hdr[1] = UKNCIMAGE_HEADER2;
    hdr[2] = UKNCIMAGE_VERSION;
    hdr[3] = UKNCIMAGE_SIZE;
    hdr[4] = (uint32_t)m_totalFrames;
    m_board->SaveToImage(img.data());

    std::ofstream out(path, std::ios::binary | std::ios::trunc);
    if (!out.is_open()) return false;
    out.write(reinterpret_cast<const char*>(img.data()), (std::streamsize)img.size());
    return out.good();
}

bool UkncCore::LoadState(const std::string& path)
{
    if (!m_board) return false;
    std::ifstream in(path, std::ios::binary);
    if (!in.is_open()) return false;
    std::vector<uint8_t> img(UKNCIMAGE_SIZE, 0);
    in.read(reinterpret_cast<char*>(img.data()), (std::streamsize)img.size());
    if (!in || in.gcount() != (std::streamsize)UKNCIMAGE_SIZE) return false;
    const uint32_t* hdr = reinterpret_cast<const uint32_t*>(img.data());
    if (hdr[0] != UKNCIMAGE_HEADER1 || hdr[1] != UKNCIMAGE_HEADER2 ||
        hdr[2] != UKNCIMAGE_VERSION || hdr[3] != UKNCIMAGE_SIZE)
        return false;

    m_board->Reset();
    m_board->LoadFromImage(img.data());
    m_totalFrames = hdr[4];
    ClearHistory();
    CaptureSnapshotForDiff();
    return true;
}

// ---- Screen, Screenshots, OCR, Display List -----------------------------

void UkncCore::RenderScreenRGB32(uint32_t* dst640x288) const
{
    if (!m_board || !dst640x288) return;
    PrepareScreenRGB32(m_board, dst640x288);
}

bool UkncCore::SaveScreenshotBMP(const std::string& path) const
{
    if (!m_board) return false;
    std::vector<uint32_t> bits((size_t)UKNC_SCREEN_WIDTH * UKNC_SCREEN_HEIGHT, 0);
    RenderScreenRGB32(bits.data());

    FILE* f = fopen(path.c_str(), "wb");
    if (!f) return false;
    int w = UKNC_SCREEN_WIDTH, h = UKNC_SCREEN_HEIGHT;
    int rowbytes = ((w * 3) + 3) & ~3;
    uint32_t datasize = (uint32_t)rowbytes * h;
    uint32_t filesize = 54 + datasize;
    uint8_t hdr[54] = {};
    hdr[0] = 'B'; hdr[1] = 'M';
    hdr[2] = filesize & 0xFF; hdr[3] = (filesize >> 8) & 0xFF;
    hdr[4] = (filesize >> 16) & 0xFF; hdr[5] = (filesize >> 24) & 0xFF;
    hdr[10] = 54; hdr[14] = 40;
    hdr[18] = w & 0xFF; hdr[19] = (w >> 8) & 0xFF;
    hdr[22] = h & 0xFF; hdr[23] = (h >> 8) & 0xFF;
    hdr[26] = 1; hdr[28] = 24;
    hdr[34] = datasize & 0xFF; hdr[35] = (datasize >> 8) & 0xFF;
    hdr[36] = (datasize >> 16) & 0xFF; hdr[37] = (datasize >> 24) & 0xFF;
    bool ok = (fwrite(hdr, 1, 54, f) == 54);
    std::vector<uint8_t> row(rowbytes, 0);
    for (int y = h - 1; y >= 0 && ok; y--) {
        for (int x = 0; x < w; x++) {
            uint32_t v = bits[(size_t)y * w + x];
            row[x * 3 + 0] = v & 0xFF;
            row[x * 3 + 1] = (v >> 8) & 0xFF;
            row[x * 3 + 2] = (v >> 16) & 0xFF;
        }
        if (fwrite(row.data(), 1, rowbytes, f) != (size_t)rowbytes) ok = false;
    }
    if (fclose(f) != 0) ok = false;
    return ok;
}

std::vector<uint8_t> UkncCore::CaptureScreenshotPNGBytes() const
{
    if (!m_board) return {};
    std::vector<uint32_t> bits((size_t)UKNC_SCREEN_WIDTH * UKNC_SCREEN_HEIGHT, 0);
    RenderScreenRGB32(bits.data());
    return EncodePNG_RGB24(bits.data(), UKNC_SCREEN_WIDTH, UKNC_SCREEN_HEIGHT);
}

bool UkncCore::SaveScreenshotPNG(const std::string& path) const
{
    auto bytes = CaptureScreenshotPNGBytes();
    if (bytes.empty()) return false;
    FILE* f = fopen(path.c_str(), "wb");
    if (!f) return false;
    bool ok = (fwrite(bytes.data(), 1, bytes.size(), f) == bytes.size());
    if (fclose(f) != 0) ok = false;
    return ok;
}

std::string UkncCore::ScreenToTextUTF8() const
{
    if (!m_board) return {};
    std::vector<uint32_t> bits((size_t)UKNC_SCREEN_WIDTH * UKNC_SCREEN_HEIGHT, 0);
    PrepareScreenToText(m_board, bits.data());

    CMemoryController* ppuMem = m_board->GetPPUMemoryController();
    int addrtype = 0;
    uint8_t fontcur[11 * 16 * 14];
    int fontcurPop[16 * 14];
    uint16_t fontaddr = 014142 + 32 * 2;
    for (int ci = 0; ci < 16 * 14; ci++) {
        uint16_t caddr = ppuMem->GetWordView((uint16_t)(fontaddr + ci * 2), false, false, &addrtype);
        int pop = 0;
        for (int y = 0; y < 11; y++) {
            uint16_t fd = ppuMem->GetWordView((uint16_t)((caddr + y) & ~1), false, false, &addrtype);
            if (((caddr + y) & 1) == 1) fd >>= 8;
            uint8_t b = (uint8_t)(fd & 0xFF);
            fontcur[ci * 11 + y] = b;
            pop += __builtin_popcount((unsigned)b);
        }
        fontcurPop[ci] = pop;
    }
    uint8_t fontstd[11 * 16 * 14];
    int fontstdPop[16 * 14];
    uint16_t stdaddr = 0120170;
    for (int ci = 0; ci < 16 * 14; ci++) {
        int pop = 0;
        for (int y = 0; y < 11; y++) {
            uint16_t fd = ppuMem->GetWordView((uint16_t)(stdaddr & ~1), false, false, &addrtype);
            if ((stdaddr & 1) == 1) fd >>= 8;
            uint8_t b = (uint8_t)(fd & 0xFF);
            fontstd[ci * 11 + y] = b;
            pop += __builtin_popcount((unsigned)b);
            stdaddr++;
        }
        fontstdPop[ci] = pop;
    }

    auto recognize = [&](const uint32_t* pBits) -> uint8_t {
        uint8_t lit[11];
        const uint32_t* pb = pBits;
        for (int y = 0; y < 11; y++) {
            uint8_t mask = 0;
            for (int x = 0; x < 8; x++) {
                uint32_t c = pb[x];
                int sum = (int)(c & 0xFF) + (int)((c >> 8) & 0xFF) + (int)((c >> 16) & 0xFF);
                if (sum > 384) mask |= (uint8_t)(1u << x);
            }
            lit[y] = mask;
            pb += 640;
        }
        int best = -32767;
        uint8_t bestCh = 0;
        for (int ci = 0; ci < 16 * 14; ci++) {
            const uint8_t* fc = fontcur + ci * 11;
            const uint8_t* fs = fontstd + ci * 11;
            int hitC = 0, hitS = 0;
            for (int y = 0; y < 11; y++) {
                hitC += __builtin_popcount((unsigned)(fc[y] & lit[y]));
                hitS += __builtin_popcount((unsigned)(fs[y] & lit[y]));
            }
            int mc = hitC * 2 - fontcurPop[ci];
            int ms = hitS * 2 - fontstdPop[ci];
            if (mc > best) { best = mc; bestCh = (uint8_t)ci; }
            if (ms > best) { best = ms; bestCh = (uint8_t)ci; }
        }
        return (uint8_t)(0x20 + bestCh);
    };

    std::string utf8;
    int y = 0;
    while (y <= UKNC_SCREEN_HEIGHT - 11) {
        const uint32_t* rowBits = bits.data() + (size_t)y * 640;
        for (int x = 0; x < 640; x += 8) {
            uint8_t koi = recognize(rowBits + x);
            AppendUtf8(utf8, Translate_KOI8R(koi));
        }
        utf8.push_back('\n');
        y += 11;
        if (y == 11) y++;
        if (y == 276) y++;
    }
    return utf8;
}

std::vector<DisplayLineEntry> UkncCore::DecodeDisplayList(int maxLines) const
{
    std::vector<DisplayLineEntry> out;
    if (!m_board) return out;
    uint16_t address = 0000270;
    bool okTagSize = false, okTagType = false;
    int scale = 1;
    uint32_t palette = 0;
    int limit = std::min(maxLines, 307);
    out.reserve(limit);
    for (int yy = 0; yy < limit; yy++) {
        DisplayLineEntry e;
        e.scanline = yy;
        e.tagAddr = address;
        if (okTagSize) {
            uint16_t tag1 = m_board->GetRAMWord(0, address); address += 2;
            uint16_t tag2 = m_board->GetRAMWord(0, address); address += 2;
            if (okTagType) {
                palette = ((uint32_t)tag1) | ((uint32_t)tag2 << 16);
                e.hasPaletteTag = true;
            } else {
                scale = 1 << ((tag2 >> 4) & 3);
                e.hasParamsTag = true;
            }
        }
        e.scale = scale;
        e.palette = palette;
        e.bitsAddr = m_board->GetRAMWord(0, address); address += 2;
        e.nextWord = m_board->GetRAMWord(0, address);
        e.cursorToggle = (e.nextWord & 1) != 0;
        out.push_back(e);

        okTagSize = (e.nextWord & 2) != 0;
        if (okTagSize) { address = e.nextWord & ~7; okTagType = (e.nextWord & 4) != 0; }
        else           { address = e.nextWord & ~3; }
    }
    return out;
}

uint16_t UkncCore::DisasmOne(ProcTarget proc, uint16_t addr, std::string& outInstr,
                             std::string& outArgs, uint16_t outWords[3], int* outJumpDelta) const
{
    MemSpace sp = (proc == ProcTarget::CPU) ? MemSpace::CPU : MemSpace::PPU;
    for (int i = 0; i < 3; i++)
        outWords[i] = ReadWord(sp, (uint16_t)(addr + i * 2));
    char instr[32] = {}, args[64] = {};
    uint16_t len = DisassembleInstruction(outWords, addr, instr, args);
    // Friendly PDP-11 aliases: JSR PC, x -> CALL x; RTS PC -> RET (ecat3 convention)
    if (!strcmp(instr, "JSR") && !strncmp(args, "PC,", 3)) {
        outInstr = "CALL";
        outArgs = args + 3;
        while (!outArgs.empty() && outArgs[0] == ' ') outArgs.erase(outArgs.begin());
    } else if (!strcmp(instr, "RTS") && !strcmp(args, "PC")) {
        outInstr = "RET";
        outArgs.clear();
    } else {
        outInstr = instr;
        outArgs = args;
    }
    if (outJumpDelta) {
        int delta = 0;
        if (Disasm_CheckForJump(outWords, addr, &delta))
            *outJumpDelta = delta;
        else
            *outJumpDelta = 0;
    }
    return len;
}

} // namespace uknc
