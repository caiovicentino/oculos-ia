# Óculos IA (AI Glasses)

**English** · [Português](README.md)

Wearable mobility aid prototype for blind and low-vision people: an ultrasonic sensor speaks up immediately, offline, when there is an obstacle ahead; a camera describes what is in front of the user on demand; and an AI agent talks with the user by voice in Brazilian Portuguese.

> **Important notice:** this is an open research/prototype project. **It is not a medical device**, it does not replace a cane, a guide dog or orientation-and-mobility training, and readings and descriptions can be wrong. Use it with supervision and common sense.

## In one sentence

**ESP32-S3 (HC-SR04 + camera) → USB → Python hub → voice** (local safety clips + answers from a configurable AI agent).

```
                    ┌────────────────────────── Glasses (bench prototype) ──────────────────────────┐
 HC-SR04 (ultrasound) ──► ESP32-S3 ──USB CDC──►  hub/relay.py  ──HTTP──►  AI agent (configurable bridge)
 OV2640/OV5640 (camera) ──►  │  TEL / EVENT / JPEG        │                    │
 status LED                  │                            │ ◄───── POST /say ──┘  (sentence + ready audio)
                             ▼                            ▼
                        PARE/AVISO/LIVRE zones       computer speaker and/or /phone page (smartphone)
```

## What each part is

| Folder | What it does | Board |
|---|---|---|
| [`firmware/fase0-esp32/`](firmware/fase0-esp32/) | **Phase 0 — talking obstacle detector.** Measures distance, applies zones with hysteresis, blinks an LED and plays pre-generated warnings through an I2S amplifier. Works 100% offline. Includes host tests for the zone logic. | Classic ESP32 DevKit (NodeMCU ESP-32S) |
| [`firmware/cam-test-esp32s3/`](firmware/cam-test-esp32s3/) | **Camera test.** Captures JPEG (OV5640 driven as OV2640, 800×600) on command over USB serial. | ESP32-S3 WROOM CAM (N16R8) |
| [`firmware/bench-hub-esp32s3/`](firmware/bench-hub-esp32s3/) | **Bench firmware:** sensor + camera + real-time telemetry and events over USB, with protection against false HC-SR04 echoes. | ESP32-S3 WROOM CAM (N16R8) |
| [`hub/`](hub/) | **Python hub:** reads the board over USB, decides when to take a photo, stores events, speaks alerts (pt-BR neural clips), handles voice conversation (VAD + local Parakeet + quick commands), serves the `/phone` page and talks to the agent through the HTTP bridge. | Mac/Linux with Python 3.9+ |
| [`docs/`](docs/) | Hardware, architecture and the voice/agent guide (Portuguese; English versions in [`docs/en/`](docs/en/)). | — |

## How safety works

- **Ultrasound is the immediate alert.** Zones with hysteresis: above 1.5 m silence; 0.6–1.5 m **AVISO** (warning); up to 0.6 m **PARE** (stop). The ESP32-S3 firmware discards false echoes (< 3 cm, crosstalk) and enters **FALHA** (fault) if short noise dominates.
- **The agent is advisory, not the brake.** If the agent does not answer in time, the hub plays the local safety clip (PARE in 6 s, FALHA in 8 s, AVISO in 10 s).
- **Audio priority:** PARE/FALHA/SEM_SINAL interrupt anything; answers to the user (voice, "olhar agora", commands) are never cut off by AVISO; an AVISO waits until the answer finishes.
- **Stationary-obstacle AVISO is not repeated.** It only calls the agent again if the obstacle distance changes by ≥ 20 cm, the path stays clearly free for 30 s, or a real PARE happens. This avoids chatter, interruptions and quota burn.
- **Privacy by default:** the board has no internet access; photos only leave the hub toward the agent **you** configure. Speech recognition and quick commands run locally.

Details in [`docs/en/architecture.md`](docs/en/architecture.md).

## Hardware

Summary (full pinout and assembly in [`docs/en/hardware.md`](docs/en/hardware.md)):

- **ESP32-S3 WROOM CAM (N16R8, 8 MB octal PSRAM)** with an **OV5640 5 MP** camera (the firmware uses the OV2640 configuration and the board reports `pid 0x5640` at boot) and two USB-C ports (native + TTL).
- **HC-SR04** powered at 5 V; `Trig` on GPIO21; `Echo` through a **1 kΩ + 2 kΩ divider to GND** on GPIO47; LED on GPIO2.
- **Camera:** N16R8/Freenove clone pinout — XCLK 15, SIOD 4, SIOC 5, D0..D7 = 11,9,8,10,12,18,17,16, VSYNC 6, HREF 7, PCLK 13.
- Phase 0 (classic ESP32): `Trig` GPIO5, `Echo` GPIO18 through a 1 kΩ + 2 kΩ divider, `LED` GPIO2; MAX98357A amplifier on `BCLK` 26, `LRC` 25, `DIN` 22.
- **Not yet on the frame:** speaker/amplifier, battery, on-glasses microphone. In the current prototype sound comes out of the computer speaker or the smartphone on the `/phone` page; the microphone is the computer's.

## Quick start

### 1) Hub without any board (tests and dry-run)

```bash
cd hub
python3 -m unittest discover -s tests -v      # 25 tests (24 run with ffmpeg in PATH; 1 optional Parakeet test)
python3 relay.py --no-trigger --simulate '{"test":true,"zone":"PARE","distance_cm":38}'
```

Hub requirements: Python 3.9+ (stdlib only for the core), `pyserial` for USB, `ffmpeg` to rotate/brighten photos. For voice: `sox` (capture), `node` + `sherpa-onnx` runtime + models (`Parakeet TDT 0.6B v3 int8` and `Supertonic 3 int8`) — all optional, falling back to `whisper-cli` and macOS `say`. Full list in [`hub/README.en.md`](hub/README.en.md).

### 2) Firmware (PlatformIO)

```bash
cd firmware/bench-hub-esp32s3
pio run -e esp32s3_bench                      # build
pio run -e esp32s3_bench -t upload            # flash (on ESP32-S3: hold BOOT, tap RST, release BOOT before flashing)
pio device monitor -b 115200
```

The other two firmwares (Phase 0 on classic ESP32 and `cam-test`) follow the same pattern; see [`firmware/README.en.md`](firmware/README.en.md).

### 3) Connect the hub to your agent (optional)

The hub only needs an HTTP service that accepts `POST {OCULOS_BRIDGE_URL}/v1/agents/{AGENT_ID}/routines/{ROUTINE_ID}/run` with `{"payload":"<json>"}` and answers by calling `POST http://<HUB>:8787/say` with the sentence and (optionally) the path to a generated WAV. Without a bridge, use `--no-trigger` and the hub works locally.

A minimal example agent (stdlib only) lives in [`hub/examples/local_bridge.py`](hub/examples/local_bridge.py) — it demonstrates the full contract by receiving events and answering through `/say`.

Contract, per-zone payloads and recognition/synthesis setup: [`docs/en/voice-and-agent.md`](docs/en/voice-and-agent.md).

## Tests and what has been validated

| What | How it was verified |
|---|---|
| Zone/hysteresis logic (Phase 0) | host tests in `firmware/fase0-esp32/test/` (82 checks) |
| HC-SR04 on ESP32-S3 | bench: LIVRE in an open room (312–367 cm), AVISO at the ceiling (~129 cm), PARE with a hand (38→23 cm); stable transitions at ~17 Hz |
| Camera on ESP32-S3 (OV5640 via OV2640 config) | JPEG 800×600 (~20–50 KB) over USB; N16R8 clone pinout confirmed |
| End-to-end pipeline | events → photo → agent → audio played on the computer and on the phone; real agent latency ~15–25 s (depends on the service) |
| Hub | `hub/tests/test_hub_voice.py`: **25 tests** — photo rotation/enhancement, VAD + transcription (fakes), local commands, fallback, always-on listening, audio priority arbitration, AVISO anti-repeat, single-output exclusivity |

## Known limitations (honest)

- The **prototype is a bench setup**: board and sensor attached to the frame with exposed wires; no battery, no onboard amplifier, no on-glasses microphone.
- The **camera needs physical adjustment** (mounted upside down on the prototype; the hub rotates 180° and brightens the photo by default) and is ~90° off the sonar axis in the current build.
- The **sonar** does not see glass, thin curtains, foam, or very low/high objects outside its ~15° cone, and with bundled wires it can produce short false echoes (already filtered in firmware and hub; see tips in `docs/en/hardware.md`).
- **Open-question latency**: the agent answers in ~15–25 s when running in the cloud; quick commands ("Tá ouvindo?", "Que horas são?", "Qual é a distância?", "Repetir", "Ajuda", "Silêncio", "Olhar agora") are local and take ~1–3 s.
- **Vision** is provided by the agent you plug in (the hub embeds no image model). There is an experimental local filter (`--vision-gate`, Apple Vision) to suppress ceiling/sky/floor AVISOs — off by default and still weak.
- In noisy environments (TV/radio/background talk), non-command speech may be sent to the agent as a question; the `/phone` page has a button to pause the microphone.

## Roadmap

See [`docs/en/roadmap.md`](docs/en/roadmap.md): onboard voice (MAX98357A), on-glasses microphone, battery and strain relief, Wi-Fi on the board (the hub already accepts `POST /event` and `/snapshot`), local/offline AI, more robust vision, 3D-printed mount.

## Contributing

Issues and pull requests are welcome. Run `python3 -m unittest discover -s tests -v` inside `hub/` before opening a PR. Documentation is in Portuguese and English; keep both in sync when you change behaviour. Never commit real photos, voice recordings, logs or tokens — `out/` is already in `.gitignore`.

## License

[MIT](LICENSE) © 2026 Caio Vicentino.
