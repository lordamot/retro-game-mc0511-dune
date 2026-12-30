# Keyboard and controls

How the game is driven, at both ends of the emulator: the **PC keys** you
press in `make run` (`bin/ukncbtl/uknc-play`) and the **УКНЦ keys** those
become on the emulated machine. The emulator reads SDL key *positions*, so
the host language layout does not matter.

The chain is: PC key → SDL scancode → `MapKey()` → УКНЦ matrix code →
the PPU keyboard ISR (`src/ppu.mac` `PP_KEYB`, `KEYON_CODES`) → a bit in
`PP_KEYS_DATA` → the CPU reads it (`src/input.mac` `KEY_READ`/`KEY_EDGE`)
→ the game acts on the bit (`src/defs.mac` `KEY_*`, `src/main.mac`).

## Battle slice controls (what the game does today)

These mirror the Sega Mega Drive pad's A / B / C buttons.

| Action | Pad | УКНЦ key | PC key |
|---|---|---|---|
| Select a player unit / order it to move / attack an enemy / deselect | A | ПРОБЕЛ (SPACE) | Space |
| Cancel / exit placement / refund build / deselect unit | B | ФИКС | Left Alt |
| Open the build menu on an idle builder; resume placement on a waiting `READY` ConYard; confirm build; place ready building (S6) | A | ПРОБЕЛ (SPACE) | Space |
| Fast cursor scroll (hold) | C | SHIFT (НР) | Left Shift |
| Move the cursor (camera follows) | d-pad | СТРЕЛКИ ← ↑ ↓ → | Arrow keys |
| Pause menu (text modal: Resume / Music / Sounds / Radar / Quit to Title) | Start | ВВОД (main Enter) | Enter |
| Quit to the RT-11 monitor | — | СТОП (fixed) | Esc |

All 8 gameplay controls (`UP`, `DOWN`, `LEFT`, `RIGHT`, `ACTION A`, `CANCEL B`,
`FAST C`, `PAUSE`) are **rebindable live** via **Options → Redefine Keys**
(`KEY_BIND` synced to PPU `PP_KMAP`; duplicate bindings swap automatically;
`DEFAULTS` restores UKNC defaults; `СТОП` stays fixed as RT-11 exit).

## Kakave+ mouse control (`Options → MOUSE: ON / OFF`)

The game supports an optional **Kakave+ PPU mouse** (`0177400`/`0177401`, see
`emulator.md` for enabling `--mouse` or the **Mouse** GUI menu/capture):

- **Options → `MOUSE: OFF / ON`** (default **OFF**, stored in `FE_OPT_MOU`
  and synced to PPU `PMOU_EN` via `PP_KSYNC`):
  - **All 8 keyboard bindings (`UP`/`DOWN`/`LEFT`/`RIGHT`, `A`, `B`, `C`,
    `ENTER` Start/Pause) and Options → Redefine Keys stay active** when
    `MOUSE: ON` — mouse LB/RB duplicate `A`/`B` so the player can combine
    mouse and keyboard freely.
  - PPU `PP_MOU_POLL` polls `@#177400` at 50 Hz under a PPU Trap-4 guard
    (`PMOU_FLT` + double-`NOP` flush): if no Kakave+ mouse is present, it
    clears mouse buttons cleanly without crashing.
- **Battle behaviour when `MOUSE: ON`**:
  - **Arrow keys scroll the map (`CAM_X`/`CAM_Y`) only** (`8 px/tick`, or
    `24 px/tick` with `C` / `SHIFT` held) — they do not lock or recenter the
    cursor.
  - **Mouse moves the cursor freely across the entire `320×288` screen**
    (`PP_MOU_X` `0..319`, `PP_MOU_Y` `0..287`, with PS/2 Y-up negated to
    screen Y-down) without recentering the camera.  On the `320×224`
    playfield, `CUR_X/Y` follow `CAM_X/Y + clamp(MOU_X/Y)`.
  - **Screen-edge map scrolling (`MOU_EDGE = 4 px`)**: moving the pointer
    within 4 pixels of any screen edge (`MOU_X < 4`, `MOU_X >= 316`,
    `MOU_Y < 4`, or `MOU_Y >= 284`) scrolls `CAM_X`/`CAM_Y` exactly as if
    the matching arrow key(s) were held (`8 px/tick`, `24 px/tick` with
    `C` / `SHIFT` held, including diagonal corners; active only in live
    battle, never in modals or Front End).
  - **Mouse LB duplicates A** (`KEY_FIRE`, bit `040`) and **Mouse RB
    duplicates B** (`KEY_AP2`, bit `200`), with `0→1` rising edges latched
    into `PK_LATCH` alongside keyboard taps.
  - **HUD & Radar minimap (`y = 224..287`)**: moving onto the bottom bar hides
    the playfield cursor (`CUR_KIND = -1`), clears battlefield hover, and
    draws a `7×7` (`13-px`) Plane-1 XOR `+` crosshair (`HCUR_DRAW`/`HCUR_ERASE`
    in `src/hud.mac`, synced with `PP_WAIT` around async `COMMAND_15`).
    Left-clicking the left HUD (`x < 256`) is ignored; **left-clicking on the
    active `64×64` tactical radar (`x = 256..319`, `MM_ACTIVE != 0` — always
    shown while `RADAR: ON` in Pause, rendering a red-bordered black square
    with white player buildings and the yellow viewport frame when no Outpost
    is built or power is low, and full 7-colour radar once a powered Outpost
    is online) jumps the viewport so its center lands on the clicked map
    position** (`MOU_HUD_CLK`).  In modals (`ov_menu.bin`) and Front End screens, arrow
    keys + LB (A) / RB (B) navigate and confirm/cancel normally.

A (SPACE) is context-sensitive, in priority order: when placement mode is active
(`GHOST_ON != 0`), it places the finished building at the cursor
(`PLACE_AT_CURSOR`); otherwise `BUILD_START` opens the build menu on an idle
player builder (ConYard/Barracks/WOR/LightFactory/HeavyFactory/HiTech) or
resumes placement mode on a waiting `READY` ConYard (`S_STATE == 2`); and in
the open menu it confirms the selected build (`MENU_CONFIRM`). Failing those,
`FIRE_CLICK` applies: on a player unit it selects (or deselects on re-click,
except MCV which deploys); on empty ground with a unit selected it gives a move
order; on an enemy unit or structure with a unit selected it gives an attack
order. B (ФИКС) follows 4-step priority (`AP2_PRESS`): (1) close an open menu,
(2) exit placement mode (`GHOST_ON -> 0`, leaving the ready building waiting in
state 2 so you can move units or press A on ConYard to resume), (3) cancel an
active or waiting build when the cursor is over its builder (refunding 100% of
`S_PAID`), or (4) deselect the unit. In the Pause modal (`ENTER` to open), `A`
or `ENTER` confirms the highlighted item (`RESUME`, `MUSIC`, `SOUNDS`, `RADAR`,
`QUIT TO TITLE`) and `B` resumes immediately.
Arrow taps step the cursor **8 px immediately** (so a short tap never jumps
over a 32-px unit), then repeat every 2 ticks while held (**24 px/tick with C /
SHIFT held**, `CURSOR_MOVE`).

## PC emulator → УКНЦ matrix code (`SdlScancodeToUknc`, `tools/uknc-emu/keymap.cpp`)

| PC key | SDL scancode | УКНЦ code (octal) | УКНЦ key |
|---|---|---|---|
| Up arrow | `SC_UP` | 154 | СТРЕЛКА ВВЕРХ |
| Down arrow | `SC_DOWN` | 134 | СТРЕЛКА ВНИЗ |
| Left arrow | `SC_LEFT` | 116 | СТРЕЛКА ВЛЕВО |
| Right arrow | `SC_RIGHT` | 133 | СТРЕЛКА ВПРАВО |
| Enter | `SC_RETURN` | 153 | ВВОД (Start/Pause) |
| Space | `SC_SPACE` | 113 | ПРОБЕЛ / SPACE (Action A) |
| Left Alt | `SC_LALT` | 107 | ФИКС (Cancel B) |
| Left / Right Shift | `SC_LSHIFT` / `SC_RSHIFT` | 105 | SHIFT / НР (Fast C) |
| Tab | `SC_TAB` | 006 | АР2 |
| Right Alt / keypad Enter | `SC_RALT` / `SC_KP_ENTER` | 166 | доп. ВВОД |
| Left / Right Ctrl | `SC_LCTRL` / `SC_RCTRL` | 046 | УПР |
| Esc | `SC_ESCAPE` | 004 | СТОП |
| `1`…`9`,`0` (digit row) | `SC_1`…`SC_0` | 030,031,032,013,034,035,016,017,177,176 | digit row |
| `A`…`Z`, `Backspace` | `SC_A`…`SC_Z`, `SC_BACKSP` | real UKNC matrix (`0072`…`0157`, `0132`) | Latin keys (for Redefine Keys) |

Ordinary **ВВОД** (Enter) and **доп. ВВОД** (Right Alt / keypad Enter) are
distinct keys. Every PC key sends its authentic UKNC scancode.

## УКНЦ matrix code → `PP_KEYS_DATA` bit → game use

The PPU ISR sets/clears these bits (`PP_KMAP`/`PP_KBITS`,
`src/ppu.mac`); the bit values are `src/defs.mac`.

| УКНЦ key | Code (octal) | `PP_KEYS_DATA` bit (octal) | `KEY_*` | Used by |
|---|---|---|---|---|
| СТОП | 004 | 100000 | `KEY_STOP` | battle: quit to monitor |
| СТРЕЛКА ВВЕРХ | 154 | 1 | `KEY_UP` | battle: cursor up |
| СТРЕЛКА ВПРАВО | 133 | 2 | `KEY_RIGHT` | battle: cursor right |
| СТРЕЛКА ВНИЗ | 134 | 4 | `KEY_DOWN` | battle: cursor down |
| СТРЕЛКА ВЛЕВО | 116 | 10 | `KEY_LEFT` | battle: cursor left |
| ВВОД | 153 | 20 | `KEY_ENTER` | front-end confirm; battle: Pause modal (default) |
| ПРОБЕЛ (SPACE) | 113 | 40 | `KEY_FIRE` | battle: select / order / deselect / build / place (A) |
| ФИКС | 107 | 200 | `KEY_AP2` | battle: cancel / deselect (B) |
| SHIFT (НР) | 105 | 20000 | `KEY_JUMP` | battle: fast scroll while held (C) |

The release codes (`PP_KEY_OFF`) differ from the press codes: real УКНЦ
keyboard hardware reports only the 4-bit row index (`0200 | (code & 017)`) on
break. Because **SHIFT** (`105`, row `5`), **ФИКС** (`107`, row `7`), and
**СТРЕЛКА ВЛЕВО** (`116`, row `6`) each sit on distinct hardware rows, holding
Fast C (`SHIFT`) with any arrow key never drops an arrow on release.

## Headless harness (`uknc-headless`, `make verify`)

The scriptable frontend injects raw УКНЦ matrix codes directly (no SDL):
`keydown OCTAL` / `keyup OCTAL` / `press OCTAL`. The verify boot sequence
uses `press 030` then `press 153` to drive the UKNC ROM's interactive boot
menu ("1 - диск" + ВВОД) so the RT-11 volume loads; gameplay tests use
`113` (SPACE - A: select/order/build), `107` (ФИКС - B: cancel), `105`
(SHIFT - C: fast scroll), `153` (ВВОД - Pause), and `133`/`116`/`154`/`134`
(arrows). A FIRE press needs `run 20` after `keydown` before `keyup` (PPU
key-scan latency) or it is missed.

## Palette note

The game defaults to **GRB** wiring (`PALWORD2 = 027572₈`), matching real UKNC
connectors and the emulator's default `--palette grb`.  **Options → `COLOR: GRB
/ RGB`** toggles live between GRB (`027572₈`) and RGB (`047574₈`) via
`SET_COLORS` for monitors or emulators wired in RGB mode (`--palette rgb`; see
`graphics.md`).
