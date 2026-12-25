# Hardware: parts, pinout and assembly

**English** · [Português](../hardware.md)

This document describes the bench prototype used during development (December 2026). It is a starting point — adapt the pinout if your board is different.

## Bill of materials (BOM)

| Part | Use | Notes |
|---|---|---|
| ESP32-S3 WROOM CAM (N16R8 / Freenove-like clone), 16 MB flash, 8 MB octal PSRAM | Prototype brain (sensor + camera + USB) | Two USB-C ports (native "USB" and "TTL"), BOOT and RST/EN buttons, onboard LED on IO2. The unit used here initialises the camera with the OV2640 configuration and identifies itself at boot as **OV5640** (`pid 0x5640`, 5 MP). |
| HC-SR04 | Ultrasonic distance sensor | 5 V; nominal 2–400 cm; ~15° cone; pins Vcc, Trig, Echo, GND. **Not** 5 V tolerant on ESP32 GPIOs: Echo needs a divider. |
| 3 × 1 kΩ resistors (or 1 kΩ + 2 kΩ) | Echo divider | Echo → 1 kΩ → node (GPIO); node → 2 kΩ → GND. With 1 kΩ + 2 kΩ: 5 V → ~3.3 V at the GPIO. 10 Ω resistors **do not** work. |
| Jumper wires, hookup wire, solder or connectors, insulation | Assembly | Short, firm wires; see "Noise and crosstalk". |
| Glasses frame (orange) | Structure | A 3D-printed mount is future work. |
| Classic ESP32 DevKit (NodeMCU ESP-32S, 38 pins) | Phase 0 (sensor + offline voice only) | Simpler alternative, no camera. |
| MAX98357A (I2S amplifier, ~3 W) | Onboard voice for Phase 0 | **Not mounted yet** on the prototype. |
| Passive oval speaker (2-pin JST connector) | Voice output | Impedance/power not confirmed on this unit; check the back. Never drive it straight from a GPIO. |
| MAX9814 (electret mic preamp with AGC) | On-glasses microphone (future) | Vdd 2.7–5.5 V (use 3.3 V); output has a 1.25 V DC offset. Kept for Phase 1/wearable. |
| Battery / power bank | Portability | Not decided yet. The prototype is tethered by USB to the computer. |

> The ESP32-S3 radio is **BLE only**, not A2DP: it cannot stream audio directly to a Bluetooth speaker. For onboard voice the path is MAX98357A + speaker (or a separate Bluetooth decoder module). In the current prototype sound comes from the computer speaker or from the phone on the `/phone` page.

## Pinout — ESP32-S3 WROOM CAM (bench firmware)

| Signal | ESP32-S3 | Notes |
|---|---|---|
| HC-SR04 Vcc | 5 V | Common ground with the board |
| HC-SR04 GND | GND | |
| HC-SR04 Trig | GPIO 21 | 10 µs pulses; 3.3 V is enough to trigger |
| HC-SR04 Echo | **divider**: Echo → 1 kΩ → node → GPIO 47; node → 2 kΩ → GND | Echo outputs 5 V; the divider brings it to ~3.3 V |
| Status LED | GPIO 2 (onboard LED, "IO2") | Blinks in FALHA |
| Camera OV2640/OV5640 (board FFC connector) | XCLK 15, SIOD 4, SIOC 5, D0..D7 = 11, 9, 8, 10, 12, 18, 17, 16, VSYNC 6, HREF 7, PCLK 13; no PWDN/RESET | N16R8/Freenove clone pinout; uses octal PSRAM (8 MB) |

These pins (21, 47, 2) are free of the camera and octal PSRAM on this board. Check with a multimeter, everything powered off: Echo→GPIO47 = 1 kΩ; GPIO47→GND = 2 kΩ; Echo→GND = 3 kΩ.

## Pinout — Phase 0 (classic ESP32 DevKit, 30/38 pins)

| Signal | ESP32 | Notes |
|---|---|---|
| HC-SR04 Vcc | 5 V (VIN/5V) | Common ground |
| HC-SR04 GND | GND | |
| HC-SR04 Trig | GPIO 5 | |
| HC-SR04 Echo | GPIO 18 through 1 kΩ + 2 kΩ divider to GND | Same rule as the S3 |
| LED | GPIO 2 (onboard) | |
| MAX98357A VIN / GND | 5 V / GND | **Not mounted on the prototype** |
| MAX98357A BCLK / LRC / DIN | GPIO 26 / 25 / 22 | I2S |
| MAX98357A output | Speaker | Check polarity |

The ESP32-S3 pinout can be overridden in the `platformio.ini` `build_flags` (`PIN_TRIG`, `PIN_ECHO`, `PIN_LED`).

## Alert zones

| Zone | Distance | Behaviour |
|---|---|---|
| LIVRE (clear) | > ~1.50 m (exits above 165 cm) | Silence |
| AVISO (warning) | ~0.60–1.50 m | Spoken warning once; does not repeat for the same stationary obstacle |
| PARE (stop) | ≤ ~0.60 m (enters at 60 cm, exits at 72 cm) | Urgent warning; repeats while it lasts |
| FALHA (fault) | dominant short noise | "Atenção! Sensor sem leitura. Cuidado." ("Attention! Sensor has no reading. Careful.") |

Hysteresis: enters PARE below 60 cm and only exits above 72 cm; enters AVISO below 150 cm and only exits above 165 cm. Above 400 cm or no echo counts as "nothing in range". The logic lives in `alert_logic.h/.cpp` and is tested on the host (`firmware/fase0-esp32/test/`).

## HC-SR04 noise and crosstalk (important when head-mounted)

When the Trig and Echo wires run together and the board moves, the Trig pulse couples into Echo and creates false echoes of ~0–0.3 cm — the sensor "sees" an obstacle right against it and fires a false PARE. What is already handled in software:

- **Bench firmware:** discards echoes < 150 µs (~2.6 cm); if short noise dominates 8 of 20 samples (~1.2 s), it enters FALHA (LED blinks, speaks, and only recovers when the window is clean); echo timeout still counts as LIVRE.
- **Hub:** ignores PARE EVENT/TEL below 3 cm (no photo, no speech, no trigger).

What helps in hardware:

- keep the Trig wire away from the Echo divider bundle (or twist Trig with GND);
- shorten and fix the wires (tape, hot glue) so they do not move while walking;
- **100 µF** between 5 V and GND near the HC-SR04 and **100 nF** between the divider node (GPIO47) and GND;
- keep both transducers' front unobstructed and the sensor firmly pointing forward.

## Camera: mounting and image

- On the prototype the camera ended up mounted **upside down** on the frame: the hub rotates every JPEG by **180°** (`hflip,vflip`) and applies a mild enhancement (`eq=gamma=1.45:contrast=1.08:brightness=0.02:saturation=0.65`) by default (`--rotate`, `--no-enhance` change this).
- The OV5640 delivers dark/purplish images in low light; enhancement helps but is no magic — scene lighting matters.
- In the current build the camera is ~90° off the sonar axis; physical alignment (camera looking where the sonar points, upward) is a known pending item.
- The camera field of view is much wider than the ~15° sonar cone: a photo description may include things the sonar does not "see", and vice versa.

## Flashing the firmware

### ESP32-S3 (native USB)

On some boards the native port does not reset by itself through DTR/RTS; if `esptool`/PlatformIO cannot connect ("Failed to connect / No serial data received"), enter download mode by hand:

1. hold **BOOT**;
2. press and release **RST**;
3. release **BOOT**;
4. flash (PlatformIO `-t upload` or `esptool.py --chip esp32s3 write_flash 0x0 <bin>`) and reboot.

On macOS the port shows up as `/dev/cu.usbmodem*`; on Linux, `/dev/ttyACM*`. Serial monitor speed is 115200 baud.

### Classic ESP32 (Phase 0)

`pio run -e esp32dev_sensor -t upload` (sensor only, no audio) or `pio run -e esp32dev -t upload` (with I2S voice). Monitor with `pio device monitor -b 115200`.

## Power and safety notes

- The HC-SR04 and the amplifier need 5 V; the ESP32 provides 5 V on the VIN/5V pin when powered over USB. Ground is common.
- Never connect Echo (5 V) directly to a 3.3 V GPIO — use the divider.
- Frayed wires, exposed splices and loose connectors risk short circuits: insulate before powering.
- The prototype is neither waterproof nor impact resistant; it is not a medical device.
