BUILD_DIR := build
GAME_DSK := $(BUILD_DIR)/dune.dsk

.PHONY: build lint run emu debug-gui shot verify test toolchain art clean

# src/ -> bootable raw .dsk (font/strings/music/art compiled, modules
# concatenated, assembled with bin/macro11, disk laid out)
build:
	python3 tools/build_dune.py $(GAME_DSK) --force

# run the 41-rule MACRO-11 listing peephole linter on all 8 built listings
lint: build
	python3 tools/lint_mac.py --fail

# pre-build art step: cartridge PNG -> the editable 24-bit BMP tilesets in
# src/res/tiles (committed).  Run only when the cartridge art changes;
# `make build` bakes the BMPs and never needs the cartridge PNGs.
art:
	python3 tools/art_prebuild.py

# build, then open a clean 4:3 playable emulator window (autoboot into Dune II).
# Press F1 anytime to toggle the menu bar & standalone debugger/keyboard windows.
run: build
	bin/ukncbtl/uknc-play --rom bin/ukncbtl/uknc_rom.bin --disk $(GAME_DSK) \
	    --symbols $(BUILD_DIR)/dune.lst

# normal UKNC start mode: waits at the UKNC ROM boot menu (with menus enabled
# and build/dune.dsk attached in FDD1 so you can choose 1-disk or open tools).
emu: build
	bin/ukncbtl/uknc-emu --gui --rom bin/ukncbtl/uknc_rom.bin \
	    --disk $(GAME_DSK) --symbols $(BUILD_DIR)/dune.lst

# desktop GUI + standalone CPU/PPU debugger window + control socket, starting
# normally at the UKNC ROM boot menu (File -> Reset & Autoboot Floppy if desired).
debug-gui: build
	bin/ukncbtl/uknc-emu --gui --debugger \
	    --rom bin/ukncbtl/uknc_rom.bin --disk $(GAME_DSK) \
	    --symbols $(BUILD_DIR)/dune.lst --control-sock tmp/uknc.sock

# headless proof-of-life: boot up to the title screen, screenshot it
shot: build
	python3 tools/uknc_control.py boot --disk $(GAME_DSK) \
	    --wait 500 --shot tmp/run-title.png

# the full check: the game builds, boots, runs, the loop keeps up
verify: build
	python3 tools/verify_live.py

# complete self-test: all 27 missions, art/LZ/sound/briefing/password
# invariants, binary caps/relocs, plus the full headless verify suite
test: build
	python3 tools/test_all.py

# rebuild macro11 and the UKNC emulator from source into bin/
# (compiles under tmp/, needs cc/make; clones from github)
toolchain:
	python3 tools/build_toolchain.py

clean:
	rm -rf $(BUILD_DIR)
