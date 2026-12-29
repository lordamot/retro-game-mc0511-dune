/*  symbols.cpp -- MACRO-11 listing (.lst) symbol table loader & multi-radix parser. */
#include "symbols.h"

#include <algorithm>
#include <cctype>
#include <cstdio>
#include <fstream>
#include <sstream>

namespace uknc {

static std::string ToUpper(const std::string& s)
{
    std::string r = s;
    for (char& c : r) c = (char)toupper((unsigned char)c);
    return r;
}

static bool IsOctalStr(const std::string& s, unsigned* out)
{
    if (s.empty()) return false;
    unsigned v = 0;
    for (char c : s) {
        if (c < '0' || c > '7') return false;
        v = (v << 3) | (unsigned)(c - '0');
    }
    *out = v;
    return true;
}

static bool IsHexStr(const std::string& s, unsigned* out)
{
    if (s.empty()) return false;
    unsigned v = 0;
    for (char c : s) {
        int d = -1;
        if (c >= '0' && c <= '9') d = c - '0';
        else if (c >= 'a' && c <= 'f') d = 10 + (c - 'a');
        else if (c >= 'A' && c <= 'F') d = 10 + (c - 'A');
        else return false;
        v = (v << 4) | (unsigned)d;
    }
    *out = v;
    return true;
}

static bool IsDecStr(const std::string& s, unsigned* out)
{
    if (s.empty()) return false;
    unsigned v = 0;
    for (char c : s) {
        if (c < '0' || c > '9') return false;
        v = v * 10 + (unsigned)(c - '0');
    }
    *out = v;
    return true;
}

void SymbolTable::Clear()
{
    m_sourcePath.clear();
    m_byName.clear();
    m_sorted.clear();
}

bool SymbolTable::LoadMacro11List(const std::string& path)
{
    std::ifstream in(path);
    if (!in.is_open()) return false;

    Clear();
    m_sourcePath = path;

    std::string line;
    bool inSymTable = false;
    std::vector<std::string> pendingLabels;

    auto addSym = [&](const std::string& rawName, uint16_t addr, bool overwrite = false) {
        if (rawName.empty()) return;
        std::string key = ToUpper(rawName);
        if (overwrite || m_byName.find(key) == m_byName.end())
            m_byName[key] = addr;
    };

    while (std::getline(in, line)) {
        if (line.find("Symbol table") != std::string::npos) {
            inSymTable = true;
            pendingLabels.clear();
            continue;
        }
        if (inSymTable) {
            std::istringstream iss(line);
            std::string tok;
            std::vector<std::string> toks;
            while (iss >> tok) toks.push_back(tok);
            for (size_t i = 0; i + 1 < toks.size(); ) {
                const std::string& name = toks[i];
                if (!isalpha((unsigned char)name[0]) && name[0] != '_' && name[0] != '.' && name[0] != '$') {
                    i++;
                    continue;
                }
                size_t valIdx = i + 1;
                if (valIdx < toks.size() && (toks[valIdx] == "=" || toks[valIdx] == "=="))
                    valIdx++;
                if (valIdx < toks.size()) {
                    std::string v = toks[valIdx];
                    while (!v.empty() && !isdigit((unsigned char)v.back())) v.pop_back();
                    unsigned addr = 0;
                    if (v.size() == 6 && IsOctalStr(v, &addr)) {
                        addSym(name, (uint16_t)addr);
                        i = valIdx + 1;
                        continue;
                    }
                }
                i++;
            }
            continue;
        }

        // Listing line format (macro11):
        //   "<linenum> <6-oct-addr> [words...] <source>"
        //   "<linenum>                          LABEL:"  (address is on next code/data line)
        //   "<linenum> <6-oct-val>              SYM = expr"
        size_t p = 0;
        while (p < line.size() && line[p] == ' ') p++;
        size_t numStart = p;
        while (p < line.size() && isdigit((unsigned char)line[p])) p++;
        if (p == numStart || p >= line.size()) continue;
        if (line[p] != ' ') continue;
        p++; // single space after line number

        bool hasAddr = false;
        bool emitsData = false;
        unsigned addr = 0;
        if (p + 6 <= line.size() && IsOctalStr(line.substr(p, 6), &addr)) {
            hasAddr = true;
            // Distinguish genuine emitted code/data/.BLKB/.BLKW from directive values
            // (e.g. ".IF EQ expr" inside .MCALL expansions).
            // macro11 indents 6-digit word data by 1 space and 3-digit byte data by 4 spaces.
            size_t r = p + 6;
            if (r + 1 < line.size() && line[r] == ' ') {
                size_t r2 = r;
                while (r2 < line.size() && line[r2] == ' ') r2++;
                if (r2 < 40 && r2 < line.size() && line[r2] >= '0' && line[r2] <= '7') {
                    size_t d = r2;
                    while (d < line.size() && line[d] >= '0' && line[d] <= '7') d++;
                    size_t n = d - r2;
                    if ((n == 3 || n == 6) &&
                        (d == line.size() || line[d] == ' ' || line[d] == '\t' || line[d] == '\'' || line[d] == 'G')) {
                        emitsData = true;
                    }
                } else {
                    while (r2 < line.size() && (line[r2] == ' ' || line[r2] == '\t')) r2++;
                    if (line.compare(r2, 5, ".BLKB") == 0 || line.compare(r2, 5, ".BLKW") == 0 ||
                        line.compare(r2, 5, ".blkb") == 0 || line.compare(r2, 5, ".blkw") == 0) {
                        emitsData = true;
                    } else if (r2 < line.size() && (isalpha((unsigned char)line[r2]) || line[r2] == '_')) {
                        // Label followed by .BLKB/.BLKW on the same line
                        size_t idE = r2;
                        while (idE < line.size() && (isalnum((unsigned char)line[idE]) ||
                               line[idE] == '_' || line[idE] == '.' || line[idE] == '$')) idE++;
                        if (idE < line.size() && line[idE] == ':') {
                            idE++;
                            while (idE < line.size() && (line[idE] == ' ' || line[idE] == '\t')) idE++;
                            if (line.compare(idE, 5, ".BLKB") == 0 || line.compare(idE, 5, ".BLKW") == 0 ||
                                line.compare(idE, 5, ".blkb") == 0 || line.compare(idE, 5, ".blkw") == 0)
                                emitsData = true;
                        }
                    }
                }
            }
        }

        // Source text starts at column ~40 (or after octal bytes/words)
        size_t srcStart = (line.size() > 40) ? 40 : p;
        if (hasAddr) {
            // Check for EQU line: "<linenum> <6-oct>   SYM ="
            size_t q = p + 6;
            while (q < line.size() && line[q] == ' ') q++;
            if (q < line.size() && (isalpha((unsigned char)line[q]) || line[q] == '_')) {
                size_t idStart = q;
                while (q < line.size() && (isalnum((unsigned char)line[q]) || line[q] == '_' || line[q] == '.' || line[q] == '$')) q++;
                size_t idEnd = q;
                while (q < line.size() && (line[q] == ' ' || line[q] == '\t')) q++;
                if (q < line.size() && line[q] == '=') {
                    addSym(line.substr(idStart, idEnd - idStart), (uint16_t)addr, true);
                    continue;
                }
            }
            // Bind pending standalone labels only when actual code/data/.BLK* is emitted
            if (emitsData && !pendingLabels.empty()) {
                for (const auto& lbl : pendingLabels) addSym(lbl, (uint16_t)addr);
                pendingLabels.clear();
            }
        }

        // Extract label at start of source column (ignoring comments and local numeric labels like 1$:)
        size_t s = srcStart;
        while (s < line.size() && (line[s] == ' ' || line[s] == '\t')) s++;
        if (s < line.size() && (isalpha((unsigned char)line[s]) || line[s] == '_')) {
            size_t idStart = s;
            while (s < line.size() && (isalnum((unsigned char)line[s]) || line[s] == '_' || line[s] == '.' || line[s] == '$')) s++;
            if (s < line.size() && line[s] == ':') {
                std::string lbl = line.substr(idStart, s - idStart);
                if (emitsData) addSym(lbl, (uint16_t)addr);
                else pendingLabels.push_back(lbl);
            }
        }
    }

    m_sorted.reserve(m_byName.size());
    for (const auto& kv : m_byName)
        m_sorted.push_back({kv.first, kv.second});
    std::sort(m_sorted.begin(), m_sorted.end(), [](const SymbolEntry& a, const SymbolEntry& b) {
        if (a.addr != b.addr) return a.addr < b.addr;
        return a.name < b.name;
    });
    return !m_byName.empty();
}

bool SymbolTable::Resolve(const std::string& name, uint16_t* outAddr) const
{
    auto it = m_byName.find(ToUpper(name));
    if (it == m_byName.end()) return false;
    *outAddr = it->second;
    return true;
}

std::string SymbolTable::ExactName(uint16_t addr) const
{
    auto it = std::lower_bound(m_sorted.begin(), m_sorted.end(), addr,
        [](const SymbolEntry& e, uint16_t a) { return e.addr < a; });
    if (it != m_sorted.end() && it->addr == addr)
        return it->name;
    return {};
}

std::string SymbolTable::FormatAddr(uint16_t addr, uint16_t maxOff) const
{
    if (m_sorted.empty()) return {};
    auto it = std::upper_bound(m_sorted.begin(), m_sorted.end(), addr,
        [](uint16_t a, const SymbolEntry& e) { return a < e.addr; });
    if (it == m_sorted.begin()) return {};
    --it;
    uint16_t off = (uint16_t)(addr - it->addr);
    if (off > maxOff) return {};
    if (off == 0) return it->name;
    char buf[32];
    snprintf(buf, sizeof(buf), "+%o", off);
    return it->name + buf;
}

bool ParseValueOrSymbol(const std::string& tok, const SymbolTable* syms, uint16_t* outVal)
{
    if (tok.empty()) return false;

    // Support SYM+off or SYM-off expressions
    auto plus = tok.find('+');
    if (plus != std::string::npos && plus > 0 && plus + 1 < tok.size()) {
        uint16_t a = 0, b = 0;
        if (ParseValueOrSymbol(tok.substr(0, plus), syms, &a) &&
            ParseValueOrSymbol(tok.substr(plus + 1), syms, &b)) {
            *outVal = (uint16_t)(a + b);
            return true;
        }
    }
    auto minus = tok.rfind('-');
    if (minus != std::string::npos && minus > 0 && minus + 1 < tok.size()) {
        uint16_t a = 0, b = 0;
        if (ParseValueOrSymbol(tok.substr(0, minus), syms, &a) &&
            ParseValueOrSymbol(tok.substr(minus + 1), syms, &b)) {
            *outVal = (uint16_t)(a - b);
            return true;
        }
    }

    unsigned v = 0;
    if (tok[0] == '$' && IsHexStr(tok.substr(1), &v)) {
        *outVal = (uint16_t)v;
        return true;
    }
    if (tok.size() > 2 && tok[0] == '0' && (tok[1] == 'x' || tok[1] == 'X') &&
        IsHexStr(tok.substr(2), &v)) {
        *outVal = (uint16_t)v;
        return true;
    }
    if (tok[0] == '&' && IsOctalStr(tok.substr(1), &v)) {
        *outVal = (uint16_t)v;
        return true;
    }
    if (tok[0] == '_' && IsDecStr(tok.substr(1), &v)) {
        *outVal = (uint16_t)v;
        return true;
    }
    if (tok.size() > 1 && tok.back() == '.' && IsDecStr(tok.substr(0, tok.size() - 1), &v)) {
        *outVal = (uint16_t)v;
        return true;
    }
    // Default UKNC radix: octal
    if (IsOctalStr(tok, &v)) {
        *outVal = (uint16_t)v;
        return true;
    }
    if (syms && syms->Resolve(tok, outVal))
        return true;
    return false;
}

} // namespace uknc
