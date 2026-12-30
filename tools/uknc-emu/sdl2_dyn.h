/*  sdl2_dyn.h -- Runtime dlopen("libSDL2-2.0.so.0") ABI bindings for uknc-emu.
    Zero host SDL2 -dev headers required, and zero runtime SDL2 dependency in
    --headless / --mcp / --selftest modes. */
#pragma once

#include <cstdint>
#include <dlfcn.h>

namespace uknc {

struct SDL_Window;
struct SDL_Renderer;
struct SDL_Texture;

static constexpr uint32_t kSDL_INIT_AUDIO = 0x00000010u;
static constexpr uint32_t kSDL_INIT_VIDEO = 0x00000020u;
static constexpr int      kSDL_WINDOWPOS_CENTERED = 0x2FFF0000;
static constexpr uint32_t kSDL_WINDOW_RESIZABLE   = 0x00000020u;
static constexpr uint32_t kSDL_RENDERER_ACCELERATED   = 0x00000002u;
static constexpr uint32_t kSDL_RENDERER_PRESENTVSYNC  = 0x00000004u;
static constexpr uint32_t kSDL_RENDERER_TARGETTEXTURE = 0x00000008u;
static constexpr uint32_t kSDL_PIXELFORMAT_ARGB8888   = 0x16362004u;
static constexpr uint32_t kSDL_PIXELFORMAT_ABGR8888   = 0x16762004u; // RGBA bytes in little-endian
static constexpr int      kSDL_TEXTUREACCESS_STATIC    = 0;
static constexpr int      kSDL_TEXTUREACCESS_STREAMING = 1;
static constexpr int      kSDL_TEXTUREACCESS_TARGET    = 2;
static constexpr int      kSDL_SCALEMODE_NEAREST       = 0;
static constexpr int      kSDL_SCALEMODE_LINEAR        = 1;
static constexpr int      kSDL_BLENDMODE_BLEND         = 1;
static constexpr uint16_t kSDL_AUDIO_S16LSB = 0x8010u;

static constexpr uint32_t kSDL_QUIT            = 0x100;
static constexpr uint32_t kSDL_WINDOWEVENT            = 0x200;
static constexpr uint8_t  kSDL_WINDOWEVENT_FOCUS_LOST = 13;
static constexpr uint8_t  kSDL_WINDOWEVENT_CLOSE      = 14;
static constexpr uint32_t kSDL_KEYDOWN         = 0x300;
static constexpr uint32_t kSDL_KEYUP           = 0x301;
static constexpr uint32_t kSDL_TEXTINPUT       = 0x303;
static constexpr uint32_t kSDL_MOUSEMOTION     = 0x400;
static constexpr uint32_t kSDL_MOUSEBUTTONDOWN = 0x401;
static constexpr uint32_t kSDL_MOUSEBUTTONUP   = 0x402;
static constexpr uint32_t kSDL_MOUSEWHEEL      = 0x403;

static constexpr uint16_t kSDL_KMOD_LSHIFT = 0x0001;
static constexpr uint16_t kSDL_KMOD_RSHIFT = 0x0002;
static constexpr uint16_t kSDL_KMOD_LCTRL  = 0x0040;
static constexpr uint16_t kSDL_KMOD_RCTRL  = 0x0080;
static constexpr uint16_t kSDL_KMOD_LALT   = 0x0100;
static constexpr uint16_t kSDL_KMOD_RALT   = 0x0200;

struct SDL_Rect { int x, y, w, h; };
struct SDL_Color { uint8_t r, g, b, a; };

struct SDL_Keysym { int32_t scancode; int32_t sym; uint16_t mod; uint32_t unused; };

struct SDL_WindowEvent {
    uint32_t type, timestamp, windowID;
    uint8_t event, pad1, pad2, pad3;
    int32_t data1, data2;
};

struct SDL_KeyboardEvent {
    uint32_t type, timestamp, windowID;
    uint8_t state, repeat, pad2, pad3;
    SDL_Keysym keysym;
};

struct SDL_TextInputEvent {
    uint32_t type, timestamp, windowID;
    char text[32];
};

struct SDL_MouseMotionEvent {
    uint32_t type, timestamp, windowID, which, state;
    int32_t x, y, xrel, yrel;
};

struct SDL_MouseButtonEvent {
    uint32_t type, timestamp, windowID, which;
    uint8_t button, state, clicks, pad1;
    int32_t x, y;
};

struct SDL_MouseWheelEvent {
    uint32_t type, timestamp, windowID, which;
    int32_t x, y;
    uint32_t direction;
    float preciseX, preciseY;
};

union SDL_Event {
    uint32_t type;
    SDL_WindowEvent window;
    SDL_KeyboardEvent key;
    SDL_TextInputEvent text;
    SDL_MouseMotionEvent motion;
    SDL_MouseButtonEvent button;
    SDL_MouseWheelEvent wheel;
    uint8_t reserve[64];
};

struct SDL_AudioSpec {
    int freq;
    uint16_t format;
    uint8_t channels;
    uint8_t silence;
    uint16_t samples;
    uint16_t padding;
    uint32_t size;
    void (*callback)(void*, uint8_t*, int);
    void* userdata;
};

struct SdlApi {
    void* handle = nullptr;

    int (*Init)(uint32_t) = nullptr;
    int (*InitSubSystem)(uint32_t) = nullptr;
    void (*Quit)() = nullptr;
    const char* (*GetError)() = nullptr;
    int (*SetHint)(const char*, const char*) = nullptr;
    SDL_Window* (*CreateWindow)(const char*, int, int, int, int, uint32_t) = nullptr;
    void (*DestroyWindow)(SDL_Window*) = nullptr;
    uint32_t (*GetWindowID)(SDL_Window*) = nullptr;
    void (*SetWindowTitle)(SDL_Window*, const char*) = nullptr;
    void (*GetWindowSize)(SDL_Window*, int*, int*) = nullptr;
    void (*SetWindowSize)(SDL_Window*, int, int) = nullptr;
    void (*GetWindowPosition)(SDL_Window*, int*, int*) = nullptr;
    void (*RaiseWindow)(SDL_Window*) = nullptr;
    SDL_Renderer* (*CreateRenderer)(SDL_Window*, int, uint32_t) = nullptr;
    void (*DestroyRenderer)(SDL_Renderer*) = nullptr;
    int (*GetRendererOutputSize)(SDL_Renderer*, int*, int*) = nullptr;
    int (*SetRenderTarget)(SDL_Renderer*, SDL_Texture*) = nullptr;
    int (*SetRenderDrawColor)(SDL_Renderer*, uint8_t, uint8_t, uint8_t, uint8_t) = nullptr;
    int (*RenderClear)(SDL_Renderer*) = nullptr;
    int (*RenderCopy)(SDL_Renderer*, SDL_Texture*, const SDL_Rect*, const SDL_Rect*) = nullptr;
    int (*RenderSetClipRect)(SDL_Renderer*, const SDL_Rect*) = nullptr;
    int (*RenderGeometryRaw)(SDL_Renderer*, SDL_Texture*,
        const float* xy, int xy_stride,
        const SDL_Color* color, int color_stride,
        const float* uv, int uv_stride,
        int num_vertices,
        const void* indices, int num_indices, int size_indices) = nullptr;
    void (*RenderPresent)(SDL_Renderer*) = nullptr;
    SDL_Texture* (*CreateTexture)(SDL_Renderer*, uint32_t, int, int, int) = nullptr;
    void (*DestroyTexture)(SDL_Texture*) = nullptr;
    int (*UpdateTexture)(SDL_Texture*, const SDL_Rect*, const void*, int) = nullptr;
    int (*SetTextureBlendMode)(SDL_Texture*, int) = nullptr;
    int (*SetTextureScaleMode)(SDL_Texture*, int) = nullptr;
    int (*PollEvent)(SDL_Event*) = nullptr;
    uint32_t (*GetTicks)() = nullptr;
    void (*Delay)(uint32_t) = nullptr;
    void (*StartTextInput)() = nullptr;
    void (*StopTextInput)() = nullptr;
    int (*SetRelativeMouseMode)(int) = nullptr;
    uint32_t (*OpenAudioDevice)(const char*, int, const SDL_AudioSpec*, SDL_AudioSpec*, int) = nullptr;
    void (*PauseAudioDevice)(uint32_t, int) = nullptr;
    int (*QueueAudio)(uint32_t, const void*, uint32_t) = nullptr;
    uint32_t (*GetQueuedAudioSize)(uint32_t) = nullptr;
    void (*ClearQueuedAudio)(uint32_t) = nullptr;
    void (*CloseAudioDevice)(uint32_t) = nullptr;

    bool Load()
    {
        if (handle) return true;
        handle = dlopen("libSDL2-2.0.so.0", RTLD_LAZY);
        if (!handle) handle = dlopen("libSDL2.so", RTLD_LAZY);
        if (!handle) return false;
#define LOAD_SYM(field, name) do { \
    field = reinterpret_cast<decltype(field)>(dlsym(handle, name)); \
    if (!field) { Unload(); return false; } \
} while (0)
        LOAD_SYM(Init, "SDL_Init");
        LOAD_SYM(InitSubSystem, "SDL_InitSubSystem");
        LOAD_SYM(Quit, "SDL_Quit");
        LOAD_SYM(GetError, "SDL_GetError");
        LOAD_SYM(SetHint, "SDL_SetHint");
        LOAD_SYM(CreateWindow, "SDL_CreateWindow");
        LOAD_SYM(DestroyWindow, "SDL_DestroyWindow");
        LOAD_SYM(GetWindowID, "SDL_GetWindowID");
        LOAD_SYM(SetWindowTitle, "SDL_SetWindowTitle");
        LOAD_SYM(GetWindowSize, "SDL_GetWindowSize");
        LOAD_SYM(SetWindowSize, "SDL_SetWindowSize");
        LOAD_SYM(GetWindowPosition, "SDL_GetWindowPosition");
        LOAD_SYM(RaiseWindow, "SDL_RaiseWindow");
        LOAD_SYM(CreateRenderer, "SDL_CreateRenderer");
        LOAD_SYM(DestroyRenderer, "SDL_DestroyRenderer");
        LOAD_SYM(GetRendererOutputSize, "SDL_GetRendererOutputSize");
        LOAD_SYM(SetRenderTarget, "SDL_SetRenderTarget");
        LOAD_SYM(SetRenderDrawColor, "SDL_SetRenderDrawColor");
        LOAD_SYM(RenderClear, "SDL_RenderClear");
        LOAD_SYM(RenderCopy, "SDL_RenderCopy");
        LOAD_SYM(RenderSetClipRect, "SDL_RenderSetClipRect");
        LOAD_SYM(RenderGeometryRaw, "SDL_RenderGeometryRaw");
        LOAD_SYM(RenderPresent, "SDL_RenderPresent");
        LOAD_SYM(CreateTexture, "SDL_CreateTexture");
        LOAD_SYM(DestroyTexture, "SDL_DestroyTexture");
        LOAD_SYM(UpdateTexture, "SDL_UpdateTexture");
        LOAD_SYM(SetTextureBlendMode, "SDL_SetTextureBlendMode");
        // Optional (SDL >= 2.0.12); SetHint fallback handles older SDL2
        SetTextureScaleMode = reinterpret_cast<decltype(SetTextureScaleMode)>(
            dlsym(handle, "SDL_SetTextureScaleMode"));
        LOAD_SYM(PollEvent, "SDL_PollEvent");
        LOAD_SYM(GetTicks, "SDL_GetTicks");
        LOAD_SYM(Delay, "SDL_Delay");
        LOAD_SYM(StartTextInput, "SDL_StartTextInput");
        LOAD_SYM(StopTextInput, "SDL_StopTextInput");
        SetRelativeMouseMode = reinterpret_cast<decltype(SetRelativeMouseMode)>(
            dlsym(handle, "SDL_SetRelativeMouseMode"));
        LOAD_SYM(OpenAudioDevice, "SDL_OpenAudioDevice");
        LOAD_SYM(PauseAudioDevice, "SDL_PauseAudioDevice");
        LOAD_SYM(QueueAudio, "SDL_QueueAudio");
        LOAD_SYM(GetQueuedAudioSize, "SDL_GetQueuedAudioSize");
        ClearQueuedAudio = reinterpret_cast<decltype(ClearQueuedAudio)>(
            dlsym(handle, "SDL_ClearQueuedAudio"));
        LOAD_SYM(CloseAudioDevice, "SDL_CloseAudioDevice");
#undef LOAD_SYM
        return true;
    }

    void Unload()
    {
        if (handle) { dlclose(handle); handle = nullptr; }
    }
};

} // namespace uknc
