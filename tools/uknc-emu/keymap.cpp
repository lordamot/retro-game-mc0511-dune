/*  keymap.cpp -- UKNC (MS-0511) scancode tables and SDL2 key translation. */
#include "keymap.h"

#include <cctype>
#include <cstring>

namespace uknc {

static const NamedKey kNamedKeys[] = {
    // Letters (Latin legend on UKNC keys)
    {"A", 0072}, {"B", 0076}, {"C", 0050}, {"D", 0057},
    {"E", 0033}, {"F", 0047}, {"G", 0055}, {"H", 0156},
    {"I", 0073}, {"J", 0027}, {"K", 0052}, {"L", 0056},
    {"M", 0112}, {"N", 0054}, {"O", 0075}, {"P", 0053},
    {"Q", 0067}, {"R", 0074}, {"S", 0111}, {"T", 0114},
    {"U", 0051}, {"V", 0137}, {"W", 0071}, {"X", 0115},
    {"Y", 0070}, {"Z", 0157},
    // Main digit row
    {"0", 0176}, {"1", 0030}, {"2", 0031}, {"3", 0032},
    {"4", 0013}, {"5", 0034}, {"6", 0035}, {"7", 0016},
    {"8", 0017}, {"9", 0177},
    // Punctuation
    {";", 0007}, {"-", 0175}, {"/", 0173}, {":", 0174},
    {",", 0117}, {".", 0135}, {"\\", 0136}, {"[", 0036},
    {"]", 0037}, {"^", 0110}, {"@", 0077},
    // Special & navigation keys
    {"ENTER",     0153}, {"RETURN", 0153}, {"VVOD", 0153},
    {"SPACE",     0113}, {"FIRE1", 0113},
    {"TAB",       0026},
    {"BACKSPACE", 0132}, {"BS", 0132}, {"ZB", 0132},
    {"LEFT",      0116}, {"RIGHT", 0133}, {"UP", 0154}, {"DOWN", 0134},
    // Function keys K1..K5
    {"K1", 0010}, {"K2", 0011}, {"K3", 0012}, {"K4", 0014}, {"K5", 0015},
    // Mode / editing keys + project aliases
    {"POM",   0172}, {"UST",   0152}, {"ISP",   0151},
    {"SBROS", 0171}, {"STOP",  0004}, {"ESC",   0004},
    {"AR2",   0006}, {"AP2",   0006},
    {"UPR",   0046}, {"CTRL",  0046},
    {"ALF",   0106}, {"GRAF",  0066},
    {"FIKS",  0107}, {"FIRE2", 0107},
    {"SHIFT", 0105},
    // Numeric keypad
    {"NUMPL", 0131}, {"NUM+", 0131},
    {"NUMMI", 0025}, {"NUM-", 0025},
    {"NUMCOMMA", 0005}, {"NUM,", 0005},
    {"NUM7", 0125}, {"NUM8", 0145}, {"NUM9", 0165},
    {"NUM4", 0130}, {"NUM5", 0150}, {"NUM6", 0170},
    {"NUM1", 0127}, {"NUM2", 0147}, {"NUM3", 0167},
    {"NUM0", 0126}, {"NUMDOT", 0146}, {"NUM.", 0146},
    {"NUMENTER", 0166}, {"KP_ENTER", 0166},
};

bool FindNamedKey(const std::string& name, uint8_t* outScan)
{
    if (name.empty()) return false;
    for (const auto& nk : kNamedKeys) {
        if (!strcasecmp(name.c_str(), nk.name)) {
            *outScan = nk.scancode;
            return true;
        }
    }
    // Raw octal scancode (0..0377)
    unsigned val = 0;
    for (char c : name) {
        if (c < '0' || c > '7') return false;
        val = (val << 3) | (unsigned)(c - '0');
    }
    if (val > 0377) return false;
    *outScan = (uint8_t)val;
    return true;
}

bool ParseKeySpec(const std::string& spec, uint8_t* outScan, uint8_t* outMod, bool* hasMod)
{
    *hasMod = false;
    *outMod = 0;
    auto plus = spec.find('+');
    if (plus != std::string::npos && plus > 0 && plus + 1 < spec.size()) {
        std::string modPart = spec.substr(0, plus);
        std::string keyPart = spec.substr(plus + 1);
        if (FindNamedKey(modPart, outMod) && FindNamedKey(keyPart, outScan)) {
            *hasMod = true;
            return true;
        }
    }
    return FindNamedKey(spec, outScan);
}

uint8_t SdlScancodeToUknc(int sc)
{
    // Standard SDL2 scancodes (USB HID usage IDs)
    switch (sc) {
        case 4:  return 0072; // A
        case 5:  return 0076; // B
        case 6:  return 0050; // C
        case 7:  return 0057; // D
        case 8:  return 0033; // E
        case 9:  return 0047; // F
        case 10: return 0055; // G
        case 11: return 0156; // H
        case 12: return 0073; // I
        case 13: return 0027; // J
        case 14: return 0052; // K
        case 15: return 0056; // L
        case 16: return 0112; // M
        case 17: return 0054; // N
        case 18: return 0075; // O
        case 19: return 0053; // P
        case 20: return 0067; // Q
        case 21: return 0074; // R
        case 22: return 0111; // S
        case 23: return 0114; // T
        case 24: return 0051; // U
        case 25: return 0137; // V
        case 26: return 0071; // W
        case 27: return 0115; // X
        case 28: return 0070; // Y
        case 29: return 0157; // Z
        case 30: return 0030; // 1
        case 31: return 0031; // 2
        case 32: return 0032; // 3
        case 33: return 0013; // 4
        case 34: return 0034; // 5
        case 35: return 0035; // 6
        case 36: return 0016; // 7
        case 37: return 0017; // 8
        case 38: return 0177; // 9
        case 39: return 0176; // 0
        case 40: return 0153; // Return -> ВВОД
        case 41: return 0004; // Escape -> СТОП
        case 42: return 0132; // Backspace -> ЗБ
        case 43: return 0006; // Tab -> АР2
        case 44: return 0113; // Space -> ПРОБЕЛ (SPACE, Action A)
        case 45: return 0175; // Minus
        case 46: return 0174; // Equals -> :
        case 47: return 0036; // [
        case 48: return 0037; // ]
        case 49: return 0136; // Backslash
        case 51: return 0007; // ;
        case 52: return 0077; // ' -> @
        case 53: return 0110; // ` -> ^
        case 54: return 0117; // ,
        case 55: return 0135; // .
        case 56: return 0173; // /
        case 79: return 0133; // Right
        case 80: return 0116; // Left
        case 81: return 0134; // Down
        case 82: return 0154; // Up
        case 86: return 0025; // KP -
        case 87: return 0131; // KP +
        case 88: return 0166; // KP Enter -> доп. ВВОД
        case 89: return 0127; // KP 1
        case 90: return 0147; // KP 2
        case 91: return 0167; // KP 3
        case 92: return 0130; // KP 4
        case 93: return 0150; // KP 5
        case 94: return 0170; // KP 6
        case 95: return 0125; // KP 7
        case 96: return 0145; // KP 8
        case 97: return 0165; // KP 9
        case 98: return 0126; // KP 0
        case 99: return 0146; // KP .
        case 224: return 0046; // LCtrl -> УПР
        case 225: return 0105; // LShift -> SHIFT (Fast C)
        case 226: return 0107; // LAlt -> ФИКС (Cancel B)
        case 228: return 0046; // RCtrl -> УПР
        case 229: return 0105; // RShift -> SHIFT
        case 230: return 0166; // RAlt -> доп. ВВОД
        default: return 0;
    }
}

static const VirtualKeyDef kVirtualLayout[] = {
    // Row 0: Function & system keys
    {"STOP", 0004, 1.3f}, {"K1", 0010, 1.1f}, {"K2", 0011, 1.1f}, {"K3", 0012, 1.1f},
    {"K4", 0014, 1.1f}, {"K5", 0015, 1.1f}, {"POM", 0172, 1.3f}, {"UST", 0152, 1.3f},
    {"ISP", 0151, 1.3f}, {"SBROS", 0171, 1.5f}, {"", 0, 0.0f},
    // Row 1: Digits + keypad top
    {"AR2", 0006, 1.2f}, {";", 0007, 1.0f}, {"1", 0030, 1.0f}, {"2", 0031, 1.0f},
    {"3", 0032, 1.0f}, {"4", 0013, 1.0f}, {"5", 0034, 1.0f}, {"6", 0035, 1.0f},
    {"7", 0016, 1.0f}, {"8", 0017, 1.0f}, {"9", 0177, 1.0f}, {"0", 0176, 1.0f},
    {"-", 0175, 1.0f}, {"/", 0173, 1.0f}, {"BS", 0132, 1.2f},
    {"N7", 0125, 1.0f}, {"N8", 0145, 1.0f}, {"N9", 0165, 1.0f}, {"", 0, 0.0f},
    // Row 2: JCUKEN / QWERTY top
    {"TAB", 0026, 1.3f}, {"J", 0027, 1.0f}, {"C", 0050, 1.0f}, {"U", 0051, 1.0f},
    {"K", 0052, 1.0f}, {"E", 0033, 1.0f}, {"N", 0054, 1.0f}, {"G", 0055, 1.0f},
    {"[", 0036, 1.0f}, {"]", 0037, 1.0f}, {"Z", 0157, 1.0f}, {"H", 0156, 1.0f},
    {":", 0174, 1.0f}, {"ENTER", 0153, 1.6f},
    {"N4", 0130, 1.0f}, {"N5", 0150, 1.0f}, {"N6", 0170, 1.0f}, {"", 0, 0.0f},
    // Row 3: Middle row
    {"UPR", 0046, 1.4f}, {"F", 0047, 1.0f}, {"Y", 0070, 1.0f}, {"W", 0071, 1.0f},
    {"A", 0072, 1.0f}, {"P", 0053, 1.0f}, {"R", 0074, 1.0f}, {"O", 0075, 1.0f},
    {"L", 0056, 1.0f}, {"D", 0057, 1.0f}, {"V", 0137, 1.0f}, {"\\", 0136, 1.0f},
    {".", 0135, 1.0f}, {"UP", 0154, 1.2f},
    {"N1", 0127, 1.0f}, {"N2", 0147, 1.0f}, {"N3", 0167, 1.0f}, {"", 0, 0.0f},
    // Row 4: Bottom row
    {"SHIFT", 0105, 1.4f}, {"Q", 0067, 1.0f}, {"^", 0110, 1.0f}, {"S", 0111, 1.0f},
    {"M", 0112, 1.0f}, {"I", 0073, 1.0f}, {"T", 0114, 1.0f}, {"X", 0115, 1.0f},
    {"B", 0076, 1.0f}, {"@", 0077, 1.0f}, {",", 0117, 1.0f},
    {"LEFT", 0116, 1.1f}, {"DOWN", 0134, 1.1f}, {"RIGHT", 0133, 1.1f},
    {"N0", 0126, 1.0f}, {"N.", 0146, 1.0f}, {"NENT", 0166, 1.3f}, {"", 0, 0.0f},
    // Row 5: Mode & Space bar
    {"ALF", 0106, 1.5f}, {"GRAF", 0066, 1.5f}, {"FIKS", 0107, 1.8f},
    {"SPACE", 0113, 6.0f}, {"N+", 0131, 1.1f}, {"N-", 0025, 1.1f}, {"N,", 0005, 1.1f},
    {"", 0, 0.0f},
    {nullptr, 0, 0.0f}
};

const VirtualKeyDef* GetVirtualKeyboardLayout()
{
    return kVirtualLayout;
}

} // namespace uknc
