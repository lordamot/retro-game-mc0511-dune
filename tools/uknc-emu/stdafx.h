/*  stdafx.h -- POSIX C++17 compatibility shim for unpatched
    nzeemin/ukncbtl/emulator/emubase/ (no Win32/Qt dependencies). */
#pragma once

#include <cassert>
#include <cctype>
#include <cerrno>
#include <cmath>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <algorithm>
#include <string>
#include <vector>

typedef char TCHAR;
typedef char* LPTSTR;
typedef const char* LPCTSTR;
typedef uint8_t BYTE;
typedef uint16_t WORD;
typedef uint32_t DWORD;
typedef int32_t LONG;
typedef int BOOL;

#ifndef TRUE
#define TRUE 1
#endif
#ifndef FALSE
#define FALSE 0
#endif

#ifndef _T
#define _T(x) x
#endif
#ifndef CALLBACK
#define CALLBACK
#endif
#ifndef _TRUNCATE
#define _TRUNCATE ((size_t)-1)
#endif
#ifndef _SH_DENYNO
#define _SH_DENYNO 0
#endif

#define MAKEWORD(a, b) ((uint16_t)(((uint8_t)(((uint32_t)(a)) & 0xff)) | ((uint16_t)((uint8_t)(((uint32_t)(b)) & 0xff))) << 8))
#define MAKELONG(a, b) ((uint32_t)(((uint16_t)(((uint32_t)(a)) & 0xffff)) | ((uint32_t)((uint16_t)(((uint32_t)(b)) & 0xffff))) << 16))

#define _tfopen     fopen
#define _tfsopen(f, m, s) fopen((f), (m))
#define _tcscpy     strcpy
#define _tcscmp     strcmp
#define _tcsicmp    strcasecmp
#define _stricmp    strcasecmp
#define _tcslen     strlen
#define _tcsrchr    strrchr
#define _tcschr     strchr
#define _tcstod     strtod
#define _sntprintf  snprintf
#define _snprintf   snprintf
#define _stprintf_s snprintf
#define _vsntprintf_s(buf, sz, cnt, fmt, ap) vsnprintf((buf), (sz), (fmt), (ap))

static inline int _tcscpy_s(char* dst, size_t dstsz, const char* src)
{
    if (!dst || !dstsz) return 1;
    if (!src) { dst[0] = 0; return 1; }
    size_t n = strlen(src);
    if (n >= dstsz) { memcpy(dst, src, dstsz - 1); dst[dstsz - 1] = 0; return 1; }
    memcpy(dst, src, n + 1);
    return 0;
}

template <size_t N>
static inline int _tcscpy_s(char (&dst)[N], const char* src)
{
    return _tcscpy_s(dst, N, src);
}

static inline int _tcsncpy_s(char* dst, size_t dstsz, const char* src, size_t count)
{
    if (!dst || !dstsz) return 1;
    if (!src) { dst[0] = 0; return 1; }
    size_t n = strlen(src);
    if (count != _TRUNCATE && count < n) n = count;
    if (n >= dstsz) n = dstsz - 1;
    memcpy(dst, src, n);
    dst[n] = 0;
    return 0;
}

template <size_t N>
static inline int _tcsncpy_s(char (&dst)[N], const char* src, size_t count)
{
    return _tcsncpy_s(dst, N, src, count);
}

static inline int _tcscat_s(char* dst, size_t dstsz, const char* src)
{
    if (!dst || !dstsz || !src) return 1;
    size_t cur = strlen(dst);
    if (cur >= dstsz) return 1;
    return _tcscpy_s(dst + cur, dstsz - cur, src);
}

template <size_t N>
static inline int _tcscat_s(char (&dst)[N], const char* src)
{
    return _tcscat_s(dst, N, src);
}

#ifndef ASSERT
#define ASSERT(f) ((void)0)
#endif
#ifndef VERIFY
#define VERIFY(f) ((void)(f))
#endif

// DebugLog / PrintOctalValue hooks required by emubase
void DebugLog(LPCTSTR message);
void DebugLogFormat(LPCTSTR pszFormat, ...);
void DebugLogClear();
void DebugLogCloseFile();
void DebugPrint(LPCTSTR message);
void DebugPrintFormat(LPCTSTR pszFormat, ...);
void PrintOctalValue(TCHAR* buffer, uint16_t value);
void PrintHexValue(TCHAR* buffer, uint16_t value);
void PrintBinaryValue(TCHAR* buffer, uint16_t value);
uint16_t Translate_KOI8R(uint8_t ch);

extern const TCHAR* REGISTER_NAME[];

static constexpr int UKNC_SCREEN_WIDTH = 640;
static constexpr int UKNC_SCREEN_HEIGHT = 288;
