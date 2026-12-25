# Changelog

**English** · [Português](CHANGELOG.md)

Format inspired by [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Dates are AAAA-MM-DD.

## [0.1.0] — 2026-12-24

First public release of the prototype.

### Added

- **Phase 0 (classic ESP32):** offline talking obstacle detector firmware (HC-SR04 + hysteresis zones + LED + PCM warnings via MAX98357A), with host tests for the logic.
- **Camera test (ESP32-S3 WROOM CAM):** `cam-test` firmware + `camera_shot.py` (JPEG 800×600 over USB).
- **Bench firmware (ESP32-S3):** sensor + camera + telemetry/events over USB; filter for short false echoes (crosstalk), FALHA state with recovery.
- **Hub (`hub/relay.py`):**
  - serial reader + embedded HTTP server (`/phone`, `/events-stream`, `/status`, `/latest.jpg`, `/event`, `/snapshot`, `/look`, `/voice/listen`, `/say`, clips);
  - photo capture on events/OLHAR/VOZ, with 180° rotation and enhancement (OV5640 mounted upside down);
  - voice alerts with pt-BR neural clips and local fallback per zone;
  - conversation mode: VAD + local Parakeet TDT 0.6B v3 recognition (whisper.cpp fallback) + local commands (are you listening?, look now, distance, time, repeat, help, silence) with local Supertonic TTS;
  - **audio priority arbitration:** PARE/FALHA/SEM_SINAL > answers (VOZ/OLHAR/commands) > AVISO; an AVISO in the middle of an answer is deferred and never cuts the answer;
  - **AVISO anti-repeat:** only calls the agent if distance changes ≥ 20 cm, the path is clear for 30 s, or a real PARE happens; AVISO neither triggers nor speaks while a question is in progress; a late AVISO answer after a local fallback is ignored;
  - `/phone` page with "Ligar voz", "👁 Olhar agora" and a microphone pause button; only the active page plays (prevents doubled voice);
  - experimental vision gate `--vision-gate` (Apple Vision), off by default.
- **Optional AI agent bridge** over HTTP (`OCULOS_BRIDGE_*`) + example agent `examples/local_bridge.py`.
- **Documentation:** root README, `docs/hardware.md`, `docs/arquitetura.md`, `docs/voz-e-agente.md`, `docs/roadmap.md`, `hub/` and `firmware/` READMEs — in Portuguese, with English versions (`README.en.md`, `docs/en/`, `hub/README.en.md`, `firmware/README.en.md`, `CHANGELOG.en.md`).
- **Tests:** `hub/tests/test_hub_voice.py` with 25 cases (24 always + 1 optional with real Parakeet) and host tests for the zone logic.
- **License:** MIT.

### Known limitations in this version

- Bench prototype: no battery, no onboard amplifier or microphone; sound through the computer or through the phone on `/phone`.
- Camera ~90° off the sonar axis; dark images in low light.
- Open questions depend on the external agent (~15–25 s on the bench).
- `--vision-gate` still weak; off by default.
