/*  keymap.h -- UKNC (MS-0511) keyboard scancode tables, named keys,
    MOD+KEY parsing, and SDL2 scancode translation. */
#pragma once

#include <cstdint>
#include <string>

namespace uknc {

struct NamedKey {
    const char* name;
    uint8_t scancode;
};

struct VirtualKeyDef {
    const char* label;
    uint8_t scancode;
    float width; // in key units (1.0 = normal key, 0 = row break)
};

// Look up a key by name (case-insensitive) or raw octal scancode (0..0377).
bool FindNamedKey(const std::string& name, uint8_t* outScan);

// Parse "KEY" or "MOD+KEY". Sets hasMod=true and modScan if '+' is present.
bool ParseKeySpec(const std::string& spec, uint8_t* outScan, uint8_t* outMod, bool* hasMod);

// Translate an SDL2 scancode to UKNC scancode (returns 0 if unmapped).
uint8_t SdlScancodeToUknc(int sdlScancode);

// Virtual UKNC keyboard layout for the GUI panel (terminated by label==nullptr).
const VirtualKeyDef* GetVirtualKeyboardLayout();

} // namespace uknc
