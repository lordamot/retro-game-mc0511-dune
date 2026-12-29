/*  symbols.h -- MACRO-11 .lst symbol table loader & resolver. */
#pragma once

#include <cstdint>
#include <string>
#include <unordered_map>
#include <vector>

namespace uknc {

struct SymbolEntry {
    std::string name;
    uint16_t addr;
};

class SymbolTable {
public:
    bool LoadMacro11List(const std::string& path);
    void Clear();
    size_t Size() const { return m_byName.size(); }
    const std::string& SourcePath() const { return m_sourcePath; }

    // Resolve symbol name (case-insensitive) to 16-bit address.
    bool Resolve(const std::string& name, uint16_t* outAddr) const;

    // Format address as "SYM" or "SYM+12" (octal offset) if within maxOff bytes; empty if none.
    std::string FormatAddr(uint16_t addr, uint16_t maxOff = 0400) const;

    // Exact match lookup (empty if none).
    std::string ExactName(uint16_t addr) const;

    const std::vector<SymbolEntry>& SortedEntries() const { return m_sorted; }

private:
    std::string m_sourcePath;
    std::unordered_map<std::string, uint16_t> m_byName;
    std::vector<SymbolEntry> m_sorted;
};

// Parse an octal (default), $hex/0xHEX, &oct, _dec, or symbol name.
bool ParseValueOrSymbol(const std::string& tok, const SymbolTable* syms, uint16_t* outVal);

} // namespace uknc
