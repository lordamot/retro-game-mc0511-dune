---
name: Build and Verify Loop
description: The make build -> make verify loop for this repo, how to read its failures, and the triage table mapping verify symptoms (odd-PC assertions, hung boot, pixel mismatches, model cross-check drift, wrong colours, noise) to their known causes. Use it after ANY change to src/, tools/, or the build pipeline, and before declaring any change done - two consecutive green verify runs are the bar.
---

# Build and verify loop

The repo's definition of "done" is two consecutive green `make verify`
runs.  The loop below catches the failure classes this project actually
hits; the triage table is a lookup index - each row's full story (why it
bites, how it was diagnosed) is in the AGENTS.md traps.

## The loop

1. `make build > tmp/build.log 2>&1; echo $?` - read the REAL exit code
   (a `tail` pipe masks it: redirect to a log or use `${PIPESTATUS[0]}`).
2. `grep -c 000000G build/dune.lst` must be 0 - an undefined symbol
   assembles SILENTLY as a global relocation and fails later at link (or
   worse, links a zero).
3. RAM ceiling: the engine must end under `PROG_TOP` - measure the LAST
   address in `build/dune.lst` (the build log's `high` LIES: savlink's TXT
   high-water excludes `.BLKB` reservations, and tail.mac's pad is a
   silent no-op when the engine already overflowed).  The `ram-budget`
   skill carries the full ritual.  `build_dune.py`'s image-size guard is
   the backstop.
4. `make verify` - expect `all checks passed` (25 checks: boot,
   RESTARTS==0, spawn, input/orders, the S3/S4/S5/S6/S10 host-model
   cross-checks, the gap2 window-tile dump, terrain ink, pixel snapshots
   A/B/C vs the independent host composite, loop-rate gate, WAV silence).
5. Green once is not done.  Run it again; both runs must pass.

## Triage table

| symptom | suspects, in order |
|---|---|
| odd-PC assertion / garbage dispatch | stale QN wrap mask on ONE side (ppucomm QSLOT/QCOMMIT AND ppu.mac cmd-11 drain must both be `^C<QN-1>`); stack overflow (68 words - measure the deepest call chain + 8-word interrupt frame); P0_STAGE too small (combat scratch aliasing the object pool/allocator - `build_dune.py` asserts the size) |
| FRAME_CNT stays 0 | the boot never happened: ROM-menu preamble missing (`press 030` + ENTER `153` before the long run) |
| PP_BUSY stuck, status bar never drawn | PPU tile bank overflow: `OV_BANK_W` (ppucomm.mac) is in WORDS and must fit the whole plane-0 tile set; `peekw 0 <bank>` reads the bank back to confirm an upload landed |
| RESTARTS > 0 | read `TRAP_PC` for the faulting PC, resolve it with `tools/symaddr.py` |
| pixel snapshot < 100% | address latch reset per column (latch once per row, then `INC @R4`); COMMAND_13 sprite data pointer cols^2 instead of cols x rows (`MUL` needs R5 = rows); masked-blit old footprint not fully repaired (every cell the OLD sprite touched); off-screen blit consuming the redraw flag; QN size desyncing CPU from PPU (8 was the lone bad size - 4 and 16 are clean) |
| model cross-check off by one | the in-flight-pass race: a per-pass counter reads P or P+1 against a FRAME_CNT delta - model the window (P-3..P+3), anchor on settled fixed points + pixels, never exact counts |
| WAV peak ~16384 on a silent game | missing DC blocker - emubase's mix is UNIPOLAR (0 = silence) |
| picture built clean but image huge / PPU reads garbage | the `high`-vs-last-symbol illusion (step 3 above); ASR sign-extension on addresses >= 32768 (use `MOV #<TILES_P0/2>,...`, never `/ ASR`) |
| colours swapped (maroon<->green etc.) | the GRB palette swap: `palette.h` defaults GRB, `PALWORD1/2` carry R<->G pre-swapped nibbles; `--palette rgb` shows the deliberately wrong picture |
| text/HUD lands in the wrong place | MACRO-11 octal-by-default: `MOV 10(R1)` reads offset 8 - record displacements >= 8 need the dot (`10.(R1)`); no operator precedence - products inside sums need `<angle brackets>` |

## After a fix

Re-run the loop from step 1.  If the fix touched a host model or a verify
check, the two runs must BOTH be green before the change is reported done
- and update `docs/progress.md` (current state only) and `VERSION` per
`rules/guideline.md`.

## Pointers

- `docs/build.md` - the pipeline steps and what each tool produces.
- `docs/tools.md` - every CLI.
- AGENTS.md "Traps worth remembering" - the why behind every table row.
- `uknc-debug` skill - poking the machine to reproduce a symptom.