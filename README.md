<a id="russian"></a>

# Dune II: The Battle for Arrakis — МС0511 (УКНЦ)

*[English version ↓](#english)*

Нативный порт игры **Dune II: The Battle for Arrakis** (Sega Mega Drive) на ассемблере **MACRO-11** для советского компьютера **Электроника МС 0511 (УКНЦ)** — двухпроцессорной PDP-11-совместимой машины (К1801ВМ2 ЦП + ПП, 56 КБ плоского ОЗУ ЦП, 32 КБ ОЗУ ПП, 8-цветная планарная графика) с опциональной стереоплатой **Aberrant 3×AY-3-8912**.

Вся игра целиком — все **27 миссий кампании** (Дома Атрейдесов, Ордосов и Харконненов × миссии 1–9), все **27 оригинальных брифингов ментатов**, честные **карты 64×64**, полное дерево технологий, нативный ИИ, интерактивное обучение (6 сцен) и четыре подгружаемые с диска композиции Фрэнка Клепаки с Mega Drive (*Virgin Intro*, ***Chosen Destiny***, ***Command Post***, ***The Lego Tune***) + 3-канальные звуковые эффекты на ПП — загружается и работает с **одной стандартной дискеты RT-11 объёмом 800 КБ** (`build/dune.dsk`).

<a id="screenshots"></a>

| Заглавный экран | Выбор Дома | Брифинг ментата |
|---|---|---|
| ![Заглавный экран](samples/fe-01-title.png) | ![Выбор Дома](samples/fe-02-house.png) | ![Брифинг ментата](samples/fe-03-brief.png) |

| Поле боя (миссия 1) | Окно строительства | Миссия 9 (64×64) |
|---|---|---|
| ![Поле боя](samples/battle-01.png) | ![Окно строительства](samples/battle-04-modal.png) | ![Миссия 9 64x64](samples/battle-05-m9-64x64.png) |

## Возможности

- **Полная кампания из 27 миссий**: Дома Атрейдесов, Ордосов и Харконненов, миссии 1–9 (32×32 для M1–M2 и честные 64×64 для M3–M9), подгружаемые по требованию из `DK:DUNE.DAT` на стандартном томе RT-11 (`DUNE.SAV` + `DUNE.DAT`).
- **Вступительная заставка, меню и обучение**:
  - Загрузочная заставка (`ov_intro.bin`): приветственный экран со снегопадом и 8-цветная заставка Virgin Interactive & Westwood Studios.
  - Фронтенд (`frontend.bin`): заглавный экран (`START GAME`, `PASSWORD`, `OPTIONS`, `TUTORIAL`, логотип с картриджа, планета Арракис и версия из `VERSION`), выбор Дома с описанием и подтверждением, 8-цветные брифинги и советы ментатов для всех 27 миссий, 8-цветная карта кампании Арракиса (10 секторов), настройки (переключатели музыки и эффектов, переключение палитры **COLOR: GRB / RGB** на лету, опциональная поддержка мыши **Kakave+ (`MOUSE: OFF / ON`)** со свободным курсором, прокруткой у краёв экрана и навигацией кликом по радару, переназначение всех 8 клавиш управления **Redefine Keys** с синхронизацией в ПП, детектор платы Aberrant `3XAY / 1XAY / NONE`) и ввод 10-буквенных паролей с поддержкой всех 29 оригинальных паролей картриджа (включая `SPLURGEOLA`).
  - Интерактивное обучение (`ov_tut.bin` + `tut_data.bin`): все 6 оригинальных обучающих сцен Mega Drive, собранных на нативной игровой графике УКНЦ с индикаторами реального управления.
- **8-цветный сопроцессорный рендерер ЦП + ПП**: прокручиваемое поле боя 320×224 (`PF_STRIDE = 44.`, аппаратный кольцевой скроллинг по таблице строк, двойная буферизация горизонтальных переходов без мерцания) + фиксированная 64-строчная нижняя панель статуса и 7-цветный тактический радар 64×64 в правом нижнем углу. Все 194 универсальных тайла загружаются один раз при старте в видеопамять gap2 (`16 КБ` плоскости 0 в `RAM0` ПП, `23,2 КБ` / `23 706 Б` tiny-LZ потоков плоскостей 1+2); спрайты активной миссии хранятся в gap2 и в банке ПП объёмом `13,0 КБ` с 5-направленной симметрией и дедупликацией отражений. Вся боевая логика и игровые меню строительства/заводов/CHOAM работают **без единого обращения к диску во время боя** (`ov_menu.bin` предзагружается в `RAM0` ПП один раз при старте).
- **Точное соответствие правилам картриджа (S1–S10)**:
  - **Движение и поиск пути (S3)**: скорости по типам рельефа, разворот корпуса, обход препятствий по контуру, перестроение маршрутов на больших дистанциях, следование колонной (convoy follow).
  - **Бой (S4)**: прицеливание по 256 направлениям, взрывы с затуханием урона, автоогонь пушечных и ракетных турелей, Песчаный червь, двойной выстрел (Double Fire), пробивающие волны звукового танка (Sonic Tank), газ девиатора (Deviator), раздавливание пехоты гусеничной техникой, орнитоптеры, супероружие Дворца (Palace).
  - **Экономика (S5)**: сбор спайса с 3-кадровой анимацией пыли, истощение клеток, доставка и автоперевозка харвестеров транспортниками (Carryall) между спайсом, очистителями и ремонтным заводом, замена уничтоженного харвестера через 900 тиков, выбросы спайса (Spice Blooms), энергобаланс и износ зданий при нехватке энергии.
  - **Производство (S6)**: прокручиваемое окно строительства поверх поля боя, индикатор здоровья объекта под курсором, 32-битные зависимости технологий, полное дерево M1–M9 (бетонные плиты `Slab`/`Slab4` с частичной укладкой, масштабирование прочности зданий от плит, улучшения зданий, развёртывание MCV, Ремонтный завод, Космопорт CHOAM и доставка фрегатом), подсветка допустимых и недопустимых клеток при размещении.
  - **ИИ, туман войны и завершение миссий (S7–S10)**: скомпилированный в MACRO-11 ИИ (`Guard`, `AreaGuard`, `Ambush`, `Hunt`, контратака, производство техники, отстройка и ремонт базы, автопуск супероружия Дворца, подкрепления `REINF`), туман войны, руины разрушенных зданий, плавный счётчик кредитов и предупреждение о нехватке средств, экраны победы/поражения с паролями следующей миссии и 9-ступенчатой шкалой званий (`SAND SNAKE` → `RULER OF ARRAKIS`).
- **Стереозвук Aberrant 3×AY на ПП**: при старте ПП безопасно проверяет `@#177360`, `@#177362`, `@#177364` под защитой прерывания Trap 4 (при отсутствии платы игра работает без звука). Весь 50 Гц секвенсор и данные размещены в ОЗУ ПП (0 байт в ОЗУ ЦП): AY1+AY2 воспроизводят 4 подгружаемые композиции Mega Drive (*Virgin Intro*, *Chosen Destiny*, *Command Post*, *The Lego Tune*) в ABC-стерео на реальной частоте `1,7734 МГц`, а AY3 отдаёт 3 независимых канала под звуковые эффекты, не прерывая музыку.

## Быстрый старт

На хост ничего устанавливать глобально не нужно — репозиторий сам собирает ассемблер `macro11` и единый эмулятор/отладчик УКНЦ (`bin/ukncbtl/uknc-emu`) в каталог `bin/`.

```bash
make toolchain   # собрать bin/macro11 и bin/ukncbtl/uknc-emu (uknc-headless + uknc-play)
make build       # ассемблировать и собрать build/dune.dsk (дискета RT-11, 800 КБ)
make lint        # прогнать 41-правильный peephole-линтер MACRO-11 по листингам
make run         # запустить игру в окне SDL2 (F1 переключает меню и отладчик)
make debug-gui   # запустить GUI-эмулятор с виртуальной клавиатурой и отладчиком ЦП/ПП
make test        # все статические проверки 27 миссий + тесты эмулятора + live-проверки (182 проверки)
make verify      # прогнать полный headless-набор проверки игры (156 live-проверок)
make shot        # загрузить игру в headless-режиме до заглавного экрана -> tmp/run-title.png
```

### Реальное железо / Tang Nano UKNC

Скопируйте `build/dune.dsk` на SD-карту или образ дискеты Gotek (`FDD0:`), сбросьте УКНЦ и выберите загрузку с диска (`1` + `ВВОД`). RT-11 автоматически запустит `R DUNE`; нажатие `СТОП` чисто глушит AY-чипы, восстанавливает векторы и видеорежим и возвращает управление монитору RT-11. Также поддерживается запуск `DUNE.SAV` + `DUNE.DAT` с жёсткого диска RT-11 (включая конфигурации с `SET USR NOSWAP` и `SET SL ON`).

## Управление

| Действие | Клавиша УКНЦ | `uknc-play` (клавиатура ПК) |
|---|---|---|
| Перемещение курсора / навигация в меню | Стрелки (`↑ ↓ ← →`) | Клавиши со стрелками |
| **A** — Выбор / приказ / меню строительства / размещение / подтвердить | `ПРОБЕЛ` (или `ВВОД` в меню) | `Space` (`Enter` в меню) |
| **B** — Отмена / снять выбор / закрыть меню / назад | `ФИКС` | `Left Alt` |
| **C** — Ускоренная прокрутка (удерживать) | `SHIFT (НР)` | `Left Shift` или `Right Shift` |
| **Пауза** — Меню паузы (Resume / Music / Sounds / Radar / Quit) | `ВВОД` | `Enter` |
| Выход в монитор RT-11 | `СТОП` | `Esc` |

Все 8 игровых клавиш (кроме `СТОП`) можно переназначить на лету в **Options → Redefine Keys**.

## Документация

Документация проекта находится в каталоге `docs/` (на английском языке):

- [docs/ram.md](docs/ram.md) — карта памяти ЦП, видеоплоскостей, ПП и диска
- [docs/overlays.md](docs/overlays.md) — дисковые и RAM0-оверлеи, слоты и точки входа
- [docs/port.md](docs/port.md) — бюджет памяти, раскладка диска, форматы записей, порядок модулей
- [docs/platform.md](docs/platform.md) — архитектура ЦП/ПП и аппаратные регистры УКНЦ (МС0511)
- [docs/graphics.md](docs/graphics.md) — 3-плоскостной сопроцессорный рендерер, кольцевой скроллинг и gap2-атлас
- [docs/sound.md](docs/sound.md) — архитектура музыки и SFX для Aberrant 3×AY
- [docs/gamedesign.md](docs/gamedesign.md) — соответствие картриджу и осознанные адаптации
- [docs/build.md](docs/build.md) — конвейер сборки и редактируемые BMP-тайлсеты
- [docs/emulator.md](docs/emulator.md) — единый эмулятор УКНЦ, отладчик, CLI/сокет/MCP
- [docs/keyboard.md](docs/keyboard.md) — матрица клавиатуры ПП и цепочка скан-кодов
- [docs/originals.md](docs/originals.md) — происхождение ресурсов и справочных материалов
- [docs/tools.md](docs/tools.md) — справочник CLI-утилит сборки, графики, звука и верификации
- [docs/progress.md](docs/progress.md) — текущее состояние порта, бюджет ОЗУ и сводка проверок

---

<a id="english"></a>

# Dune II: The Battle for Arrakis — MS0511 (UKNC)

*[Русская версия ↑](#russian) · [Screenshots ↑](#screenshots)*

A native **MACRO-11** port of Sega Mega Drive **Dune II: The Battle for Arrakis** for the Soviet **Elektronika MS 0511 (UKNC)** — a dual PDP-11-compatible computer (К1801ВМ2 CPU + PPU, 56 KB flat CPU RAM, 32 KB PPU RAM, 8-colour planar video) with optional **Aberrant 3×AY-3-8912** stereo sound.

Everything — all **27 campaign missions** (Atreides, Ordos, and Harkonnen × Missions 1–9), all **27 cartridge Mentat briefings**, true **64×64 maps**, full tech tree, native AI, the 6-scene interactive Tutorial demo, and four disk-streamed Frank Klepacki Mega Drive songs (*Virgin Intro*, ***Chosen Destiny***, ***Command Post***, ***The Lego Tune***) + 3-channel SFX running on the PPU — boots and runs from a **single 800 KB RT-11 floppy image** (`build/dune.dsk`).

## Features

- **Full 27-Mission Campaign**: House Atreides, House Ordos, and House Harkonnen across Missions 1–9 (32×32 for M1–M2, true 64×64 for M3–M9), streamed on demand from `DK:DUNE.DAT` on a standard RT-11 volume (`DUNE.SAV` + `DUNE.DAT`).
- **Boot Intro, Front End & Tutorial**:
  - Boot Intro overlay (`ov_intro.bin`): greetings & snowfall splash followed by the 8-colour Virgin Interactive & Westwood Studios opening screen.
  - Front End overlay (`frontend.bin`): Title screen (`START GAME`, `PASSWORD`, `OPTIONS`, `TUTORIAL`, cartridge logo, Arrakis planet, and version string baked from `VERSION`), House Select with house introductions and confirmation, 8-colour Mentat Briefings + Advice for all 27 missions, 8-colour 10-territory Arrakis Campaign Map, Options (Music/Sounds toggles, live **COLOR: GRB / RGB** palette switch, optional **Kakave+ mouse (`MOUSE: OFF / ON`)** with free cursor, screen-edge scrolling, and radar click-to-jump, **Redefine Keys** for all 8 controls synced live to the PPU, and live Aberrant `3XAY / 1XAY / NONE` hardware readout), and 10-letter Password Entry supporting all 29 cartridge passwords (including `SPLURGEOLA`).
  - Interactive **Tutorial** demo (`ov_tut.bin` + `tut_data.bin`): all 6 original Mega Drive tutorial scripts rendered with native in-game UKNC graphics and live control indicators.
- **CPU+PPU 8-Colour Co-Renderer**: 320×224 scrolling battlefield (`PF_STRIDE = 44.`, 256-line hardware line-table ring scrolling, off-screen double-buffered `TRY_HSHIFT` with zero flicker) + 64-line fixed bottom HUD with status bar and bottom-right 64×64 solid 7-colour tactical radar. All 194 universal tiles load once at boot into hardware video gap2 (`16 KB` tile plane-0 in PPU `RAM0`, `23.2 KB` / `23,706 B` tiny-LZ plane-1+2 streams in Planes 1+2); active mission sprites live in gap2 + a `13.0 KB` PPU bank with 5-dir symmetry and joint CPU+PPU H/V-flip deduplication. All active battle logic and mid-battle Build/Factory/CHOAM modals run with **zero disk I/O** (`ov_menu.bin` is preloaded once at boot into PPU `RAM0`).
- **Faithful Cartridge Rules (S1–S10)**:
  - **Movement & Pathfinding (S3)**: terrain speeds, hull turning, obstacle contour routing, long-range (>16 square) re-planning, and `A`-only convoy follow.
  - **Combat (S4)**: 256-direction aiming, explosions with falloff, Gun & Rocket Turret auto-fire, Sandworm predator hunting and swallowing ground units on sand/spice, Double Fire, Sonic Tank piercing waves, Deviator gas, infantry crushing, Ornithopters, and Palace superweapons.
  - **Economy (S5)**: spice harvesting with 3-frame dust animation, square depletion, Carryall delivery & automatic spice↔Refinery/Repair ferrying, 900-tick Harvester replacement, multi-Refinery parking with visible docked Harvester, Spice Blooms, power balance & 900-tick `POWER_TO_HEALTH` decay.
  - **Production (S6)**: scrollable centered playfield modal (`>6` ConYard items), multi-builder status bar, live hover health readout (`NAME HP/MAX`), 32-bit prerequisites, full M1–M9 tech tree (Concrete `Slab` / partial `Slab4`, slab-scaled building HP, structure upgrades, MCV deploy, `HeavyFactory`, `HiTech`, `Repair`, `Starport` CHOAM & Frigate delivery, `Palace`, `Wall`, `Turret`, `RTurret`), and per-cell yellow/red placement cursor enforcing terrain, overlap, Slab-on-Slab rejection, and base/Slab connectivity.
  - **AI, Fog & Campaign Finish (S7–S10)**: compiled native MACRO-11 AI (`Guard`, `AreaGuard`, `Ambush`, `Hunt`, retaliation, enemy factory production, base rebuild/repair & Palace auto-fire, timed `REINF` waves), permanent tile-granular fog-of-war, 2×2/3×2 structure rubble, rolling credits counter + low-credits warning blink, and Victory/Defeat modals with next-mission passwords and the cartridge 9-step Rank ladder (`SAND SNAKE` → `RULER OF ARRAKIS`).
- **PPU-Resident Aberrant 3×AY Stereo Sound**: probes `@#177360`, `@#177362`, `@#177364` under a PPU trap-4 guard (runs silent safely when absent). The entire 50 Hz sequencer and data live in PPU RAM (0 bytes of song/SFX data in CPU RAM); AY1+AY2 stream 4 Mega Drive Dune II songs screen-to-screen from disk (*Virgin Intro*, *Chosen Destiny* on Title/Menus, *Command Post* on Mentat Briefing/Campaign, *The Lego Tune* in Battle) in ABC stereo at real `1.7734 MHz` pitch, while AY3 drives 3 independent SFX channels so weapons, explosions, Sandworms, and UI cues never cut music voices.

## Quick Start

Nothing needs to be installed globally; the repository builds its own `macro11` assembler and unified UKNC emulator & debugger into `bin/`.

```bash
make toolchain   # build bin/macro11 and bin/ukncbtl/uknc-emu (uknc-headless + uknc-play)
make build       # assemble & pack build/dune.dsk (800 KB RT-11 floppy)
make lint        # run the 41-rule MACRO-11 listing peephole linter
make run         # boot and play in SDL2 window (F1 toggles menus & debugger)
make debug-gui   # desktop GUI + virtual UKNC keyboard + CPU/PPU debugger
make test        # static 27-mission invariants + emulator tests + live checks (182 total)
make verify      # run the full headless emulator verification suite (156 live checks)
make shot        # boot headless to the Title screen -> tmp/run-title.png
```

### Real Hardware / Tang Nano UKNC

Copy `build/dune.dsk` onto your SD card or Gotek floppy image (`FDD0:`), reset the UKNC, and select floppy boot (`1` + `ENTER`). RT-11 auto-starts `R DUNE`; pressing `STOP` cleanly mutes the AY chips, restores vectors/video, and returns to the RT-11 monitor. Running `DUNE.SAV` + `DUNE.DAT` from an RT-11 HDD (including untouched systems with `SET USR NOSWAP` and `SET SL ON`) is also supported.

## Controls

| Action | UKNC Key | `uknc-play` (PC Keyboard) |
|---|---|---|
| Move cursor / menu | Arrows (`↑ ↓ ← →`) | Arrow keys |
| **A** — Select / Order / Open Build Menu / Place / Confirm | `ПРОБЕЛ` (or `ВВОД` in menus) | `Space` (`Enter` in menus) |
| **B** — Cancel / Deselect / Close Menu / Back | `ФИКС` | `Left Alt` |
| **C** — Fast scroll (hold) | `SHIFT (НР)` | `Left Shift` or `Right Shift` |
| **Pause** — In-game Pause text modal (Resume / Music / Sounds / Radar / Quit) | `ВВОД` | `Enter` |
| Exit to RT-11 monitor | `СТОП` | `Esc` |

All 8 gameplay keys (except `СТОП`) can be rebound live in **Options → Redefine Keys**.

## Documentation

- [docs/ram.md](docs/ram.md) — authoritative CPU, plane-space, PPU, and disk memory map
- [docs/overlays.md](docs/overlays.md) — disk-streamed and RAM0 overlays, slots, and entry vectors
- [docs/port.md](docs/port.md) — memory budget, disk layout, record formats, module order
- [docs/platform.md](docs/platform.md) — UKNC (МС0511) CPU/PPU architecture and hardware maps
- [docs/graphics.md](docs/graphics.md) — 3-plane co-renderer, line-table ring scrolling, gap2 atlas
- [docs/sound.md](docs/sound.md) — Aberrant 3×AY music & SFX architecture
- [docs/gamedesign.md](docs/gamedesign.md) — cartridge fidelity and documented adaptations
- [docs/build.md](docs/build.md) — build pipeline and editable BMP tilesets
- [docs/emulator.md](docs/emulator.md) — unified UKNC emulator, debugger UI, CLI/socket/MCP
- [docs/keyboard.md](docs/keyboard.md) — PPU keyboard matrix and scancode chain
- [docs/originals.md](docs/originals.md) — provenance of cartridge resources and references
- [docs/tools.md](docs/tools.md) — build/art/sound/verification CLI reference
- [docs/progress.md](docs/progress.md) — current state, RAM budget, and verification summary
