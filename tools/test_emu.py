#!/usr/bin/env python3
"""test_emu.py -- Regression suite for the unified bin/ukncbtl/uknc-emu
emulator & debugger (headless CLI, control socket, MCP stdio, SDL2+ImGui GUI,
breakpoints, watchpoints, history ring, snapshots, peripherals, symbols).
"""

import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
EMU = REPO_ROOT / "bin/ukncbtl/uknc-emu"
MACRO11 = REPO_ROOT / "bin/macro11/macro11"
ROM = REPO_ROOT / "bin/ukncbtl/uknc_rom.bin"
DSK = REPO_ROOT / "build/dune.dsk"
LST = REPO_ROOT / "build/dune.lst"

sys.path.insert(0, str(REPO_ROOT / "tools"))
import uknc_control
import uknc_emu


def main():
    failures = []

    def check(ok, title, detail=""):
        mark = "ok  " if ok else "FAIL"
        tail = f"  - {detail}" if detail else ""
        print(f"  {mark}  {title}{tail}")
        if not ok:
            failures.append(title)

    print("test_emu: unified uknc-emu instrumentation & modes self-test")

    # 1. Built-in --selftest (standard + --strict-hw)
    with ThreadPoolExecutor(max_workers=2) as ex:
        f1 = ex.submit(subprocess.run, [str(EMU), "--rom", str(ROM), "--selftest"],
                       capture_output=True, text=True)
        f2 = ex.submit(subprocess.run, [str(EMU), "--rom", str(ROM), "--strict-hw", "--selftest"],
                       capture_output=True, text=True)
        r, r_rh = f1.result(), f2.result()
    check(r.returncode == 0 and "SELFTEST OK" in r.stdout
          and r_rh.returncode == 0 and "SELFTEST OK" in r_rh.stdout,
          "uknc-emu --selftest & --strict-hw --selftest (RAM, PPU BP, history, snapshot, PNG, OCR, dlist, AY)",
          f"std=({r.stdout.strip()}) strict=({r_rh.stdout.strip()})")

    # 2. MCP JSON-RPC 2.0 stdio server (incl. ping, devices, describe, unknown method/tool) + SIGINT clean exit
    mcp_in = "\n".join([
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                    "params": {"name": "uknc_status", "arguments": {}}}),
        json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                    "params": {"name": "uknc_run",
                               "arguments": {"commands": "run 10\nregs\nchan\ntimer"}}}),
        json.dumps({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                    "params": {"name": "uknc_screenshot", "arguments": {"wait_frames": 2}}}),
        json.dumps({"jsonrpc": "2.0", "id": 6, "method": "ping", "params": {}}),
        json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                    "params": {"name": "uknc_devices", "arguments": {}}}),
        json.dumps({"jsonrpc": "2.0", "id": 8, "method": "tools/call",
                    "params": {"name": "uknc_describe", "arguments": {"device": "ay"}}}),
        json.dumps({"jsonrpc": "2.0", "id": 11, "method": "tools/call",
                    "params": {"name": "uknc_describe", "arguments": {"device": "mouse"}}}),
        json.dumps({"jsonrpc": "2.0", "id": 9, "method": "no/such_method", "params": {}}),
        json.dumps({"jsonrpc": "2.0", "id": 10, "method": "tools/call",
                    "params": {"name": "no_such_tool", "arguments": {}}}),
    ]) + "\n"
    r = subprocess.run([str(EMU), "--mcp", "--rom", str(ROM)],
                       input=mcp_in, capture_output=True, text=True, timeout=15)
    lines = [l for l in r.stdout.splitlines() if l.strip()]
    mcp_ok = (r.returncode == 0 and len(lines) == 11)
    if mcp_ok:
        msgs = [json.loads(l) for l in lines]
        tools = [t["name"] for t in msgs[1]["result"]["tools"]]
        shot_img = msgs[4]["result"]["content"][0]
        mcp_ok = ("uknc_run" in tools and "uknc_screenshot" in tools
                  and shot_img["type"] == "image"
                  and shot_img["mimeType"] == "image/png"
                  and len(shot_img["data"]) > 1000
                  and "result" in msgs[5]
                  and "fdd" in msgs[6]["result"]["content"][0]["text"].lower()
                  and "mouse" in msgs[6]["result"]["content"][0]["text"].lower()
                  and "177360" in msgs[7]["result"]["content"][0]["text"]
                  and "177400" in msgs[8]["result"]["content"][0]["text"]
                  and msgs[9].get("error", {}).get("code") == -32601
                  and msgs[10].get("error", {}).get("code") == -32601)
    # SIGINT must interrupt blocking stdin read cleanly (SA_RESTART disabled);
    # synchronize via ping round-trip first so sigaction & getline are guaranteed active!
    sig_p = subprocess.Popen([str(EMU), "--mcp", "--rom", str(ROM)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
    sig_ok = False
    try:
        sig_p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 99, "method": "ping", "params": {}}) + "\n")
        sig_p.stdin.flush()
        pong = sig_p.stdout.readline()
        if '"id":99' in pong:
            sig_p.send_signal(signal.SIGINT)
            sig_ok = (sig_p.wait(timeout=3.0) == 0)
    except subprocess.TimeoutExpired:
        sig_p.kill()
        sig_p.wait()
    finally:
        for strm in (sig_p.stdin, sig_p.stdout, sig_p.stderr):
            if strm:
                strm.close()
    check(mcp_ok and sig_ok,
          "MCP stdio JSON-RPC 2.0 (init/list/status/run/PNG/ping/devices/describe/errors) + SIGINT exit",
          f"responses={len(lines)} sig_ok={sig_ok}")

    # 3. Control-socket daemon + symbols + watchpoint + BP continue + WAIT step + asm + history + OCR
    with tempfile.TemporaryDirectory(prefix="uknc_emu_test_") as td:
        td = Path(td)
        sock = td / "emu.sock"
        argv = [str(EMU), "--headless", "--rom", str(ROM),
                "--control-sock", str(sock), "--stopped", "--no-ay"]
        if DSK.exists():
            argv += ["--disk", str(DSK)]
        if LST.exists():
            argv += ["--symbols", str(LST)]
        proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            ready = uknc_emu._wait_for_sock(sock, timeout=5.0)
            check(ready, "headless --control-sock daemon startup (--no-ay, --stopped)")
            if ready:
                c = uknc_emu.UkncClient(sock)
                st = c.status()
                check(st["ok"] and st["status"]["ay"] is False and st["status"]["running"] is False,
                      "structured JSON status (--no-ay, paused state)")

                if LST.exists():
                    import symaddr as _sa
                    _syms = _sa.symbols(LST)
                    _fc = _syms["FRAME_CNT"]
                    _rt = _syms["RT_REPORT"]
                    # Verify 100% symbol-table parity (incl. .BYTE/.ASCII labels like PMM_TAB/SFX_CH/RT_PPERR)
                    r_ld = c.send(f"sym load {LST}")
                    m_cnt = re.search(r"Loaded (\d+) symbols", r_ld.get("output", ""))
                    emu_cnt = int(m_cnt.group(1)) if m_cnt else -1
                    sample_syms = ["FRAME_CNT", "MOVE_TICK", "BATTLE_LOOP", "RT_REPORT",
                                   "PMM_TAB", "SFX_CH_CPU", "RT_PPERR", "PP_START", "PP_END"]
                    rs = c.batch(["sym FRAME_CNT-2"] + [f"sym {n}" for n in sample_syms])
                    all_match = all(f"{n} = {_syms[n]:06o}" in rs["output"] for n in sample_syms)
                    check(rs["ok"] and emu_cnt == len(_syms) and all_match
                          and f"{_fc - 2:06o} =" in rs["output"],
                          "MACRO-11 .lst symbol table 100% parity (count, .BYTE/.ASCII labels, SYM-off, .MCALL)",
                          f"emu={emu_cnt} symaddr={len(_syms)} sample_match={all_match}")

                # History + live watchpoint + BP continue + StepInto WAIT + bare d/m + chan N/A + describe cart
                rb = c.batch([
                    "history on",
                    "pokecpu 002000 012345",
                    "peekcpu 002000",
                    "pokeppu 004000 054321",
                    "peekppu 004000",
                    "watch ppu 004200",
                    "watch",
                    "run 2",
                    # Trigger live PPU watchpoint on 004200 & verify watchpoint stops execution!
                    "pokeppu 004200 000000",
                    "asm ppu 004100 MOV #777, @#004200",
                    "asm ppu 004106 NOP",
                    "asm ppu 004110 NOP",
                    "asm ppu 004112 WAIT",
                    "ppu",
                    "rpc=004100",
                    "run 1",
                    "peekppu 004200",
                    "watchc 1",
                    # BP continue must advance past BP instead of re-triggering on same PC
                    "b ppu 004106",
                    "rpc=004100",
                    "run 1",
                    "regs ppu",
                    "run 1",
                    "regs ppu",
                    "bc ppu 004106",
                    # step N must stop immediately on Watchpoint (not keep stepping!)
                    "watch ppu 004200",
                    "pokeppu 004200 000000",
                    "rpc=004100",
                    "step ppu 5",
                    "regs ppu",
                    "watchc 2",
                    # StepInto on WAIT with IRQs & V100 EVNT enabled wakes via SystemFrame (no stall!)
                    "run 15",
                    "pokeppu 177054 000001",
                    "rps=000000",
                    "rpc=004112",
                    "step ppu 2",
                    # Valid ROM/Cart reads + bare d/m continuation
                    "peekrom 000000",
                    "peekcart 1 000000",
                    "d ppu 004100 2",
                    "d",
                    "m ppu 004100 4",
                    "m",
                    "history ppu 10",
                    "dlist 0 6",
                    "chan",
                    "timer",
                    "devices",
                    "describe ay",
                    "describe cart",
                    "screentext",
                    "history off",
                ])
                out_rb = rb["output"]
                r_oob1 = c.send("peekrom 100000")
                r_oob2 = c.send("peekcart 1 060000")
                r_badwav = c.send("wav /nonexistent_uknc_dir_xyz/bad.wav")
                oob_ok = ((not r_oob1["ok"]) and "out of range" in r_oob1.get("error", "")
                          and (not r_oob2["ok"]) and "out of range" in r_oob2.get("error", "")
                          and (not r_badwav["ok"]))
                # Check BP hit at 004106 then advanced past 004106 on next run, and step stopped at WP (PC=004106)
                reg_pcs = re.findall(r"^PPU PC=([0-7]{6})", out_rb, re.M)
                bp_cont_ok = ("Stopped at PPU breakpoint 004106" in out_rb
                              and len(reg_pcs) >= 3 and reg_pcs[0] == "004106" and reg_pcs[1] != "004106"
                              and reg_pcs[2] == "004106" and "Stopped at watchpoint #2" in out_rb
                              and "[stalled]" not in out_rb)
                bare_dm_ok = ("004106:" in out_rb and "004110:" in out_rb and "004120:" in out_rb)
                chan_na_ok = ("CH2:" in out_rb and "CPU_RX(N/A)" in out_rb and "PPU_TX(N/A)" in out_rb)
                cart_ok = ("cart1: empty" in out_rb and "cart2: empty" in out_rb)
                check(rb["ok"] and "012345" in out_rb and "054321" in out_rb
                      and "ppu:004200" in out_rb and "Stopped at watchpoint #1" in out_rb
                      and "004200 = 000777" in out_rb and oob_ok
                      and bp_cont_ok and bare_dm_ok and chan_na_ok
                      and cart_ok and "Timer:" in out_rb
                      and "PPU history (10" in out_rb,
                      "atomic batch: watchpoint #1, BP continue, WAIT step, bare d/m, CH2 N/A, cart, history, OCR")

                # Inline KM1801VM2/PDP-11 assembler + region export (.mac & .lst) + macro11 re-assembly
                mac_out = td / "region.mac"
                lst_out = td / "region.lst"
                ra_cmds = [
                    "asm cpu 002100 MOV #1234, R0",
                    "asm cpu 002104 ADD 10(R1), R0",
                    "asm cpu 002110 BNE 002100",
                    "asm cpu 002112 RET",
                    # Round-3 asm regressions: unary - left-to-right (-10+2 == -6 == 177772) & CLNZ (000254)
                    "asm cpu 002120 MOV #-10+2, R0",
                    "asm cpu 002124 CLNZ",
                    "peekcpu 002122",
                    "peekcpu 002124",
                    # Round-5 disasm-export: external symbol EQU + VM2-only/composite-CC (.WORD) + CLRB 2-word + interior addr
                    "asm cpu 002114 MOV #002102, R2",       # 002102 is interior of 002100 -> must NOT emit L002102!
                    "pokecpu 002126 000012",                # VM2-only START opcode -> must export as .WORD 000012
                    "asm cpu 002130 CLRB @#002200",         # standard 2-word CLRB must stay CLRB (not matched as CC op!)
                ]
                if LST.exists():
                    ra_cmds.append(f"asm cpu 002134 JSR PC, {_fc:06o}")
                    exp_end = "002140"
                else:
                    exp_end = "002134"
                ra_cmds += [
                    f"disasm-export cpu 002100 {exp_end} {mac_out} mac",
                    f"disasm-export cpu 002100 {exp_end} {lst_out} lst",
                ]
                ra = c.batch(ra_cmds)
                r_bad_jmp = c.send("asm cpu 002144 JMP R0")
                r_bad_emt = c.send("asm cpu 002144 EMT 400")
                r_bad_trp = c.send("asm cpu 002144 TRAP 400")
                mac_txt = mac_out.read_text() if mac_out.exists() else ""
                lst_txt = lst_out.read_text() if lst_out.exists() else ""
                reasm_ok = True
                if MACRO11.exists() and mac_out.exists():
                    r_m11 = subprocess.run([str(MACRO11), "-yus", "-ysl", "64",
                                            "-o", str(td / "region.obj"),
                                            "-l", str(td / "region_m11.lst"), str(mac_out)],
                                           capture_output=True, text=True, timeout=10)
                    m11_lst = (td / "region_m11.lst").read_text() if (td / "region_m11.lst").exists() else ""
                    reasm_ok = (r_m11.returncode == 0
                                and "***ERROR" not in (r_m11.stdout + r_m11.stderr + m11_lst)
                                and "000000G" not in m11_lst
                                and "L002102:" not in mac_txt
                                and "CLRB" in mac_txt
                                and re.search(r"\.WORD\s+000012", mac_txt) is not None
                                and re.search(r"\.WORD\s+000254", mac_txt) is not None
                                and (not LST.exists() or f"FRAME_CNT = {_fc:06o}" in mac_txt))
                check(ra["ok"] and ".ASECT" in mac_txt and "L002100:" in mac_txt
                      and "MOV" in mac_txt and "BNE" in mac_txt and "002100:" in lst_txt
                      and "002122 = 177772" in ra["output"] and "002124 = 000254" in ra["output"]
                      and (not r_bad_jmp["ok"]) and (not r_bad_emt["ok"]) and (not r_bad_trp["ok"])
                      and reasm_ok,
                      "inline KM1801VM2 asm (-10+2, CLNZ, reject JMP R0/EMT 400/TRAP 400) + macro11-clean export")

                # Snapshot save/load + in-memory PNG + uknc_emu boot-snap cache-hit disk re-attach
                snap = td / "s.uknc"
                r1 = c.batch(["pokecpu 002000 012345", f"statesave {snap}",
                              "pokecpu 002000 000000", f"stateload {snap}",
                              "peekcpu 002000"])
                png = c.screenshot_png()
                bs_ok = True
                if DSK.exists():
                    c.send("disk1 detach")
                    os.utime(snap, None)  # newer than DSK so boot-snap takes the cache-hit path
                    r_bs = subprocess.run(
                        [sys.executable, str(REPO_ROOT / "tools/uknc_emu.py"),
                         "--sock", str(sock), "boot-snap", "--snap", str(snap), "--disk", str(DSK)],
                        capture_output=True, text=True, timeout=10)
                    r_dev = c.send("i floppy")
                    bs_ok = (r_bs.returncode == 0 and "restored cached boot snapshot" in r_bs.stdout
                             and "disk1: attached" in r_dev.get("output", ""))
                check(r1["ok"] and "012345" in r1["output"] and png[:4] == b"\x89PNG" and bs_ok,
                      "control-socket statesave/stateload + PNG + boot-snap cache-hit disk1 attach")

                # Round-5 HDD attach failure (no ghost HDD) + re-attach + detach + ControlSocket overflow/pipelined quit
                r_hbad = c.send("hdd1 attach /nonexistent_uknc_hdd_xyz.img")
                r_hi0 = c.send("i hdd")
                hdd_bad = td / "bad.hdd"
                hdd_bad.write_bytes(b"\0" * 512 * 16)       # invalid geometry (sectors=0) -> AttachImage fails
                r_hinv = c.send(f"hdd1 attach {hdd_bad}")
                r_hi0b = c.send("i hdd")
                hdd_img = td / "tiny.hdd"
                hdd_img.write_bytes(bytes([4, 2]) + b"\0" * (512 * 16 - 2))
                r_hok = c.send(f"hdd1 attach {hdd_img}")
                r_hre = c.send(f"hdd1 attach {hdd_img}")    # re-attach over live slot (must detach first!)
                r_hi1 = c.send("i hdd")
                r_hdet = c.send("hdd1 detach")
                r_hi2 = c.send("i hdd")
                hdd_ok = ((not r_hbad["ok"]) and "hdd1: empty" in r_hi0.get("output", "")
                          and (not r_hinv["ok"]) and "hdd1: empty" in r_hi0b.get("output", "")
                          and r_hok["ok"] and r_hre["ok"] and "hdd1: attached" in r_hi1.get("output", "")
                          and r_hdet["ok"] and "hdd1: empty" in r_hi2.get("output", ""))

                # ControlSocket >1 MB overflow: buffer 1040000 B (no \n), then burst
                # \npokecpu 002010 077777\n + 16 KB so pokecpu lands in c.inBuf & trips >1 MB in same Poll()!
                c.send("pokecpu 002010 000000")
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as raw_s:
                    raw_s.settimeout(3.0)
                    raw_s.connect(str(sock))
                    try:
                        raw_s.sendall(b"A" * 1040000)
                        time.sleep(0.05)
                        raw_s.sendall(b"\npokecpu 002010 077777\n" + (b"A" * 16384))
                    except OSError:
                        pass
                time.sleep(0.05)
                r_ovf = c.send("peekcpu 002010")
                ovf_ok = (r_ovf["ok"] and "002010 = 000000" in r_ovf["output"])

                # Pipelined `quit\npokecpu ...` emits exactly 1 "bye" reply and exits 0 without running pokecpu
                q_chunks = []
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as raw_q:
                    raw_q.settimeout(3.0)
                    raw_q.connect(str(sock))
                    raw_q.sendall(b"quit\npokecpu 002010 077777\n")
                    while True:
                        try:
                            chunk = raw_q.recv(4096)
                            if not chunk:
                                break
                            q_chunks.append(chunk)
                        except OSError:
                            break
                q_lines = [l for l in b"".join(q_chunks).decode("utf-8", "replace").splitlines() if l.strip()]
                q_rc = proc.wait(timeout=3.0)
                quit_ok = (len(q_lines) == 1 and '"quit":true' in q_lines[0]
                           and "002010" not in q_lines[0] and q_rc == 0)
                check(hdd_ok and ovf_ok and quit_ok,
                      "HDD attach-fail ghost/detach cleanup + ControlSocket >1MB overflow & pipelined quit guard",
                      f"hdd_ok={hdd_ok} ovf_ok={ovf_ok} quit_ok={quit_ok}({len(q_lines)} replies, rc={q_rc})")
        finally:
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

        # 4. SDL2 + Dear ImGui GUI smoke test (WITHOUT --debugger: verifies BPs work via control-sock!)
        gsock = td / "gui.sock"
        env = os.environ.copy()
        env["SDL_VIDEODRIVER"] = "dummy"
        env["SDL_AUDIODRIVER"] = "dummy"
        gargv = [str(EMU), "--gui", "--rom", str(ROM),
                 "--control-sock", str(gsock), "--no-sound"]
        if LST.exists():
            gargv += ["--symbols", str(LST)]
        gproc = subprocess.Popen(gargv, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            gready = uknc_emu._wait_for_sock(gsock, timeout=5.0)
            gui_ok = False
            if gready:
                gc = uknc_emu.UkncClient(gsock)
                time.sleep(0.25)
                gr = gc.batch([
                    "pause", "ppu",
                    "asm ppu 004100 NOP",
                    "asm ppu 004102 NOP",
                    "b ppu 004102",
                    "rpc=004100",
                    "run 1",
                    "regs ppu",
                    "bc ppu 004102",
                    "step ppu 2", "d ppu", "screenshot -",
                ])
                gui_ok = (gr["ok"] and "Stopped at PPU breakpoint 004102" in gr["output"]
                          and "PPU PC=004102" in gr["output"] and len(gr.get("png_b64", "")) > 1000)
                gc.send("quit")
            check(gui_ok, "SDL2 + Dear ImGui --gui (no --debugger) live frame + control-sock BP co-debug")
        finally:
            try:
                gproc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                gproc.kill()
                gproc.wait()

        # 5. Real-HW strictness unit checks (--strict-hw --no-ay + 24 KB cart2):
        #    dirty 0xA5 RAM, absent-AY Trap 4 (safe NOP vs unsafe double-BTO HALT),
        #    PPU direct RAM0 >= 120000 -> ROM diversion, MOVB/MFPS dummy dst-read,
        #    cart2 bank-0 guard (177054=#10/#70 no OOB / no cart_contention vs #62).
        rsock = td / "realhw.sock"
        cart2_p = td / "cart2.bin"
        cart2_p.write_bytes(b"\x5A\xA5" * (24 * 512))
        rproc = subprocess.Popen(
            [str(EMU), "--headless", "--rom", str(ROM), "--cart2", str(cart2_p),
             "--control-sock", str(rsock), "--stopped", "--strict-hw", "--no-ay"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            rready = uknc_emu._wait_for_sock(rsock, timeout=5.0)
            rh_unit_ok = False
            rh_detail = ""
            if rready:
                rc = uknc_emu.UkncClient(rsock)
                st0 = rc.status()
                rom_bytes = ROM.read_bytes()
                rom_w0 = int.from_bytes(rom_bytes[0:2], "little")
                rom_w = int.from_bytes(rom_bytes[0o20000:0o20002], "little")
                bad_w = rom_w ^ 0o52525
                bad_w0 = rom_w0 ^ 0o52525
                r_chk = rc.batch([
                    "ppu",
                    "peekcpu 040000",
                    "run 2",
                    "realhw reset",
                    # Install PPU trap-4 handler @004140 -> increments @#4500, redirects PC->004114, RTI
                    "pokeppu 000004 004140",
                    "pokeppu 000006 000340",
                    "pokeppu 004500 000000",
                    "asm ppu 004140 INC @#004500",
                    "asm ppu 004144 MOV #4114, (SP)",
                    "asm ppu 004150 RTI",
                    # Safe absent-AY probes (MOV, single-op TST, CLRB & odd-port 177361 + NOP -> 4 Trap 4s, 0 double-BTO!)
                    "asm ppu 004100 MOV #7, R0",
                    "asm ppu 004104 MOV R0, @#177360",
                    "asm ppu 004110 NOP",
                    "asm ppu 004112 NOP",
                    "asm ppu 004114 NOP",
                    "asm ppu 004300 TST @#177360",
                    "asm ppu 004304 NOP",
                    "asm ppu 004310 CLRB @#177360",
                    "asm ppu 004314 NOP",
                    "asm ppu 004316 MOVB R0, @#177361",
                    "asm ppu 004322 NOP",
                    "rsp=002000",
                    "rps=000340",
                    "rpc=004100",
                    "step ppu 5",
                    "rpc=004300",
                    "step ppu 4",
                    "rpc=004310",
                    "step ppu 4",
                    "rpc=004316",
                    "step ppu 4",
                    "peekppu 004500",
                    "realhw",
                    # Direct RAM0 >= 120000 read @004160 must return ROM word & increment ram0_rom
                    f"pokew 0 120000 {bad_w:06o}",
                    "asm ppu 004160 MOV #60, @#177054",
                    "asm ppu 004166 MOV @#120000, R0",
                    "asm ppu 004172 MOV #1, @#177054",
                    "asm ppu 004200 MOV R0, @#004510",
                    "rpc=004160",
                    "step ppu 4",
                    "peekppu 004510",
                    "realhw",
                    # 100000..117777 ROM-over-RAM0 priority when 177054 bit 0 & bit 4 are BOTH set (#61)
                    f"pokew 0 100000 {bad_w0:06o}",
                    "asm ppu 004330 MOV #61, @#177054",
                    "asm ppu 004336 MOV @#100000, R0",
                    "asm ppu 004342 MOV #1, @#177054",
                    "asm ppu 004350 MOV R0, @#004512",
                    "rpc=004330",
                    "step ppu 4",
                    "peekppu 004512",
                    "realhw",
                    # Instruction fetch (nextop) at 100000 under 177054=#61 must fetch ROM (not RAM0 NOP!)
                    "realhw reset",
                    "pokew 0 100000 000240",
                    "pokeppu 177054 000061",
                    "rsp=002000",
                    "rpc=100000",
                    "step ppu 1",
                    "regs ppu",
                    "pokeppu 177054 000001",
                    "realhw",
                    # Exact MOVB/MFPS dst-write vs src-read under --strict-hw (177054=360 maps 100000..176777):
                    # MOVB R0, @#140000 & MFPS @#140000 (dummy dst read) -> ram0_rom stays 0!
                    # MOVB @#140000, R0 (real src read) -> ram0_rom increments to 1!
                    "realhw reset",
                    "asm ppu 004240 MOV #360, @#177054",
                    "asm ppu 004246 MOVB R0, @#140000",
                    "asm ppu 004252 MFPS @#140000",
                    "asm ppu 004256 MOV #1, @#177054",
                    "rpc=004240",
                    "step ppu 4",
                    "realhw",
                    "asm ppu 004260 MOV #360, @#177054",
                    "asm ppu 004266 MOVB @#140000, R0",
                    "asm ppu 004272 MOV #1, @#177054",
                    "rpc=004260",
                    "step ppu 3",
                    "realhw",
                    # Unaligned word read increments odd counter under --strict-hw
                    "asm ppu 004360 MOV #4501, R0",
                    "asm ppu 004364 TST (R0)+",
                    "rpc=004360",
                    "step ppu 2",
                    # Round-6 cart2 bank-0 guard (MOV #imm,@#addr is 6 bytes!):
                    # 1) 177054=#10 (slot bit 3 only, bank bits 2:1==0) -> ADDRTYPE_NONE -> Trap 4 (004500==5), 0 cart_contention
                    "asm ppu 004400 MOV #10, @#177054",
                    "asm ppu 004406 MOV @#100000, R0",
                    "asm ppu 004412 NOP",
                    "rpc=004400",
                    "step ppu 6",
                    "peekppu 004500",
                    "realhw",
                    # 2) 177054=#70 (RAM0 bits 5:4 + slot bit 3, bank bits 2:1==0) + write @110000 -> 0 cart_contention
                    "asm ppu 004414 MOV #70, @#177054",
                    "asm ppu 004422 MOV #0, @#110000",
                    "asm ppu 004430 MOV #1, @#177054",
                    "rpc=004414",
                    "step ppu 3",
                    "realhw",
                    # 3) 177054 with RAM0 bit 4 + cartridge bank bit 1 (000062) MUST flag cart_contention
                    "asm ppu 004224 MOV #62, @#177054",
                    "asm ppu 004232 MOV #1, @#177054",
                    "rpc=004224",
                    "step ppu 2",
                    "realhw",
                    # Unsafe adjacent absent-AY write @004120 (no NOP) -> double_bto=1 & PPU HALT
                    "asm ppu 004120 MOV #7, @#177360",
                    "asm ppu 004126 MOVB #70, @#177360",
                    "rpc=004120",
                    "step ppu 2",
                    "realhw",
                ])
                st1 = rc.status()
                out = r_chk.get("output", "")
                rh_stats = st1.get("status", {}).get("realhw", {})
                rh_outs = [l for l in out.splitlines() if "ram0_rom=" in l]
                dirty_ok = "040000 = 122645" in out
                trap4_ok = ("004500 = 000004" in out and len(rh_outs) >= 1 and "double_bto=0" in rh_outs[0])
                rom_ok = (f"004510 = {rom_w:06o}" in out and len(rh_outs) >= 4
                          and "ram0_rom=1" in rh_outs[1]
                          and f"004512 = {rom_w0:06o}" in out and "ram0_rom=2" in rh_outs[2]
                          and "ram0_rom=0" not in rh_outs[3] and "PPU PC=100002" not in out)
                movb_ok = (len(rh_outs) >= 6
                           and "ram0_rom=0" in rh_outs[4]
                           and "ram0_rom=1" in rh_outs[5])
                odd_ok = rh_stats.get("odd", 0) >= 1
                cart_ok = (len(rh_outs) >= 9
                           and "004500 = 000005" in out
                           and "cart_contention=0" in rh_outs[6]
                           and "cart_contention=0" in rh_outs[7]
                           and "cart_contention=0" not in rh_outs[8]
                           and rh_stats.get("cart_contention", 0) >= 1)
                bto_ok = rh_stats.get("double_bto", 0) >= 1 and st1["status"]["ppu"]["halt"] is True
                rh_unit_ok = (st0["ok"] and st0["status"]["strict_hw"] is True
                              and st0["status"]["ay"] is False
                              and dirty_ok and trap4_ok and rom_ok and movb_ok
                              and odd_ok and cart_ok and bto_ok)
                rh_detail = (f"dirty={dirty_ok} ay_trap4={trap4_ok} rom={rom_ok} movb_mfps={movb_ok} "
                             f"odd={rh_stats.get('odd')} cart={rh_stats.get('cart_contention')} "
                             f"double_bto={rh_stats.get('double_bto')} ppu_halt={st1['status']['ppu']['halt']}")
                rc.send("quit")
            check(rh_unit_ok,
                  "real-HW strict mode (--strict-hw --no-ay + cart2: 0xA5 RAM, AY Trap 4, RAM0->ROM, MOVB/MFPS, cart bank-0 guard, double-BTO)",
                  rh_detail)
        finally:
            try:
                rproc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                rproc.kill()
                rproc.wait()

        # 5b. Kakave+ mouse (PPU 0177400/0177401) hardware protocol & on/off switch checks
        msock = td / "mouse.sock"
        mproc = subprocess.Popen(
            [str(EMU), "--headless", "--rom", str(ROM),
             "--control-sock", str(msock), "--stopped", "--strict-hw", "--mouse"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            mready = uknc_emu._wait_for_sock(msock, timeout=5.0)
            mou_ok = False
            mou_detail = ""
            if mready:
                mc = uknc_emu.UkncClient(msock)
                mst0 = mc.status()
                mr = mc.batch([
                    "ppu",
                    "run 2",
                    # Install PPU trap-4 counter at 004400 -> increments 004500 and RTI
                    "pokeppu 000004 004400",
                    "pokeppu 000006 000340",
                    "pokeppu 004500 000000",
                    "pokeppu 004530 000000",
                    "asm ppu 004400 INC @#004500",
                    "asm ppu 004404 RTI",
                    "rsp=002000",
                    "rps=000340",
                    # With --mouse ON: cmd 7 -> 0x3336 (031466), cmd 0 -> 000000,
                    # motion before MOVB #1 -> dummy dst read MUST NOT clear motion;
                    # read 1 -> 0x00AA (000252), read 2 -> preserved motion (dx=+5, dy=+3 -> 003012),
                    # read 3 -> cleared 000000, echo 012345 -> 012345
                    "asm ppu 004100 MOV #7, @#177400",
                    "asm ppu 004106 MOV @#177400, @#004510",
                    "asm ppu 004114 MOV #0, @#177400",
                    "asm ppu 004122 MOV @#177400, @#004512",
                    "rpc=004100",
                    "step ppu 4",
                    "mouse 5 -3 0 0",
                    "asm ppu 004130 MOVB #1, @#177400",
                    "asm ppu 004136 MOV @#177400, @#004514",
                    "asm ppu 004144 MOV @#177400, @#004516",
                    "asm ppu 004152 MOV @#177400, @#004520",
                    "asm ppu 004160 MOV #012345, @#177400",
                    "asm ppu 004166 MOV @#177400, @#004522",
                    "rpc=004130",
                    "step ppu 6",
                    # Saturation to +-63 (no leftover!) & buttons + odd-byte read 177401
                    "mouse 40 40 1 1",
                    "mouse 40 40 1 1",
                    "asm ppu 004200 MOV @#177400, @#004524",
                    "asm ppu 004206 MOV @#177400, @#004526",
                    "rpc=004200",
                    "step ppu 2",
                    "mouse 0 1 1 0",
                    "asm ppu 004214 MOVB @#177401, @#004530",
                    "rpc=004214",
                    "step ppu 1",
                    # Switch mouse OFF live -> TST (R3) @177400 and TSTB 1(R3) @177401 raise Trap 4 (count=2)
                    "mouse off",
                    "asm ppu 004222 MOV #177400, R3",
                    "asm ppu 004226 TST (R3)",
                    "asm ppu 004230 TSTB 1(R3)",
                    "asm ppu 004234 NOP",
                    "rpc=004222",
                    "step ppu 7",
                    "peekppu 004500",
                    "peekppu 004510",
                    "peekppu 004512",
                    "peekppu 004514",
                    "peekppu 004516",
                    "peekppu 004520",
                    "peekppu 004522",
                    "peekppu 004524",
                    "peekppu 004526",
                    "peekppu 004530",
                    "describe mouse",
                ])
                mst1 = mc.status()
                mout = mr.get("output", "")
                mou_ok = (mst0["ok"] and mst0["status"].get("mouse") is True
                          and mst1["ok"] and mst1["status"].get("mouse") is False
                          and mr["ok"]
                          and "004500 = 000002" in mout   # 2 Trap 4s after mouse off (177400 & 177401)
                          and "004510 = 031466" in mout   # cmd 7 -> 0x3336 ("3.6")
                          and "004512 = 000000" in mout   # cmd 0 -> 0x0000 (no RTC)
                          and "004514 = 000252" in mout   # MOVB #1 -> 0x00AA (PS/2 mouse)
                          and "004516 = 003012" in mout   # preserved dx=+5, dy=+3 (0x060A)
                          and "004520 = 000000" in mout   # cleared on read
                          and "004522 = 012345" in mout   # echo
                          and "004524 = 101577" in mout   # sat dx=+63, dy=-63, L+R (0x837F)
                          and "004526 = 000401" in mout   # cleared deltas, L+R still held (0x0101)
                          and "004530 = 000377" in mout   # MOVB @#177401 -> 0xFF (dy=-1, L=1)
                          and "enabled=off port=177400" in mout)
                mou_detail = (f"on={mst0['status'].get('mouse')} off={mst1['status'].get('mouse')} "
                              + " ".join(l.strip() for l in mout.splitlines() if l.startswith("peekppu")))
                mc.send("quit")
            check(mou_ok,
                  "Kakave+ mouse (PPU 177400/177401: --mouse, v3.6 cmds, MOVB dummy-read guard, Y-up, +-63 sat, live off->Trap 4)",
                  mou_detail)
        finally:
            try:
                mproc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                mproc.kill()
                mproc.wait()

        # 6 & 7. Live dune.dsk stress + ov_intro STOP exit (in parallel!)
        if DSK.exists() and LST.exists():
            import symaddr
            syms = symaddr.symbols(LST)
            oi_lst = REPO_ROOT / "build/ov_intro.lst"
            show_splash = bool(symaddr.symbols(oi_lst).get("OI_SPL", 1)) if oi_lst.exists() else True
            fc, rs, ay = syms["FRAME_CNT"], syms["RESTARTS"], syms["AY_FOUND"]
            intro_skip = (["keydown 113", "run 8", "keyup 113", "run 220"]
                          if show_splash else ["run 220"])
            sc_txt = "\n".join([
                "run 900", "press 030", "run 30", "press 153", "run 1350",
                "realhw reset",
                *intro_skip,
                "keydown 113", "run 8", "keyup 113", "run 220",
                "keydown 113", "run 15", "keyup 113", "run 200",
                "keydown 113", "run 15", "keyup 113", "run 200",
                "keydown 113", "run 15", "keyup 113", "run 200",
                "keydown 113", "run 15", "keyup 113", "run 200",
                "keydown 113", "run 15", "keyup 113", "run 350",
                f"peekcpu {fc:06o}",
                "keydown 133", "run 30", "keyup 133", "run 400",
                f"peekcpu {fc:06o}",
                f"peekcpu {rs:06o}",
                f"peekcpu {ay:06o}",
                "peekppu 000332",
                "realhw",
                "quit",
            ]) + "\n"
            sc_stop = "\n".join([
                "run 900", "press 030", "run 30", "press 153", "run 1350",
                "keydown 004", "run 10", "keyup 004", "run 220",
                f"peekcpu {syms['PP_VSYNC_READY']:o}",
                "pokecpu " + f"{syms['PP_VSYNC_READY']:o}" + " 0",
                "run 10",
                f"peekcpu {syms['PP_VSYNC_READY']:o}",
                # Verify COMMAND_1 cleared top VRAM strip 175700..177777 on exit
                "peekw 0 175700", "peekw 1 175700", "peekw 2 175700",
                "regs cpu",
                "screentext",
                "quit",
            ]) + "\n"
            sc_ctl = "\n".join(
                uknc_control.boot_preamble(stay_intro=False)
                + [f"peekcpu {syms['FE_STATE']:o}",
                   f"peekcpu {syms['PP_VSYNC_READY']:o}",
                   f"peekcpu {syms['SND_TEMPO']:o}",
                   "quit"]
            ) + "\n"
            with ThreadPoolExecutor(max_workers=3) as ex:
                f_live = ex.submit(
                    subprocess.run,
                    [str(EMU), "--headless", "--rom", str(ROM), "--disk", str(DSK),
                     "--strict-hw", "--no-ay", "--drop-k1", "100", "--jitter", "2"],
                    input=sc_txt, capture_output=True, text=True, timeout=60)
                f_stop = ex.submit(
                    subprocess.run,
                    [str(EMU), "--headless", "--rom", str(ROM), "--disk", str(DSK), "--strict-hw"],
                    input=sc_stop, capture_output=True, text=True, timeout=40)
                f_ctl = ex.submit(
                    subprocess.run,
                    [str(EMU), "--headless", "--rom", str(ROM), "--disk", str(DSK), "--strict-hw"],
                    input=sc_ctl, capture_output=True, text=True, timeout=40)
                r_live = f_live.result()
                r_stop = f_stop.result()
                r_ctl = f_ctl.result()

            pvals = [int(l.split("(")[1].split(")")[0])
                     for l in r_live.stdout.splitlines() if l.startswith("peekcpu")]
            p332 = [l for l in r_live.stdout.splitlines() if "peekppu 000332" in l]
            rh_lines = [l for l in r_live.stdout.splitlines() if l.startswith("realhw:")]
            rh_last = rh_lines[-1] if rh_lines else ""
            kv = {}
            for tok in rh_last.split():
                if "=" in tok:
                    k, val = tok.split("=", 1)
                    if val.isdigit():
                        kv[k] = int(val)
            live_ok = (r_live.returncode == 0 and len(pvals) == 4
                       and pvals[1] >= pvals[0] + 150
                       and pvals[2] == 0 and pvals[3] == 0
                       and any("000340" in l for l in p332)
                       and kv.get("ram0_rom") == 0
                       and kv.get("double_bto") == 0
                       and kv.get("odd") == 0
                       and kv.get("cart_contention") == 0
                       and kv.get("k1_dropped", 0) >= 2)
            check(live_ok,
                  "live dune.dsk real-HW stress (--strict-hw --no-ay --drop-k1 100 --jitter 2)",
                  f"fc={pvals[0]}->{pvals[1]} rs={pvals[2]} ay={pvals[3]} "
                  f"k1_drop={kv.get('k1_dropped')} ram0={kv.get('ram0_rom')} "
                  f"cart={kv.get('cart_contention')} "
                  f"bto={kv.get('double_bto')} odd={kv.get('odd')}" if len(pvals) == 4 else r_live.stdout[-200:])

            svals = [int(l.split("(")[1].split(")")[0])
                     for l in r_stop.stdout.splitlines() if l.startswith("peekcpu")]
            top_clr = (r_stop.stdout.count("175700 = 000000") == 3)
            m_pc = re.search(r"CPU PC=([0-7]{6})", r_stop.stdout)
            rt_prompt = bool(re.search(r"^\.\s*$", r_stop.stdout, re.M))
            pc_in_mon = (m_pc is not None and int(m_pc.group(1), 8) >= 0o136000)
            stop_ok = (r_stop.returncode == 0 and len(svals) == 2
                       and svals[1] == 0 and top_clr and (rt_prompt or pc_in_mon))
            check(stop_ok,
                  "ov_intro STOP (004) tears down PPU, clears top VRAM 175700 & returns to RT-11 monitor",
                  f"vsync_after_stop={svals} top_clr={top_clr} prompt={rt_prompt} pc={m_pc.group(1) if m_pc else '?'}")
            cvals = [int(l.split("(")[1].split(")")[0])
                     for l in r_ctl.stdout.splitlines() if l.startswith("peekcpu")]
            stay_lines = uknc_control.boot_preamble(stay_intro=True)
            from types import SimpleNamespace as _NS
            _base = dict(rom=ROM, disk=None, hdd=None, cart=None, symbols=None,
                         state=None, no_menu=False, debugger=False, no_ay=False,
                         no_sound=False, palette="grb")
            argv_gui_ab = uknc_emu._start_argv(_NS(**_base, gui=True, autoboot=True, stopped=None), EMU, sock)
            argv_hl_def = uknc_emu._start_argv(_NS(**_base, gui=False, autoboot=False, stopped=None), EMU, sock)
            argv_hl_ab  = uknc_emu._start_argv(_NS(**_base, gui=False, autoboot=True, stopped=None), EMU, sock)
            cli_ab_ok = ("--stopped" not in argv_gui_ab and "--autoboot" in argv_gui_ab
                         and "--stopped" in argv_hl_def and "--stopped" not in argv_hl_ab)
            ctl_ok = (r_ctl.returncode == 0 and len(cvals) == 3
                      and cvals[0] == 0 and cvals[1] != 0 and cvals[2] == 143
                      and "press 113 8" not in stay_lines and cli_ab_ok)
            check(ctl_ok,
                  "uknc_control.boot_preamble() reaches live Title (FE_STATE=0, VSYNC!=0, tempo=143) & uknc_emu --autoboot CLI",
                  f"fe_state={cvals[0] if cvals else '?'} vsync={cvals[1] if len(cvals)>1 else '?'} "
                  f"tempo={cvals[2] if len(cvals)>2 else '?'} cli_ab={cli_ab_ok}")

    # 8. Floppy.cpp trace guard: emulator runs must NEVER create stray trace.log in repo root
    trace_clean = not (REPO_ROOT / "trace.log").exists()
    check(trace_clean, "No stray trace.log created in repo root (Floppy.cpp m_okTrace guard)")

    if failures:
        print(f"TEST_EMU FAILED: {len(failures)}: {', '.join(failures)}")
        return 1
    print("TEST_EMU OK: all emulator/debugger/MCP/GUI checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
