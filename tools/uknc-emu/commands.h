/*  commands.h -- Unified UKNC debugger & automation command interpreter
    (legacy uknc-headless + ukncbtl-debugger + extended peripherals/watch/JSON). */
#pragma once

#include "emu_core.h"

#include <string>
#include <vector>

namespace uknc {

struct CommandResult {
    bool ok = true;
    bool shouldQuit = false;
    std::string output;
    std::string error;
    std::vector<uint8_t> pngBytes; // populated by "screenshot -" / "screen -"
};

class CommandInterpreter {
public:
    explicit CommandInterpreter(UkncCore& core);

    void SetJsonMode(bool on) { m_jsonMode = on; }
    bool JsonMode() const { return m_jsonMode; }

    // Execute a single command line.
    CommandResult ExecuteLine(const std::string& rawLine);

    // Execute a multi-line batch atomically (newline-separated commands).
    CommandResult ExecuteBatch(const std::string& scriptText);

    // Format interactive prompt, e.g. "CPU:001000> " or "PPU:104134> "
    std::string Prompt() const;

    // Build a JSON status object for the current machine state.
    std::string BuildStatusJson() const;

    static std::string JsonEscape(const std::string& s);

private:
    bool ParseAddr(const std::string& tok, uint16_t* out) const;
    bool ParseMemSpace(const std::string& tok, MemSpace* out) const;
    std::string FormatRegsJson(ProcTarget proc) const;
    std::string FormatRunResult(const RunResult& r) const;

    UkncCore& m_core;
    bool m_jsonMode = false;
    bool m_hasDisasmAddr = false;
    ProcTarget m_lastDisasmProc = ProcTarget::CPU;
    uint16_t m_lastDisasmAddr = 0;
    bool m_hasMemAddr = false;
    MemSpace m_lastMemSpace = MemSpace::CPU;
    uint16_t m_lastMemAddr = 0;
};

} // namespace uknc
