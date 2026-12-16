# What's new

## v0.5.0 (in progress)

![AeroBoard v0.4.0 and v0.5.0, top view at the same scale](docs/whatsnew/v0.5.0/board.png)

| | v0.4.0 | v0.5.0 |
|---|---|---|
| VMA channels | 9 | **12** |
| Board | 80 × 80 mm, 2 layers | **100 × 100 mm, 4 layers** |
| Closest coil-to-coil spacing | 8.1 mm | **25 mm** (≈ 29× less magnetic crosstalk) |
| DC input | 1 A jack, unprotected | **5 A jack, reverse-polarity protected** |
| GPIO access | none | **2 × 20-pin breakout headers** (not fitted) |

### Layout

- **Coils on a grid.** The 12 coils sit in a mirror-symmetric grid on both sides of the Pico and along the bottom edge. Coupling between flat coils falls off roughly as 1/r³, so tripling the closest spacing cuts worst-case crosstalk by about 29×.
- **4-layer stack-up.** F.Cu carries signals and a GND pour. In1 is a solid GND plane, In2 is the VCC plane and B.Cu is GND. Every switching loop gets a short, unbroken return path.
- **Tight switching loops.** Each coil, its JST and its MOSFET are oriented so the drain pad faces the FET. The coil-to-drain run is a short 0.8 mm trace on the top layer. Each FET source drops straight into the GND plane through its own vias. The coil's supply pin connects solidly, with no thermal relief, to the VCC plane.
- **High-voltage clearance.** The coil and VMA nets carry ~100 V spikes, so they are in a `Coil_HV` net class with 0.5 mm clearance.
- **Aux (valve/motor) outputs** now sit along the top edge, beside the USB cable. Each is marked **+** (VCC, high side) and **−** (switched low side). The pin header and the terminal block now have the same pin order; in v0.4 they were mirrored.
- **The silkscreen names the GPIO** at every connector (`VMA1 GP7`, `AUX3 GP21`, …), and every breakout-header pin is labelled. Each VMA label is one line along its connector's long side. Pins the board leaves free (GP0–GP6, GP28) are underlined. Every reference label sits beside its own part, clear of pads and neighbouring labels, and the aux freewheel diodes (D13–D16), the VSYS power LED (D41, R41) and the VCC bulk capacitor (C43) are now labelled.
- **Mounting holes** are on a 90 mm square, 5 mm in from each corner (they were on a 70 mm square).

![Outer copper layers of v0.5.0: top in red, bottom in blue, planes hidden](docs/whatsnew/v0.5.0/copper.png)

### Schematic

**Gate DC restore.** A BAT54WS Schottky diode on each channel clamps the MOSFET gate to GND. The AC-coupled gate can no longer drift negative and miss pulses.

![One VMA channel before and after](docs/whatsnew/v0.5.0/vma-channel.png)

**DC input.** The barrel jack is now an XKB DC-005-5A-2.0 (LCSC C381116), rated 5 A / 24 V; the old one (C16214) was rated 1 A / 12 V. An AO3401A P-MOSFET blocks reverse polarity, with a 10 V Zener protecting its gate. 22 µF of bulk capacitance follows.

![DC input with reverse-polarity protection](docs/whatsnew/v0.5.0/dc-input.png)

**Input voltage.** The coil and aux MOSFETs (IRLML6344) are rated 30 V, and each coil's drain rings well above VCC every time its MOSFET switches off. Measure the drain swing before running VCC above 5 V.

**Reference designators follow the channel.** Channel *n*'s parts are Q*n*, L*n*, J*n*, C*n*, D*n* and R*n* (VMA 1–12, aux 13–16). Where a channel has two parts of a kind, the second is 20 + *n*: the gate Schottky (D21–D32), the gate pull-down (R21–R32) and the aux terminal block (J33–J36). Board-level parts are numbered from 41.

**GPIO breakout.** J44 and J45 run along both sides of the Pico and follow its pin order. They are marked *do not populate*, so they add nothing to the assembly cost; solder them by hand if you need them.

### Pin map (firmware)

The 12 VMA channels are now a single contiguous block, as PIO requires: **VMA *n* = GP(6 + *n*)**. VMA 1–9 keep their v0.4 pins.

| | v0.4.0 | v0.5.0 |
|---|---|---|
| VMA 1–9 | GP7–GP15 | GP7–GP15 (unchanged) |
| VMA 10–12 | — | GP16–GP18 |
| AUX 1 / 2 / 3 / 4 | GP19 / GP18 / GP17 / GP16 | GP19 / GP20 / GP21 / GP22 |

### Other

- Works with the Raspberry Pi Pico or the pin-compatible Pico 2.
- The Pico's 3D model now renders at its true size, in the board's colours, on its soldered headers.
- Version, date and title are now project variables (`${VERSION}`, `${RELEASE_DATE}`). The schematic title block, the PCB title block and the board silkscreen all read from them.
- Ideas deferred to later releases are in [ROADMAP.md](ROADMAP.md).
