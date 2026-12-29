# Temperature sensor review and bring-up

This review covers the catalog `temperature` design: an MCP9808 I²C temperature sensor (U1, MSOP-8) with 4.7 kΩ pull-ups (R1 on SDA, R2 on SCL), a 100 nF decoupling capacitor (C1) and a 4-pin header (J1: VDD, GND, SDA, SCL), on two layers in a 35 x 25 mm outline. The figures below come from a board generated from the example requirements and routed by AutoPCB in one round with KiCad 10.0.9 on Linux, as in the [worked example](worked-example.md). Runs can draw the tracks a little differently, so measure your own board before you reuse a figure. Datasheet values come from Microchip DS20005095B, the source the catalog names for this part.

This page records software checks, KiCad measurements and calculations. It is not hardware evidence, and it does not replace the source-bound electrical review that a checked export requires.

## What KiCad checked

| Check | Result |
| --- | --- |
| Open connections, generated board before routing | 13 |
| Open connections, saved board after Apply | 0 |
| Native checks on the saved board (`verify`) | Passed, no findings |
| Reference-copper screen | Not applicable, the design has no differential pair |
| Checked export | Blocked until a source-bound electrical review is attached |
| Hardware validation | Pending |

## Routed copper

Four nets take about 95 mm of 0.25 mm track, the generated default width, all on the front layer and without a via. The back layer is empty and the board has no copper zone. The board declares 1.6 mm total thickness and 35 µm copper on both layers. Resistance is calculated from the declared copper as ρL/(wt), with ρ = 1.72 x 10⁻⁸ Ω·m at 20 °C. It leaves out pad and via resistance.

## Supply and decoupling

U1 draws 200 µA typical and 400 µA maximum from 2.7 to 5.5 V. The supply current flows through 23.4 mm of track from J1.1 to U1 pin 8 and 20.4 mm from U1 pin 4 to J1.2, about 86 mΩ together, so 400 µA drops about 34 µV. The datasheet gives a power-supply rejection of −0.1 °C/V, so the drop has no measurable effect on the reading.

C1 is 100 nF, inside the 0.1 to 1 µF the datasheet recommends between VDD and GND, and the datasheet asks for it as close to the pins as possible. Its VDD pad is 4.03 mm in a straight line from U1 pin 8. Its GND pad reaches U1 pin 4 through 11.5 mm of track, by way of the address pins and under the chip. The supply ripple at U1 has not been measured.

## I²C bus

The three address inputs, pins 5 to 7 (A2, A1, A0), are tied to GND. With the datasheet base code 0011, the 7-bit address is 0x18. ALERT (pin 3) is left open. If ALERT is ever used it needs its own pull-up, because the output is open-drain.

Rise time between the 30 % and 70 % levels is about 0.8473·R·C. With R = 4.7 kΩ:

| Bus speed | Rise-time limit | Largest bus capacitance |
| --- | --- | --- |
| 400 kHz | 300 ns, the MCP9808 interface table | about 75 pF |
| 100 kHz | 1000 ns, I²C-bus specification UM10204 | about 250 pF |

The bus capacitance is the sum of the host, any cable on J1 and the board. The board's bus tracks are 17 and 21 mm long and add little, but the capacitance has not been measured. Check it on the bench, especially with a cable. With the line held low, a 4.7 kΩ pull-up from 3.3 V carries about 0.70 mA, well under the 3 mA at which the datasheet specifies VOL of 0.4 V.

## Thermal

The sensor reads its own die temperature, which follows the board through its leads. Two points matter for accuracy:

- **Self-heating.** The datasheet gives 211 °C/W for the MSOP-8. At 3.3 V, 200 µA typical gives 0.66 mW and about 0.14 °C. 400 µA maximum gives 1.32 mW and about 0.28 °C. These are calculated, not measured. The datasheet's own worked example uses 3.6 V and 500 µA and names a different package.
- **No ground layer.** Section 6.1 of the datasheet recommends a ground layer under the device pins for good thermal conduction from the board to the die. The generated board has none. The heat path from a host warmer than the room runs through 0.25 mm tracks, and from the air through the package. A ground pour under U1 is a candidate improvement that AutoPCB does not make today.

Heat from a host or cable enters the board at J1, which is 13.2 mm from U1, centre to centre.

## Bench bring-up

Use a magnifier, a DMM with a µA range, a 3.3 V supply with current limit, an I²C host with 3.3 V logic (for example a USB-to-I²C adapter) and a reference thermometer with a stated uncertainty. An oscilloscope of at least 100 MHz is optional. The generated board prints no signal names beside J1: J1.1 (VDD) is the pin with the square pad, followed by GND, SDA and SCL. The triangle beside U1 marks its pin 1.

| Step | Method | Pass |
| --- | --- | --- |
| 1. Inspect | Check U1 pins, the 0805 parts and J1 for bridges, voids and orientation. | No defect |
| 2. Continuity | Unpowered, measure J1.1 to U1.8, R1.1, R2.1 and C1.1 (VDD), J1.2 to U1.4, U1.5, U1.6, U1.7 and C1.2 (GND), J1.3 to U1.1 (SDA) and J1.4 to U1.2 (SCL). Subtract the resistance of the leads. | Each below 1 Ω |
| 3. Resistance between nets | Unpowered and with nothing on J1, measure VDD to SDA, VDD to SCL and SDA to SCL, then with the red lead on the first point VDD, SDA and SCL to GND and U1.3 to U1.2 and U1.4. | VDD to SDA and VDD to SCL about 4.7 kΩ, SDA to SCL about 9.4 kΩ, all others above 1 kΩ |
| 4. Idle supply | Limit the supply to 10 mA. With nothing on J1.3 and J1.4, apply +3.3 V to J1.1 and 0 V to J1.2, with the DMM on its µA range in series with +3.3 V. | At most 400 µA |
| 5. Identify | Power off and take the DMM out of the supply line. Connect only SDA, SCL and GND of the host, then power on, so that two supplies never meet. Scan the bus, then read registers 0x06 and 0x07. | One device at 0x18, 0x0054 in register 0x06 and 0x04 in the upper byte of register 0x07 |
| 6. Read temperature | After 10 minutes at steady room temperature, read register 0x05 and compare it with the reference thermometer placed next to U1. Above 0 °C the temperature is the lower 12 bits divided by 16. | Difference within 0.5 °C plus the reference uncertainty |
| 7. Bus edges, optional | Probe SDA and SCL at J1 at 400 kHz. | Rise time between 30 % and 70 % at most 300 ns |
| 8. Repeat reads | Read the ambient register 1000 times. | No NACK or bus error |

Record the board serial, host, cable, reference thermometer and each measured value.

In step 3 a solder bridge reads a few ohms. The limit is no higher than 1 kΩ because U1 lies between these points and its datasheet states no resistance for the unpowered chip. The 0.5 °C limit is the datasheet maximum accuracy from −20 to +100 °C at 3.3 V. The self-heating above can add to it in still air, so record which of the two reads higher.
