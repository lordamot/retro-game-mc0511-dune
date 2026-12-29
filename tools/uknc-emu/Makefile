# Makefile for uknc-emu (unified UKNC emulator & debugger)
#
# Built under tmp/uknc-emu/ by tools/build_toolchain.py against:
#   EMUBASE_DIR = ../ukncbtl/emulator/emubase   (latest nzeemin/ukncbtl)
#   IMGUI_DIR   = ../imgui                      (optional, Phase 4 GUI)

CXX      ?= g++
EMUBASE_DIR ?= ../ukncbtl/emulator/emubase
IMGUI_DIR   ?= ../imgui

CXXFLAGS := -std=c++17 -O3 -flto -fno-strict-aliasing -MMD -MP -DNDEBUG -Wall -Wno-unused-parameter -Wno-sign-compare -Wno-format-truncation \
            -I. -Icompat -I$(EMUBASE_DIR)
LDFLAGS  := -flto -ldl -lpthread

EMU_SRCS := \
	$(EMUBASE_DIR)/Board.cpp \
	$(EMUBASE_DIR)/Memory.cpp \
	$(EMUBASE_DIR)/Processor.cpp \
	$(EMUBASE_DIR)/Floppy.cpp \
	$(EMUBASE_DIR)/Hard.cpp \
	$(EMUBASE_DIR)/SoundAY.cpp \
	$(EMUBASE_DIR)/Disasm.cpp

APP_SRCS := \
	keymap.cpp \
	symbols.cpp \
	pdp11_asm.cpp \
	emu_core.cpp \
	commands.cpp \
	control.cpp \
	gui_sdl.cpp \
	main.cpp

# Include Dear ImGui sources when IMGUI_DIR is populated
ifneq ($(wildcard $(IMGUI_DIR)/imgui.cpp),)
CXXFLAGS += -DUKNC_HAS_IMGUI=1 -I$(IMGUI_DIR)
IMGUI_SRCS := \
	$(IMGUI_DIR)/imgui.cpp \
	$(IMGUI_DIR)/imgui_draw.cpp \
	$(IMGUI_DIR)/imgui_tables.cpp \
	$(IMGUI_DIR)/imgui_widgets.cpp
else
IMGUI_SRCS :=
endif

OBJS := $(patsubst %.cpp,obj/%.o,$(notdir $(EMU_SRCS) $(APP_SRCS) $(IMGUI_SRCS)))

.PHONY: all clean

all: uknc-emu

uknc-emu: $(OBJS)
	$(CXX) $(OBJS) $(LDFLAGS) -o $@

obj:
	@mkdir -p obj

define COMPILE_RULE
obj/$(notdir $(1:.cpp=.o)): $(1) | obj
	$(CXX) $(CXXFLAGS) -c $$< -o $$@
endef

$(foreach f,$(EMU_SRCS) $(APP_SRCS) $(IMGUI_SRCS),$(eval $(call COMPILE_RULE,$(f))))

-include $(OBJS:.o=.d)

clean:
	rm -rf obj uknc-emu
