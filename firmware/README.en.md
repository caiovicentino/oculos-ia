# Firmwares (PlatformIO / Arduino)

**English** · [Português](README.md)

Three firmwares tell the story of the prototype. All use PlatformIO with the Arduino framework for ESP32 (`platform = espressif32@6.9.0`). Install [PlatformIO Core](https://platformio.org/install/cli) and run the commands inside each firmware folder.

| Folder | Board | PlatformIO environment | What it does |
|---|---|---|---|
| [`fase0-esp32/`](fase0-esp32/) | Classic ESP32 DevKit (ESP-WROOM-32, 38 pins) | `esp32dev` (sensor + I2S voice) or `esp32dev_sensor` (sensor only) | **Offline Phase 0:** HC-SR04 → hysteresis zones → LED + pre-recorded voice warnings via MAX98357A. Works without internet. |
| [`cam-test-esp32s3/`](cam-test-esp32s3/) | ESP32-S3 WROOM CAM (N16R8) | `esp32s3_cam_test` | Camera test: captures JPEG 800×600 on command over USB serial (`tools/camera_shot.py`). |
| [`bench-hub-esp32s3/`](bench-hub-esp32s3/) | ESP32-S3 WROOM CAM (N16R8) | `esp32s3_bench` | **Bench firmware:** HC-SR04 + camera + real-time telemetry (`TEL`) and events (`EVENT`) over USB, with short-echo/crosstalk filter and FALHA. This is what `hub/relay.py` reads. |

Pinout, assembly and noise tips: [`../docs/en/hardware.md`](../docs/en/hardware.md). Serial protocol: [`../docs/en/architecture.md`](../docs/en/architecture.md).

## Build, flash and monitor

```bash
# Phase 0 (classic ESP32)
cd fase0-esp32
pio run -e esp32dev_sensor -t upload      # sensor only (tests the HC-SR04 without the amplifier)
pio run -e esp32dev -t upload             # with I2S voice (needs the MAX98357A)
pio device monitor -b 115200

# Camera (ESP32-S3)
cd ../cam-test-esp32s3
pio run -e esp32s3_cam_test -t upload
python3 tools/camera_shot.py -o photo.jpg  # requests one photo over USB (needs pyserial)

# Bench (ESP32-S3) — the firmware used by the hub
cd ../bench-hub-esp32s3
pio run -e esp32s3_bench -t upload
pio device monitor -b 115200
```

### Flashing the ESP32-S3 (native USB)

If upload does not connect ("Failed to connect / No serial data received"), enter download mode by hand: **hold BOOT → tap and release RST → release BOOT**, then flash again. On macOS the port is `/dev/cu.usbmodem*`; on Linux, `/dev/ttyACM*`. Serial monitor speed is 115200 baud. You can also flash with `esptool.py --chip esp32s3 write_flash 0x0 firmware.bin` using the merged image.

## Protocol summary

The bench firmware speaks lines and frames over serial (USB CDC):

- `TEL ms=<n> zone=<LIVRE|AVISO|PARE|FALHA> med=<cm|-> bruta=<cm|->` every ~60 ms;
- `EVENT {"device":"oculos-ia-bench","zone":"PARE","distance_cm":38.2,"raw_cm":38.4,"ms":12345}` when the zone changes;
- `IMG_BEGIN <n> <w>x<h> fmt=<n> grab_ms=<n>` + `n` JPEG bytes + `IMG_END <n>` when the host sends `c`;
- `CAM_OK …`, `GLASSES_READY`, `FAULT …`, `FAULT_RECOVERED …`, `CAP_FAIL …`.

`cam-test` uses the same `IMG_BEGIN`/`IMG_END` frame and accepts `c` (capture), `r` (VGA), `s` (SVGA) and `q` (quality 8).

## Zone logic (shared)

`alert_logic.h/.cpp` is pure C++ (no Arduino), used by Phase 0 and the bench firmware:

- enters **PARE** below 60 cm, exits above 72 cm;
- enters **AVISO** below 150 cm, exits above 165 cm;
- above 400 cm, reading ≤ 0 or no echo = **LIVRE**;
- `median3` rejects an isolated spike; `echoUsToCm` converts the Echo pulse to cm (331.3 + 0.606·T °C).

Host tests for the logic (no board needed):

```bash
cd fase0-esp32
c++ -std=c++11 -I src test/test_alert_logic.cpp src/alert_logic.cpp -o /tmp/test_alert_logic && /tmp/test_alert_logic
```

## Phase 0: offline voice

`fase0-esp32/src/voice_clips.cpp` (generated) embeds the two warnings as 16 kHz mono PCM. To regenerate the clips and the C header on macOS (uses `say` + `ffmpeg`):

```bash
cd fase0-esp32
python3 tools/make_voice.py                 # warnings in out/voz/ (WAV + PCM) and src/voice_clips.{h,cpp}
pio run -e esp32dev -t upload
```

The `esp32dev` firmware plays the clips through the MAX98357A (I2S: BCLK 26, LRC 25, DIN 22). Without the amplifier, use `esp32dev_sensor` and follow along via LED/Serial.
