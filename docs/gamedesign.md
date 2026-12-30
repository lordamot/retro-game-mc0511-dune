# The game: what is kept, what is adapted

The port plays by the **Mega Drive cartridge's rules**, written down in
`../retro-game-zxevo-dune/orig/sega/spec/S1-S10` and checked by the port's
tests.  This document records what is reproduced faithfully and where the
machine forces a deliberate difference (the same discipline as the ZX port's
and `../mc0511-dune-demo`'s gamedesign docs).

## Kept from the cartridge (M2-M4)
- **The frame** (S1): one tick = one 50 Hz frame; the main loop runs units
  then one of teams/structures/houses in turn; timers are "next due" times on
  the game clock; the clock stops in menus/mentat/selection modes.
- **Records** (S2): units, structures, and houses preserve the cartridge's
  semantics in compact PDP-11 records (`U_STRIDE = 56`, `S_STRIDE = 22`,
  `H_STRIDE = 18`; nibble-packed 16-step `U_ROUTE`, byte `U_GOALX/Y` and
  `S_UPG/STATE/FLAGS2/OBJTYPE/BCREM`; no team pool, matching the cartridge's
  inert team bug).
- **Movement** (S3), **combat** (S4), **economy** (S5: spice, harvester,
  refinery, credits, silos, power), **production** (S6: build queues, costs,
  times, prerequisites, upgrades, Starport).
- **The AI** (S7): the cartridge's own unit/structure/house AI rules
  (`UNIT.EMC` order state machines, sight waking, retaliation, multi-mode
  target finding), compiled into native MACRO-11 handlers instead of a
  bytecode VM to fit the 56 KB CPU.
- **Map and fog** (S8): all 27 authored battlefields (32×32 for M1–M2, true
  64×64 for M3–M9 on a fixed 64-stride grid), landscape types, fog of war,
  structure rubble, `GEN` concrete slabs/walls, and spice blooms.
- **Missions** (S9): the 27 tagged mission files (BASIC/MAP/HOUSE/CHOAM/TEAM/
  UNIT/GEN/STRUCT/REINF), win/lose conditions, reinforcements, quotas.
- **Controls and screens** (S10): one button does almost everything (A
  selects/orders, B backs out, C scrolls, Start options); the cursor is a
  sprite over the map; structures have a panel; the front end (title, house
  select, mentat briefings, options, campaign map, score, passwords).

## Battle slice controls (as built)
Arrows move the cursor (camera follows); all unit coordinates and initial
cursor placement use cartridge-exact tile centers (`tx*256 + 128` / `tx*32 + 16`),
keeping units centered inside their 32×32 tiles with symmetric fog and 4-edge
viewport clipping.  SPACE (A) is context-sensitive, in
priority: it places a finished (ready-state) building at the cursor when
placement mode is active, opens the unified **structure text modal** (`ov_menu.bin`)
on any actionable player structure (ConYard/Factory/Starport production & upgrades,
ConYard `PLACE <NAME>` / `CANCEL <NAME>`, Palace `LAUNCH`, Repair Facility
`EJECT UNIT`, and `REPAIR` / `STOP REPAIR` — single-clicking a damaged building
never silently starts repair), confirms the selected modal item, deploys an
already-selected MCV, and otherwise on a player unit selects it (or, when another unit is
already selected, attaches the selected unit to follow that friendly unit in a
caravan, or re-clicking the selected unit deselects it), on empty ground orders
the selected unit to move, and on an enemy unit or structure orders an attack
(pursue until in range, then halt and fire; tracked tanks and Harvesters crush
enemy foot infantry on entry; clicking a Refinery or Repair Facility with a
unit selected docks it without opening the modal).  Issuing any unit order
(move, attack, dock, or caravan attach) deselects the unit and returns the
cursor to its normal frame.
Up/down pick the modal item.  While a building is ready, the ConYard displays
a yellow-framed **`READY`** badge on top of the building (plus `READY` on the
hover bar), ФИКС (B) exits placement mode (leaving it waiting), clicking the waiting
ConYard opens its modal (`PLACE <NAME>` / `CANCEL <NAME>` with 100% refund /
`REPAIR` / `EXIT`), and ФИКС over the ConYard also cancels with a 100% refund; ФИКС
(B) otherwise closes the menu / cancels / deselects; SHIFT (C) fast-scrolls
while held; ENTER toggles the Battle Pause modal (Music/Sounds/Radar toggles
and Quit to Title).  Guard units auto-acquire the first enemy in range (the
Mega Drive's list-order quirk); computer units shot at turn on their attacker
(ground units ignore flying Ornithopters unless anti-air).  СТОП returns to the
RT-11 monitor.  The full key chain is in `keyboard.md`.
Combat implements S4: 256-direction aiming, bullets/shells/rockets/sonic
blasts/Deviator gas/Ornithopter MiniRockets with distance falloff, `firesTwice`
double fire above 50% HP, death explosions/score/killed counters,
structure destruction leaving passable/buildable rubble tiles (S8), Gun &
Rocket Turret auto-fire (`TURRET_TICK`, anti-air at 24 sq), and Sandworm
predator hunting & swallowing on sand/spice (`WORM_TICK`).

## Production (S6) — as built
The build loop keeps the cartridge's formulas (spec S6): a build is a
1/256-unit countdown (`buildTime << 8`) that pays
`buildCredits × 256 / buildTime` per build tick (every 30 game ticks) plus
a carried remainder, `pay = cost >> 8` is capped by the credits available,
and a build that cannot pay at 0 credits goes **onHold** until funds
arrive.  Prerequisites are the cartridge's `structuresBuilt` mask
(`H_BUILT & req == req`).  Mission 1's ConYard builds a Windtrap
(300 credits / 12 ticks) then a Refinery (400 / 20, which requires the
Windtrap).

The finished flow is the cartridge's (spec S6): SPACE (A) on an idle ConYard
opens the **build menu** (the clock stops while it is open, as in a
cartridge menu); the chosen item counts down; at 0 the structure goes
**ready** - a per-cell `w x h` **placement area cursor** follows the cursor
(`MAP_ICON` is untouched until placement), shading valid cells in
yellow/olive and invalid cells in red + X; SPACE places it there when every
cell is valid and connected to the player's base (the stamps become real
ground, the type bit is set, a structure record is allocated, and
`STORAGE_RECOUNT` updates `H_STORAGE`), and ФИКС (B) over the ConYard
**cancels** - refunding everything the build has paid so far
(`creditsPaid`, the MD's whole-refund rule).  The build's progress shows
on the status bar as `NAME: NN%` (the cartridge's build-percentage readout)
while the countdown runs.

**Scope deviations** (the machine, and simplicity):
- **Menu = unified structure playfield text modal (`ov_menu.bin`).**  The
  cartridge opens a graphical command/build panel over the battlefield; the port
  swaps in a `RAM0`-cached 3-block paused text modal (`COMMAND_16`, zero disk I/O,
  `192×96` px, `24` cols × `96` lines)
  headed by the clicked structure's name (`NAME_TAB[O_TYPE]`, pure black interior
  with zero plane-0 bleed, and `VIEW_RESET` on close) for **all** structure
  actions: Mode A on idle builders (ConYard, Unit Factories, Starport CHOAM +
  `UPGRADE` + `REPAIR`/`STOP REPAIR`) and Mode B on busy/ready/non-builder
  structures (`PLACE <NAME>`, `CANCEL <NAME>`, `LAUNCH`, `EJECT UNIT`,
  `REPAIR`/`STOP REPAIR`, `EXIT`).  Single-clicking a damaged building never
  starts repair silently, and clicking a full-HP non-builder with nothing
  actionable does not needlessly open an empty modal.  The bottom status bar is
  **never wiped** while the modal is open, keeping credits and up to 3
  simultaneous builder progress readouts (`NAME: NN%` / `NAME: READY`) visible
  at all times.  Deferred post-close actions execute in resident `MENU_EXEC_ACT`
  after `SWAP_OVU` restores `SPR_POOL..READY_DESC`.
- **Per-cell valid/invalid area cursor (yellow/olive vs red).**  Like the
  cartridge's footprint cursor, the `w x h` area cursor follows the cursor
  everywhere without mutating `MAP_ICON`.  Because the fixed 8-colour
  desert palette has no pure green slot, valid cells draw as a hollow
  yellow/olive frame (slots 2+1) and invalid cells draw as a red/maroon
  frame with a red diagonal X (slots 4+7).  Placement enforces every cartridge rule for buildings: whole footprint on
  the active map (`MIS_MAP_W`, 32 or 64), buildable terrain (landscape
  4/5/10/13), no overlap with any existing structure, no overlap with any
  vehicle or own/allied infantry (current cell or mid-step destination), and 1-cell
  Chebyshev connectivity to at least one player structure
  (`struct_check_location`'s 16-around rule; if disconnected, every cell of
  the area cursor turns red).  Enemy infantry does not block the player: a
  building or Wall crushes it, also in mid-step (death effect, score and kill
  count, no Saboteur blast), a Slab leaves it unharmed.  Slabs may be laid
  under fog; buildings and Walls may not.  Player-own Concrete Slab and Wall tiles also
  extend base connectivity; non-player GEN slabs/walls use distinct alias
  tile indices (sharing their art/landscape) so enemy pavement never counts
  as player base connectivity.  `Slab4` (2×2 concrete) supports partial "what
  fits" placement, stamping only valid cells in `PL_MASK` when at least one
  cell is valid and base-connected; newly placed buildings receive exact
  cartridge slab-scaled initial HP (`50%` on 0 slabs up to `100%` on full
  foundation).  ConYard never lists `HeavyFactory` directly (obtained by
  upgrading `LightFactory` in M4 or auto-morphing a placed `LightFactory` in
  M5+), and Atreides never receives `WOR`/`Trooper`/`Troopers` (Atreides gets
  allied Fremen Troopers only via Palace in M8–M9).  Outpost-gated structure
  upgrades (`UPGRADE` row in builder modals, `50%` cost, 10 ticks) unlock
  higher-tier units/buildings (including HiTech lvl 1 Ornithopters) and morph
  Ordos `Barracks` → `WOR` and `LightFactory` → `HeavyFactory`.  ConYard lists
  exceeding 6 items scroll cleanly inside the 6-row modal window.  No
  construction-site animation is drawn while the countdown runs (the progress
  readout stands in for it).
- **Cancel needs the cursor over the ConYard.**  ФИКС (B) is also deselect;
  v1 cancels an active build only with the cursor on the ConYard, so
  deselecting a unit never eats a build.  The refund is the cartridge's:
  `creditsPaid` in whole (MD behaviour).
- **Build speed (S6).**  The cartridge scales a structure's build speed
  by its hitpoints and caps AI production speed by campaign mission
  (`min(256, FE_MISSION * 20 + 75)`).  The port applies the exact S6 AI
  campaign speed cap (scaling both the countdown step and the credit slice)
  while keeping player speed at 256 (no damage-HP scaling).
- **Duplicates allowed.**  When every yard item is already built, the
  picker's fallback re-offers the first satisfied item, so a ConYard can
  build duplicates (several Windtraps) rather than idle.
- **Structure & unit pool caps.**  `MAX_STRUCT = 73` (exact Mega Drive
  cartridge structure limit — 39–40 free building slots even on 33–34-struct
  M8/M9 bases before destroying any enemy buildings) and `MAX_UNIT = 36`
  (covering every mission through M9's 28 starting units).  Units, aircraft and the Sandworm share 32
  slots (`U_CAP`); the last 4 belong to projectiles alone (`SHOT_ALLOC`,
  which spills into free unit slots), so a full pool never stops the
  shooting.  AI factories stop two units short of the cap, leaving the
  player room to build.
- **A full pool sends out the garrison.**  The cartridge has room for the
  reinforcements and produced units this pool cannot take.  When a finished
  enemy unit or an enemy reinforcement finds no slot, one `AreaGuard`/`Ambush`
  unit of that house goes hunting instead (`GARRISON_OUT`; walled-in units
  stay); the finished unit waits in its factory.  A house at its own scenario
  `MaxUnit` just waits.  A player reinforcement is retried until a slot frees.  If the structure pool fills, cancel and
  refund or destroy something to place another building.

## Harvest loop (S5) — as built
The money loop is the cartridge's (spec S5), driven by a real Harvester
unit and Carryall airlift (`src/economy.mac`, `src/carryall.mac`): a
Harvester drives to spice (`map_find_spice`), enters `ACT_HARVEST` and
plays the cartridge's 3-frame spice-dust overlay animation (`282..284` at
the exact `unit_set_harvest_overlay` per-direction offsets, 10 game ticks
per frame = 5 fps at 50 Hz) while filling at `random & 1` a harvest call
(every 25 game ticks, 1 call in 32 taking a square step off the ground
9→8→0), returns to a Refinery of its house, docks (the unit leaves the
map, as `unit_enter_structure` does), refines at
`min((3·ratio+$50)>>8, amount)` a call (every 44 ticks) for 7 credits a
spice up to storage, then heads back out to harvest again.

**Carryall delivery & ferrying (`src/carryall.mac`)**:
- Placing a Refinery for a house with no Harvester (`HOUSE_ENSURE`), or
  losing all Harvesters while owning an active Refinery (checked on the
  cartridge's 900-tick `house_ensure_harvester` cadence in `ECON_PWR_STEP` ->
  `CHECK_HARV`, resident with zero disk I/O), spawns a temporary (`UF_SCEN`) loaded **Carryall** (`type 0`, frames
  `8..15` loaded / `0..7` empty, flying on layer `$10` above ground units
  and ignoring all terrain/obstacles) at the nearest map edge; it flies in,
  drops off the Harvester at the Refinery park square (`ACT_HARVEST`,
  unveils fog), switches to empty, and flies back off the map edge
  (matching the cartridge's `unit_deliver` / `byScenario` Carryall).
- Whenever a house owns a permanent (`UF_SCEN == 0`) idle Carryall, it
  orbits near its home square and automatically ferries Harvesters both
  ways (lifting a full Harvester from the spice field and docking it
  directly inside an idle Refinery `CA_PICK_FIELD -> CA_DELIV_DOCK`,
  then lifting the refined Harvester back out to its remembered spice square
  `CA_PICK_REF -> CA_DELIV_SPICE`), and also ferries damaged vehicles (`<50%`
  HP guarding vehicles or vehicles ordered onto a Repair Facility) to an idle
  Repair Facility and back out when boxed in.

**Scope deviations**:
- **find_spice simplifications.**  The cartridge skips building-interior
  edge masks ($BF/$CF - the port's map icons carry no edge masks), prefers
  thick spice near spice, and latches a sticky `noSpiceFound`; v1 takes
  the first spice/thick square in ring order within radius 32 (skipping
  squares occupied by another ground unit) and retries every 25 ticks until
  it finds one.
- **Docking on foot is from an adjacent square.**  Buildings are
  impassable terrain, so a walking Harvester (when no owned Carryall is
  available) paths to the first passable square next to the Refinery, then
  docks from there; Carryall-ferried Harvesters dock directly onto the
  Refinery pad (`+1.0, +0.5` sq).
- **No harvester combat.**  Harvesters carry no weapon (`bulletType = $FFFF`);
  clicking an enemy unit/structure with a Harvester does not engage (clicking
  an unveiled Spice Bloom or Wall issues `ACT_MOVE`, and clicking a friendly
  Refinery/Repair bay returns/docks).
- **Shared house-palette slots for Carryalls, Thopters, and enemy Harvesters.**
  To fit all 6 merged sprite packs inside `WIN_SPR_BASE` (`12,800 B`), the
  PPU sprite bank (`4,720 w`), and `SPR_POOL` (`826 B`), Carryalls,
  Ornithopters, and 900-tick enemy replacement Harvesters reuse the player's
  house sprite line rather than allocating a second enemy palette copy.

## Owner knob — as built
Every qualifying structure (all buildings except Slabs `0`/`1`, Wall `14`,
and Turrets `15`/`16`, matching `struct_animate`) carries the cartridge's
static 14×14 round house-marker orb (`house_marker.f0`, frame 319) in the
bottom-left 16×16 quarter of its bottom-left layout square (`+1/+17` px
inside that square, matching `struct_draw_house_marker $00B3E0` and
`icons_marker.png`, without the 8-frame rotation).  It is composited masked
through the sprite path (both processors) from `units.bmp` (`319@1` Atreides
blue/grey/white, `319@3` Ordos olive/yellow/white, `319@0` Harkonnen red/white)
so it reaches the odd palette slots across all 6 merged house-pair sprite
packs, and is cleared immediately when a structure is destroyed.

## Build progress readout — as built
The bottom status bar (`BAR_BASE`) stays visible even while the playfield
build modal is open and supports up to **3 simultaneous builder readouts**
(row 22 col 1, row 22 col 21, and row 12 col 21 beside the credits
counter) by scanning all active player builders (`S_OBJTYPE >= 0`, skipping
docked Refineries).  Producing builders show `NAME: NN%` in yellow
(`TXT_SAND`), and ready builders show `NAME: READY` in white
(`TXT_WHITE`).  The percentage is word-safe: the countdown drops a whole
256 a build tick, so `k = buildTime − (countDown >> 8)` is the ticks spent
and `k × 100 / buildTime` never leaves the word.  An onHold build freezes
its percentage naturally.

## HUD credits counter & low-credits warning — as built
The cartridge has no house-level spice counter: the resource display IS the
credits counter (`ui_draw_credits`, S10) - the refinery converts spice to
credits, so the balance is the spice balance.  As built it is the faithful
roll on the status bar: the shown number creeps towards the real one by an
eighth of an accumulated step (the step a quarter of the gap, at least 1),
settling exactly at the balance, in a 6-column white digit field at bar row
12.  Once the player has reached 50 credits, dropping below 50 blinks a red
`'!'` beside the counter (`HU_WARN`, 90/90/60 cadence, clearing immediately
at `>= 50`).  The roll and blink state are cross-checked per pass against
`tools/hud_model.py` and the digits byte-for-byte against the host's glyph
table.

**Scope deviations** (chosen simplifications):
- **Digits only.**  No credit icon beside the number, no shown-vs-digits
  lead-lag (shown == digits == the rolling value).
- **One roll step per loop pass** (~30-42 Hz) instead of the cartridge's
  50 Hz GUI tick; no per-step credit-roll tick sound.
- **16-bit math** throughout (credits are word-bounded; the roll assumes
  <= 32767) and no +-128 clamp on the step delta (the low-3-bit remainder
  keeps the step small anyway).

## Map and fog (S8) — as built
The battlefield starts veiled in black fog (`MAP_FOG`, 1 bit per cell =
512 B for the fixed 64×64 grid in `P0_STAGE`): fog is player-only and permanent once lifted.
`map_unfog_radius` uses the cartridge's exact packed-distance circle
`((max(|dx|,|dy|)*256 + min(|dx|,|dy|)*128 + 128) >> 8) <= sight` around
player units (at spawn and on each new cell entered), player structures
(from `pos + layout_centre`, at spawn and placement), and enemy shooters
(radius 2 on fire).  Fogged squares render tile 0 (black), hide enemy
units and enemy structure knobs, and block player click-targeting and
auto-targeting.  Destroyed 2×2 and 3×2 structures immediately stamp their
cartridge rubble icons (`353-356` / `347-352`, landscape 13 = passable and
buildable) into `MAP_ICON`.

**Scope deviations**:
- **Tile-granular fog (no 16-mask edge smoothing).**  The renderer holds
  one map-icon index per cell with no separate overlay plane, so veiled
  cells draw solid black tile 0 rather than the cartridge's `$6C-$7B`
  corner/edge masks.
- **Immediate rubble stamp.**  Destroyed buildings become rubble on the
  destruction frame rather than stepping through the cartridge's 20–40
  frame `map_anim` collapse sequence.
- **Spice blooms.**  All `MAP Bloom` entries across Missions 2–9 pop on
  unit arrival or projectile impact (spreading a radius-5 spice patch with a
  thick-spice centre).

## Enemy AI (S7 / M3) — as built
Rather than shipping a ~10.5 KB EMC bytecode VM + 56 B/object script
stack, the cartridge's `UNIT.EMC` order state machines and S7 68k AI
routines are compiled directly into native MACRO-11 handlers (`src/ai.mac`)
sharing existing free bytes inside `UNITS`/`STRUCTS`/`HOUSES` (0 extra
pool RAM).  Every 5-tick unit-script pass steps `U_DELAY` and dispatches
`Attack`, `Move`, `Retreat`, `Guard`, `AreaGuard`, `Ambush`, and `Hunt`
(with `Harvest`/`Return`/`Die` already native).  `FIND_TARGET` supports
modes `0` (Hunt: whole map), `1` (Guard: `<= fireRange`), and `2`
(AreaGuard: `<= 2*fireRange` of `U_ORIGIN`), preserving the Mega Drive's
list-order unit tie-break and structure priority scoring.  Spotting an
unseen enemy (via `UNFOG_RADIUS` or enemy fire) runs `UNIT_SEEN_BY_HOUSE`:
marks `U_SEEN`, wakes `H_FLAGS` (`HF_ACTIVE`) on both houses, and flips
`Ambush` units to `Hunt`.  Retaliation in `UNIT_DAMAGE` matches S7
(`Ambush` hit → `Attack`, `byScenario` computer `Guard` hit → `Hunt`,
out-of-range `Hunt` unit → retarget attacker).  A computer unit whose target is
a building or Wall turns on the unit that hits it.  Enemy houses produce and
attack from first contact on; until then only timed reinforcements move.

**Scope deviations**:
- **Compiled native MACRO-11 handlers instead of an EMC bytecode VM.**
  Matches `UNIT.EMC`'s state machines and delays (`12+rnd(0..11)` Ambush,
  `24` Hunt rescan, `12/24` AreaGuard idle, `2` Hunt pursue) in <1 KB of
  PDP-11 code.
- **Teams remain inert.**  Faithful to the Mega Drive cartridge's
  `emc_team_recruit` bug (teams hold 0 members across all 27 missions); no
  team pool is allocated.
- **Full M2–M9 base AI.**  AI factory production (`AIF_ONE`), ConYard
  `AI_REB_TAB` structure rebuild, AI structure repair below 50% HP, Palace
  auto-fire, Gun/Rocket Turret scripts, timed reinforcements (`REINF_SPAWN`),
  and Carryall ferrying all run natively across all 27 missions.

## Deliberate differences (the machine)
- **Eight colours, not 31.**  The battlefield is quantised to the 8-slot
  palette; sand is a Bayer dither of olive under yellow, spice red under
  olive, rock grey/maroon (a flat-yellow sand variant was tried and
  rejected - the dither reads better).  Because the fixed 8-colour palette
  stays constant across missions, each campaign house-pair streams one of
  **6 merged `(pl_house, en_line)` pre-quantised sprite packs** from
  `DUNE.DAT` (using slots 3/7 for player/enemy house accents).  (A 4-color "light" build is a
  possible fallback, not the default —
  dropping planes does not speed the CPU word-write path.)
- **320×288, not 320×224.**  Viewport 10×7 cells of 32 px (320×224, matching
  the Mega Drive's 224-line active height) + a fixed 64-line bottom HUD
  (status/credits/3 builder rows on the left 256×64, `64×64` tactical radar on
  the right 64×64) with its own palette tag.
- **32 px cells** match the cartridge's 32×32 map icons.
- **Per-mission disk loads, not 4 MB resident.**  The 56 KB CPU holds the
  resident engine + constant tables + core runtime; each mission's map,
  records, scripts, text and art load from the 800 KB disk into staging.
- **3 AYs, not YM2612 FM + DAC.**  Music/SFX transcribed to 9 AY channels;
  DAC samples approximated by noise/envelopes.  Optional (silent if absent).
- **Object-pool caps** to fit RAM (the cartridge's 102 units / 73 structures
  may be capped; MaxUnit per house still respected).
- **PPU pathfinder & turn cadence (S3).**  To keep obstacle pathfinding fast in
  the PPU (`COMMAND_14`), wall-following uses a 32-step per-side / 64-step
  total budget with CW branch-and-bound pruning and omits the cartridge's
  diagonal `path_smooth` post-pass; hull turning runs on the 3-frame
  `MOVE_TICK` cadence.
- **Intentional gameplay simplifications for 56 KB CPU RAM.**  Vehicle repair
  in the Repair Facility heals at a flat `+14 HP` per repair tick (at cartridge
  cost `(buildCredits * 2 + 80) >> 8`, holding in the bay when out of credits);
  the 10,800-tick power-upkeep tax, structure-destruction Soldier
  survivors, Launcher/Deviator `notAccurate` scatter, and multi-Refinery
  `harvestersIncoming` counter are omitted; AI Refineries pay a fixed
  `7 × step` credits; `REINF_SPAWN` `Enemybase` spawns beside the enemy base
  rather than via a dedicated Carryall drop; victory Rank 5 abbreviates to
  `"OUTPOST CMDR"` (12 chars) to fit the 16-column rank field inside the
  24-column modal; turret reload uses `14`/`18` 5-tick combat ticks;
  Saboteurs detonate on 1-cell Chebyshev contact against enemy Walls (rather
  than stepping onto them); and the password table carries all 29 cartridge entries
  (25 campaign + `SPLURGEOLA` + the 3 extra cartridge debug entries).
- **Sprite x-alignment**: 8-px byte-grid stepping (`SCR_ADDR` `ASH #-3,R0`)
  keeps sprite blits word-aligned without per-pixel plane-rotation shifting.

## Speed optimizations (by design)
320 mode (8 px/byte, minimal video fetch); CPU+PPU co-render; free line-table
scrolling (ring canvas); dirty-rect rendering; batched PPU tile queue;
word-wide window writes; fixed-rate sim decoupled from render; PPU offload of
sound/scroll/keyboard; per-mission loads keep the resident engine small;
recentre hysteresis.  `make verify` carries a frame-budget check (M2) so a
one-instruction slowdown cannot pass quietly.
