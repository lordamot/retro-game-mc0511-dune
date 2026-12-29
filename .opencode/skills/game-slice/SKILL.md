---
name: Adding a Verified Game Slice
description: The methodology for implementing any part of the Dune II cartridge rules (specs S1-S10 - movement, combat, economy, production, AI, missions, front end) as a slice on the UKNC - spec grounding, MACRO-11 implementation with the record conventions, the host-model cross-check, verify extension, RAM discipline, and the doc/VERSION updates that close a slice. Use it whenever the task is "implement/port/fix cartridge behaviour S#" or adds a game subsystem - this is the repo's repeatable development workflow and skipping its steps is how regressions get in.
---

# Adding a verified game slice

Every cartridge rule in this port arrives the same way: read the spec,
implement it, transcribe it as a host model, cross-check the machine
against the model, prove the pixels.  The host model is what makes a 56 KB
machine debuggable - a failing cross-check localises the bug to a rule
transcription; the pixel composite localises it to rendering.  Follow the
sequence; each step exists because a missing one shipped a bug before.

## 1. Ground in the spec

- Behaviour: `../retro-game-zxevo-dune/orig/sega/spec/S1-S10` - every
  claim cites a 68000 address, checked in the emulator.  Read the section
  BEFORE writing code; the port plays by the cartridge's rules.
- Data: `src/res/data/*.txt` (cartridge-faithful, little-endian, every
  field cites its ROM address).  Type tables compile via
  `tools/data_gen.py`; missions via `tools/mission_gen.py`.
- The spec's quirks are features: list-order target choice, packed
  tile-distance ranges, the MD's own bugs - transcribe them, don't
  "fix" them.

## 2. Scope and document deviations FIRST

Decide what the slice does NOT do (the S4/S5/S6 pattern), and write the
deviations into `docs/gamedesign.md` before coding - the "v1 scope
deviations" list is the established form: what the cartridge does, what
v1 does, why (RAM, simplicity).  Undocumented deviations are how the port
drifts from its own design.

## 3. Implement in `src/*.mac`

- Module order = memory order (`src/dune.list`); new modules slot in
  before `gamevars.mac`.  `tail.mac` stays last.
- Record conventions (objects.mac): compact strides (`U_STRIDE`/
  `S_STRIDE`/`H_STRIDE`), cartridge offsets noted in brackets, WORDS AT
  EVEN OFFSETS (a word field at an odd record offset reads the
  neighbour), and never hardcode a stride in a shift-multiply - derive
  products from the stride EQU.
- Re-derive record-walk pointers from the base; reading a subset of
  fields still advances by the FULL stride.
- Forward symbol chains resolve late: a label referenced from an earlier
  module assembles as 0/garbage.  Emit a runtime word where the chain
  resolves and `MOV word,Rn` from earlier modules.
- The MACRO-11 landmines are in the AGENTS.md traps (no precedence -
  angle brackets around products; octal default - the dot means decimal;
  MUL's low product in the ODD register; DIV dividend HIGH:LOW; MOVB
  sign-extends; `BIC #mask` drops the mask bits, not keeps them; emubase's
  CMP is src-dst).  Read them before the first assemble - they fail
  silently.
- Rendering invariants: change-only (dirty-rect) updates, the fixed frame
  order (terrain batch -> TQ_END -> sprites -> second TQ_END), full
  old-footprint repair on masked blits, off-screen blits KEEP their
  redraw flag.
- The PPU program (`ppu.mac` PP_START..PP_END) is position-independent:
  no @label absolute-deferred data refs inside it, nothing concatenated
  inside the block.

## 4. Write the host model

`tools/sN_model.py` - a frame-by-frame transcription of the rules (the
s3/s4/s5/s6/hud models are the pattern).  The model is the spec's
executable form: it predicts machine state so verify can compare, and it
is where "is my rule reading right?" gets answered.

## 5. Extend `tools/verify_build.py`

- Cross-checks are model WINDOWS over loop counts (`run N` counts vsyncs,
  the loop runs ~30-42 Hz) - never exact frame equality.  Settle the
  machine at fixed points; pixels and settled state are the deterministic
  anchors; mid-motion states fall in P-3..P+3 windows.
- Poke byte fields as WORDS at even offsets (odd addresses truncate);
  FIRE presses need `run 20` after keydown.
- Add the check to the suite; the bar is two consecutive green runs.

## 6. RAM discipline (before and after)

The engine ends ~10 bytes under the RT-11 grant.  Load the `ram-budget`
skill: it carries the measurement ritual (the build log's `high` lies -
measure the last address in `build/dune.lst`) and the full reclamation
ladder.  Check before adding code and after; if you touched the stack,
re-run verify's FX snapshot scenario - it is the overflow canary.

## 7. Close the slice

- `make verify` twice, both green (the `build-verify` loop).
- `docs/progress.md`: current state only - what works now, the planned
  slice list; no session narrative, no dates (rules/guideline.md
  Housekeeping).
- `docs/gamedesign.md`: the deviations you documented in step 2, if not
  already.
- `VERSION`: bump per rules/guideline.md.

## Pointers

- `build-verify` skill - the loop and the failure triage table.
- `uknc-debug` skill - reproducing a symptom by poking the machine.
- `art-pipeline` skill - when the slice needs new sprites/tiles.
- `docs/port.md` - memory map, record layouts, module order.