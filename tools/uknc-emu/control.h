/*  control.h -- Live Unix domain socket control server (--control-sock)
    and MCP JSON-RPC 2.0 stdio server (--mcp). */
#pragma once

#include "commands.h"

#include <string>
#include <vector>

namespace uknc {

std::string Base64Encode(const uint8_t* data, size_t len);

class ControlSocketServer {
public:
    ControlSocketServer() = default;
    ~ControlSocketServer();

    bool Start(const std::string& sockPath);
    void Stop();
    bool Active() const { return m_listenFd >= 0; }
    const std::string& Path() const { return m_path; }

    // Poll for incoming connections/requests (timeoutMs=0 for non-blocking GUI tick).
    // Returns true if a client requested "quit".
    bool Poll(CommandInterpreter& interp, UkncCore& core, int timeoutMs = 0);

private:
    struct Client {
        int fd = -1;
        std::string inBuf;
    };

    std::string HandleRequest(const std::string& line, CommandInterpreter& interp, UkncCore& core, bool* shouldQuit);

    int m_listenFd = -1;
    std::string m_path;
    std::vector<Client> m_clients;
};

// Run blocking MCP JSON-RPC 2.0 loop on stdin/stdout until EOF or quit.
int RunMcpStdioServer(CommandInterpreter& interp, UkncCore& core, bool traceStderr = false);

} // namespace uknc
