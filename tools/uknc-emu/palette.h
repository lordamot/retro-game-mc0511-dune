/*  palette.h -- MS-0511 (UKNC) YRGB palette, GRB/RGB physical wiring,
    and screen rasterizers (colour RGB32 + grayscale OCR). */
#pragma once

#include <cstdint>
#include <cstring>
#include "Board.h"

namespace uknc {

// Physical colour wiring: real MS-0511 swaps G and R relative to emubase's
// ScreenView_StandardRGBColors (default: GRB).
inline bool g_paletteGRB = true;

inline bool SetPaletteLayout(const char* name)
{
    if (!name) return false;
    if (!strcasecmp(name, "grb")) { g_paletteGRB = true; return true; }
    if (!strcasecmp(name, "rgb")) { g_paletteGRB = false; return true; }
    return false;
}

inline const char* GetPaletteLayoutName()
{
    return g_paletteGRB ? "grb" : "rgb";
}

inline uint32_t PhysicalColor(uint32_t argb)
{
    if (!g_paletteGRB) return argb;
    return (argb & 0xFF0000FFu)
         | ((argb & 0x00FF0000u) >> 8)
         | ((argb & 0x0000FF00u) << 8);
}

// YRGB -> ARGB32 table (ScreenView_StandardRGBColors from UKNCBTL).
inline constexpr uint32_t kStandardColors[16 * 8] =
{
    0xFF000000, 0xFF000080, 0xFF008000, 0xFF008080, 0xFF800000, 0xFF800080, 0xFF808000, 0xFF808080,
    0xFF000000, 0xFF0000FF, 0xFF00FF00, 0xFF00FFFF, 0xFFFF0000, 0xFFFF00FF, 0xFFFFFF00, 0xFFFFFFFF,
    0xFF000000, 0xFF000060, 0xFF008000, 0xFF008060, 0xFF800000, 0xFF800060, 0xFF808000, 0xFF808060,
    0xFF000000, 0xFF0000DF, 0xFF00FF00, 0xFF00FFDF, 0xFFFF0000, 0xFFFF00DF, 0xFFFFFF00, 0xFFFFFFDF,
    0xFF000000, 0xFF000080, 0xFF006000, 0xFF006080, 0xFF800000, 0xFF800080, 0xFF806000, 0xFF806080,
    0xFF000000, 0xFF0000FF, 0xFF00DF00, 0xFF00DFFF, 0xFFFF0000, 0xFFFF00FF, 0xFFFFDF00, 0xFFFFDFFF,
    0xFF000000, 0xFF000060, 0xFF006000, 0xFF006060, 0xFF800000, 0xFF800060, 0xFF806000, 0xFF806060,
    0xFF000000, 0xFF0000DF, 0xFF00DF00, 0xFF00DFDF, 0xFFFF0000, 0xFFFF00DF, 0xFFFFDF00, 0xFFFFDFDF,
    0xFF000000, 0xFF000080, 0xFF008000, 0xFF008080, 0xFF600000, 0xFF600080, 0xFF608000, 0xFF608080,
    0xFF000000, 0xFF0000FF, 0xFF00FF00, 0xFF00FFFF, 0xFFDF0000, 0xFFDF00FF, 0xFFDFFF00, 0xFFDFFFFF,
    0xFF000000, 0xFF000060, 0xFF008000, 0xFF008060, 0xFF600000, 0xFF600060, 0xFF608000, 0xFF608060,
    0xFF000000, 0xFF0000DF, 0xFF00FF00, 0xFF00FFDF, 0xFFDF0000, 0xFFDF00DF, 0xFFDFFF00, 0xFFDFFFDF,
    0xFF000000, 0xFF000080, 0xFF006000, 0xFF006080, 0xFF600000, 0xFF600080, 0xFF606000, 0xFF606080,
    0xFF000000, 0xFF0000FF, 0xFF00DF00, 0xFF00DFFF, 0xFFDF0000, 0xFFDF00FF, 0xFFDFDF00, 0xFFDFDFFF,
    0xFF000000, 0xFF000060, 0xFF006000, 0xFF006060, 0xFF600000, 0xFF600060, 0xFF606000, 0xFF606060,
    0xFF000000, 0xFF0000DF, 0xFF00DF00, 0xFF00DFDF, 0xFFDF0000, 0xFFDF00DF, 0xFFDFDF00, 0xFFDFDFDF,
};

inline constexpr uint32_t kGrayColors[8] =
{
    0xFF000000, 0xFF242424, 0xFF484848, 0xFF6C6C6C,
    0xFF909090, 0xFFB4B4B4, 0xFFD8D8D8, 0xFFFFFFFF,
};

inline void PrepareScreenRGB32(const CMotherboard* board, uint32_t* pImageBits)
{
    uint8_t  cursorYRGB = 0;
    bool     okCursorType = false;
    uint8_t  cursorPos = 128;
    bool     cursorOn = false;
    uint8_t  cursorAddress = 0;
    uint16_t address = 0000270;
    bool     okTagSize = false;
    bool     okTagType = false;
    int      scale = 1;
    uint32_t palette = 0;
    uint32_t palettecurrent[8];
    for (int i = 0; i < 8; i++) palettecurrent[i] = 0xFF000000;
    uint8_t pbpgpr = 0;

    for (int yy = 0; yy < 307; yy++)
    {
        if (okTagSize)
        {
            uint16_t tag1 = board->GetRAMWord(0, address); address += 2;
            uint16_t tag2 = board->GetRAMWord(0, address); address += 2;
            if (okTagType)
                palette = ((uint32_t)tag1) | ((uint32_t)tag2 << 16);
            else
            {
                scale = (tag2 >> 4) & 3;
                pbpgpr = (uint8_t)((7 - (tag2 & 7)) << 4);
                cursorYRGB = (uint8_t)(tag1 & 15);
                okCursorType = ((tag1 & 16) != 0);
                cursorPos = (uint8_t)(((tag1 >> 8) >> scale) & 0x7f);
                cursorAddress = (uint8_t)((tag1 >> 5) & 7);
                scale = 1 << scale;
            }
            for (uint8_t c = 0; c < 8; c++)
            {
                uint8_t valueYRGB = (uint8_t)(palette >> (c << 2)) & 15;
                palettecurrent[c] = PhysicalColor(kStandardColors[pbpgpr | valueYRGB]);
            }
        }

        uint16_t addressBits = board->GetRAMWord(0, address); address += 2;
        uint16_t tagB = board->GetRAMWord(0, address);
        okTagSize = (tagB & 2) != 0;
        if (okTagSize) { address = tagB & ~7; okTagType = (tagB & 4) != 0; }
        else           { address = tagB & ~3; }
        if ((tagB & 1) != 0) cursorOn = !cursorOn;

        if (yy < 19) continue;

        int xr = 640;
        int y = yy - 19;
        uint32_t* pBits = pImageBits + y * 640;
        int pos = 0;
        for (;;)
        {
            uint8_t src0 = board->GetRAMByte(0, addressBits);
            uint8_t src1 = board->GetRAMByte(1, addressBits);
            uint8_t src2 = board->GetRAMByte(2, addressBits);
            for (int bit = 0; bit < 8; bit++)
            {
                uint32_t valueRGB;
                if (cursorOn && (pos == cursorPos) && (!okCursorType || bit == cursorAddress))
                    valueRGB = PhysicalColor(kStandardColors[cursorYRGB]);
                else
                {
                    uint8_t v = (src0 & 1) | ((src1 & 1) << 1) | ((src2 & 1) << 2);
                    valueRGB = palettecurrent[v];
                }
                for (int s = 0; s < scale && xr > 0; s++)
                {
                    *pBits++ = valueRGB;
                    xr--;
                }
                src0 >>= 1; src1 >>= 1; src2 >>= 1;
            }
            if (xr <= 0) break;
            addressBits++;
            pos++;
        }
    }
}

inline void PrepareScreenToText(const CMotherboard* board, uint32_t* pImageBits)
{
    uint16_t address = 0000270;
    bool okTagSize = false, okTagType = false;
    int scale = 1;
    for (int yy = 0; yy < 307; yy++)
    {
        if (okTagSize)
        {
            address += 2;
            uint16_t tag2 = board->GetRAMWord(0, address); address += 2;
            if (!okTagType) scale = 1 << ((tag2 >> 4) & 3);
        }
        uint16_t addressBits = board->GetRAMWord(0, address); address += 2;
        uint16_t tagB = board->GetRAMWord(0, address);
        okTagSize = (tagB & 2) != 0;
        if (okTagSize) { address = tagB & ~7; okTagType = (tagB & 4) != 0; }
        else           { address = tagB & ~3; }
        if (yy < 19) continue;

        int xr = 640;
        int y = yy - 19;
        uint32_t* pBits = pImageBits + y * 640;
        for (;;)
        {
            uint8_t src0 = board->GetRAMByte(0, addressBits);
            uint8_t src1 = board->GetRAMByte(1, addressBits);
            uint8_t src2 = board->GetRAMByte(2, addressBits);
            for (int bit = 0; bit < 8; bit++)
            {
                uint8_t v = (src0 & 1) | ((src1 & 1) << 1) | ((src2 & 1) << 2);
                uint32_t gray = kGrayColors[v];
                for (int s = 0; s < scale && xr > 0; s++)
                {
                    *pBits++ = gray;
                    xr--;
                }
                src0 >>= 1; src1 >>= 1; src2 >>= 1;
            }
            if (xr <= 0) break;
            addressBits++;
        }
    }
}

} // namespace uknc
