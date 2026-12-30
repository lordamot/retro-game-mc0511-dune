#!/usr/bin/env python3
"""uknc_emu.py -- High-level CLI & Python client for bin/ukncbtl/uknc-emu.

Drives persistent headless or GUI UKNC emulator sessions over --control-sock,
supports automatic build/dune.lst symbol loading, fast boot-snapshot caching,
atomic multi-command batches, symbolic breakpoints/watchpoints, screenshots,
KOI8-R OCR, and structured JSON output.

Examples:
  python3 tools/uknc_emu.py start --disk build/dune.dsk --symbols build/dune.lst
  python3 tools/uknc_emu.py boot-snap
  python3 tools/uknc_emu.py cmd "regs" "chan" "dlist 0 8"
  python3 tools/uknc_emu.py bp set MOVE_TICK
  python3 tools/uknc_emu.py run 100
  python3 tools/uknc_emu.py shot tmp/screen.png
  python3 tools/uknc_emu.py ocr
  python3 tools/uknc_emu.py stop
"""

import argparse
import base64
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_EMU = REPO_ROOT / "bin/ukncbtl/uknc-emu"
DEFAULT_ROM = REPO_ROOT / "bin/ukncbtl/uknc_rom.bin"
DEFAULT_DISK = REPO_ROOT / "build/dune.dsk"
DEFAULT_SYMS = REPO_ROOT / "build/dune.lst"
DEFAULT_SOCK = REPO_ROOT / "tmp/uknc.sock"
DEFAULT_PID = REPO_ROOT / "tmp/uknc.pid"
DEFAULT_SNAP = REPO_ROOT / "tmp/dune_booted.uknc"


class UkncClient:
    """Client for a live uknc-emu instance listening on a Unix domain socket."""

    def __init__(self, sock_path=DEFAULT_SOCK, timeout=30.0):
        self.sock_path = Path(sock_path)
        self.timeout = timeout

    def send(self, command: str) -> dict:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        try:
            s.connect(str(self.sock_path))
            payload = json.dumps({"cmd": command}) + "\n"
            s.sendall(payload.encode("utf-8"))
            buf = b""
            while b"\n" not in buf:
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
            line = buf.split(b"\n", 1)[0].decode("utf-8", errors="replace")
            if not line:
                return {"ok": False, "error": "empty response from emulator"}
            return json.loads(line)
        finally:
            s.close()

    def batch(self, commands) -> dict:
        return self.send("\n".join(commands))

    def status(self) -> dict:
        return self.send("status")

    def screenshot_png(self) -> bytes:
        r = self.send("screenshot -")
        if not r.get("ok") or "png_b64" not in r:
            raise RuntimeError(r.get("error", "screenshot failed"))
        return base64.b64decode(r["png_b64"])


def _find_emu():
    if DEFAULT_EMU.exists():
        return DEFAULT_EMU
    alt = REPO_ROOT / "tmp/uknc-emu/uknc-emu"
    if alt.exists():
        return alt
    sys.exit("error: uknc-emu binary not found (run `make toolchain`)")


def _wait_for_sock(sock_path: Path, timeout=5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if sock_path.exists():
            try:
                c = UkncClient(sock_path, timeout=1.0)
                if c.status().get("ok"):
                    return True
            except OSError:
                pass
        time.sleep(0.05)
    return False


def _start_argv(args, emu, sock_path):
    argv = [str(emu), "--rom", str(args.rom), "--control-sock", str(sock_path)]
    if args.gui:
        argv.append("--gui")
        if args.no_menu:
            argv.append("--no-menu")
        if args.debugger:
            argv.append("--debugger")
        if args.autoboot:
            argv.append("--autoboot")
    else:
        argv.append("--headless")
    if args.disk:
        argv += ["--disk", str(args.disk)]
    if args.hdd:
        argv += ["--hdd1", str(args.hdd)]
    if args.cart:
        argv += ["--cart1", str(args.cart)]
    if args.symbols and Path(args.symbols).exists():
        argv += ["--symbols", str(args.symbols)]
    if args.state:
        if not Path(args.state).exists():
            sys.exit(f"error: state snapshot not found: {args.state}")
        argv += ["--state", str(args.state)]
    if args.no_ay:
        argv.append("--no-ay")
    if args.no_sound:
        argv.append("--no-sound")
    if getattr(args, "mouse", False):
        argv.append("--mouse")
    start_stopped = (not args.gui and not args.autoboot) if args.stopped is None else (args.stopped and not args.autoboot)
    if start_stopped:
        argv.append("--stopped")
    if args.palette:
        argv += ["--palette", args.palette]
    return argv


def cmd_start(args):
    sock_path = Path(args.sock)
    pid_path = Path(args.pid)
    sock_path.parent.mkdir(parents=True, exist_ok=True)
    if sock_path.exists():
        try:
            if UkncClient(sock_path, timeout=0.5).status().get("ok"):
                print(f"uknc-emu already running on {sock_path}")
                return 0
        except OSError:
            sock_path.unlink(missing_ok=True)

    emu = _find_emu()
    argv = _start_argv(args, emu, sock_path)

    pid_path.parent.mkdir(parents=True, exist_ok=True)
    log_path = sock_path.with_suffix(".log")
    with open(log_path, "wb") as logf:
        proc = subprocess.Popen(
            argv, stdout=logf, stderr=logf, start_new_session=True
        )
    pid_path.write_text(f"{proc.pid}\n")
    if not _wait_for_sock(sock_path, timeout=15.0 if args.autoboot else 5.0):
        try:
            proc.terminate()
            proc.wait(timeout=2.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        pid_path.unlink(missing_ok=True)
        sock_path.unlink(missing_ok=True)
        sys.exit(f"error: uknc-emu failed to open {sock_path} (see {log_path})")
    print(f"started uknc-emu pid={proc.pid} sock={sock_path}")
    return 0


def cmd_stop(args):
    sock_path = Path(args.sock)
    pid_path = Path(args.pid)
    if sock_path.exists():
        try:
            UkncClient(sock_path, timeout=2.0).send("quit")
        except OSError:
            pass
    if pid_path.exists():
        try:
            pid = int(pid_path.read_text().strip())
            for _ in range(20):
                try:
                    os.kill(pid, 0)
                    time.sleep(0.05)
                except ProcessLookupError:
                    break
            else:
                os.kill(pid, signal.SIGTERM)
        except (ValueError, ProcessLookupError, PermissionError):
            pass
        pid_path.unlink(missing_ok=True)
    sock_path.unlink(missing_ok=True)
    print("stopped uknc-emu")
    return 0


def cmd_boot_snap(args):
    snap = Path(args.snap).resolve()
    disk = Path(args.disk).resolve()
    client = UkncClient(args.sock, timeout=60.0)
    if not args.force and snap.exists() and (not disk.exists() or snap.stat().st_mtime >= disk.stat().st_mtime):
        cmds = []
        if disk.exists():
            cmds.append(f'disk1 attach "{disk}"')
        cmds.append(f'stateload "{snap}"')
        r = client.batch(cmds)
        if not r.get("ok"):
            sys.exit(f"error: {r.get('error')}")
        print(f"restored cached boot snapshot {snap} (0 ms boot)")
        return 0

    snap.parent.mkdir(parents=True, exist_ok=True)
    r = client.batch([
        "pause",
        "reset",
        f'disk1 attach "{disk}"',
        "run 900",
        "press 030 5",
        "run 30",
        "press 153 5",
        f"run {args.boot_frames}",
        f'statesave "{snap}"',
    ])
    if not r.get("ok"):
        sys.exit(f"error: {r.get('error')}\n{r.get('output', '')}")
    print(f"booted {disk} and saved snapshot {snap}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Control a live uknc-emu instance.")
    ap.add_argument("--sock", default=str(DEFAULT_SOCK))
    ap.add_argument("--pid", default=str(DEFAULT_PID))
    ap.add_argument("--json", action="store_true", dest="as_json")

    sub = ap.add_subparsers(dest="sub", required=True)

    p_start = sub.add_parser("start", help="Launch background uknc-emu daemon (headless or GUI)")
    p_start.add_argument("--rom", default=str(DEFAULT_ROM))
    p_start.add_argument("--disk", default=str(DEFAULT_DISK))
    p_start.add_argument("--hdd")
    p_start.add_argument("--cart")
    p_start.add_argument("--symbols", default=str(DEFAULT_SYMS))
    p_start.add_argument("--state")
    p_start.add_argument("--gui", action="store_true")
    p_start.add_argument("--no-menu", action="store_true")
    p_start.add_argument("--debugger", action="store_true")
    p_start.add_argument("--autoboot", action="store_true")
    p_start.add_argument("--no-ay", action="store_true")
    p_start.add_argument("--no-sound", action="store_true")
    p_start.add_argument("--mouse", action="store_true", help="Enable Kakave+ mouse on PPU port 177400")
    p_start.add_argument("--stopped", action="store_true", default=None)
    p_start.add_argument("--running", action="store_false", dest="stopped")
    p_start.add_argument("--palette", choices=["grb", "rgb"], default="grb")
    p_start.set_defaults(func=cmd_start)

    p_stop = sub.add_parser("stop", help="Stop running daemon")
    p_stop.set_defaults(func=cmd_stop)

    p_snap = sub.add_parser("boot-snap", help="Boot disk once and cache/restore snapshot")
    p_snap.add_argument("--disk", default=str(DEFAULT_DISK))
    p_snap.add_argument("--snap", default=str(DEFAULT_SNAP))
    p_snap.add_argument("--boot-frames", type=int, default=2200)
    p_snap.add_argument("--force", action="store_true")
    p_snap.set_defaults(func=cmd_boot_snap)

    p_cmd = sub.add_parser("cmd", help="Execute one or more commands atomically")
    p_cmd.add_argument("commands", nargs="+")

    p_status = sub.add_parser("status", help="Show live machine status")
    p_regs = sub.add_parser("regs", help="Show CPU/PPU registers")
    p_regs.add_argument("which", nargs="?", default="both")

    p_run = sub.add_parser("run", help="Advance N frames (50 Hz)")
    p_run.add_argument("frames", type=int)

    p_shot = sub.add_parser("shot", help="Save colour PNG/BMP screenshot")
    p_shot.add_argument("path")

    p_ocr = sub.add_parser("ocr", help="KOI8-R OCR screen to UTF-8 text")

    p_bp = sub.add_parser("bp", help="Manage breakpoints (list|set|del|clear)")
    p_bp.add_argument("op", choices=["list", "set", "del", "clear"])
    p_bp.add_argument("target", nargs="?")
    p_bp.add_argument("--proc", choices=["cpu", "ppu"], default="cpu")

    args = ap.parse_args(argv)
    if hasattr(args, "func"):
        return args.func(args)

    c = UkncClient(args.sock)
    if args.sub == "cmd":
        r = c.batch(args.commands)
    elif args.sub == "status":
        r = c.status()
    elif args.sub == "regs":
        r = c.send(f"regs {args.which}")
    elif args.sub == "run":
        r = c.send(f"run {args.frames}")
    elif args.sub == "shot":
        if args.path == "-":
            r = c.send("screenshot -")
        else:
            out_path = Path(args.path).resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            r = c.send(f'screenshot "{out_path}"')
    elif args.sub == "ocr":
        r = c.send("screentext")
    elif args.sub == "bp":
        if args.op == "list":
            r = c.send("b")
        elif args.op == "clear":
            r = c.send(f"bc {args.proc}")
        elif args.op == "set":
            if not args.target:
                sys.exit("error: bp set requires TARGET address or symbol")
            r = c.send(f"b {args.proc} {args.target}")
        else:
            if not args.target:
                sys.exit("error: bp del requires TARGET address or symbol")
            r = c.send(f"bc {args.proc} {args.target}")
    else:
        sys.exit(2)

    if args.as_json:
        print(json.dumps(r, indent=2))
    else:
        if r.get("output"):
            sys.stdout.write(r["output"])
        if not r.get("ok"):
            sys.stderr.write(f"error: {r.get('error', 'unknown')}\n")
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
