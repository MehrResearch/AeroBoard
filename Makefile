# AeroBoard build targets. Needs kicad-cli (KiCad 10) and uv on PATH;
# override either on the command line, e.g.
#   make fab KICAD_CLI=/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli

KICAD_CLI ?= kicad-cli
UV        ?= uv
PROJECT   := aeroboard
SCH       := $(PROJECT).kicad_sch
PCB       := $(PROJECT).kicad_pcb
BUILD     := build
SCRIPT    := $(UV) run --script

# Reference labels the placer leaves alone (U1's sits under the Pico by design)
LABEL_KEEP := U1

# Everything the 3D render reads besides the board itself
MODELS    := Pico.wrl PinHeader_1x20_P2.54mm_Vertical.step Inductor.step

.PHONY: help check erc drc labels-check labels fab pdf render all clean

help:
	@echo "make check   ERC and DRC (with schematic parity), fails on any error;"
	@echo "             then a silkscreen label check, which only warns"
	@echo "make labels  move reference labels to clear spots (rewrites the board)"
	@echo "make fab     JLCPCB files in production/: Gerber zip, BOM, CPL, IPC netlist"
	@echo "make pdf     schematic PDF in $(BUILD)/"
	@echo "make render  README image renders/pcb.png (all parts, DNP included)"
	@echo "make all     all of the above"
	@echo "make clean   remove $(BUILD)/"

all: check fab pdf render

check: erc drc labels-check

erc: | $(BUILD)
	$(KICAD_CLI) sch erc --severity-error --exit-code-violations \
		-o $(BUILD)/erc.rpt $(SCH)

drc: | $(BUILD)
	$(KICAD_CLI) pcb drc --schematic-parity --refill-zones --severity-error \
		--exit-code-violations -o $(BUILD)/drc.rpt $(PCB)

labels-check:
	$(SCRIPT) tools/labels.py check $(PCB) --keep $(LABEL_KEEP)

labels:
	$(SCRIPT) tools/labels.py place $(PCB) --keep $(LABEL_KEEP)

fab:
	$(SCRIPT) tools/fab.py --kicad-cli "$(KICAD_CLI)" $(PCB)

pdf: $(BUILD)/$(PROJECT).pdf

$(BUILD)/$(PROJECT).pdf: $(SCH) $(PROJECT).kicad_pro | $(BUILD)
	$(KICAD_CLI) sch export pdf -o $@ $(SCH)

render: renders/pcb.png

renders/pcb.png: $(PCB) $(PROJECT).kicad_pro $(MODELS) tools/render.py
	$(SCRIPT) tools/render.py --kicad-cli "$(KICAD_CLI)" --size 1200 --quality high $(PCB) $@

$(BUILD):
	mkdir -p $@

clean:
	rm -rf $(BUILD)
