# Changelog

**English** · [Português](CHANGELOG.md)

Format inspired by [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Dates are AAAA-MM-DD.

## [0.3.0] — 2026-12-26

### Added

- **Usage modes `andando` × `parado`:** in `parado` (seated work/study) the sonar neither speaks nor calls the cloud on its own (desk, monitor and chair are expected obstacles); "Olhar agora" / "o que tem na minha frente?" keeps describing the environment through the agent (LLM) and spoken questions keep working. Switching by voice ("modo parado", "estou sentado", "modo andando", "vamos andar"), 🚶/🪑 buttons on `/phone`, `POST /mode` or `--mode`/`OCULOS_MODE` (default `andando`). Switching resets the sonar states.
- **OLHAR routine:** the agent now describes the environment in 1–2 sentences (main objects, relative position, what is closest) instead of a single generic sentence.

### Fixed

- **PARE with unstable echo:** confirmed by 3 telemetry frames (~180 ms) **or 1 frame already at ≥ 20 cm**; a real obstacle at ~50 cm whose echo drops is no longer discarded as transient (3–12 cm table spikes remain ignored). The spoken distance is the median of the window readings.
- **More stable, honest distance:** for AVISO the distance is the median of valid telemetry from the last 0.9 s (including the EVENT) rounded to 5 cm in speech ("a mais ou menos 1 metro e 45 centímetros"); a minimum gap of 8 s between automatic AVISOs avoids chatter with an oscillating echo.
- **More cautious Jev phrases:** "Parece um móvel/pessoa/objeto à frente" instead of asserting the type; Jev does not repeat the distance on PARE.
- Hub tests: **43** (5 new in `TestModesAndStableDistance`).

## [0.2.1] — 2026-12-26

### Fixed

- **Ultrasonic distance in Jev speech:** the AVISO spoken by Jev now includes the sonar distance ("Atenção: parece uma parede à frente, a mais ou menos 1 metro e 35 centímetros."); PARE keeps the distance in the immediate local clip and the complement does not repeat it.
- **Distance sanitised across the hub:** only a numeric reading between 3 and 400 cm from the current telemetry in PARE/AVISO is accepted. Noise of 0.1 cm (crosstalk) or `-` no longer reach OLHAR/VOZ/Jev as a distance nor the "Qual é a distância?" command; in that case the command says there is an obstacle but no exact reading (it could previously say "nothing in range" while in PARE).
- Hub tests: **38** (3 new in `TestDistanceSanitized`).

## [0.2.0] — 2026-12-26

### Added

- **Jev fast layer (optional):** with a Vercel AI Gateway key (`OCULOS_JEV_KEY_FILE` or `AI_GATEWAY_API_KEY`), the hub uses the `typesafe-ai/jev-1.16.0` decision model (TypeSafe System One, vision-capable) through `POST /v1/decisions` to classify the photo of **PARE** and **AVISO** alerts in ~1–1.6 s (wall, furniture, person, step/hole, object, vehicle, empty; risk; probabilities). The hub speaks the short sentence through local TTS (e.g. "É uma parede logo à frente.") and **does not call the LLM** for those alerts; the LLM remains for OLHAR/VOZ (full description, reading, conversation). Without a key, or with `--no-jev` / `OCULOS_JEV=0`, the previous behaviour is unchanged.
- `hub/jev_client.py` (stdlib client for `/v1/decisions`, typed questions and per-zone phrases, with confidence gating: `tem_obstaculo ≥ 0.55` and type confidence ≥ 0.40) and `hub/tools/jev_check.py` (isolated test on a photo).
- Jev failure/uncertainty falls back to the local clip: AVISO uses `voice/aviso.wav`; PARE has already spoken its local clip immediately.
- Hub tests: **35** (4 new in `TestJevFastLayer` with a fake client; the suite never calls the gateway).

## [0.1.1] — 2026-12-26

### Fixed

- **Immediate PARE and FALHA in `--agent-voice` mode:** the local safety clip speaks at once (priority 3), without waiting for the 6 s/8 s fallback or the cloud. The agent is called once per PARE obstacle only to add visual context; its reply is stripped of the repeated "Pare!" and dropped if the obstacle is no longer in PARE or the reply is stale.
- **Transient PARE (3–10 cm) ignored:** PARE is only accepted if it persists ~200 ms (3 telemetry frames). Echo spikes from the table/wires neither speak nor call the agent; previously, with the glasses resting on the table, they fired "Pare! Obstáculo muito perto" and re-armed AVISO every ~2 min.
- **Static PARE no longer chatters or burns quota:** immediate warning + at most 2 reminders 4 s apart; speaks again immediately if it gets ≥ 10 cm closer; the cloud is called only once per encounter (new obstacle after 2 s out of PARE).
- **FALHA no longer calls the agent** (no photo to describe): local clip only, immediately.
- Hub tests: **31** (6 new in `TestPareLocalImmediateAndNatural`).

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
