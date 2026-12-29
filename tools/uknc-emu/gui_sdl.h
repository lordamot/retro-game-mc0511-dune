/*  gui_sdl.h -- Unified SDL2 + Dear ImGui GUI runner (--gui / --gui --no-menu). */
#pragma once

#include "commands.h"
#include "control.h"
#include "emu_core.h"

namespace uknc {

struct GuiOptions {
    bool showMenus = true;
    bool openDebugger = false;
    bool openDisasm = false;
    bool autoboot = false;
    bool noSound = false;
    bool startStopped = false;
    int winW = 1920;         // default: exact 3x5 integer 4:3
    int winH = 1440;
    bool sharpFilter = true; // 2-pass sharp bilinear when scaled != 1920x1440
    std::string iniPath = "uknc-emu.ini";
};

// Launch the SDL2 GUI (dynamically loads libSDL2-2.0.so.0 at runtime).
// Returns process exit code.
int RunGuiSdl(UkncCore& core, CommandInterpreter& interp, ControlSocketServer& sock, const GuiOptions& opt);

} // namespace uknc
