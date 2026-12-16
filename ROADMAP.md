# AeroBoard roadmap

## Under consideration

- **VMA current sensing.** A shunt and current-sense amplifier on the VMA supply rail, read by a spare ADC pin, would let firmware detect dry, clogged or disconnected mesh discs and confirm that each channel is actually atomising.
- **Separate supply rails.** Power the VMA coils from an on-board 5 V buck and the valves/motors from the raw DC input, so each rail's components are sized for its own voltage and switching noise stays apart.
- **VMA indicator LEDs off the drain.** Drive each indicator from its GPIO (or add a series blocking diode) so the LED is no longer reverse-biased by the coil's flyback pulses.
