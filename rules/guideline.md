# Work guideline

## General

All discussions in english.
All code except text strings must be in english.

## Project

Never work outside the repository root.  Reading the sibling reference
repos (`../retro-game-zxevo-dune`, `../tang-uknc`, `../mc0511-dune-demo`,
`../retro-game-mc0511-darkroom`, `../retro-game-mc0511-dizzy`) is how the
port is grounded, but every file written lives here.  Binaries that have
to be built are built in `tmp/` and then moved under `bin/` - with a
subfolder for each tool that has more than one file.

If something needs to be installed onto the host system - ask for it.
The operator will do it or suggest another solution.  Nothing in this
repository requires a host install: the MACRO-11 assembler, the UKNC
emulator and the SDL2 runtime are all built or vendored into `bin/`.

Any problem like "screenshot needed but can't be obtained" - ask before
researching it yourself.

## Project tools

The preferred way to solve a typical task (build the game from source,
convert the art, drive the emulator) is a standalone CLI Python script
under `tools/`, so it can be reused.  Every one of them is documented in
`docs/tools.md`.

Resources are text and pictures taken out of the original cartridge, never
drawn or typed in by hand.  The cartridge-faithful data and art come from
`../retro-game-zxevo-dune/src/res/` (extracted from `orig/dune2.gen` by its
`tools/sega/` and proven byte-exact).  Those files are copied here as the
source; `make build` converts them.  No other binary goes in `src/`.
`orig/` is reference material and never edited.

The one exception is what only the port has need - any port-added screen
text: marked as the port's own and kept as short as the screen allows.

## Housekeeping

Docs describe the **current state only**.  No CHANGELOG, no prompts
transcript, no dated entries or session histories - the git log is the
history.  When a fact changes, update the doc in place; when something is
done, its story leaves the docs (the traps it taught stay, in `AGENTS.md`).
Do not reintroduce a changelog or date-stamped files.

`VERSION` names the current state: `<major>.<minor>.<patch>-m<N>` with `N`
the milestone in progress (`docs/progress.md`).  Update it in the same
change that advances the port - bump the minor when a milestone completes -
so it never lags the docs.  Generated artefacts (`build/`, `tmp/`,
`samples/`) are never committed.

## Verification

Two commands have to keep passing:

```sh
make build     # src/ -> build/dune.dsk
make verify    # it boots, mission 1's battle runs, orders and building
               # work, the host-model cross-checks match, the loop keeps
               # up (frame budget), RESTARTS==0, pixels match the host
               # composite, sound is silent until M5
```

The full subsystem suite (every model against the specs + all 27
missions, `make test`) arrives with the campaign (M4/M5); until then the
per-slice host models (`tools/s*_model.py`, `tools/hud_model.py`) run
inside `make verify`.

`make verify` includes a frame-budget check on purpose.  The ZX Evolution
port was once slow enough to be unplayable because of a one-instruction
mistake; the check is there so it cannot happen again quietly.

Rendering is verified from **pixels, not vision**: headless screenshots
read back through PIL, plane dumps for the bitplanes, ASCII maps and ink
histograms.  A screenshot that "looks right" to the eye is not evidence.

## Main goal

A port of the Mega Drive *Dune II - The Battle for Arrakis* to the Soviet
МС0511 (УКНЦ) with an optional Aberrant 3×AY sound module, as an RT-11
volume (`build/dune.dsk`) buildable with modern tools: the cartridge's own
front end, its 27 missions and 27 battlefields, its economy, units and
buildings, its AI running its own EMC scripts, its graphics in the
machine's eight-colour planar mode and its music and effects on the AYs -
playing by the cartridge's rules, which `orig/sega/spec/S1-S10` (in the ZX
reference repo) write down and the port's tests check.
