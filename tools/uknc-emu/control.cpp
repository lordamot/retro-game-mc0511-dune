/*  control.cpp -- Unix domain socket control server & MCP JSON-RPC 2.0 stdio server. */
#include "control.h"

#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <iostream>
#include <poll.h>
#include <sstream>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

namespace uknc {

std::string Base64Encode(const uint8_t* data, size_t len)
{
    static const char* kTbl = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    std::string out;
    out.reserve(((len + 2) / 3) * 4);
    for (size_t i = 0; i < len; i += 3) {
        uint32_t v = ((uint32_t)data[i]) << 16;
        if (i + 1 < len) v |= ((uint32_t)data[i + 1]) << 8;
        if (i + 2 < len) v |= (uint32_t)data[i + 2];
        out.push_back(kTbl[(v >> 18) & 63]);
        out.push_back(kTbl[(v >> 12) & 63]);
        out.push_back((i + 1 < len) ? kTbl[(v >> 6) & 63] : '=');
        out.push_back((i + 2 < len) ? kTbl[v & 63] : '=');
    }
    return out;
}

// =========================================================================
// Minimal JSON field extractor for flat/nested JSON-RPC objects
// =========================================================================

namespace {

void SkipWs(const std::string& s, size_t& i)
{
    while (i < s.size() && (s[i] == ' ' || s[i] == '\t' || s[i] == '\r' || s[i] == '\n')) i++;
}

bool ParseJsonString(const std::string& s, size_t& i, std::string& out)
{
    SkipWs(s, i);
    if (i >= s.size() || s[i] != '"') return false;
    i++;
    out.clear();
    while (i < s.size() && s[i] != '"') {
        if (s[i] == '\\' && i + 1 < s.size()) {
            i++;
            char c = s[i++];
            switch (c) {
                case 'b': out.push_back('\b'); break;
                case 'f': out.push_back('\f'); break;
                case 'n': out.push_back('\n'); break;
                case 'r': out.push_back('\r'); break;
                case 't': out.push_back('\t'); break;
                case '"': out.push_back('"'); break;
                case '\\': out.push_back('\\'); break;
                case '/': out.push_back('/'); break;
                case 'u':
                    if (i + 4 <= s.size() &&
                        isxdigit((unsigned char)s[i]) && isxdigit((unsigned char)s[i + 1]) &&
                        isxdigit((unsigned char)s[i + 2]) && isxdigit((unsigned char)s[i + 3])) {
                        unsigned code = 0;
                        for (int k = 0; k < 4; k++) {
                            char h = s[i + k];
                            unsigned d = (h >= '0' && h <= '9') ? (unsigned)(h - '0') :
                                         (h >= 'a' && h <= 'f') ? (unsigned)(10 + h - 'a') :
                                                                  (unsigned)(10 + h - 'A');
                            code = (code << 4) | d;
                        }
                        if (code < 0x80) {
                            out.push_back((char)code);
                        } else if (code < 0x800) {
                            out.push_back((char)(0xC0 | (code >> 6)));
                            out.push_back((char)(0x80 | (code & 0x3F)));
                        } else {
                            out.push_back((char)(0xE0 | (code >> 12)));
                            out.push_back((char)(0x80 | ((code >> 6) & 0x3F)));
                            out.push_back((char)(0x80 | (code & 0x3F)));
                        }
                        i += 4;
                    } else {
                        return false;
                    }
                    break;
                default: out.push_back(c); break;
            }
        } else {
            out.push_back(s[i++]);
        }
    }
    if (i >= s.size() || s[i] != '"') return false;
    i++;
    return true;
}

// Skip any JSON value and return raw substring
bool ExtractJsonValueRaw(const std::string& s, size_t& i, std::string& rawOut)
{
    SkipWs(s, i);
    if (i >= s.size()) return false;
    size_t start = i;
    if (s[i] == '"') {
        std::string tmp;
        if (!ParseJsonString(s, i, tmp)) return false;
        rawOut = s.substr(start, i - start);
        return true;
    }
    if (s[i] == '{' || s[i] == '[') {
        char open = s[i], close = (open == '{') ? '}' : ']';
        int depth = 0;
        bool inStr = false;
        while (i < s.size()) {
            char c = s[i++];
            if (inStr) {
                if (c == '\\' && i < s.size()) i++;
                else if (c == '"') inStr = false;
            } else {
                if (c == '"') inStr = true;
                else if (c == open) depth++;
                else if (c == close && --depth == 0) break;
            }
        }
        rawOut = s.substr(start, i - start);
        return depth == 0;
    }
    while (i < s.size() && s[i] != ',' && s[i] != '}' && s[i] != ']' &&
           !isspace((unsigned char)s[i])) i++;
    rawOut = s.substr(start, i - start);
    return !rawOut.empty();
}

// Find a top-level key inside a JSON object string "{ ... }"
bool FindJsonField(const std::string& obj, const std::string& key, std::string& rawVal)
{
    size_t i = 0;
    SkipWs(obj, i);
    if (i >= obj.size() || obj[i] != '{') return false;
    i++;
    while (i < obj.size()) {
        SkipWs(obj, i);
        if (i < obj.size() && obj[i] == '}') return false;
        std::string k;
        if (!ParseJsonString(obj, i, k)) return false;
        SkipWs(obj, i);
        if (i >= obj.size() || obj[i] != ':') return false;
        i++;
        std::string v;
        if (!ExtractJsonValueRaw(obj, i, v)) return false;
        if (k == key) { rawVal = v; return true; }
        SkipWs(obj, i);
        if (i < obj.size() && obj[i] == ',') i++;
    }
    return false;
}

bool FindJsonString(const std::string& obj, const std::string& key, std::string& out)
{
    std::string raw;
    if (!FindJsonField(obj, key, raw)) return false;
    size_t i = 0;
    return ParseJsonString(raw, i, out);
}

bool FindJsonInt(const std::string& obj, const std::string& key, int& out)
{
    std::string raw;
    if (!FindJsonField(obj, key, raw)) return false;
    char* end = nullptr;
    long v = strtol(raw.c_str(), &end, 10);
    if (end == raw.c_str()) return false;
    out = (int)v;
    return true;
}

bool IsValidJsonRpcId(const std::string& raw)
{
    if (raw.empty()) return false;
    if (raw == "null") return true;
    if (raw.front() == '"') {
        size_t i = 0;
        std::string tmp;
        return ParseJsonString(raw, i, tmp) && i == raw.size();
    }
    size_t j = (raw[0] == '-') ? 1 : 0;
    if (j >= raw.size()) return false;
    for (; j < raw.size(); j++)
        if (!isdigit((unsigned char)raw[j])) return false;
    return true;
}

bool WriteAll(int fd, const std::string& data)
{
    size_t off = 0;
    int stalls = 0;
    while (off < data.size()) {
        ssize_t n = send(fd, data.data() + off, data.size() - off, MSG_NOSIGNAL);
        if (n <= 0) {
            if (n < 0 && errno == EINTR) continue;
            if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK) && stalls < 50) {
                stalls++;
                pollfd pfd{fd, POLLOUT, 0};
                int pr;
                do { pr = poll(&pfd, 1, 100); } while (pr < 0 && errno == EINTR);
                if (pr > 0) continue;
            }
            return false;
        }
        stalls = 0;
        off += (size_t)n;
    }
    return true;
}

} // namespace

// =========================================================================
// ControlSocketServer
// =========================================================================

ControlSocketServer::~ControlSocketServer()
{
    Stop();
}

bool ControlSocketServer::Start(const std::string& sockPath)
{
    Stop();
    unlink(sockPath.c_str());

    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) return false;
    int flags = fcntl(fd, F_GETFL, 0);
    if (flags >= 0) fcntl(fd, F_SETFL, flags | O_NONBLOCK);

    sockaddr_un addr{};
    addr.sun_family = AF_UNIX;
    if (sockPath.size() >= sizeof(addr.sun_path)) {
        close(fd);
        return false;
    }
    strncpy(addr.sun_path, sockPath.c_str(), sizeof(addr.sun_path) - 1);

    if (bind(fd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) < 0 || listen(fd, 8) < 0) {
        close(fd);
        return false;
    }
    m_listenFd = fd;
    m_path = sockPath;
    return true;
}

void ControlSocketServer::Stop()
{
    for (auto& c : m_clients) {
        if (c.fd >= 0) close(c.fd);
    }
    m_clients.clear();
    if (m_listenFd >= 0) {
        close(m_listenFd);
        m_listenFd = -1;
    }
    if (!m_path.empty()) {
        unlink(m_path.c_str());
        m_path.clear();
    }
}

std::string ControlSocketServer::HandleRequest(
    const std::string& line, CommandInterpreter& interp, UkncCore& core, bool* shouldQuit)
{
    std::string trimmed = line;
    while (!trimmed.empty() && (trimmed.back() == '\r' || trimmed.back() == '\n')) trimmed.pop_back();
    if (trimmed.empty()) return {};

    std::string cmdText = trimmed;
    bool isBatch = false;
    if (!trimmed.empty() && trimmed[0] == '{') {
        std::string extracted;
        if (FindJsonString(trimmed, "cmd", extracted) || FindJsonString(trimmed, "commands", extracted)) {
            cmdText = extracted;
            isBatch = (cmdText.find('\n') != std::string::npos);
        }
    }

    bool prevJson = interp.JsonMode();
    interp.SetJsonMode(false);
    CommandResult cr = isBatch ? interp.ExecuteBatch(cmdText) : interp.ExecuteLine(cmdText);
    interp.SetJsonMode(prevJson);
    if (cr.shouldQuit) *shouldQuit = true;

    std::ostringstream js;
    js << "{\"ok\":" << (cr.ok ? "true" : "false")
       << ",\"quit\":" << (cr.shouldQuit ? "true" : "false")
       << ",\"output\":\"" << CommandInterpreter::JsonEscape(cr.output) << "\""
       << ",\"error\":\"" << CommandInterpreter::JsonEscape(cr.error) << "\""
       << ",\"status\":" << interp.BuildStatusJson();
    if (!cr.pngBytes.empty()) {
        js << ",\"png_b64\":\"" << Base64Encode(cr.pngBytes.data(), cr.pngBytes.size()) << "\"";
    }
    js << "}\n";
    return js.str();
}

bool ControlSocketServer::Poll(CommandInterpreter& interp, UkncCore& core, int timeoutMs)
{
    if (m_listenFd < 0) return false;

    std::vector<pollfd> pfds;
    pfds.reserve(1 + m_clients.size());
    pfds.push_back({m_listenFd, POLLIN, 0});
    for (auto& c : m_clients) pfds.push_back({c.fd, POLLIN, 0});

    int r = poll(pfds.data(), (nfds_t)pfds.size(), timeoutMs);
    if (r <= 0) return false;

    // Accept new clients
    if (pfds[0].revents & POLLIN) {
        for (;;) {
            int cfd = accept(m_listenFd, nullptr, nullptr);
            if (cfd < 0) break;
            int fl = fcntl(cfd, F_GETFL, 0);
            if (fl >= 0) fcntl(cfd, F_SETFL, fl | O_NONBLOCK);
            m_clients.push_back({cfd, {}});
        }
    }

    bool shouldQuit = false;
    for (size_t idx = 1; idx < pfds.size(); idx++) {
        if (!(pfds[idx].revents & (POLLIN | POLLHUP | POLLERR))) continue;
        auto& c = m_clients[idx - 1];
        char buf[4096];
        bool dead = false;
        bool overflow = false;
        constexpr size_t kMaxClientBuf = 1024 * 1024;
        for (;;) {
            ssize_t n = read(c.fd, buf, sizeof(buf));
            if (n > 0) {
                if (c.inBuf.size() + (size_t)n > kMaxClientBuf) {
                    overflow = true;
                    dead = true;
                    break;
                }
                c.inBuf.append(buf, (size_t)n);
            } else if (n == 0) {
                dead = true;
                break;
            } else {
                if (errno == EINTR) continue;
                if (errno == EAGAIN || errno == EWOULDBLOCK) break;
                dead = true;
                break;
            }
        }
        while (!overflow && !shouldQuit) {
            auto nl = c.inBuf.find('\n');
            if (nl == std::string::npos) break;
            std::string line = c.inBuf.substr(0, nl);
            c.inBuf.erase(0, nl + 1);
            std::string reply = HandleRequest(line, interp, core, &shouldQuit);
            if (!reply.empty() && !WriteAll(c.fd, reply)) {
                dead = true;
                break;
            }
        }
        if (dead) {
            close(c.fd);
            c.fd = -1;
        }
        if (shouldQuit) break;
    }

    m_clients.erase(
        std::remove_if(m_clients.begin(), m_clients.end(), [](const Client& c) { return c.fd < 0; }),
        m_clients.end());

    return shouldQuit;
}

// =========================================================================
// MCP JSON-RPC 2.0 Stdio Server (--mcp)
// =========================================================================

int RunMcpStdioServer(CommandInterpreter& interp, UkncCore& core, bool traceStderr)
{
    auto sendMsg = [&](const std::string& json) {
        if (traceStderr) fprintf(stderr, "[mcp->client] %s\n", json.c_str());
        fwrite(json.data(), 1, json.size(), stdout);
        fputc('\n', stdout);
        fflush(stdout);
    };

    std::string line;
    while (!StopRequested() && std::getline(std::cin, line)) {
        while (!line.empty() && (line.back() == '\r' || line.back() == '\n')) line.pop_back();
        if (line.empty()) continue;
        if (traceStderr) fprintf(stderr, "[client->mcp] %s\n", line.c_str());

        std::string method;
        std::string idRaw;
        bool hasId = FindJsonField(line, "id", idRaw);
        FindJsonString(line, "method", method);

        if (method == "notifications/initialized" || !hasId)
            continue;
        if (!IsValidJsonRpcId(idRaw))
            idRaw = "null";

        if (method == "initialize") {
            sendMsg("{\"jsonrpc\":\"2.0\",\"id\":" + idRaw +
                    ",\"result\":{\"protocolVersion\":\"2024-11-05\","
                    "\"capabilities\":{\"tools\":{}},"
                    "\"serverInfo\":{\"name\":\"uknc-emu\",\"version\":\"1.0.0\"}}}");
            continue;
        }
        if (method == "ping") {
            sendMsg("{\"jsonrpc\":\"2.0\",\"id\":" + idRaw + ",\"result\":{}}");
            continue;
        }
        if (method == "tools/list") {
            sendMsg(
                "{\"jsonrpc\":\"2.0\",\"id\":" + idRaw + ",\"result\":{\"tools\":["
                "{\"name\":\"uknc_run\",\"description\":\"Execute one or more UKNC debugger/emulator commands atomically (newline-separated) on the live UKNC VM.\","
                "\"inputSchema\":{\"type\":\"object\",\"properties\":{\"commands\":{\"type\":\"string\",\"description\":\"One or more UKNC commands separated by newlines\"}},\"required\":[\"commands\"]}},"
                "{\"name\":\"uknc_screenshot\",\"description\":\"Capture the current 640x288 colour UKNC screen as a PNG image.\","
                "\"inputSchema\":{\"type\":\"object\",\"properties\":{\"wait_frames\":{\"type\":\"integer\",\"description\":\"Optional frames (50 Hz) to advance before capture\"}}}},"
                "{\"name\":\"uknc_status\",\"description\":\"Return live UKNC machine status, uptime, palette, AY state, and both CPU & PPU registers.\","
                "\"inputSchema\":{\"type\":\"object\",\"properties\":{}}},"
                "{\"name\":\"uknc_devices\",\"description\":\"List all emulated UKNC devices.\","
                "\"inputSchema\":{\"type\":\"object\",\"properties\":{}}},"
                "{\"name\":\"uknc_describe\",\"description\":\"Inspect live state and commands for one UKNC device (cpu, ppu, fdd, hdd, cart, ay, mouse, chan, timer, video, kbd).\","
                "\"inputSchema\":{\"type\":\"object\",\"properties\":{\"device\":{\"type\":\"string\"}},\"required\":[\"device\"]}}"
                "]}}");
            continue;
        }
        if (method == "tools/call") {
            std::string paramsRaw, toolName, argsRaw;
            FindJsonField(line, "params", paramsRaw);
            FindJsonString(paramsRaw, "name", toolName);
            FindJsonField(paramsRaw, "arguments", argsRaw);

            bool prevJson = interp.JsonMode();
            interp.SetJsonMode(false);

            if (toolName == "uknc_run") {
                std::string cmds;
                FindJsonString(argsRaw, "commands", cmds);
                CommandResult cr = interp.ExecuteBatch(cmds);
                std::string text = cr.output;
                if (!cr.ok && !cr.error.empty() && text.find(cr.error) == std::string::npos)
                    text += "error: " + cr.error + "\n";
                std::ostringstream resp;
                resp << "{\"jsonrpc\":\"2.0\",\"id\":" << idRaw << ",\"result\":{\"content\":["
                     << "{\"type\":\"text\",\"text\":\"" << CommandInterpreter::JsonEscape(text) << "\"}";
                if (!cr.pngBytes.empty()) {
                    resp << ",{\"type\":\"image\",\"data\":\""
                         << Base64Encode(cr.pngBytes.data(), cr.pngBytes.size())
                         << "\",\"mimeType\":\"image/png\"}";
                }
                resp << "],\"isError\":" << (cr.ok ? "false" : "true") << "}}";
                sendMsg(resp.str());
                interp.SetJsonMode(prevJson);
                if (cr.shouldQuit) break;
                continue;
            }
            if (toolName == "uknc_screenshot") {
                int wf = 0;
                if (FindJsonInt(argsRaw, "wait_frames", wf) && wf > 0)
                    core.RunFrames(wf);
                auto png = core.CaptureScreenshotPNGBytes();
                std::ostringstream resp;
                resp << "{\"jsonrpc\":\"2.0\",\"id\":" << idRaw << ",\"result\":{\"content\":["
                     << "{\"type\":\"image\",\"data\":\"" << Base64Encode(png.data(), png.size())
                     << "\",\"mimeType\":\"image/png\"}]}}";
                sendMsg(resp.str());
                interp.SetJsonMode(prevJson);
                continue;
            }
            if (toolName == "uknc_status") {
                std::string st = interp.BuildStatusJson();
                sendMsg("{\"jsonrpc\":\"2.0\",\"id\":" + idRaw +
                        ",\"result\":{\"content\":[{\"type\":\"text\",\"text\":\"" +
                        CommandInterpreter::JsonEscape(st) + "\"}]}}");
                interp.SetJsonMode(prevJson);
                continue;
            }
            if (toolName == "uknc_devices") {
                auto cr = interp.ExecuteLine("devices");
                sendMsg("{\"jsonrpc\":\"2.0\",\"id\":" + idRaw +
                        ",\"result\":{\"content\":[{\"type\":\"text\",\"text\":\"" +
                        CommandInterpreter::JsonEscape(cr.output) + "\"}]}}");
                interp.SetJsonMode(prevJson);
                continue;
            }
            if (toolName == "uknc_describe") {
                std::string dev;
                FindJsonString(argsRaw, "device", dev);
                auto cr = interp.ExecuteLine("describe " + dev);
                sendMsg("{\"jsonrpc\":\"2.0\",\"id\":" + idRaw +
                        ",\"result\":{\"content\":[{\"type\":\"text\",\"text\":\"" +
                        CommandInterpreter::JsonEscape(cr.ok ? cr.output : cr.error) +
                        "\"}],\"isError\":" + (cr.ok ? "false" : "true") + "}}");
                interp.SetJsonMode(prevJson);
                continue;
            }
            interp.SetJsonMode(prevJson);
            sendMsg("{\"jsonrpc\":\"2.0\",\"id\":" + idRaw +
                    ",\"error\":{\"code\":-32601,\"message\":\"unknown tool: " +
                    CommandInterpreter::JsonEscape(toolName) + "\"}}");
            continue;
        }

        sendMsg("{\"jsonrpc\":\"2.0\",\"id\":" + idRaw +
                ",\"error\":{\"code\":-32601,\"message\":\"method not found\"}}");
    }
    return 0;
}

} // namespace uknc
