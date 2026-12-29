/*  pdp11_asm.h -- KM1801VM2 / PDP-11 single-line inline assembler (modeled on
    SIMH pdp11_sys.c parse_sym + KM1801VM2 extensions) and MACRO-11/listing
    region disassembler exporter over nzeemin/ukncbtl's Disasm.cpp. */
#pragma once

#include "emu_core.h"

#include <cstdint>
#include <string>
#include <vector>

namespace uknc {

struct AsmResult {
    bool ok = false;
    uint16_t words[3] = {0, 0, 0};
    int wordCount = 0;
    std::string error;
};

// Assemble a single PDP-11 / KM1801VM2 instruction (e.g. "MOV #100, R0",
// "CALL MOVE_TICK", "BNE 1024", "NOP", ".WORD 123456") at target address `addr`.
// Default radix is octal; $hex, 0xHEX, &oct, _dec, dec., and SymbolTable names work.
AsmResult AssemblePdp11(const std::string& text, uint16_t addr, const SymbolTable* syms = nullptr);

enum class DisasmExportFormat {
    Listing = 0, // "001000: 012706 001000  MOV #001000, SP"
    Macro11 = 1, // Re-assemblable MACRO-11 .mac with auto L_xxxxxx labels & .=origin
};

// Export a disassembled memory region [startAddr, endAddr) to a string or file.
std::string FormatDisasmRegion(const UkncCore& core, ProcTarget proc,
                               uint16_t startAddr, uint16_t endAddr,
                               DisasmExportFormat fmt, bool annotateSymbols = true);

bool ExportDisasmRegionFile(const UkncCore& core, ProcTarget proc,
                            uint16_t startAddr, uint16_t endAddr,
                            DisasmExportFormat fmt, const std::string& path,
                            std::string* outError = nullptr);

} // namespace uknc
