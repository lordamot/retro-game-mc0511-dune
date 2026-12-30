/*  gui_sdl.cpp -- Unified multi-window SDL2 + Dear ImGui GUI for uknc-emu.
    - Main window renders UKNC 640x288 at authentic 4:3 CRT proportions
      (1920x1440 default = exact 3x5 integer scale), with optional top menu bar toggled via F1.
    - Standalone OS windows (outside the main emulator window) for:
        * UKNC Debugger (CPU + PPU tabs, jump arrows, live re-disasm,
          octal+binary regs with change highlights, clickable PSW flags,
          multi-space memory viewer + address-owner footer, Stack,
          Breakpoints/Watchpoints, 256-entry History, Devices, Console)
        * Virtual UKNC (MS-0511) Keyboard
        * Drives / Cartridges / State Manager
        * Display Line Table (000270)
    - Supports both Normal Start (waits at UKNC ROM start menu) and --autoboot.
    - Keeps --control-sock active for live human+agent co-debugging. */
#include "gui_sdl.h"
#include "keymap.h"
#include "palette.h"
#include "pdp11_asm.h"
#include "sdl2_dyn.h"

#include <algorithm>
#include <cctype>
#include <climits>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dirent.h>
#include <sstream>
#include <string>
#include <sys/stat.h>
#include <vector>

#ifdef UKNC_HAS_IMGUI
#include "imgui.h"
#endif

namespace uknc {

namespace {

static constexpr uint32_t kFrameMs = 1000 / FRAMERATE;
static constexpr uint32_t kFrameBytes = (SAMPLERATE / FRAMERATE) * sizeof(int16_t);
// Authentic 4:3 UKNC proportions (320x240 integer steps; 1920x1440 = exact 3x5 integer scale)
static constexpr int kAspectW = 640;
static constexpr int kAspectH = 480;
static constexpr int kStepW   = 320;
static constexpr int kStepH   = 240;
static constexpr int kSharpW  = 1920;
static constexpr int kSharpH  = 1440;

#ifdef UKNC_HAS_IMGUI

void UpdateImGuiTexture(SdlApi& sdl, SDL_Renderer* ren, ImTextureData* tex)
{
    if (tex->Status == ImTextureStatus_WantCreate) {
        SDL_Texture* t = sdl.CreateTexture(ren, kSDL_PIXELFORMAT_ABGR8888,
                                           kSDL_TEXTUREACCESS_STATIC, tex->Width, tex->Height);
        if (t) {
            sdl.SetTextureBlendMode(t, kSDL_BLENDMODE_BLEND);
            sdl.UpdateTexture(t, nullptr, tex->GetPixels(), tex->GetPitch());
            tex->SetTexID((ImTextureID)(uintptr_t)t);
            tex->SetStatus(ImTextureStatus_OK);
        }
    } else if (tex->Status == ImTextureStatus_WantUpdates) {
        SDL_Texture* t = (SDL_Texture*)(uintptr_t)tex->GetTexID();
        if (t) {
            SDL_Rect r{tex->UpdateRect.x, tex->UpdateRect.y, tex->UpdateRect.w, tex->UpdateRect.h};
            sdl.UpdateTexture(t, &r, tex->GetPixelsAt(r.x, r.y), tex->GetPitch());
            tex->SetStatus(ImTextureStatus_OK);
        }
    } else if (tex->Status == ImTextureStatus_WantDestroy) {
        SDL_Texture* t = (SDL_Texture*)(uintptr_t)tex->GetTexID();
        if (t) sdl.DestroyTexture(t);
        tex->SetTexID(ImTextureID_Invalid);
        tex->SetStatus(ImTextureStatus_Destroyed);
    }
}

void DestroyImGuiTextures(SdlApi& sdl, ImGuiContext* ctx)
{
    if (!ctx) return;
    ImGui::SetCurrentContext(ctx);
    for (ImTextureData* tex : ImGui::GetPlatformIO().Textures) {
        SDL_Texture* t = (SDL_Texture*)(uintptr_t)tex->GetTexID();
        if (t) sdl.DestroyTexture(t);
        tex->SetTexID(ImTextureID_Invalid);
        tex->SetStatus(ImTextureStatus_Destroyed);
    }
}

void RenderImGuiDrawData(SdlApi& sdl, SDL_Renderer* ren, ImDrawData* dd)
{
    if (!dd || dd->DisplaySize.x <= 0.0f || dd->DisplaySize.y <= 0.0f) return;
    if (dd->Textures) {
        for (ImTextureData* tex : *dd->Textures) {
            if (tex->Status != ImTextureStatus_OK)
                UpdateImGuiTexture(sdl, ren, tex);
        }
    }
    int fbW = (int)(dd->DisplaySize.x * dd->FramebufferScale.x);
    int fbH = (int)(dd->DisplaySize.y * dd->FramebufferScale.y);
    if (fbW <= 0 || fbH <= 0) return;

    ImVec2 clipOff = dd->DisplayPos;
    ImVec2 clipScale = dd->FramebufferScale;

    for (const ImDrawList* dl : dd->CmdLists) {
        const ImDrawVert* vtx = dl->VtxBuffer.Data;
        const ImDrawIdx* idx = dl->IdxBuffer.Data;
        for (int ci = 0; ci < dl->CmdBuffer.Size; ci++) {
            const ImDrawCmd& cmd = dl->CmdBuffer[ci];
            if (cmd.UserCallback) {
                cmd.UserCallback(dl, &cmd);
                continue;
            }
            float x0 = std::max(0.0f, (cmd.ClipRect.x - clipOff.x) * clipScale.x);
            float y0 = std::max(0.0f, (cmd.ClipRect.y - clipOff.y) * clipScale.y);
            float x1 = std::min((float)fbW, (cmd.ClipRect.z - clipOff.x) * clipScale.x);
            float y1 = std::min((float)fbH, (cmd.ClipRect.w - clipOff.y) * clipScale.y);
            if (x1 <= x0 || y1 <= y0) continue;

            SDL_Rect clip{(int)x0, (int)y0, (int)(x1 - x0), (int)(y1 - y0)};
            sdl.RenderSetClipRect(ren, &clip);

            SDL_Texture* tex = (SDL_Texture*)(uintptr_t)cmd.GetTexID();
            const ImDrawVert* v0 = vtx + cmd.VtxOffset;
            sdl.RenderGeometryRaw(
                ren, tex,
                (const float*)((const char*)v0 + offsetof(ImDrawVert, pos)), (int)sizeof(ImDrawVert),
                (const SDL_Color*)((const char*)v0 + offsetof(ImDrawVert, col)), (int)sizeof(ImDrawVert),
                (const float*)((const char*)v0 + offsetof(ImDrawVert, uv)), (int)sizeof(ImDrawVert),
                dl->VtxBuffer.Size - (int)cmd.VtxOffset,
                idx + cmd.IdxOffset, (int)cmd.ElemCount, (int)sizeof(ImDrawIdx));
        }
    }
    sdl.RenderSetClipRect(ren, nullptr);
}

ImGuiKey SdlScancodeToImGuiKey(int sc)
{
    switch (sc) {
        case 40: return ImGuiKey_Enter;
        case 41: return ImGuiKey_Escape;
        case 42: return ImGuiKey_Backspace;
        case 43: return ImGuiKey_Tab;
        case 44: return ImGuiKey_Space;
        case 73: return ImGuiKey_Insert;
        case 74: return ImGuiKey_Home;
        case 75: return ImGuiKey_PageUp;
        case 76: return ImGuiKey_Delete;
        case 77: return ImGuiKey_End;
        case 78: return ImGuiKey_PageDown;
        case 79: return ImGuiKey_RightArrow;
        case 80: return ImGuiKey_LeftArrow;
        case 81: return ImGuiKey_DownArrow;
        case 82: return ImGuiKey_UpArrow;
        case 88: return ImGuiKey_KeypadEnter;
        case 224: return ImGuiKey_LeftCtrl;
        case 225: return ImGuiKey_LeftShift;
        case 226: return ImGuiKey_LeftAlt;
        case 228: return ImGuiKey_RightCtrl;
        case 229: return ImGuiKey_RightShift;
        case 230: return ImGuiKey_RightAlt;
        default:
            if (sc >= 4 && sc <= 29) return (ImGuiKey)(ImGuiKey_A + (sc - 4));
            if (sc >= 30 && sc <= 38) return (ImGuiKey)(ImGuiKey_1 + (sc - 30));
            if (sc == 39) return ImGuiKey_0;
            return ImGuiKey_None;
    }
}

void FeedImGuiEvent(ImGuiContext* ctx, const SDL_Event& ev)
{
    if (!ctx) return;
    ImGui::SetCurrentContext(ctx);
    ImGuiIO& io = ImGui::GetIO();
    if (ev.type == kSDL_MOUSEMOTION) {
        io.AddMousePosEvent((float)ev.motion.x, (float)ev.motion.y);
    } else if (ev.type == kSDL_MOUSEBUTTONDOWN || ev.type == kSDL_MOUSEBUTTONUP) {
        int b = -1;
        if (ev.button.button == 1) b = 0;
        else if (ev.button.button == 3) b = 1;
        else if (ev.button.button == 2) b = 2;
        if (b >= 0) io.AddMouseButtonEvent(b, ev.type == kSDL_MOUSEBUTTONDOWN);
    } else if (ev.type == kSDL_MOUSEWHEEL) {
        io.AddMouseWheelEvent((float)ev.wheel.x, (float)ev.wheel.y);
    } else if (ev.type == kSDL_TEXTINPUT) {
        io.AddInputCharactersUTF8(ev.text.text);
    } else if (ev.type == kSDL_KEYDOWN || ev.type == kSDL_KEYUP) {
        bool down = (ev.type == kSDL_KEYDOWN);
        uint16_t mod = ev.key.keysym.mod;
        io.AddKeyEvent(ImGuiMod_Ctrl, (mod & (kSDL_KMOD_LCTRL | kSDL_KMOD_RCTRL)) != 0);
        io.AddKeyEvent(ImGuiMod_Shift, (mod & (kSDL_KMOD_LSHIFT | kSDL_KMOD_RSHIFT)) != 0);
        io.AddKeyEvent(ImGuiMod_Alt, (mod & (kSDL_KMOD_LALT | kSDL_KMOD_RALT)) != 0);
        ImGuiKey ik = SdlScancodeToImGuiKey(ev.key.keysym.scancode);
        if (ik != ImGuiKey_None) io.AddKeyEvent(ik, down);
    }
}

// Standalone OS top-level window hosting its own SDL_Renderer + ImGuiContext
struct StandaloneWindow {
    SDL_Window* win = nullptr;
    SDL_Renderer* ren = nullptr;
    ImGuiContext* ctx = nullptr;
    uint32_t id = 0;
    bool needRaise = false;

    bool IsOpen() const { return win != nullptr; }

    bool Open(SdlApi& sdl, const char* title, int x, int y, int w, int h)
    {
        if (win) { sdl.RaiseWindow(win); return true; }
        win = sdl.CreateWindow(title, x, y, w, h, kSDL_WINDOW_RESIZABLE);
        if (!win) return false;
        ren = sdl.CreateRenderer(win, -1, kSDL_RENDERER_ACCELERATED);
        if (!ren) ren = sdl.CreateRenderer(win, -1, 0);
        if (!ren) { sdl.DestroyWindow(win); win = nullptr; return false; }
        id = sdl.GetWindowID(win);
        ctx = ImGui::CreateContext();
        ImGui::SetCurrentContext(ctx);
        ImGuiIO& io = ImGui::GetIO();
        io.IniFilename = nullptr;
        io.BackendFlags |= ImGuiBackendFlags_RendererHasTextures;
        ImGui::StyleColorsDark();
        sdl.StartTextInput();
        needRaise = true;
        return true;
    }

    void RequestRaise() { needRaise = true; }

    void Close(SdlApi& sdl)
    {
        if (ctx) {
            DestroyImGuiTextures(sdl, ctx);
            ImGui::DestroyContext(ctx);
            ctx = nullptr;
        }
        if (ren) { sdl.DestroyRenderer(ren); ren = nullptr; }
        if (win) { sdl.DestroyWindow(win); win = nullptr; }
        id = 0;
        needRaise = false;
    }

    bool BeginFrame(SdlApi& sdl, int* outW, int* outH)
    {
        if (!win || !ren || !ctx) return false;
        if (needRaise) {
            needRaise = false;
            sdl.RaiseWindow(win);
        }
        ImGui::SetCurrentContext(ctx);
        int w = 0, h = 0;
        sdl.GetWindowSize(win, &w, &h);
        if (w <= 0 || h <= 0) return false;
        *outW = w; *outH = h;
        ImGuiIO& io = ImGui::GetIO();
        io.DisplaySize = ImVec2((float)w, (float)h);
        if (sdl.GetRendererOutputSize) {
            int rw = w, rh = h;
            if (sdl.GetRendererOutputSize(ren, &rw, &rh) == 0 && w > 0 && h > 0)
                io.DisplayFramebufferScale = ImVec2((float)rw / (float)w, (float)rh / (float)h);
        }
        io.DeltaTime = 1.0f / 50.0f;
        ImGui::NewFrame();
        ImGui::SetNextWindowPos(ImVec2(0, 0));
        ImGui::SetNextWindowSize(ImVec2((float)w, (float)h));
        return true;
    }

    void EndFrame(SdlApi& sdl)
    {
        ImGui::Render();
        sdl.SetRenderDrawColor(ren, 22, 24, 28, 255);
        sdl.RenderClear(ren);
        RenderImGuiDrawData(sdl, ren, ImGui::GetDrawData());
        sdl.RenderPresent(ren);
    }
};

struct PatchUndo {
    MemSpace space = MemSpace::CPU;
    uint16_t addr = 0;
    uint16_t oldWords[3] = {};
    int count = 0;
};

struct DebuggerUiState {
    bool wantDebugger = false;
    bool prevDebuggerOpen = false;
    bool wantDisasm = false;
    bool wantKeyboard = false;
    bool wantDrives = false;
    bool wantDlist = false;

    // Drive/image picker (FDD/HDD/Cart image browser opened from the Drives menu)
    struct PickerEntry {
        std::string name;
        bool isDir = false;
    };
    bool pickerOpen = false;
    bool pickerFocus = false;
    bool pickerImagesOnly = true;
    bool pickerNeedRescan = true;
    bool pickerReturnDrives = false;
    int pickerKind = 0; // 0=FDD, 1=HDD, 2=Cart
    int pickerSlot = 0;
    char pickerDirBuf[512] = ".";
    char pickerPath[512] = "";
    std::string pickerStatus;
    std::vector<PickerEntry> pickerEntries;
    std::string drvStatus;

    // Disassembly state (shared / Debugger)
    uint16_t disasmAddr[2] = {0001000, 0100000};
    uint16_t disasmCursor[2] = {0001000, 0100000};
    bool disasmFollowPc[2] = {true, true};
    char gotoBuf[64] = "";

    // Standalone Disassembler & Patcher window state
    int dwinProc = 0; // 0=CPU, 1=PPU
    uint16_t dwinTop = 0001000;
    uint16_t dwinCursor = 0001000;
    bool dwinFollowPc = false;
    char dwinGoto[64] = "";
    char dwinAsmEdit[128] = "";
    char dwinWordEdit[3][32] = {};
    uint16_t dwinEditLoadedAddr = 0177777;
    bool dwinNopPad = true;
    std::vector<uint16_t> dwinBackStack;
    std::vector<uint16_t> dwinFwdStack;
    std::vector<PatchUndo> dwinUndoStack;
    uint16_t dwinRegionStart = 0001000;
    uint16_t dwinRegionEnd = 0001200;
    char dwinStartBuf[64] = "001000";
    char dwinEndBuf[64] = "001200";
    int dwinExportFmt = 1; // 0=Listing, 1=Macro11
    char dwinExportPath[256] = "tmp/disasm_region.mac";
    std::string dwinStatus;

    // Memory viewer state
    int memTab = 0;
    uint16_t memBase = 0001000;
    uint16_t memCursor = 0001000;
    bool memHex = false;
    bool memBytes = false;
    char memGotoBuf[64] = "";
    char memSearchBuf[64] = "";

    // Breakpoint / watch / drive / console inputs
    char bpInputBuf[64] = "";
    char watchInputBuf[64] = "";
    bool drvPathsInit = false;
    char pathBuf[4][256] = {};
    char hddBuf[2][256] = {};
    char cartBuf[2][256] = {};
    char stateBuf[256] = "tmp/quicksave.uknc";
    char symBuf[256] = "build/dune.lst";
    char consoleInput[256] = "";
    std::string consoleLog;
    bool consoleScrollToBottom = false;

    uint32_t lastDisasmMs = 0;
};

static constexpr ImGuiWindowFlags kFillWinFlags =
    ImGuiWindowFlags_NoTitleBar | ImGuiWindowFlags_NoResize |
    ImGuiWindowFlags_NoMove | ImGuiWindowFlags_NoCollapse |
    ImGuiWindowFlags_NoBringToFrontOnFocus;

void DrawDebuggerContents(UkncCore& core, CommandInterpreter& interp, DebuggerUiState& ui, uint32_t nowMs, bool* requestQuit = nullptr)
{
    int pi = (core.ActiveProc() == ProcTarget::CPU) ? 0 : 1;
    CMotherboard* board = core.Board();
    CProcessor* curProc = (pi == 0) ? board->GetCPU() : board->GetPPU();

    // ---- Toolbar (ecat3-inspired) ---------------------------------------
    if (ImGui::Button(core.IsRunning() ? "Pause (F12)" : "Run (F9/F12)")) {
        if (core.IsRunning()) core.SetRunning(false);
        else { core.SetBreakpointsActive(true); core.SetRunning(true); }
    }
    ImGui::SameLine();
    if (ImGui::Button("Run w/o BP")) {
        core.SetBreakpointsActive(false);
        core.SetRunning(true);
    }
    ImGui::SameLine();
    ImGui::BeginDisabled(core.IsRunning());
    if (ImGui::Button("Step (F7)")) {
        core.StepInto(core.ActiveProc(), 1);
        ui.disasmFollowPc[pi] = true;
    }
    ImGui::SameLine();
    if (ImGui::Button("Over (F8)")) {
        core.StepOver(core.ActiveProc(), 500);
        ui.disasmFollowPc[pi] = true;
    }
    ImGui::SameLine();
    if (ImGui::Button("Out (C-F8)")) {
        core.StepOut(core.ActiveProc(), 500);
        ui.disasmFollowPc[pi] = true;
    }
    ImGui::SameLine();
    if (ImGui::Button("Until Cursor (F4)")) {
        core.ContinueUntil(core.ActiveProc(), ui.disasmCursor[pi], 500);
        ui.disasmFollowPc[pi] = true;
    }
    ImGui::EndDisabled();
    ImGui::SameLine();
    if (ImGui::Button("* PC")) {
        ui.disasmFollowPc[pi] = true;
        ui.disasmAddr[pi] = curProc->GetPC();
        ui.disasmCursor[pi] = curProc->GetPC();
    }
    ImGui::SameLine();
    ImGui::SetNextItemWidth(130);
    if (ImGui::InputTextWithHint("##goto", "Addr / Symbol", ui.gotoBuf, sizeof(ui.gotoBuf),
                                 ImGuiInputTextFlags_EnterReturnsTrue)) {
        uint16_t a = 0;
        if (ParseValueOrSymbol(ui.gotoBuf, &core.Symbols(), &a)) {
            ui.disasmFollowPc[pi] = false;
            ui.disasmAddr[pi] = a & ~1;
            ui.disasmCursor[pi] = a & ~1;
        }
    }
    ImGui::SameLine();
    if (ImGui::Button("Toggle BP (F2)")) {
        if (core.HasBreakpoint(core.ActiveProc(), ui.disasmCursor[pi]))
            core.RemoveBreakpoint(core.ActiveProc(), ui.disasmCursor[pi]);
        else
            core.AddBreakpoint(core.ActiveProc(), ui.disasmCursor[pi]);
    }
    ImGui::SameLine();
    if (core.IsRunning()) {
        ImGui::TextColored(ImVec4(0.3f, 1.0f, 0.4f, 1.0f), "[RUNNING]");
    } else {
        const auto& lr = core.LastResult();
        ImGui::TextColored(ImVec4(1.0f, 0.75f, 0.25f, 1.0f), "[PAUSED: %s %s@%06o]",
                           StopReasonName(lr.reason), lr.stopIsCpu ? "CPU" : "PPU", lr.stopPc);
    }

    ImGui::Separator();

    // ---- Upper Split: CPU / PPU tabs (Disasm left + Regs/Flags right) ---
    float upperH = ImGui::GetContentRegionAvail().y * 0.50f;
    if (ImGui::BeginChild("UpperSplit", ImVec2(0, upperH), false)) {
        if (ImGui::BeginTabBar("ProcTabs")) {
            for (int t = 0; t < 2; t++) {
                ProcTarget pt = (t == 0) ? ProcTarget::CPU : ProcTarget::PPU;
                CProcessor* proc = (t == 0) ? board->GetCPU() : board->GetPPU();
                char tabLabel[48];
                snprintf(tabLabel, sizeof(tabLabel), "%s  PC:%06o###proc%d",
                         t == 0 ? "CPU (KM1801VM2)" : "PPU (KM1801VM2)", proc->GetPC(), t);
                if (ImGui::BeginTabItem(tabLabel)) {
                    core.SetActiveProc(pt);
                    pi = t;
                    if (ui.disasmFollowPc[t]) {
                        ui.disasmAddr[t] = proc->GetPC();
                        ui.disasmCursor[t] = proc->GetPC();
                    }
                    if (!core.IsRunning() || (nowMs - ui.lastDisasmMs) >= 200)
                        ui.lastDisasmMs = nowMs;

                    float disW = ImGui::GetContentRegionAvail().x - 320.0f;
                    if (disW < 260.0f) disW = 260.0f;
                    if (ImGui::BeginChild("DisasmPane", ImVec2(disW, 0), true)) {
                        uint16_t pc = proc->GetPC();
                        uint16_t a = ui.disasmAddr[t];
                        struct RowInfo {
                            uint16_t addr;
                            uint16_t words[3];
                            uint16_t len;
                            int jumpDelta;
                            std::string instr, args, sym;
                            float yMid;
                        };
                        std::vector<RowInfo> rows;
                        rows.reserve(24);
                        for (int r = 0; r < 24; r++) {
                            RowInfo ri;
                            ri.addr = a;
                            ri.len = core.DisasmOne(pt, a, ri.instr, ri.args, ri.words, &ri.jumpDelta);
                            if (t == 0) ri.sym = core.Symbols().ExactName(a);
                            rows.push_back(ri);
                            a = (uint16_t)(a + ri.len * 2);
                        }

                        ImDrawList* dl = ImGui::GetWindowDrawList();
                        ImVec2 winPos = ImGui::GetCursorScreenPos();
                        float gutterW = 36.0f;

                        for (size_t i = 0; i < rows.size(); i++) {
                            auto& ri = rows[i];
                            if (!ri.sym.empty()) {
                                ImGui::SetCursorPosX(ImGui::GetCursorPosX() + gutterW);
                                ImGui::TextColored(ImVec4(0.45f, 0.85f, 1.0f, 1.0f), "%s:", ri.sym.c_str());
                            }
                            ImVec2 rowStart = ImGui::GetCursorScreenPos();
                            ri.yMid = rowStart.y + ImGui::GetTextLineHeight() * 0.5f;

                            bool hasBp = core.HasBreakpoint(pt, ri.addr);
                            bool isPc = (ri.addr == pc);
                            bool isCur = (ri.addr == ui.disasmCursor[t]);

                            if (hasBp)
                                dl->AddCircleFilled(ImVec2(winPos.x + 8.0f, ri.yMid), 5.0f, IM_COL32(235, 65, 65, 255));
                            if (isPc)
                                dl->AddTriangleFilled(
                                    ImVec2(winPos.x + 15.0f, ri.yMid - 4.0f),
                                    ImVec2(winPos.x + 15.0f, ri.yMid + 4.0f),
                                    ImVec2(winPos.x + 23.0f, ri.yMid),
                                    IM_COL32(250, 220, 60, 255));

                            ImGui::SetCursorPosX(ImGui::GetCursorPosX() + gutterW);
                            char lineBuf[128];
                            snprintf(lineBuf, sizeof(lineBuf), "%06o: %06o  %-6s %s##dis%zu",
                                     ri.addr, ri.words[0], ri.instr.c_str(), ri.args.c_str(), i);
                            if (isPc) ImGui::PushStyleColor(ImGuiCol_Text, ImVec4(1.0f, 0.95f, 0.45f, 1.0f));
                            if (ImGui::Selectable(lineBuf, isCur, ImGuiSelectableFlags_AllowDoubleClick)) {
                                ui.disasmCursor[t] = ri.addr;
                                ui.disasmFollowPc[t] = false;
                                if (ImGui::IsMouseDoubleClicked(0)) {
                                    if (ri.jumpDelta != 0) {
                                        uint16_t tgt = (uint16_t)(ri.addr + ri.jumpDelta * 2);
                                        ui.disasmAddr[t] = tgt;
                                        ui.disasmCursor[t] = tgt;
                                    } else {
                                        if (hasBp) core.RemoveBreakpoint(pt, ri.addr);
                                        else core.AddBreakpoint(pt, ri.addr);
                                    }
                                }
                            }
                            if (isPc) ImGui::PopStyleColor();
                        }

                        int arrowCol = 0;
                        for (size_t i = 0; i < rows.size(); i++) {
                            if (rows[i].jumpDelta == 0) continue;
                            uint16_t tgt = (uint16_t)(rows[i].addr + rows[i].jumpDelta * 2);
                            for (size_t j = 0; j < rows.size(); j++) {
                                if (rows[j].addr == tgt) {
                                    float x = winPos.x + 27.0f + (arrowCol % 3) * 3.0f;
                                    ImU32 col = (rows[i].instr == "BR" || rows[i].instr == "JMP" || rows[i].instr == "CALL")
                                                    ? IM_COL32(100, 210, 255, 220)
                                                    : IM_COL32(180, 180, 120, 200);
                                    dl->AddLine(ImVec2(x, rows[i].yMid), ImVec2(x, rows[j].yMid), col, 1.3f);
                                    dl->AddLine(ImVec2(x, rows[j].yMid), ImVec2(winPos.x + gutterW - 2.0f, rows[j].yMid), col, 1.3f);
                                    arrowCol++;
                                    break;
                                }
                            }
                        }

                        if (ImGui::IsWindowHovered() && ImGui::GetIO().MouseWheel != 0.0f) {
                            ui.disasmFollowPc[t] = false;
                            ui.disasmAddr[t] = (uint16_t)(ui.disasmAddr[t] + (ImGui::GetIO().MouseWheel > 0.0f ? -4 : 4));
                        }
                    }
                    ImGui::EndChild();

                    ImGui::SameLine();
                    if (ImGui::BeginChild("RegsPane", ImVec2(0, 0), true)) {
                        const char* names[8] = {"R0", "R1", "R2", "R3", "R4", "R5", "SP", "PC"};
                        for (int r = 0; r < 8; r++) {
                            uint16_t v = proc->GetReg(r);
                            bool chg = core.IsRegChanged(pt, r);
                            char bin[20]; PrintBinaryValue(bin, v);
                            if (chg) ImGui::PushStyleColor(ImGuiCol_Text, ImVec4(1.0f, 0.35f, 0.35f, 1.0f));
                            ImGui::Text("%s  %06o  %s", names[r], v, bin);
                            if (chg) ImGui::PopStyleColor();
                        }
                        uint16_t psw = proc->GetPSW();
                        bool pswChg = core.IsRegChanged(pt, 8);
                        char pbin[20]; PrintBinaryValue(pbin, psw);
                        if (pswChg) ImGui::PushStyleColor(ImGuiCol_Text, ImVec4(1.0f, 0.35f, 0.35f, 1.0f));
                        ImGui::Text("PS  %06o  %s", psw, pbin);
                        if (pswChg) ImGui::PopStyleColor();

                        ImGui::Separator();
                        ImGui::Text("Flags (click to toggle):");
                        struct Flg { const char* lbl; uint16_t mask; };
                        static const Flg flgs[] = {
                            {"H", PSW_HALT}, {"P", PSW_P}, {"T", PSW_T},
                            {"N", PSW_N}, {"Z", PSW_Z}, {"V", PSW_V}, {"C", PSW_C}
                        };
                        for (int fi = 0; fi < 7; fi++) {
                            if (fi > 0) ImGui::SameLine();
                            bool on = (psw & flgs[fi].mask) != 0;
                            if (on) ImGui::PushStyleColor(ImGuiCol_Button, ImVec4(0.25f, 0.55f, 0.25f, 1.0f));
                            if (ImGui::SmallButton(flgs[fi].lbl)) proc->SetPSW(psw ^ flgs[fi].mask);
                            if (on) ImGui::PopStyleColor();
                        }
                        ImGui::Separator();
                        ImGui::Text("Stopped:%d  Halt:%d  Frames:%llu",
                                    (int)proc->IsStopped(), (int)proc->IsHaltMode(),
                                    (unsigned long long)core.TotalFrames());
                    }
                    ImGui::EndChild();

                    ImGui::EndTabItem();
                }
            }
            ImGui::EndTabBar();
        }
    }
    ImGui::EndChild();

    // ---- Lower Split: Memory, Stack, Breakpoints, History, Devices, Console ----
    if (ImGui::BeginChild("LowerSplit", ImVec2(0, 0), true)) {
        if (ImGui::BeginTabBar("BottomTabs")) {
            if (ImGui::BeginTabItem("Memory")) {
                static const char* kSpaces[] = {"CPU", "PPU", "Plane0", "Plane1", "Plane2", "ROM", "Cart1", "Cart2"};
                ImGui::SetNextItemWidth(90);
                ImGui::Combo("##space", &ui.memTab, kSpaces, 8);
                ImGui::SameLine();
                ImGui::SetNextItemWidth(110);
                if (ImGui::InputTextWithHint("##mgoto", "Addr/Sym", ui.memGotoBuf, sizeof(ui.memGotoBuf),
                                             ImGuiInputTextFlags_EnterReturnsTrue)) {
                    uint16_t a = 0;
                    if (ParseValueOrSymbol(ui.memGotoBuf, &core.Symbols(), &a)) {
                        ui.memBase = a & ~15;
                        ui.memCursor = a & ~1;
                    }
                }
                ImGui::SameLine();
                if (ImGui::Button(ui.memHex ? "Hex" : "Oct")) ui.memHex = !ui.memHex;
                ImGui::SameLine();
                if (ImGui::Button(ui.memBytes ? "Bytes" : "Words")) ui.memBytes = !ui.memBytes;
                ImGui::SameLine();
                ImGui::SetNextItemWidth(120);
                if (ImGui::InputTextWithHint("##mfind", "Search...", ui.memSearchBuf, sizeof(ui.memSearchBuf),
                                             ImGuiInputTextFlags_EnterReturnsTrue) && ui.memSearchBuf[0]) {
                    MemSpace sp = (MemSpace)ui.memTab;
                    uint32_t limit = (sp == MemSpace::ROM) ? 32768u
                                   : (sp == MemSpace::Cart1 || sp == MemSpace::Cart2) ? 24576u
                                   : 65536u;
                    std::string pat = ui.memSearchBuf;
                    std::vector<uint8_t> needle(pat.begin(), pat.end());
                    uint32_t base = (uint32_t)ui.memCursor % limit;
                    for (uint32_t off = 1; off < limit; off++) {
                        uint32_t cand = (base + off) % limit;
                        if (cand + needle.size() > limit) continue;
                        bool m = true;
                        for (size_t j = 0; j < needle.size(); j++) {
                            if (core.ReadByte(sp, (uint16_t)(cand + j)) != needle[j]) { m = false; break; }
                        }
                        if (m) { ui.memCursor = (uint16_t)cand; ui.memBase = (uint16_t)(cand & ~15u); break; }
                    }
                }
                ImGui::SameLine();
                if (ImGui::SmallButton("-Pg")) ui.memBase = (uint16_t)(ui.memBase - 128);
                ImGui::SameLine();
                if (ImGui::SmallButton("+Pg")) ui.memBase = (uint16_t)(ui.memBase + 128);

                MemSpace sp = (MemSpace)ui.memTab;
                if (ImGui::BeginChild("MemGrid", ImVec2(0, -24), true)) {
                    for (int row = 0; row < 12; row++) {
                        uint16_t ra = (uint16_t)(ui.memBase + row * 16);
                        ImGui::Text(ui.memHex ? "%04X:" : "%06o:", ra);
                        std::string chars;
                        if (ui.memBytes) {
                            for (int c = 0; c < 16; c++) {
                                uint16_t ca = (uint16_t)(ra + c);
                                uint8_t b = core.ReadByte(sp, ca);
                                ImGui::SameLine();
                                char cell[16];
                                snprintf(cell, sizeof(cell), ui.memHex ? "%02X##m%u" : "%03o##m%u", b, (unsigned)ca);
                                if (ImGui::Selectable(cell, ca == ui.memCursor, 0, ImVec2(ui.memHex ? 20.0f : 26.0f, 0)))
                                    ui.memCursor = ca;
                                chars.push_back((b >= 32 && b < 127) ? (char)b : '.');
                            }
                        } else {
                            for (int c = 0; c < 16; c += 2) {
                                uint16_t ca = (uint16_t)(ra + c);
                                uint16_t w = core.ReadWord(sp, ca);
                                ImGui::SameLine();
                                char cell[24];
                                snprintf(cell, sizeof(cell), ui.memHex ? "%04X##w%u" : "%06o##w%u", w, (unsigned)ca);
                                if (ImGui::Selectable(cell, ca == ui.memCursor, 0, ImVec2(ui.memHex ? 36.0f : 50.0f, 0)))
                                    ui.memCursor = ca;
                                uint8_t lo = w & 0xFF, hi = w >> 8;
                                chars.push_back((lo >= 32 && lo < 127) ? (char)lo : '.');
                                chars.push_back((hi >= 32 && hi < 127) ? (char)hi : '.');
                            }
                        }
                        ImGui::SameLine();
                        ImGui::Text(" %s", chars.c_str());
                    }
                    if (ImGui::IsWindowHovered() && ImGui::GetIO().MouseWheel != 0.0f)
                        ui.memBase = (uint16_t)(ui.memBase + (ImGui::GetIO().MouseWheel > 0.0f ? -32 : 32));
                }
                ImGui::EndChild();

                std::string owner = core.DescribeAddressOwner(sp, ui.memCursor);
                std::string sym = (sp == MemSpace::CPU) ? core.Symbols().FormatAddr(ui.memCursor) : "";
                ImGui::Text("Cursor %06o ($%04X): %s%s%s",
                            ui.memCursor, ui.memCursor, owner.c_str(),
                            sym.empty() ? "" : "  |  ", sym.c_str());
                ImGui::EndTabItem();
            }

            if (ImGui::BeginTabItem("Stack")) {
                ProcTarget pt = core.ActiveProc();
                MemSpace sp = (pt == ProcTarget::CPU) ? MemSpace::CPU : MemSpace::PPU;
                uint16_t spReg = curProc->GetSP();
                for (int i = 0; i < 16; i++) {
                    uint16_t a = (uint16_t)(spReg + i * 2);
                    uint16_t w = core.ReadWord(sp, a);
                    std::string sym = (pt == ProcTarget::CPU) ? core.Symbols().FormatAddr(w) : "";
                    char lbl[96];
                    snprintf(lbl, sizeof(lbl), "%s%06o: %06o  %s##st%d",
                             i == 0 ? "SP-> " : "     ", a, w, sym.c_str(), i);
                    if (ImGui::Selectable(lbl, false, ImGuiSelectableFlags_AllowDoubleClick) &&
                        ImGui::IsMouseDoubleClicked(0)) {
                        ui.disasmFollowPc[pi] = false;
                        ui.disasmAddr[pi] = w & ~1;
                        ui.disasmCursor[pi] = w & ~1;
                    }
                }
                ImGui::EndTabItem();
            }

            if (ImGui::BeginTabItem("Breakpoints")) {
                ImGui::SetNextItemWidth(140);
                ImGui::InputTextWithHint("##bpadd", "BP Addr/Sym", ui.bpInputBuf, sizeof(ui.bpInputBuf));
                ImGui::SameLine();
                if (ImGui::Button("Add BP")) {
                    uint16_t a = 0;
                    if (ParseValueOrSymbol(ui.bpInputBuf, &core.Symbols(), &a))
                        core.AddBreakpoint(core.ActiveProc(), a);
                }
                ImGui::SameLine();
                if (ImGui::Button("Clear All BPs")) core.ClearAllBreakpoints();
                ImGui::SameLine();
                bool tb = core.TrapBreakEnabled();
                if (ImGui::Checkbox("Break on Trap 4", &tb)) core.SetTrapBreak(tb, 4);

                for (int t = 0; t < 2; t++) {
                    ProcTarget pt = (t == 0) ? ProcTarget::CPU : ProcTarget::PPU;
                    auto bps = core.Breakpoints(pt);
                    for (uint16_t a : bps) {
                        std::string instr, args; uint16_t w[3];
                        core.DisasmOne(pt, a, instr, args, w);
                        char lbl[128];
                        snprintf(lbl, sizeof(lbl), "%s %06o  %s %s##bp%d_%o",
                                 t == 0 ? "CPU" : "PPU", a, instr.c_str(), args.c_str(), t, a);
                        if (ImGui::Selectable(lbl, false, ImGuiSelectableFlags_AllowDoubleClick) &&
                            ImGui::IsMouseDoubleClicked(0)) {
                            core.SetActiveProc(pt);
                            ui.disasmFollowPc[t] = false;
                            ui.disasmAddr[t] = a;
                            ui.disasmCursor[t] = a;
                        }
                        ImGui::SameLine();
                        char del[32]; snprintf(del, sizeof(del), "X##d%d_%o", t, a);
                        if (ImGui::SmallButton(del)) core.RemoveBreakpoint(pt, a);
                    }
                }

                ImGui::Separator();
                ImGui::SetNextItemWidth(140);
                ImGui::InputTextWithHint("##wadd", "Watch Addr/Sym", ui.watchInputBuf, sizeof(ui.watchInputBuf));
                ImGui::SameLine();
                if (ImGui::Button("Add Watch")) {
                    uint16_t a = 0;
                    if (ParseValueOrSymbol(ui.watchInputBuf, &core.Symbols(), &a))
                        core.AddWatchpoint(core.ActiveProc() == ProcTarget::CPU ? MemSpace::CPU : MemSpace::PPU, a);
                }
                ImGui::SameLine();
                if (ImGui::Button("Clear Watches")) core.ClearWatchpoints();
                for (const auto& w : core.Watchpoints()) {
                    ImGui::Text("Watch #%d: %06o last=%06o", w.id, w.addr, w.lastVal);
                    ImGui::SameLine();
                    char del[32]; snprintf(del, sizeof(del), "X##w%d", w.id);
                    if (ImGui::SmallButton(del)) { core.RemoveWatchpoint(w.id); break; }
                }
                ImGui::EndTabItem();
            }

            if (ImGui::BeginTabItem("History")) {
                bool he = core.HistoryEnabled();
                if (ImGui::Checkbox("Record 256-entry CPU+PPU PC history", &he))
                    core.SetHistoryEnabled(he);
                ImGui::SameLine();
                if (ImGui::Button("Clear")) core.ClearHistory();
                auto hist = core.GetHistory(core.ActiveProc(), 256);
                if (ImGui::BeginChild("HistList", ImVec2(0, 0), true)) {
                    for (size_t i = 0; i < hist.size(); i++) {
                        const auto& h = hist[i];
                        std::string sym = (pi == 0) ? core.Symbols().FormatAddr(h.pc) : "";
                        char lbl[128];
                        snprintf(lbl, sizeof(lbl), "%3zu: %06o  op=%06o  SP=%06o  %s##h%zu",
                                 i, h.pc, h.opcode, h.sp, sym.c_str(), i);
                        if (ImGui::Selectable(lbl, false, ImGuiSelectableFlags_AllowDoubleClick) &&
                            ImGui::IsMouseDoubleClicked(0)) {
                            ui.disasmFollowPc[pi] = false;
                            ui.disasmAddr[pi] = h.pc;
                            ui.disasmCursor[pi] = h.pc;
                        }
                    }
                }
                ImGui::EndChild();
                ImGui::EndTabItem();
            }

            if (ImGui::BeginTabItem("Devices")) {
                auto cr = interp.ExecuteBatch("i\nchan\ntimer");
                ImGui::TextUnformatted(cr.output.c_str());
                ImGui::EndTabItem();
            }

            if (ImGui::BeginTabItem("Console")) {
                if (ImGui::BeginChild("ConOut", ImVec2(0, -28), true)) {
                    ImGui::TextUnformatted(ui.consoleLog.c_str());
                    if (ui.consoleScrollToBottom) {
                        ImGui::SetScrollHereY(1.0f);
                        ui.consoleScrollToBottom = false;
                    }
                }
                ImGui::EndChild();
                ImGui::SetNextItemWidth(-70);
                if (ImGui::InputTextWithHint("##conin", "Enter debugger command (h for help)...",
                                             ui.consoleInput, sizeof(ui.consoleInput),
                                             ImGuiInputTextFlags_EnterReturnsTrue)) {
                    if (ui.consoleInput[0]) {
                        ui.consoleLog += interp.Prompt() + ui.consoleInput + "\n";
                        auto cr = interp.ExecuteLine(ui.consoleInput);
                        if (!cr.output.empty()) ui.consoleLog += cr.output;
                        if (!cr.ok && !cr.error.empty()) ui.consoleLog += "error: " + cr.error + "\n";
                        constexpr size_t kMaxConsoleLog = 65536;
                        if (ui.consoleLog.size() > kMaxConsoleLog) {
                            size_t cut = ui.consoleLog.find('\n', ui.consoleLog.size() - kMaxConsoleLog);
                            if (cut != std::string::npos) ui.consoleLog.erase(0, cut + 1);
                            else ui.consoleLog.erase(0, ui.consoleLog.size() - kMaxConsoleLog);
                        }
                        ui.consoleScrollToBottom = true;
                        ui.consoleInput[0] = 0;
                        if (cr.shouldQuit && requestQuit) *requestQuit = true;
                    }
                }
                ImGui::SameLine();
                if (ImGui::Button("Clear##con")) ui.consoleLog.clear();
                ImGui::EndTabItem();
            }

            ImGui::EndTabBar();
        }
    }
    ImGui::EndChild();
}

void DrawVirtualKeyboardContents(UkncCore& core)
{
    const VirtualKeyDef* layout = GetVirtualKeyboardLayout();
    bool firstInRow = true;
    for (int i = 0; layout[i].label != nullptr; i++) {
        if (layout[i].width <= 0.0f) { firstInRow = true; continue; }
        if (!firstInRow) ImGui::SameLine(0.0f, 3.0f);
        firstInRow = false;
        char id[32];
        snprintf(id, sizeof(id), "%s##vk%d", layout[i].label, i);
        ImGui::Button(id, ImVec2(layout[i].width * 34.0f, 26.0f));
        if (ImGui::IsItemActivated()) core.KeyEvent(layout[i].scancode, true);
        if (ImGui::IsItemDeactivated()) core.KeyEvent(layout[i].scancode, false);
    }
}

static std::string SlotName(int kind, int slot)
{
    char b[32];
    snprintf(b, sizeof(b), "%s %d", kind == 0 ? "FDD" : (kind == 1 ? "HDD" : "Cart"), slot + 1);
    return b;
}

static std::string SlotPath(const UkncCore& core, int kind, int slot)
{
    if (kind == 0) return core.FloppyPath(slot);
    if (kind == 1) return core.HardPath(slot);
    return core.CartPath(slot);
}

static void SetSlotBuf(DebuggerUiState& ui, int kind, int slot, const std::string& path)
{
    char* dst = nullptr;
    size_t cap = 0;
    if (kind == 0 && slot >= 0 && slot < 4) {
        dst = ui.pathBuf[slot]; cap = sizeof(ui.pathBuf[slot]);
    } else if (kind == 1 && slot >= 0 && slot < 2) {
        dst = ui.hddBuf[slot]; cap = sizeof(ui.hddBuf[slot]);
    } else if (kind == 2 && slot >= 0 && slot < 2) {
        dst = ui.cartBuf[slot]; cap = sizeof(ui.cartBuf[slot]);
    }
    if (dst && cap) snprintf(dst, cap, "%s", path.c_str());
}

static bool AttachSlot(UkncCore& core, DebuggerUiState& ui, int kind, int slot, const std::string& path)
{
    if (path.empty()) {
        ui.pickerStatus = "Choose an image file or enter a path first";
        ui.drvStatus = ui.pickerStatus;
        return false;
    }
    bool ok = false;
    if (kind == 0) ok = core.AttachFloppy(slot, path);
    else if (kind == 1) ok = core.AttachHard(slot, path);
    else if (kind == 2) ok = core.AttachCart(slot, path);
    if (ok) {
        SetSlotBuf(ui, kind, slot, path);
        char b[640];
        snprintf(b, sizeof(b), "Attached %s to %s", path.c_str(),
                 SlotName(kind, slot).c_str());
        ui.drvStatus = b;
        ui.pickerStatus.clear();
        return true;
    }
    char b[640];
    snprintf(b, sizeof(b), "Cannot attach image: %s (%s)", path.c_str(),
             SlotName(kind, slot).c_str());
    ui.drvStatus = b;
    ui.pickerStatus = b;
    return false;
}

static void DetachSlot(UkncCore& core, DebuggerUiState& ui, int kind, int slot)
{
    std::string old = SlotPath(core, kind, slot);
    if (kind == 0) core.DetachFloppy(slot);
    else if (kind == 1) core.DetachHard(slot);
    else if (kind == 2) core.DetachCart(slot);
    SetSlotBuf(ui, kind, slot, "");
    char b[640];
    if (old.empty())
        snprintf(b, sizeof(b), "%s is already empty", SlotName(kind, slot).c_str());
    else
        snprintf(b, sizeof(b), "Ejected %s from %s", old.c_str(),
                 SlotName(kind, slot).c_str());
    ui.drvStatus = b;
    ui.pickerStatus = b;
}

static bool PathIsDir(const std::string& p)
{
    if (p.empty()) return false;
    struct stat st{};
    return stat(p.c_str(), &st) == 0 && S_ISDIR(st.st_mode);
}

static std::string PathRealDir(const std::string& p)
{
    char resolved[PATH_MAX];
    if (realpath(p.empty() ? "." : p.c_str(), resolved))
        return std::string(resolved);
    return p.empty() ? "." : p;
}

static std::string PathDirName(const std::string& p)
{
    std::string s = (p.empty() || p == ".") ? PathRealDir(".") : p;
    while (s.size() > 1 && s.back() == '/') s.pop_back();
    size_t slash = s.find_last_of('/');
    if (slash == std::string::npos) {
        std::string r = PathRealDir(s);
        if (r.find('/') == std::string::npos) return PathRealDir(".");
        return PathDirName(r);
    }
    if (slash == 0) return "/";
    return s.substr(0, slash);
}

static std::string PathJoin(const std::string& d, const std::string& n)
{
    if (d.empty() || d == ".") return n;
    if (d.back() == '/') return d + n;
    return d + "/" + n;
}

static bool LooksLikeImage(const std::string& name)
{
    size_t dot = name.find_last_of('.');
    if (dot == std::string::npos) return false;
    std::string ext = name.substr(dot + 1);
    for (char& c : ext) c = (char)std::tolower((unsigned char)c);
    return ext == "dsk" || ext == "rtd" || ext == "img" || ext == "hdd" ||
           ext == "bin" || ext == "rom" || ext == "cart";
}

static void RefreshImagePicker(DebuggerUiState& ui)
{
    ui.pickerEntries.clear();
    const std::string dir = ui.pickerDirBuf[0] ? ui.pickerDirBuf : ".";
    DIR* dp = opendir(dir.c_str());
    if (!dp) {
        ui.pickerStatus = "Cannot open folder: " + dir;
        return;
    }
    while (struct dirent* de = readdir(dp)) {
        const char* name = de->d_name;
        if (name[0] == '.') continue;
        std::string full = PathJoin(dir, name);
        bool isDir = PathIsDir(full);
        if (!isDir && ui.pickerImagesOnly && !LooksLikeImage(name)) continue;
        ui.pickerEntries.push_back({name, isDir});
    }
    closedir(dp);
    std::sort(ui.pickerEntries.begin(), ui.pickerEntries.end(),
              [](const DebuggerUiState::PickerEntry& a, const DebuggerUiState::PickerEntry& b) {
                  if (a.isDir != b.isDir) return a.isDir > b.isDir;
                  std::string al = a.name, bl = b.name;
                  for (char& c : al) c = (char)std::tolower((unsigned char)c);
                  for (char& c : bl) c = (char)std::tolower((unsigned char)c);
                  return al < bl;
              });
    if (ui.pickerEntries.size() > 2000)
        ui.pickerEntries.resize(2000);
}

static void OpenImagePicker(UkncCore& core, DebuggerUiState& ui, int kind, int slot)
{
    ui.pickerOpen = true;
    ui.pickerFocus = true;
    ui.pickerReturnDrives = false;
    ui.pickerKind = kind;
    ui.pickerSlot = slot;
    ui.pickerStatus.clear();
    std::string cur = SlotPath(core, kind, slot);
    snprintf(ui.pickerPath, sizeof(ui.pickerPath), "%s", cur.c_str());
    std::string dir = cur.empty() ? PathRealDir(".") : PathRealDir(PathDirName(cur));
    if (!PathIsDir(dir)) dir = PathRealDir(".");
    snprintf(ui.pickerDirBuf, sizeof(ui.pickerDirBuf), "%s", dir.c_str());
    ui.pickerNeedRescan = true;
}

static void DrawImagePicker(UkncCore& core, DebuggerUiState& ui)
{
    if (!ui.pickerOpen) return;
    if (ui.pickerNeedRescan) {
        ui.pickerNeedRescan = false;
        RefreshImagePicker(ui);
    }
    char title[160];
    snprintf(title, sizeof(title), "Attach image to %s###image_picker",
             SlotName(ui.pickerKind, ui.pickerSlot).c_str());
    ImGui::SetNextWindowSize(ImVec2(700, 480), ImGuiCond_Appearing);
    ImGui::SetNextWindowPos(ImGui::GetMainViewport()->GetCenter(),
                            ImGuiCond_Appearing, ImVec2(0.5f, 0.5f));
    if (ui.pickerFocus) ImGui::SetNextWindowFocus();
    if (ImGui::Begin(title, &ui.pickerOpen, ImGuiWindowFlags_NoCollapse)) {
        ImGui::TextUnformatted("Folder:");
        ImGui::SameLine();
        ImGui::SetNextItemWidth(-210);
        bool enterDir = ImGui::InputText("##pbar_dir", ui.pickerDirBuf,
                                         sizeof(ui.pickerDirBuf),
                                         ImGuiInputTextFlags_EnterReturnsTrue);
        ImGui::SameLine();
        if (ImGui::Button("Go") || enterDir) ui.pickerNeedRescan = true;
        ImGui::SameLine();
        if (ImGui::Button("Up")) {
            std::string up = PathDirName(ui.pickerDirBuf[0] ? ui.pickerDirBuf : ".");
            snprintf(ui.pickerDirBuf, sizeof(ui.pickerDirBuf), "%s", up.c_str());
            ui.pickerNeedRescan = true;
        }
        ImGui::SameLine();
        if (ImGui::Checkbox("Images only", &ui.pickerImagesOnly))
            ui.pickerNeedRescan = true;

        const std::string dir = ui.pickerDirBuf[0] ? ui.pickerDirBuf : ".";
        if (ImGui::BeginChild("##picker_list", ImVec2(0, -98), true)) {
            if (ui.pickerEntries.empty())
                ImGui::TextDisabled("(no matching entries)");
            for (const auto& e : ui.pickerEntries) {
                ImGui::PushID(e.name.c_str());
                std::string disp = e.name + (e.isDir ? "/" : "");
                std::string full = PathJoin(dir, e.name);
                bool selected = !e.isDir && strcmp(ui.pickerPath, full.c_str()) == 0;
                if (ImGui::Selectable(disp.c_str(), selected,
                                      ImGuiSelectableFlags_AllowDoubleClick)) {
                    if (e.isDir) {
                        snprintf(ui.pickerDirBuf, sizeof(ui.pickerDirBuf), "%s", full.c_str());
                        ui.pickerPath[0] = 0;
                        ui.pickerNeedRescan = true;
                    } else {
                        snprintf(ui.pickerPath, sizeof(ui.pickerPath), "%s", full.c_str());
                        if (ImGui::IsMouseDoubleClicked(0)) {
                            if (AttachSlot(core, ui, ui.pickerKind, ui.pickerSlot, full))
                                ui.pickerOpen = false;
                        }
                    }
                }
                ImGui::PopID();
                if (!ui.pickerOpen) break;
            }
        }
        ImGui::EndChild();

        ImGui::TextUnformatted("Image:");
        ImGui::SameLine();
        ImGui::SetNextItemWidth(-235);
        ImGuiInputTextFlags pflags = ImGuiInputTextFlags_EnterReturnsTrue;
        if (ui.pickerFocus) {
            ImGui::SetKeyboardFocusHere();
            pflags |= ImGuiInputTextFlags_AutoSelectAll;
        }
        bool enterPath = ImGui::InputText("##ppath", ui.pickerPath,
                                          sizeof(ui.pickerPath), pflags);
        ui.pickerFocus = false;
        ImGui::SameLine();
        if (ImGui::Button("Attach") || enterPath) {
            if (ui.pickerPath[0]) {
                if (AttachSlot(core, ui, ui.pickerKind, ui.pickerSlot, ui.pickerPath))
                    ui.pickerOpen = false;
            } else {
                ui.pickerStatus = "Choose an image file or enter a path first";
            }
        }
        ImGui::SameLine();
        if (ImGui::Button("Eject")) {
            if (!SlotPath(core, ui.pickerKind, ui.pickerSlot).empty())
                DetachSlot(core, ui, ui.pickerKind, ui.pickerSlot);
        }
        ImGui::SameLine();
        if (ImGui::Button("Cancel")) ui.pickerOpen = false;

        if (!ui.pickerStatus.empty()) {
            ImGui::PushStyleColor(ImGuiCol_Text, ImVec4(0.95f, 0.72f, 0.35f, 1.0f));
            ImGui::TextWrapped("%s", ui.pickerStatus.c_str());
            ImGui::PopStyleColor();
        } else {
            ImGui::TextDisabled("Double-click a file to attach immediately.");
        }
    }
    ImGui::End();
}

void DrawDrivesContents(UkncCore& core, DebuggerUiState& ui)
{
    if (!ui.drvPathsInit) {
        ui.drvPathsInit = true;
        for (int s = 0; s < 4; s++)
            snprintf(ui.pathBuf[s], sizeof(ui.pathBuf[s]), "%s", core.FloppyPath(s).c_str());
        for (int s = 0; s < 2; s++) {
            snprintf(ui.hddBuf[s], sizeof(ui.hddBuf[s]), "%s", core.HardPath(s).c_str());
            snprintf(ui.cartBuf[s], sizeof(ui.cartBuf[s]), "%s", core.CartPath(s).c_str());
        }
    }
    for (int s = 0; s < 4; s++) {
        ImGui::PushID(s);
        ImGui::Text("FDD %d:", s + 1); ImGui::SameLine();
        ImGui::SetNextItemWidth(260);
        ImGui::InputText("##fd", ui.pathBuf[s], sizeof(ui.pathBuf[s]));
        ImGui::SameLine();
        if (ImGui::Button("Browse")) {
            OpenImagePicker(core, ui, 0, s);
            ui.pickerReturnDrives = true;
        }
        ImGui::SameLine();
        if (ImGui::Button("Attach")) AttachSlot(core, ui, 0, s, ui.pathBuf[s]);
        ImGui::SameLine();
        if (ImGui::Button("Eject")) DetachSlot(core, ui, 0, s);
        ImGui::PopID();
    }
    ImGui::Separator();
    for (int s = 0; s < 2; s++) {
        ImGui::PushID(10 + s);
        ImGui::Text("HDD %d:", s + 1); ImGui::SameLine();
        ImGui::SetNextItemWidth(260);
        ImGui::InputText("##hd", ui.hddBuf[s], sizeof(ui.hddBuf[s]));
        ImGui::SameLine();
        if (ImGui::Button("Browse")) {
            OpenImagePicker(core, ui, 1, s);
            ui.pickerReturnDrives = true;
        }
        ImGui::SameLine();
        if (ImGui::Button("Attach")) AttachSlot(core, ui, 1, s, ui.hddBuf[s]);
        ImGui::SameLine();
        if (ImGui::Button("Eject")) DetachSlot(core, ui, 1, s);
        ImGui::PopID();
    }
    ImGui::Separator();
    for (int s = 0; s < 2; s++) {
        ImGui::PushID(20 + s);
        ImGui::Text("Cart %d:", s + 1); ImGui::SameLine();
        ImGui::SetNextItemWidth(252);
        ImGui::InputText("##ct", ui.cartBuf[s], sizeof(ui.cartBuf[s]));
        ImGui::SameLine();
        if (ImGui::Button("Browse")) {
            OpenImagePicker(core, ui, 2, s);
            ui.pickerReturnDrives = true;
        }
        ImGui::SameLine();
        if (ImGui::Button("Attach")) AttachSlot(core, ui, 2, s, ui.cartBuf[s]);
        ImGui::SameLine();
        if (ImGui::Button("Eject")) DetachSlot(core, ui, 2, s);
        ImGui::PopID();
    }
    ImGui::Separator();
    ImGui::Text("State:"); ImGui::SameLine();
    ImGui::SetNextItemWidth(315);
    ImGui::InputText("##st", ui.stateBuf, sizeof(ui.stateBuf));
    ImGui::SameLine();
    if (ImGui::Button("Save")) {
        ui.drvStatus = core.SaveState(ui.stateBuf) ? std::string("Saved state: ") + ui.stateBuf
                                                   : std::string("Cannot save state: ") + ui.stateBuf;
    }
    ImGui::SameLine();
    if (ImGui::Button("Load")) {
        ui.drvStatus = core.LoadState(ui.stateBuf) ? std::string("Loaded state: ") + ui.stateBuf
                                                   : std::string("Cannot load state: ") + ui.stateBuf;
    }

    ImGui::Text("Syms: "); ImGui::SameLine();
    ImGui::SetNextItemWidth(315);
    ImGui::InputText("##sy", ui.symBuf, sizeof(ui.symBuf));
    ImGui::SameLine();
    if (ImGui::Button("Load .lst")) {
        ui.drvStatus = core.Symbols().LoadMacro11List(ui.symBuf)
            ? std::string("Loaded symbols: ") + ui.symBuf
            : std::string("Cannot load symbols: ") + ui.symBuf;
    }
    if (!ui.drvStatus.empty())
        ImGui::TextWrapped("%s", ui.drvStatus.c_str());
}

void DrawDisplayListContents(UkncCore& core)
{
    auto dl = core.DecodeDisplayList(307);
    if (ImGui::BeginChild("DLList", ImVec2(0, 0), true)) {
        for (const auto& e : dl) {
            ImGui::Text("y=%3d  tag=%06o  bits=%06o  next=%06o  x%d  pal=%08X%s%s",
                        e.scanline, e.tagAddr, e.bitsAddr, e.nextWord, e.scale, e.palette,
                        e.hasPaletteTag ? " [PAL]" : "", e.hasParamsTag ? " [PAR]" : "");
        }
    }
    ImGui::EndChild();
}

void DrawDisassemblerWindowContents(UkncCore& core, DebuggerUiState& ui)
{
    CMotherboard* board = core.Board();
    ProcTarget pt = (ui.dwinProc == 0) ? ProcTarget::CPU : ProcTarget::PPU;
    MemSpace msp = (ui.dwinProc == 0) ? MemSpace::CPU : MemSpace::PPU;
    CProcessor* proc = (ui.dwinProc == 0) ? board->GetCPU() : board->GetPPU();
    CMemoryController* mctl = (ui.dwinProc == 0) ? board->GetCPUMemoryController()
                                                 : board->GetPPUMemoryController();

    auto jumpTo = [&](uint16_t target, bool pushHistory) {
        target &= ~1;
        if (pushHistory && target != ui.dwinCursor) {
            ui.dwinBackStack.push_back(ui.dwinCursor);
            if (ui.dwinBackStack.size() > 64) ui.dwinBackStack.erase(ui.dwinBackStack.begin());
            ui.dwinFwdStack.clear();
        }
        ui.dwinFollowPc = false;
        ui.dwinTop = target;
        ui.dwinCursor = target;
        ui.dwinEditLoadedAddr = 0177777;
    };

    // ---- Top toolbar ----------------------------------------------------
    if (ImGui::RadioButton("CPU", &ui.dwinProc, 0)) { ui.dwinEditLoadedAddr = 0177777; }
    ImGui::SameLine();
    if (ImGui::RadioButton("PPU", &ui.dwinProc, 1)) { ui.dwinEditLoadedAddr = 0177777; }
    ImGui::SameLine();
    ImGui::BeginDisabled(ui.dwinBackStack.empty());
    if (ImGui::Button("< Back")) {
        uint16_t prev = ui.dwinBackStack.back(); ui.dwinBackStack.pop_back();
        ui.dwinFwdStack.push_back(ui.dwinCursor);
        jumpTo(prev, false);
    }
    ImGui::EndDisabled();
    ImGui::SameLine();
    ImGui::BeginDisabled(ui.dwinFwdStack.empty());
    if (ImGui::Button("Fwd >")) {
        uint16_t nxt = ui.dwinFwdStack.back(); ui.dwinFwdStack.pop_back();
        ui.dwinBackStack.push_back(ui.dwinCursor);
        jumpTo(nxt, false);
    }
    ImGui::EndDisabled();
    ImGui::SameLine();
    ImGui::Checkbox("Follow PC", &ui.dwinFollowPc);
    ImGui::SameLine();
    if (ImGui::Button("* PC")) jumpTo(proc->GetPC(), true);
    ImGui::SameLine();
    ImGui::SetNextItemWidth(145);
    if (ImGui::InputTextWithHint("##dgoto", "Addr / Symbol", ui.dwinGoto, sizeof(ui.dwinGoto),
                                 ImGuiInputTextFlags_EnterReturnsTrue)) {
        uint16_t a = 0;
        if (ParseValueOrSymbol(ui.dwinGoto, &core.Symbols(), &a)) jumpTo(a, true);
        else ui.dwinStatus = std::string("Unknown address/symbol: ") + ui.dwinGoto;
    }
    ImGui::SameLine();
    ImGui::BeginDisabled(ui.dwinUndoStack.empty());
    if (ImGui::Button("Undo Patch")) {
        PatchUndo u = ui.dwinUndoStack.back();
        ui.dwinUndoStack.pop_back();
        for (int i = 0; i < u.count; i++)
            core.WriteWord(u.space, (uint16_t)(u.addr + i * 2), u.oldWords[i], false);
        ui.dwinEditLoadedAddr = 0177777;
        char b[64]; snprintf(b, sizeof(b), "Reverted %d word(s) at %06o", u.count, u.addr);
        ui.dwinStatus = b;
    }
    ImGui::EndDisabled();
    ImGui::SameLine();
    if (ImGui::Button("-Pg")) { ui.dwinFollowPc = false; ui.dwinTop = (uint16_t)(ui.dwinTop - 040); }
    ImGui::SameLine();
    if (ImGui::Button("+Pg")) { ui.dwinFollowPc = false; ui.dwinTop = (uint16_t)(ui.dwinTop + 040); }

    if (ui.dwinFollowPc) {
        ui.dwinTop = proc->GetPC();
        ui.dwinCursor = proc->GetPC();
    }

    // ---- Live operand / branch hint for current PC (emubase Disasm_GetHint) ----
    {
        uint16_t pc = proc->GetPC();
        uint16_t pcWords[3] = {
            core.ReadWord(msp, pc),
            core.ReadWord(msp, (uint16_t)(pc + 2)),
            core.ReadWord(msp, (uint16_t)(pc + 4))
        };
        DisasmHint hint{};
        Disasm_GetHint(pcWords, proc, mctl, &hint);
        std::string htxt;
        for (int i = 0; i < hint.count; i++) {
            if (i > 0) htxt += "  |  ";
            htxt += hint.lines[i];
        }
        ImGui::TextColored(ImVec4(0.65f, 0.90f, 0.70f, 1.0f),
                           "%s PC=%06o  %s%s",
                           ui.dwinProc == 0 ? "CPU" : "PPU", pc,
                           htxt.empty() ? "(no live hint)" : htxt.c_str(),
                           hint.isJump ? (hint.jumpPredict ? "  [WILL JUMP]" : "  [NO JUMP]") : "");
    }

    ImGui::Separator();

    // ---- Main Disassembly Listing ---------------------------------------
    float bottomH = 215.0f;
    float listH = std::max(140.0f, ImGui::GetContentRegionAvail().y - bottomH);
    uint16_t selWords[3] = {};
    uint16_t selLen = 1;
    std::string selInstr, selArgs;

    if (ImGui::BeginChild("DisasmMainList", ImVec2(0, listH), true)) {
        uint16_t pc = proc->GetPC();
        uint16_t a = ui.dwinTop & ~1;
        struct Row {
            uint16_t addr;
            uint16_t words[3];
            uint16_t len;
            int jumpDelta;
            std::string instr, args, sym, comment;
            float yMid;
        };
        std::vector<Row> rows;
        rows.reserve(30);
        for (int r = 0; r < 30; r++) {
            Row ri;
            ri.addr = a;
            ri.len = core.DisasmOne(pt, a, ri.instr, ri.args, ri.words, &ri.jumpDelta);
            if (ui.dwinProc == 0) ri.sym = core.Symbols().ExactName(a);
            if (ri.jumpDelta != 0) {
                uint16_t tgt = (uint16_t)(a + ri.jumpDelta * 2);
                std::string ts = (ui.dwinProc == 0) ? core.Symbols().FormatAddr(tgt, 040) : "";
                if (!ts.empty()) ri.comment = "; -> " + ts;
            }
            rows.push_back(ri);
            a = (uint16_t)(a + ri.len * 2);
        }

        ImDrawList* dl = ImGui::GetWindowDrawList();
        ImVec2 winPos = ImGui::GetCursorScreenPos();
        float gutterW = 42.0f;

        for (size_t i = 0; i < rows.size(); i++) {
            auto& ri = rows[i];
            if (!ri.sym.empty()) {
                ImGui::SetCursorPosX(ImGui::GetCursorPosX() + gutterW);
                ImGui::TextColored(ImVec4(0.45f, 0.85f, 1.0f, 1.0f), "%s:", ri.sym.c_str());
            }
            ImVec2 rowStart = ImGui::GetCursorScreenPos();
            float lineH = ImGui::GetTextLineHeight();
            ri.yMid = rowStart.y + lineH * 0.5f;

            bool inRegion = (ri.addr >= ui.dwinRegionStart && ri.addr < ui.dwinRegionEnd);
            if (inRegion) {
                dl->AddRectFilled(ImVec2(winPos.x, rowStart.y),
                                  ImVec2(winPos.x + 3.0f, rowStart.y + lineH),
                                  IM_COL32(70, 165, 255, 255));
            }
            if (core.HasBreakpoint(pt, ri.addr)) {
                dl->AddCircleFilled(ImVec2(winPos.x + 11.0f, ri.yMid), 4.5f, IM_COL32(235, 65, 65, 255));
            }
            if (ri.addr == pc) {
                dl->AddTriangleFilled(
                    ImVec2(winPos.x + 18.0f, ri.yMid - 4.0f),
                    ImVec2(winPos.x + 18.0f, ri.yMid + 4.0f),
                    ImVec2(winPos.x + 26.0f, ri.yMid),
                    IM_COL32(250, 220, 60, 255));
            }

            char wcol[32];
            if (ri.len == 1)      snprintf(wcol, sizeof(wcol), "%06o              ", ri.words[0]);
            else if (ri.len == 2) snprintf(wcol, sizeof(wcol), "%06o %06o       ", ri.words[0], ri.words[1]);
            else                  snprintf(wcol, sizeof(wcol), "%06o %06o %06o", ri.words[0], ri.words[1], ri.words[2]);

            char lineBuf[192];
            snprintf(lineBuf, sizeof(lineBuf), "%06o: %s  %-7s %-22s %s##dw%zu",
                     ri.addr, wcol, ri.instr.c_str(), ri.args.c_str(), ri.comment.c_str(), i);

            ImGui::SetCursorPosX(ImGui::GetCursorPosX() + gutterW);
            bool isCur = (ri.addr == ui.dwinCursor);
            if (ri.addr == pc) ImGui::PushStyleColor(ImGuiCol_Text, ImVec4(1.0f, 0.95f, 0.45f, 1.0f));
            if (ImGui::Selectable(lineBuf, isCur, ImGuiSelectableFlags_AllowDoubleClick)) {
                ui.dwinCursor = ri.addr;
                ui.dwinFollowPc = false;
                if (ImGui::IsMouseDoubleClicked(0) && ri.jumpDelta != 0) {
                    jumpTo((uint16_t)(ri.addr + ri.jumpDelta * 2), true);
                }
            }
            if (ri.addr == pc) ImGui::PopStyleColor();
        }

        // Left-gutter jump arrows
        int arrowCol = 0;
        for (size_t i = 0; i < rows.size(); i++) {
            if (rows[i].jumpDelta == 0) continue;
            uint16_t tgt = (uint16_t)(rows[i].addr + rows[i].jumpDelta * 2);
            for (size_t j = 0; j < rows.size(); j++) {
                if (rows[j].addr == tgt) {
                    float x = winPos.x + 30.0f + (arrowCol % 3) * 3.5f;
                    ImU32 col = (rows[i].instr == "BR" || rows[i].instr == "JMP" || rows[i].instr == "CALL")
                                    ? IM_COL32(100, 210, 255, 230)
                                    : IM_COL32(190, 190, 110, 210);
                    dl->AddLine(ImVec2(x, rows[i].yMid), ImVec2(x, rows[j].yMid), col, 1.3f);
                    dl->AddLine(ImVec2(x, rows[j].yMid), ImVec2(winPos.x + gutterW - 2.0f, rows[j].yMid), col, 1.3f);
                    arrowCol++;
                    break;
                }
            }
        }

        if (ImGui::IsWindowHovered() && ImGui::GetIO().MouseWheel != 0.0f) {
            ui.dwinFollowPc = false;
            ui.dwinTop = (uint16_t)(ui.dwinTop + (ImGui::GetIO().MouseWheel > 0.0f ? -4 : 4));
        }
    }
    ImGui::EndChild();

    // Load currently selected instruction into editor buffers on cursor change
    selLen = core.DisasmOne(pt, ui.dwinCursor, selInstr, selArgs, selWords);
    if (ui.dwinEditLoadedAddr != ui.dwinCursor) {
        ui.dwinEditLoadedAddr = ui.dwinCursor;
        snprintf(ui.dwinAsmEdit, sizeof(ui.dwinAsmEdit), "%s%s%s",
                 selInstr.c_str(), selArgs.empty() ? "" : " ", selArgs.c_str());
        for (int k = 0; k < 3; k++)
            snprintf(ui.dwinWordEdit[k], sizeof(ui.dwinWordEdit[k]), "%06o", selWords[k]);
    }

    // ---- Bottom Split: Left = Instruction & Operand Patcher, Right = Region Export ----
    float leftW = ImGui::GetContentRegionAvail().x * 0.56f;
    if (ImGui::BeginChild("PatchPane", ImVec2(leftW, 0), true)) {
        ImGui::Text("Patch %s @ %06o (current: %u word%s):",
                    ui.dwinProc == 0 ? "CPU" : "PPU", ui.dwinCursor,
                    selLen, selLen == 1 ? "" : "s");

        // 1. Inline KM1801VM2 / PDP-11 Assembler
        AsmResult preview = AssemblePdp11(ui.dwinAsmEdit, ui.dwinCursor, &core.Symbols());
        ImGui::SetNextItemWidth(-125);
        bool enterAsm = ImGui::InputTextWithHint("##asmed", "MOV #10, R0", ui.dwinAsmEdit,
                                                 sizeof(ui.dwinAsmEdit),
                                                 ImGuiInputTextFlags_EnterReturnsTrue);
        ImGui::SameLine();
        bool clickAsm = ImGui::Button("Assemble & Patch", ImVec2(118, 0));

        if (preview.ok) {
            char pbuf[96];
            if (preview.wordCount == 1)      snprintf(pbuf, sizeof(pbuf), "Preview (1w): %06o", preview.words[0]);
            else if (preview.wordCount == 2) snprintf(pbuf, sizeof(pbuf), "Preview (2w): %06o %06o", preview.words[0], preview.words[1]);
            else                             snprintf(pbuf, sizeof(pbuf), "Preview (3w): %06o %06o %06o", preview.words[0], preview.words[1], preview.words[2]);
            ImGui::TextColored(ImVec4(0.45f, 0.95f, 0.55f, 1.0f), "%s%s", pbuf,
                               (preview.wordCount > (int)selLen) ? "  [OVERWRITES NEXT INSTR!]" : "");
        } else {
            ImGui::TextColored(ImVec4(1.0f, 0.45f, 0.45f, 1.0f), "Syntax: %s", preview.error.c_str());
        }
        ImGui::Checkbox("NOP-pad leftover words if shorter", &ui.dwinNopPad);

        if ((enterAsm || clickAsm) && preview.ok) {
            int writeCnt = preview.wordCount;
            if (ui.dwinNopPad && writeCnt < (int)selLen) writeCnt = (int)selLen;
            PatchUndo undo;
            undo.space = msp;
            undo.addr = ui.dwinCursor;
            undo.count = writeCnt;
            bool ok = true;
            int written = 0;
            for (int i = 0; i < writeCnt; i++) {
                uint16_t a = (uint16_t)(ui.dwinCursor + i * 2);
                undo.oldWords[i] = core.ReadWord(msp, a);
                uint16_t w = (i < preview.wordCount) ? preview.words[i] : PI_NOP;
                if (!core.WriteWord(msp, a, w, false)) { ok = false; break; }
                written++;
            }
            if (ok) {
                ui.dwinUndoStack.push_back(undo);
                ui.dwinEditLoadedAddr = 0177777;
                char b[96];
                snprintf(b, sizeof(b), "Patched %d word(s) at %06o", writeCnt, ui.dwinCursor);
                ui.dwinStatus = b;
            } else {
                for (int i = 0; i < written; i++)
                    core.WriteWord(msp, (uint16_t)(ui.dwinCursor + i * 2), undo.oldWords[i], false);
                ui.dwinStatus = "Write failed (read-only ROM or I/O space)";
            }
        }

        ImGui::Separator();

        // 2. Direct Opcode / Operand Word Editor (edit immediate/displacement words directly!)
        ImGui::Text("Direct words (octal / $hex / _dec / SYM):");
        for (int k = 0; k < (int)selLen; k++) {
            if (k > 0) ImGui::SameLine();
            ImGui::PushID(k);
            ImGui::Text(k == 0 ? "Op:" : (k == 1 ? "W1:" : "W2:"));
            ImGui::SameLine();
            ImGui::SetNextItemWidth(72);
            ImGui::InputText("##w", ui.dwinWordEdit[k], sizeof(ui.dwinWordEdit[k]));
            ImGui::PopID();
        }
        ImGui::SameLine();
        if (ImGui::Button("Write Words")) {
            uint16_t newW[3] = {};
            bool parsed = true;
            for (int k = 0; k < (int)selLen; k++) {
                if (!ParseValueOrSymbol(ui.dwinWordEdit[k], &core.Symbols(), &newW[k])) {
                    ui.dwinStatus = std::string("Bad word value: ") + ui.dwinWordEdit[k];
                    parsed = false;
                    break;
                }
            }
            if (parsed) {
                PatchUndo undo;
                undo.space = msp;
                undo.addr = ui.dwinCursor;
                undo.count = (int)selLen;
                bool ok = true;
                int written = 0;
                for (int k = 0; k < (int)selLen; k++) {
                    uint16_t a = (uint16_t)(ui.dwinCursor + k * 2);
                    undo.oldWords[k] = core.ReadWord(msp, a);
                    if (!core.WriteWord(msp, a, newW[k], false)) { ok = false; break; }
                    written++;
                }
                if (ok) {
                    ui.dwinUndoStack.push_back(undo);
                    ui.dwinEditLoadedAddr = 0177777;
                    char b[64]; snprintf(b, sizeof(b), "Wrote %u word(s) at %06o", selLen, ui.dwinCursor);
                    ui.dwinStatus = b;
                } else {
                    for (int k = 0; k < written; k++)
                        core.WriteWord(msp, (uint16_t)(ui.dwinCursor + k * 2), undo.oldWords[k], false);
                    ui.dwinStatus = "Write failed (read-only ROM or I/O space)";
                }
            }
        }
        if (!ui.dwinStatus.empty()) {
            ImGui::TextColored(ImVec4(0.85f, 0.85f, 0.55f, 1.0f), "%s", ui.dwinStatus.c_str());
        }
    }
    ImGui::EndChild();

    ImGui::SameLine();
    if (ImGui::BeginChild("ExportPane", ImVec2(0, 0), true)) {
        ImGui::Text("Export Region of Interest:");
        ImGui::Text("Start:"); ImGui::SameLine();
        ImGui::SetNextItemWidth(92);
        if (ImGui::InputText("##rstart", ui.dwinStartBuf, sizeof(ui.dwinStartBuf))) {
            uint16_t a = 0;
            if (ParseValueOrSymbol(ui.dwinStartBuf, &core.Symbols(), &a)) ui.dwinRegionStart = a & ~1;
        }
        ImGui::SameLine();
        if (ImGui::SmallButton("= Cursor##ms")) {
            ui.dwinRegionStart = ui.dwinCursor;
            snprintf(ui.dwinStartBuf, sizeof(ui.dwinStartBuf), "%06o", ui.dwinRegionStart);
        }

        ImGui::Text("End:  "); ImGui::SameLine();
        ImGui::SetNextItemWidth(92);
        if (ImGui::InputText("##rend", ui.dwinEndBuf, sizeof(ui.dwinEndBuf))) {
            uint16_t a = 0;
            if (ParseValueOrSymbol(ui.dwinEndBuf, &core.Symbols(), &a)) ui.dwinRegionEnd = a & ~1;
        }
        ImGui::SameLine();
        if (ImGui::SmallButton("= After Cursor##me")) {
            ui.dwinRegionEnd = (uint16_t)(ui.dwinCursor + selLen * 2);
            snprintf(ui.dwinEndBuf, sizeof(ui.dwinEndBuf), "%06o", ui.dwinRegionEnd);
        }

        ImGui::RadioButton("MACRO-11 (.mac)", &ui.dwinExportFmt, 1);
        ImGui::SameLine();
        ImGui::RadioButton("Listing (.lst)", &ui.dwinExportFmt, 0);

        ImGui::Text("File:"); ImGui::SameLine();
        ImGui::SetNextItemWidth(-1);
        ImGui::InputText("##expath", ui.dwinExportPath, sizeof(ui.dwinExportPath));

        if (ImGui::Button("Export Region to File", ImVec2(-1, 0))) {
            uint16_t sa = ui.dwinRegionStart, ea = ui.dwinRegionEnd;
            ParseValueOrSymbol(ui.dwinStartBuf, &core.Symbols(), &sa);
            ParseValueOrSymbol(ui.dwinEndBuf, &core.Symbols(), &ea);
            ui.dwinRegionStart = sa & ~1;
            ui.dwinRegionEnd = ea & ~1;
            DisasmExportFormat fmt = (ui.dwinExportFmt == 1) ? DisasmExportFormat::Macro11 : DisasmExportFormat::Listing;
            std::string err;
            if (ExportDisasmRegionFile(core, pt, ui.dwinRegionStart, ui.dwinRegionEnd, fmt, ui.dwinExportPath, &err)) {
                char b[160];
                snprintf(b, sizeof(b), "Exported %06o..%06o -> %s",
                         ui.dwinRegionStart, ui.dwinRegionEnd, ui.dwinExportPath);
                ui.dwinStatus = b;
            } else {
                ui.dwinStatus = err;
            }
        }
    }
    ImGui::EndChild();
}

#endif // UKNC_HAS_IMGUI

void RunAutobootFloppy(UkncCore& core)
{
    bool prevBp = core.BreakpointsActive();
    bool prevSnd = core.SoundEnabled();
    core.SetBreakpointsActive(false);
    core.SetSoundEnabled(false);
    core.Reset();
    core.RunFrames(900);
    core.PressKey(0030, 5, 3); // '1' (floppy)
    core.RunFrames(30);
    core.PressKey(0153, 5, 3); // ENTER
    core.SetSoundEnabled(prevSnd);
    core.SetBreakpointsActive(prevBp);
}

} // namespace

int RunGuiSdl(UkncCore& core, CommandInterpreter& interp, ControlSocketServer& sock, const GuiOptions& opt)
{
    SdlApi sdl;
    if (!sdl.Load()) {
        fprintf(stderr, "error: cannot load libSDL2-2.0.so.0 for --gui mode\n");
        return 1;
    }
    if (sdl.Init(kSDL_INIT_VIDEO) != 0) {
        fprintf(stderr, "SDL_Init failed: %s\n", sdl.GetError());
        sdl.Unload();
        return 1;
    }

    bool showMenus = opt.showMenus;
    bool sharpFilter = opt.sharpFilter;
    bool stepSnap = true;
    int winW = std::max(320, opt.winW);
    int winH = std::max(240, opt.winH);
    if (showMenus) winH += 22;

    SDL_Window* mainWin = sdl.CreateWindow("UKNC-EMU (MS-0511)",
        kSDL_WINDOWPOS_CENTERED, kSDL_WINDOWPOS_CENTERED,
        winW, winH, kSDL_WINDOW_RESIZABLE);
    if (!mainWin) {
        fprintf(stderr, "SDL_CreateWindow failed: %s\n", sdl.GetError());
        sdl.Quit(); sdl.Unload();
        return 1;
    }
    uint32_t mainWinId = sdl.GetWindowID(mainWin);

    SDL_Renderer* mainRen = sdl.CreateRenderer(mainWin, -1,
        kSDL_RENDERER_ACCELERATED | kSDL_RENDERER_TARGETTEXTURE);
    if (!mainRen) mainRen = sdl.CreateRenderer(mainWin, -1, kSDL_RENDERER_TARGETTEXTURE);
    if (!mainRen) mainRen = sdl.CreateRenderer(mainWin, -1, 0);
    if (!mainRen) {
        fprintf(stderr, "SDL_CreateRenderer failed: %s\n", sdl.GetError());
        sdl.DestroyWindow(mainWin); sdl.Quit(); sdl.Unload();
        return 1;
    }

    // Source 640x288 texture uses nearest-neighbor for crisp 3x5 integer upscale
    sdl.SetHint("SDL_RENDER_SCALE_QUALITY", "0");
    SDL_Texture* screenTex = sdl.CreateTexture(mainRen, kSDL_PIXELFORMAT_ARGB8888,
        kSDL_TEXTUREACCESS_STREAMING, UKNC_SCREEN_WIDTH, UKNC_SCREEN_HEIGHT);
    if (!screenTex) {
        fprintf(stderr, "SDL_CreateTexture failed: %s\n", sdl.GetError());
        sdl.DestroyRenderer(mainRen); sdl.DestroyWindow(mainWin); sdl.Quit(); sdl.Unload();
        return 1;
    }
    if (sdl.SetTextureScaleMode)
        sdl.SetTextureScaleMode(screenTex, kSDL_SCALEMODE_NEAREST);

    // Intermediate 1920x1440 (3x5 exact) render target for 2-pass sharp bilinear
    sdl.SetHint("SDL_RENDER_SCALE_QUALITY", "1");
    SDL_Texture* sharpTex = sdl.CreateTexture(mainRen, kSDL_PIXELFORMAT_ARGB8888,
        kSDL_TEXTUREACCESS_TARGET, kSharpW, kSharpH);
    if (sharpTex && sdl.SetTextureScaleMode)
        sdl.SetTextureScaleMode(sharpTex, kSDL_SCALEMODE_LINEAR);
    sdl.SetHint("SDL_RENDER_SCALE_QUALITY", "0");

    auto setDisplaySize = [&](int w, int h) {
        sdl.SetWindowSize(mainWin, w, h + (showMenus ? 22 : 0));
    };
    auto toggleMenus = [&]() {
        int cw = 0, ch = 0;
        sdl.GetWindowSize(mainWin, &cw, &ch);
        showMenus = !showMenus;
        int nh = ch + (showMenus ? 22 : -22);
        if (nh >= 240) sdl.SetWindowSize(mainWin, cw, nh);
    };

    // Optional SDL2 audio queue (DC-blocked 50 Hz with 3-frame cushion)
    uint32_t audioDev = 0;
    std::vector<int16_t> audioBuf;
    audioBuf.reserve(SAMPLERATE / FRAMERATE * 2);
    int audioDc = 0;
    bool audioHookBound = false;
    auto bindAudioHook = [&](bool bind) {
        if (!audioDev || bind == audioHookBound) return;
        audioHookBound = bind;
        if (bind) {
            core.SetAudioHook([&](uint16_t l, uint16_t r) {
                if (!core.IsRunning()) return;
                int raw = (int)((l >> 1) + (r >> 1));
                audioDc += (raw - audioDc) >> 12;
                int v = raw - audioDc;
                if (v > 32767) v = 32767;
                else if (v < -32768) v = -32768;
                audioBuf.push_back((int16_t)v);
            });
        } else {
            core.SetAudioHook(nullptr);
        }
    };
    if (!opt.noSound && sdl.InitSubSystem(kSDL_INIT_AUDIO) == 0) {
        SDL_AudioSpec want{}, got{};
        want.freq = SAMPLERATE;
        want.format = kSDL_AUDIO_S16LSB;
        want.channels = 1;
        want.samples = 512;
        audioDev = sdl.OpenAudioDevice(nullptr, 0, &want, &got, 0);
        if (audioDev) bindAudioHook(true);
    }

#ifdef UKNC_HAS_IMGUI
    IMGUI_CHECKVERSION();
    ImGuiContext* mainCtx = ImGui::CreateContext();
    ImGui::SetCurrentContext(mainCtx);
    ImGuiIO& mainIo = ImGui::GetIO();
    mainIo.IniFilename = nullptr;
    mainIo.BackendFlags |= ImGuiBackendFlags_RendererHasTextures;
    ImGui::StyleColorsDark();

    DebuggerUiState ui;
    ui.wantDebugger = opt.openDebugger;
    ui.wantDisasm = opt.openDisasm;
    ui.prevDebuggerOpen = false;
    StandaloneWindow dbgWin, disWin, kbdWin, drvWin, dlistWin;
    sdl.StartTextInput();
#endif

    if (opt.autoboot && !opt.startStopped) {
        RunAutobootFloppy(core);
        audioBuf.clear();
    }

    core.SetRunning(!opt.startStopped);
    core.SetBreakpointsActive(true);

    bool prevRunning = core.IsRunning();
    bool prevMouseEn = core.MouseEnabled();
    bool mouseCaptured = false;
    bool mouseBtnL = false;
    bool mouseBtnR = false;
    SDL_Rect screenDst{0, showMenus ? 22 : 0, winW, std::max(1, winH - (showMenus ? 22 : 0))};

    auto updateWindowTitle = [&]() {
        if (!core.IsRunning()) {
            sdl.SetWindowTitle(mainWin, "UKNC-EMU (MS-0511) [PAUSED - F12/F9 to resume]");
        } else if (mouseCaptured) {
            sdl.SetWindowTitle(mainWin, "UKNC-EMU (MS-0511) [MOUSE CAPTURED - Middle-Click / Alt+G to release]");
        } else if (core.MouseEnabled()) {
            sdl.SetWindowTitle(mainWin, "UKNC-EMU (MS-0511) [Mouse ON (177400) - click screen to capture]");
        } else {
            sdl.SetWindowTitle(mainWin, "UKNC-EMU (MS-0511)");
        }
    };
    auto setMouseCapture = [&](bool cap) {
        if (cap && (!core.MouseEnabled() || !core.IsRunning())) cap = false;
        if (cap == mouseCaptured) return;
        mouseCaptured = cap;
        if (sdl.SetRelativeMouseMode)
            sdl.SetRelativeMouseMode(cap ? 1 : 0);
        if (!cap && (mouseBtnL || mouseBtnR)) {
            mouseBtnL = mouseBtnR = false;
            core.MouseMove(0, 0, false, false);
        }
        updateWindowTitle();
    };
    updateWindowTitle();

    std::vector<uint32_t> fb((size_t)UKNC_SCREEN_WIDTH * UKNC_SCREEN_HEIGHT, 0);
    bool quit = false;
    bool audioStarted = false;
    bool pickerWasOpen = false;
    uint32_t nextFrameMs = sdl.GetTicks();

    while (!quit && !StopRequested()) {
        uint32_t nowMs = sdl.GetTicks();

        if (sock.Active() && sock.Poll(interp, core, 0)) {
            quit = true;
            break;
        }

#ifdef UKNC_HAS_IMGUI
        // Open/close standalone OS tool windows according to desired flags
        int mx = 100, my = 100, mw = winW, mh = winH;
        sdl.GetWindowPosition(mainWin, &mx, &my);
        sdl.GetWindowSize(mainWin, &mw, &mh);

        if (ui.wantDebugger && !dbgWin.IsOpen())
            dbgWin.Open(sdl, "UKNC Debugger (CPU + PPU)", mx + mw + 12, my, 960, 640);
        else if (!ui.wantDebugger && dbgWin.IsOpen())
            dbgWin.Close(sdl);

        if (ui.wantDisasm && !disWin.IsOpen())
            disWin.Open(sdl, "UKNC Disassembler & Patcher (KM1801VM2)", mx + mw + 24, my + 24, 920, 660);
        else if (!ui.wantDisasm && disWin.IsOpen())
            disWin.Close(sdl);

        if (ui.wantKeyboard && !kbdWin.IsOpen())
            kbdWin.Open(sdl, "Virtual UKNC (MS-0511) Keyboard", mx, my + mh + 36, 740, 210);
        else if (!ui.wantKeyboard && kbdWin.IsOpen())
            kbdWin.Close(sdl);

        if (ui.wantDrives && !drvWin.IsOpen())
            drvWin.Open(sdl, "UKNC Drives, Cartridges & State", mx + 40, my + 40, 620, 420);
        else if (!ui.wantDrives && drvWin.IsOpen())
            drvWin.Close(sdl);

        // Image picker lives in the main window's ImGui overlay so it can never
        // end up hidden behind the main window or a standalone tool window.
        if (ui.pickerOpen && !pickerWasOpen) {
            setMouseCapture(false);
            sdl.RaiseWindow(mainWin);
        }
        if (!ui.pickerOpen && pickerWasOpen) {
            if (ui.pickerReturnDrives && ui.wantDrives && drvWin.IsOpen())
                drvWin.RequestRaise();
            ui.pickerReturnDrives = false;
        }
        pickerWasOpen = ui.pickerOpen;

        if (ui.wantDlist && !dlistWin.IsOpen())
            dlistWin.Open(sdl, "UKNC Display Line Table (000270)", mx + 80, my + 80, 540, 420);
        else if (!ui.wantDlist && dlistWin.IsOpen())
            dlistWin.Close(sdl);

        // ecat3 semantics: closing Debugger resumes paused machine & suspends BPs (keeps BPs saved)
        bool dbgOpenNow = dbgWin.IsOpen();
        if (ui.prevDebuggerOpen && !dbgOpenNow) {
            core.SetBreakpointsActive(false);
            if (!core.IsRunning()) core.SetRunning(true);
        } else if (!ui.prevDebuggerOpen && dbgOpenNow) {
            core.SetBreakpointsActive(true);
        }
        ui.prevDebuggerOpen = dbgOpenNow;
#endif

        // Poll SDL events & route by windowID
        SDL_Event ev;
        while (sdl.PollEvent(&ev)) {
            if (ev.type == kSDL_QUIT) { quit = true; break; }

            uint32_t evWinId = 0;
            if (ev.type == kSDL_WINDOWEVENT) evWinId = ev.window.windowID;
            else if (ev.type == kSDL_KEYDOWN || ev.type == kSDL_KEYUP) evWinId = ev.key.windowID;
            else if (ev.type == kSDL_TEXTINPUT) evWinId = ev.text.windowID;
            else if (ev.type == kSDL_MOUSEMOTION) evWinId = ev.motion.windowID;
            else if (ev.type == kSDL_MOUSEBUTTONDOWN || ev.type == kSDL_MOUSEBUTTONUP) evWinId = ev.button.windowID;
            else if (ev.type == kSDL_MOUSEWHEEL) evWinId = ev.wheel.windowID;

            if (ev.type == kSDL_WINDOWEVENT && ev.window.event == kSDL_WINDOWEVENT_FOCUS_LOST) {
                if (evWinId == mainWinId) setMouseCapture(false);
                continue;
            }
            if (ev.type == kSDL_WINDOWEVENT && ev.window.event == kSDL_WINDOWEVENT_CLOSE) {
                if (evWinId == mainWinId) { quit = true; break; }
#ifdef UKNC_HAS_IMGUI
                if (dbgWin.IsOpen() && evWinId == dbgWin.id) ui.wantDebugger = false;
                else if (disWin.IsOpen() && evWinId == disWin.id) ui.wantDisasm = false;
                else if (kbdWin.IsOpen() && evWinId == kbdWin.id) ui.wantKeyboard = false;
                else if (drvWin.IsOpen() && evWinId == drvWin.id) ui.wantDrives = false;
                else if (dlistWin.IsOpen() && evWinId == dlistWin.id) ui.wantDlist = false;
#endif
                continue;
            }

            // Route captured mouse motion/buttons straight to Kakave+ PPU port 0177400
            bool isMouseEv = (ev.type == kSDL_MOUSEMOTION ||
                              ev.type == kSDL_MOUSEBUTTONDOWN ||
                              ev.type == kSDL_MOUSEBUTTONUP);
            if (isMouseEv && evWinId == mainWinId && mouseCaptured) {
                if (ev.type == kSDL_MOUSEMOTION) {
                    if (ev.motion.xrel != 0 || ev.motion.yrel != 0)
                        core.MouseMove((int16_t)ev.motion.xrel, (int16_t)ev.motion.yrel, mouseBtnL, mouseBtnR);
                } else if (ev.type == kSDL_MOUSEBUTTONDOWN) {
                    if (ev.button.button == 2) {
                        setMouseCapture(false); // middle-click releases capture
                    } else if (ev.button.button == 1 || ev.button.button == 3) {
                        if (ev.button.button == 1) mouseBtnL = true;
                        else mouseBtnR = true;
                        core.MouseMove(0, 0, mouseBtnL, mouseBtnR);
                    }
                } else if (ev.type == kSDL_MOUSEBUTTONUP) {
                    if (ev.button.button == 1 || ev.button.button == 3) {
                        if (ev.button.button == 1) mouseBtnL = false;
                        else mouseBtnR = false;
                        core.MouseMove(0, 0, mouseBtnL, mouseBtnR);
                    }
                }
                continue;
            }

#ifdef UKNC_HAS_IMGUI
            ImGuiContext* targetCtx = nullptr;
            if (evWinId == mainWinId) targetCtx = (showMenus || ui.pickerOpen) ? mainCtx : nullptr;
            else if (dbgWin.IsOpen() && evWinId == dbgWin.id) targetCtx = dbgWin.ctx;
            else if (disWin.IsOpen() && evWinId == disWin.id) targetCtx = disWin.ctx;
            else if (kbdWin.IsOpen() && evWinId == kbdWin.id) targetCtx = kbdWin.ctx;
            else if (drvWin.IsOpen() && evWinId == drvWin.id) targetCtx = drvWin.ctx;
            else if (dlistWin.IsOpen() && evWinId == dlistWin.id) targetCtx = dlistWin.ctx;
            if (targetCtx) FeedImGuiEvent(targetCtx, ev);
#endif

            // Left-click inside the UKNC screen area captures mouse when Kakave+ Mouse is ON
            if (ev.type == kSDL_MOUSEBUTTONDOWN && ev.button.button == 1 &&
                evWinId == mainWinId && !mouseCaptured &&
                core.MouseEnabled() && core.IsRunning()) {
                bool uiWantsMouse = false;
#ifdef UKNC_HAS_IMGUI
                if (ui.pickerOpen) uiWantsMouse = true;
                else if (showMenus) {
                    ImGui::SetCurrentContext(mainCtx);
                    if (mainIo.WantCaptureMouse) uiWantsMouse = true;
                }
#endif
                int cx = ev.button.x, cy = ev.button.y;
                if (!uiWantsMouse &&
                    cx >= screenDst.x && cx < screenDst.x + screenDst.w &&
                    cy >= screenDst.y && cy < screenDst.y + screenDst.h) {
                    setMouseCapture(true);
                    continue;
                }
            }

            if (ev.type == kSDL_KEYDOWN || ev.type == kSDL_KEYUP) {
                bool down = (ev.type == kSDL_KEYDOWN);
                int sc = ev.key.keysym.scancode;
                uint16_t mod = ev.key.keysym.mod;
                bool ctrl = (mod & (kSDL_KMOD_LCTRL | kSDL_KMOD_RCTRL)) != 0;
                bool shift = (mod & (kSDL_KMOD_LSHIFT | kSDL_KMOD_RSHIFT)) != 0;
                bool alt = (mod & (kSDL_KMOD_LALT | kSDL_KMOD_RALT)) != 0;

                if (down && !ev.key.repeat) {
                    if (mouseCaptured && ctrl && alt && (sc == 224 || sc == 226 || sc == 228 || sc == 230)) {
                        setMouseCapture(false);
                        continue;
                    } // Ctrl+Alt releases mouse capture
                    if (alt && sc == 10 && mouseCaptured) { setMouseCapture(false); continue; } // Alt+G
                    if (alt && sc == 16) { // Alt+M toggles Kakave+ Mouse on/off
                        bool next = !core.MouseEnabled();
                        core.SetMouse(next);
                        if (!next) setMouseCapture(false);
                        updateWindowTitle();
                        continue;
                    }
                    if (sc == 58) { setMouseCapture(false); toggleMenus(); continue; } // F1
                    if (alt && sc == 19) { SetPaletteLayout(g_paletteGRB ? "rgb" : "grb"); continue; } // Alt+P
                    if (sc == 62) { mkdir("tmp", 0755); core.SaveState("tmp/quicksave.uknc"); continue; } // F5
                    if (sc == 63) { core.LoadState("tmp/quicksave.uknc"); continue; } // F6
                    if (sc == 66) { core.SetBreakpointsActive(!shift); core.SetRunning(true); continue; } // F9
                    if (sc == 69) {
                        if (ctrl) { mkdir("tmp", 0755); core.SaveScreenshotPNG("tmp/uknc_shot.png"); }
                        else {
                            if (core.IsRunning()) setMouseCapture(false);
                            core.SetRunning(!core.IsRunning());
                        }
                        continue;
                    } // F12 (toggle pause/resume)
#ifdef UKNC_HAS_IMGUI
                    if (dbgWin.IsOpen() && !core.IsRunning()) {
                        int pi = (core.ActiveProc() == ProcTarget::CPU) ? 0 : 1;
                        if (sc == 59) { // F2
                            if (core.HasBreakpoint(core.ActiveProc(), ui.disasmCursor[pi]))
                                core.RemoveBreakpoint(core.ActiveProc(), ui.disasmCursor[pi]);
                            else core.AddBreakpoint(core.ActiveProc(), ui.disasmCursor[pi]);
                            continue;
                        }
                        if (sc == 61) { core.ContinueUntil(core.ActiveProc(), ui.disasmCursor[pi], 500); ui.disasmFollowPc[pi] = true; continue; } // F4
                        if (sc == 64) { core.StepInto(core.ActiveProc(), 1); ui.disasmFollowPc[pi] = true; continue; } // F7
                        if (sc == 65) {
                            if (ctrl) core.StepOut(core.ActiveProc(), 500);
                            else core.StepOver(core.ActiveProc(), 500);
                            ui.disasmFollowPc[pi] = true;
                            continue;
                        } // F8 / Ctrl+F8
                    }
#endif
                }

                // Route keys to UKNC when main window (or virtual keyboard) is focused and no text field active;
                // always deliver key-up releases so keys never stick if focus shifts while held.
                bool sendToUknc = !down || (evWinId == mainWinId);
#ifdef UKNC_HAS_IMGUI
                if (kbdWin.IsOpen() && evWinId == kbdWin.id) sendToUknc = true;
                if (down && ui.pickerOpen) sendToUknc = false;
                if (down && targetCtx) {
                    ImGui::SetCurrentContext(targetCtx);
                    const ImGuiIO& tio = ImGui::GetIO();
                    if (tio.WantTextInput || tio.WantCaptureKeyboard) sendToUknc = false;
                }
#endif
                if (sendToUknc && !ev.key.repeat && (!down || core.IsRunning())) {
                    uint8_t ukey = SdlScancodeToUknc(sc);
                    if (ukey) core.KeyEvent(ukey, down);
                }
            }
        }

        // Advance emulated UKNC frame(s) at 50 Hz pacing (or unthrottled for --speed max)
        if (core.IsRunning() && (core.Speed() <= 0.0f || nowMs >= nextFrameMs)) {
            float spd = core.Speed();
            int steps = (spd <= 0.0f) ? 32 : (spd > 1.0f ? std::min(8, (int)spd) : 1);

            bool wantAudio = (audioDev != 0 && spd == 1.0f);
            bindAudioHook(wantAudio);
            if (!wantAudio && audioDev && audioStarted) {
                sdl.PauseAudioDevice(audioDev, 1);
                if (sdl.ClearQueuedAudio) sdl.ClearQueuedAudio(audioDev);
                audioBuf.clear();
                audioStarted = false;
            }

            uint32_t maxDeadline = nowMs + 16;
            for (int s = 0; s < steps && core.IsRunning(); s++) {
                audioBuf.clear();
                auto rr = core.RunFrames(1);
                if (wantAudio && !audioBuf.empty()) {
                    if (sdl.GetQueuedAudioSize(audioDev) < kFrameBytes * 6)
                        sdl.QueueAudio(audioDev, audioBuf.data(), (uint32_t)(audioBuf.size() * sizeof(int16_t)));
                    if (!audioStarted && sdl.GetQueuedAudioSize(audioDev) >= kFrameBytes * 3) {
                        sdl.PauseAudioDevice(audioDev, 0);
                        audioStarted = true;
                    }
                }
                if (rr.reason != StopReason::FramesDone) {
                    core.SetRunning(false);
                    break;
                }
                if (spd <= 0.0f && sdl.GetTicks() >= maxDeadline) break;
            }
            if (spd <= 0.0f) {
                nextFrameMs = sdl.GetTicks();
            } else {
                nextFrameMs += (spd < 1.0f) ? (uint32_t)(kFrameMs / spd) : kFrameMs;
                if (nowMs > nextFrameMs + 100) nextFrameMs = nowMs + kFrameMs;
            }
        } else if (!core.IsRunning()) {
            bindAudioHook(false);
            if (audioDev && audioStarted) {
                sdl.PauseAudioDevice(audioDev, 1);
                if (sdl.ClearQueuedAudio) sdl.ClearQueuedAudio(audioDev);
                audioBuf.clear();
                audioStarted = false;
            }
            nextFrameMs = nowMs + kFrameMs;
        }
        if (core.IsRunning() != prevRunning || core.MouseEnabled() != prevMouseEn) {
            prevRunning = core.IsRunning();
            prevMouseEn = core.MouseEnabled();
            if (!prevRunning || !prevMouseEn) setMouseCapture(false);
            updateWindowTitle();
        }

        // ---- Render Main Window (authentic 4:3 UKNC proportions) --------
        core.RenderScreenRGB32(fb.data());
        sdl.UpdateTexture(screenTex, nullptr, fb.data(), UKNC_SCREEN_WIDTH * (int)sizeof(uint32_t));

        int curW = 0, curH = 0;
        sdl.GetWindowSize(mainWin, &curW, &curH);
        int topBar = showMenus ? 22 : 0;
        int availW = std::max(1, curW);
        int availH = std::max(1, curH - topBar);
        // Scale 640x288 framebuffer into 4:3 centered in window.
        // In step-snapped mode (default), output snaps to integer multiples of 320x240
        // (640x480, 960x720, 1280x960, 1600x1200, 1920x1440, ...) as the window is resized.
        int dstW = 0, dstH = 0;
        if (stepSnap && availW >= kStepW && availH >= kStepH) {
            int step = std::min(availW / kStepW, availH / kStepH);
            dstW = step * kStepW;
            dstH = step * kStepH;
        } else {
            float sx = (float)availW / (float)kAspectW;
            float sy = (float)availH / (float)kAspectH;
            float sc = std::min(sx, sy);
            dstW = std::max(1, (int)std::lround(kAspectW * sc));
            dstH = std::max(1, (int)std::lround(kAspectH * sc));
        }
        SDL_Rect dst{(availW - dstW) / 2, topBar + (availH - dstH) / 2, dstW, dstH};
        screenDst = dst;

        // At exact integer multiples of 640x288 (e.g. 1920x1440 = 3x5, 3840x2880 = 6x10),
        // blit directly with zero filtering; at other sizes, optionally run 2-pass sharp bilinear.
        bool exactInt = (dstW % UKNC_SCREEN_WIDTH == 0) && (dstH % UKNC_SCREEN_HEIGHT == 0);
        bool useSharp = sharpFilter && sharpTex && !exactInt;
        if (useSharp) {
            sdl.SetRenderTarget(mainRen, sharpTex);
            sdl.RenderCopy(mainRen, screenTex, nullptr, nullptr);
            sdl.SetRenderTarget(mainRen, nullptr);
        }
        sdl.SetRenderDrawColor(mainRen, 12, 14, 18, 255);
        sdl.RenderClear(mainRen);
        sdl.RenderCopy(mainRen, useSharp ? sharpTex : screenTex, nullptr, &dst);

#ifdef UKNC_HAS_IMGUI
        if (showMenus || !core.IsRunning() || ui.pickerOpen) {
            ImGui::SetCurrentContext(mainCtx);
            mainIo.DisplaySize = ImVec2((float)curW, (float)curH);
            if (sdl.GetRendererOutputSize) {
                int rw = curW, rh = curH;
                if (sdl.GetRendererOutputSize(mainRen, &rw, &rh) == 0 && curW > 0 && curH > 0)
                    mainIo.DisplayFramebufferScale = ImVec2((float)rw / (float)curW, (float)rh / (float)curH);
            }
            mainIo.DeltaTime = 1.0f / 50.0f;
            ImGui::NewFrame();

            if (!showMenus && !core.IsRunning()) {
                ImGui::SetNextWindowPos(ImVec2(curW * 0.5f, 16.0f), ImGuiCond_Always, ImVec2(0.5f, 0.0f));
                ImGui::SetNextWindowBgAlpha(0.75f);
                ImGuiWindowFlags pf = ImGuiWindowFlags_NoDecoration | ImGuiWindowFlags_AlwaysAutoResize |
                                      ImGuiWindowFlags_NoSavedSettings | ImGuiWindowFlags_NoFocusOnAppearing |
                                      ImGuiWindowFlags_NoNav | ImGuiWindowFlags_NoInputs;
                if (ImGui::Begin("##pause_overlay", nullptr, pf)) {
                    ImGui::Text("PAUSED  (F12 / F9 to resume, F1 for menu)");
                }
                ImGui::End();
            }

            if (showMenus && ImGui::BeginMainMenuBar()) {
                if (ImGui::BeginMenu("File")) {
                    if (ImGui::MenuItem("Quick Save State", "F5")) { mkdir("tmp", 0755); core.SaveState("tmp/quicksave.uknc"); }
                    if (ImGui::MenuItem("Quick Load State", "F6")) core.LoadState("tmp/quicksave.uknc");
                    if (ImGui::MenuItem("Screenshot (PNG)", "Ctrl+F12")) { mkdir("tmp", 0755); core.SaveScreenshotPNG("tmp/uknc_shot.png"); }
                    ImGui::Separator();
                    if (ImGui::MenuItem("Reset (Normal ROM Start Menu)")) { core.Reset(); core.SetRunning(true); }
                    if (ImGui::MenuItem("Reset & Autoboot Floppy 1")) {
                        bindAudioHook(false);
                        RunAutobootFloppy(core);
                        audioBuf.clear();
                        if (audioDev && audioStarted) {
                            sdl.PauseAudioDevice(audioDev, 1);
                            if (sdl.ClearQueuedAudio) sdl.ClearQueuedAudio(audioDev);
                            audioStarted = false;
                        }
                        core.SetRunning(true);
                    }
                    ImGui::Separator();
                    if (ImGui::MenuItem("Quit")) quit = true;
                    ImGui::EndMenu();
                }
                if (ImGui::BeginMenu("Drives")) {
                    if (ImGui::MenuItem("Drives / Carts / State Window...", nullptr, &ui.wantDrives)) {}
                    ImGui::Separator();
                    auto shortPath = [](const std::string& p, size_t maxLen) {
                        if (p.size() <= maxLen) return p;
                        return std::string("...") + p.substr(p.size() - (maxLen - 3));
                    };
                    for (int s = 0; s < 4; s++) {
                        std::string cur = core.Board()->IsFloppyImageAttached(s) ? core.FloppyPath(s) : std::string();
                        char lbl[160];
                        snprintf(lbl, sizeof(lbl), "FDD%d: %s###fddmenu%d", s + 1,
                                 cur.empty() ? "(empty)" : shortPath(cur, 56).c_str(), s);
                        if (ImGui::BeginMenu(lbl)) {
                            if (ImGui::MenuItem("Attach / Change Image..."))
                                OpenImagePicker(core, ui, 0, s);
                            if (ImGui::MenuItem("Eject", nullptr, false, !cur.empty()))
                                DetachSlot(core, ui, 0, s);
                            ImGui::EndMenu();
                        }
                    }
                    ImGui::Separator();
                    for (int s = 0; s < 2; s++) {
                        std::string cur = core.Board()->IsHardImageAttached(s + 1) ? core.HardPath(s) : std::string();
                        char lbl[160];
                        snprintf(lbl, sizeof(lbl), "HDD%d: %s###hddmenu%d", s + 1,
                                 cur.empty() ? "(empty)" : shortPath(cur, 56).c_str(), s);
                        if (ImGui::BeginMenu(lbl)) {
                            if (ImGui::MenuItem("Attach / Change Image..."))
                                OpenImagePicker(core, ui, 1, s);
                            if (ImGui::MenuItem("Eject", nullptr, false, !cur.empty()))
                                DetachSlot(core, ui, 1, s);
                            ImGui::EndMenu();
                        }
                    }
                    ImGui::Separator();
                    for (int s = 0; s < 2; s++) {
                        std::string cur = core.CartPath(s);
                        char lbl[160];
                        snprintf(lbl, sizeof(lbl), "Cart%d: %s###cartmenu%d", s + 1,
                                 cur.empty() ? "(empty)" : shortPath(cur, 56).c_str(), s);
                        if (ImGui::BeginMenu(lbl)) {
                            if (ImGui::MenuItem("Attach / Change Image..."))
                                OpenImagePicker(core, ui, 2, s);
                            if (ImGui::MenuItem("Eject", nullptr, false, !cur.empty()))
                                DetachSlot(core, ui, 2, s);
                            ImGui::EndMenu();
                        }
                    }
                    ImGui::EndMenu();
                }
                if (ImGui::BeginMenu("Machine")) {
                    if (ImGui::MenuItem("Run", "F9", core.IsRunning())) { core.SetBreakpointsActive(true); core.SetRunning(true); }
                    if (ImGui::MenuItem("Run w/o Breakpoints", "Shift+F9")) { core.SetBreakpointsActive(false); core.SetRunning(true); }
                    if (ImGui::MenuItem(core.IsRunning() ? "Pause" : "Resume", "F12", !core.IsRunning()))
                        core.SetRunning(!core.IsRunning());
                    ImGui::Separator();
                    if (ImGui::BeginMenu("Speed")) {
                        if (ImGui::MenuItem("0.5x", nullptr, core.Speed() == 0.5f)) core.SetSpeed(0.5f);
                        if (ImGui::MenuItem("1x (50 Hz)", nullptr, core.Speed() == 1.0f)) core.SetSpeed(1.0f);
                        if (ImGui::MenuItem("2x", nullptr, core.Speed() == 2.0f)) core.SetSpeed(2.0f);
                        if (ImGui::MenuItem("4x", nullptr, core.Speed() == 4.0f)) core.SetSpeed(4.0f);
                        if (ImGui::MenuItem("Max", nullptr, core.Speed() <= 0.0f)) core.SetSpeed(0.0f);
                        ImGui::EndMenu();
                    }
                    bool ay = core.SoundAYEnabled();
                    if (ImGui::MenuItem("Aberrant 3xAY Sound", nullptr, &ay)) core.SetSoundAY(ay);
                    bool snd = core.SoundEnabled();
                    if (ImGui::MenuItem("Speaker Sound", nullptr, &snd)) core.SetSoundEnabled(snd);
                    bool mou = core.MouseEnabled();
                    if (ImGui::MenuItem("Kakave+ Mouse (PPU 177400)", "Alt+M", &mou)) {
                        core.SetMouse(mou);
                        if (!mou) setMouseCapture(false);
                        updateWindowTitle();
                    }
                    if (ImGui::MenuItem("Capture Mouse", "Alt+G", mouseCaptured, core.MouseEnabled() && core.IsRunning()))
                        setMouseCapture(!mouseCaptured);
                    if (ImGui::MenuItem(g_paletteGRB ? "Palette: GRB (hardware)" : "Palette: RGB", "Alt+P"))
                        SetPaletteLayout(g_paletteGRB ? "rgb" : "grb");
                    ImGui::EndMenu();
                }
                if (ImGui::BeginMenu("Debug / View")) {
                    if (ImGui::MenuItem("Debugger Window (CPU + PPU)", nullptr, &ui.wantDebugger)) {}
                    if (ImGui::MenuItem("Disassembler & Patcher Window", nullptr, &ui.wantDisasm)) {}
                    if (ImGui::MenuItem("Virtual UKNC Keyboard Window", nullptr, &ui.wantKeyboard)) {}
                    if (ImGui::MenuItem("Drives & State Window", nullptr, &ui.wantDrives)) {}
                    if (ImGui::MenuItem("Display Line Table Window", nullptr, &ui.wantDlist)) {}
                    ImGui::Separator();
                    if (ImGui::BeginMenu("Display Size & Filter")) {
                        ImGui::TextDisabled("Output: %dx%d (%s)", dstW, dstH,
                            exactInt ? "exact integer" : (useSharp ? "sharp bilinear" : "nearest"));
                        ImGui::Separator();
                        bool isFull = (dstW == kSharpW && dstH == kSharpH);
                        bool is1280 = (dstW == 1280 && dstH == 960);
                        bool is960  = (dstW == 960  && dstH == 720);
                        if (ImGui::MenuItem("Full Size 1920x1440 (3x5 Exact)", nullptr, isFull)) {
                            setDisplaySize(1920, 1440);
                        }
                        if (ImGui::MenuItem("1280x960 (Sharp Bilinear)", nullptr, is1280 && sharpFilter)) {
                            sharpFilter = true;
                            setDisplaySize(1280, 960);
                        }
                        if (ImGui::MenuItem("960x720 (Sharp Bilinear)", nullptr, is960 && sharpFilter)) {
                            sharpFilter = true;
                            setDisplaySize(960, 720);
                        }
                        ImGui::Separator();
                        ImGui::MenuItem("Sharp Bilinear Filter", nullptr, &sharpFilter);
                        ImGui::MenuItem("Snap Resize to 320x240 Steps", nullptr, &stepSnap);
                        ImGui::EndMenu();
                    }
                    ImGui::Separator();
                    if (ImGui::MenuItem("Minimal Mode (Hide Menu Bar)", "F1")) toggleMenus();
                    ImGui::EndMenu();
                }

                ImGui::Separator();
                ImGui::Text("%s | %s | AY:%s | MOU:%s | FDD:%s%s",
                            core.IsRunning() ? "RUN" : "PAUSE",
                            g_paletteGRB ? "GRB" : "RGB",
                            core.SoundAYEnabled() ? "ON" : "OFF",
                            core.MouseEnabled() ? (mouseCaptured ? "CAP" : "ON") : "OFF",
                            core.Board()->IsFloppyEngineOn() ? "BUSY" : "idle",
                            sock.Active() ? " | SOCK" : "");
                ImGui::EndMainMenuBar();
            }

            if (ui.pickerOpen) DrawImagePicker(core, ui);

            ImGui::Render();
            RenderImGuiDrawData(sdl, mainRen, ImGui::GetDrawData());
        }
#endif
        sdl.RenderPresent(mainRen);

#ifdef UKNC_HAS_IMGUI
        // ---- Render Standalone OS Tool Windows --------------------------
        int tw = 0, th = 0;
        if (dbgWin.BeginFrame(sdl, &tw, &th)) {
            if (ImGui::Begin("##dbgroot", nullptr, kFillWinFlags))
                DrawDebuggerContents(core, interp, ui, nowMs, &quit);
            ImGui::End();
            dbgWin.EndFrame(sdl);
        }
        if (disWin.BeginFrame(sdl, &tw, &th)) {
            if (ImGui::Begin("##disroot", nullptr, kFillWinFlags))
                DrawDisassemblerWindowContents(core, ui);
            ImGui::End();
            disWin.EndFrame(sdl);
        }
        if (kbdWin.BeginFrame(sdl, &tw, &th)) {
            if (ImGui::Begin("##kbdroot", nullptr, kFillWinFlags))
                DrawVirtualKeyboardContents(core);
            ImGui::End();
            kbdWin.EndFrame(sdl);
        }
        if (drvWin.BeginFrame(sdl, &tw, &th)) {
            if (ImGui::Begin("##drvroot", nullptr, kFillWinFlags))
                DrawDrivesContents(core, ui);
            ImGui::End();
            drvWin.EndFrame(sdl);
        }
        if (dlistWin.BeginFrame(sdl, &tw, &th)) {
            if (ImGui::Begin("##dlroot", nullptr, kFillWinFlags))
                DrawDisplayListContents(core);
            ImGui::End();
            dlistWin.EndFrame(sdl);
        }
#endif

        uint32_t afterMs = sdl.GetTicks();
        if (afterMs < nextFrameMs) {
            uint32_t sleepMs = std::min<uint32_t>(10, nextFrameMs - afterMs);
            if (sleepMs > 0) sdl.Delay(sleepMs);
        }
    }

    if (mouseCaptured && sdl.SetRelativeMouseMode)
        sdl.SetRelativeMouseMode(0);
#ifdef UKNC_HAS_IMGUI
    sdl.StopTextInput();
    dbgWin.Close(sdl);
    disWin.Close(sdl);
    kbdWin.Close(sdl);
    drvWin.Close(sdl);
    dlistWin.Close(sdl);
    DestroyImGuiTextures(sdl, mainCtx);
    ImGui::DestroyContext(mainCtx);
#endif
    if (audioDev) {
        core.SetAudioHook(nullptr);
        sdl.CloseAudioDevice(audioDev);
    }
    if (sharpTex) sdl.DestroyTexture(sharpTex);
    if (screenTex) sdl.DestroyTexture(screenTex);
    sdl.DestroyRenderer(mainRen);
    sdl.DestroyWindow(mainWin);
    sdl.Quit();
    sdl.Unload();
    return 0;
}

} // namespace uknc
