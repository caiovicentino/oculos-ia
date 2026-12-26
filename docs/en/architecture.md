# Architecture

**English** · [Português](../arquitetura.md)

## Overview

```
┌──────────────────────────── ESP32-S3 (bench firmware) ────────────────────────────────────┐
│ HC-SR04 ──► AlertLogic (zones + hysteresis + short-echo filter + FALHA)                   │
│ OV2640/OV5640 ──► esp_camera (JPEG 800×600)                                                │
│ USB CDC 115200:  TEL …  |  EVENT {json}  |  IMG_BEGIN n … bytes … IMG_END  (on command 'c')│
└────────────────────────────────────────────────────────────────────────────────────────────┘
                                         │ USB
                                         ▼
┌──────────────────────────────────────── hub/relay.py ─────────────────────────────────────┐
│ serial reader (or POST /event + /snapshot)                                                │
│   ├─ telemetry ─► state + continuous-LIVRE detection (re-arms AVISO)                       │
│   ├─ EVENT PARE/FALHA/AVISO ─► cooldown + anti-repeat rules ─► request photo ─► trigger    │
│   │                                                                    └─► agent bridge     │
│   ├─ camera ─► JPEG saved under out/ (180° rotation + enhancement)                         │
│   ├─ voice ─► sox (VAD) ─► Parakeet (or whisper) ─► local commands / question to the agent │
│   └─ Voice.emit (priority arbitration) ─► SSE /phone + afplay/say on the computer          │
│                                                                                            │
│ HTTP :8787  /phone  /status  /latest.jpg  /events-stream  /say  /look  /voice/listen …     │
└────────────────────────────────────────────────────────────────────────────────────────────┘
                                         │ HTTP (optional bridge)
                                         ▼
                           AI agent / LLM (external to this repository)
                           receives {payload} and answers POST /say
```

The hub embeds no language or vision model. It **talks** to an agent through a configurable HTTP bridge (see `docs/en/voice-and-agent.md`) or runs on its own in local mode (`--no-trigger` + clips + commands).

## Bench firmware (ESP32-S3)

Files: `firmware/bench-hub-esp32s3/src/main.cpp`, `alert_logic.h/.cpp`.

### Serial protocol (USB CDC, 115200 baud)

| Line / frame | When | Content |
|---|---|---|
| `TEL ms=<n> zone=<LIVRE\|AVISO\|PARE\|FALHA> med=<cm\|-> bruta=<cm\|->` | every ~60 ms (~16.7 Hz) | continuous telemetry |
| `EVENT {"device":"oculos-ia-bench","zone":"PARE","distance_cm":38.2,"raw_cm":38.4,"ms":12345}` | when the zone changes (or after FALHA) | `PARE`, `AVISO`, `FALHA`; `distance_cm` may be `null` |
| `IMG_BEGIN <n> <w>x<h> fmt=<n> grab_ms=<n>` + `\n` + `n` JPEG bytes + `\nIMG_END <n>` | on receiving `'c'` | JPEG capture (800×600, ~20–50 KB) |
| `CAM_OK …`, `GLASSES_READY`, `FAULT …`, `FAULT_RECOVERED …`, `CAP_FAIL`, `CAM_INIT_FAIL` | boot / diagnostics | plain text |

Host commands: `c` captures and sends one JPEG; `i` prints INFO (camera, PSRAM, heap).

### Sensor

- Reads every 60 ms; 10 µs Trig pulse; `pulseIn` with 25 ms timeout (~4.3 m). Distance = echo time × speed of sound (331.3 + 0.606 × T °C; 20 °C).
- Median-of-3 filter and discards readings ≤ 0. No echo (timeout) = LIVRE.
- **Short noise (crosstalk):** echo < 150 µs (~2.6 cm) becomes `-2` and is discarded. Sliding window of the last 20 frames (~1.2 s): if ≥ 8 are short noise, it enters **FALHA** (LED blinks 150 ms, TEL/EVENT `FALHA`); recovers when the window is clean (`FAULT_RECOVERED`, `forceEvent`).
- Onboard LED (IO2) follows the zone (blinks in FALHA).

The zone logic (`AlertLogic`) is pure, with no Arduino dependency, and is shared by both firmwares (host tests in `firmware/fase0-esp32/test/test_alert_logic.cpp`).

## Hub

File: `hub/relay.py` (stdlib only in the core; `pyserial` for USB; `ffmpeg` for images).

### File input/output

Everything is written under `out/` (git-ignored):

| File | Content |
|---|---|
| `out/relay.log` | text log of everything |
| `out/events.jsonl` | one JSON per received EVENT |
| `out/snap-<ts>.jpg` | photo captured for an event/OLHAR/VOZ |
| `out/latest.jpg` | always the latest photo (rotated and brightened) |
| `out/agent_voice/agent-<event_id>.wav` | audio received via `POST /say` (served at `/voice-agent/…`) |
| `out/voice_in/utt-<ms>.wav` | recording of each utterance captured from the microphone |

### Zones, cooldown and fallback (`--agent-voice` mode)

| Zone | Trigger | Cooldown between triggers | Local fallback if the agent does not answer |
|---|---|---|---|
| PARE | EVENT `PARE` with ≥ 3 cm that **persists ~200 ms** (3 TEL frames) | 1 agent call per obstacle | **immediate local clip** (`voice/pare.wav`); the agent only adds visual context |
| FALHA | EVENT `FALHA` | 10 s between warnings | **immediate local clip** (`voice/falha.wav`); the agent is not called |
| AVISO | EVENT `AVISO` with ≥ 3 cm and the anti-repeat rules | 45 s | 10 s (`voice/aviso.wav`) |
| OLHAR | `POST /look`, the 👁 button or the spoken command "Olhar agora" | — | 35 s (`voice/limitado.wav`) |
| VOZ | spoken question that is not a local command | — | 45 s (`voice/voz_falhou.wav`) |

If the fallback fires and the agent's answer for the same `event_id` arrives later, a late AVISO answer is ignored (the local clip already warned); VOZ/OLHAR answers still play.

### Usage modes: `andando` (walking) × `parado` (seated)

- **`andando` (default):** automatic sonar alerts on (immediate local PARE, local FALHA, AVISO through Jev/agent with distance). Walking mode.
- **`parado` (seated work/study):** sonar PARE/AVISO/FALHA events are logged but **neither speak nor call the cloud** — desk, monitor and chair are expected obstacles. "Olhar agora" / "o que tem na minha frente?" still describes the environment through the agent (LLM), and spoken questions keep working.
- Switching: voice ("modo parado", "estou sentado", "modo andando", "vamos andar"), the 🚶/🪑 buttons on `/phone`, `POST /mode {"mode":"andando"|"parado"}`, or `--mode` / `OCULOS_MODE` at startup (default `andando`). Switching resets the sonar states.

### Immediate local PARE and FALHA (agent mode)

- **PARE is only accepted if it persists:** the hub combines the `PARE` EVENT with telemetry (`TEL`) and requires 3 PARE frames (~180 ms, 0.45 s maximum window). An isolated 3–10 cm spike (table or wire echo) is logged as `PARE transitório ignorado`: it does not speak, does not call the agent and does not re-arm AVISO.
- **Confirmed PARE speaks at once** through the local clip (priority 3, interrupts any audio) and the agent is called **once per encounter** only to add visual context (e.g. "Parece uma parede logo à frente."). Confirmation accepts 3 telemetry frames (~180 ms) **or 1 frame already at ≥ 20 cm** — with an unstable echo a real obstacle at 50 cm is not lost; 3–12 cm table spikes remain ignored. The spoken distance is the median of the window readings. The agent reply has its leading "Pare!" stripped (if needed, the complement is re-synthesised by local TTS) and is dropped if the obstacle is no longer in PARE or after 30 s.
- **A stationary obstacle does not chatter:** after the immediate warning, at most 2 reminders 4 s apart; it speaks earlier only if the obstacle gets ≥ 10 cm closer. The encounter ends after 2 s out of PARE (then a new PARE speaks and calls the agent again).
- **FALHA** plays the local clip immediately and does not call the agent (there is no photo to describe).
- **Smoothed, rounded distance:** for AVISO, the spoken distance is the median of valid telemetry from the last 0.9 s (including the EVENT reading) rounded to 5 cm ("a mais ou menos 1 metro e 45 centímetros"); automatic AVISOs have a minimum gap of 8 s so an oscillating echo does not chatter.
- **Jev fast layer (optional):** with a Vercel AI Gateway key configured, PARE and AVISO do not call the LLM: the photo goes to the `typesafe-ai/jev-1.16.0` decision model (~1–1.6 s), which returns the obstacle type and risk; the hub speaks the short sentence through local TTS (e.g. "É uma parede logo à frente.") and falls back to the generic clip if classification is uncertain or fails. OLHAR and VOZ remain with the agent. Details in `voice-and-agent.md`.

### AVISO anti-repeat

A stationary obstacle must not trigger agent calls every 45 s nor cut answers off. The hub remembers the last announced AVISO (`_aviso_announced`: distance, instant, event_id) and only accepts a new AVISO when:

1. the distance changed by **≥ 20 cm** (`AVISO_CHANGE_CM`) relative to the announced one; or
2. the sensor stayed in **continuous LIVRE for 30 s** (`AVISO_CLEAR_SECONDS`) in telemetry — `PARE < 3 cm` noise does not break LIVRE; or
3. a **real PARE** (≥ 3 cm) happened since the last AVISO (something passed very close).

In addition, AVISO does **not trigger** and does **not speak** while a question/answer (`VOZ`/`OLHAR`) is in progress. Thresholds live at the top of `relay.py`.

The 30 s threshold was calibrated on the bench: with a stationary obstacle the sonar loses the echo for up to ~15 s and reports LIVRE; with 3 s the AVISO re-armed by itself every ~45 s.

### Audio priority arbitration (`Voice.emit`)

Every spoken sound — agent answer, local command, fallback, alert — goes through a single gate:

| Priority | Zones | Rule |
|---|---|---|
| 3 — safety | `PARE`, `FALHA`, `SEM_SINAL` | Interrupts any audio immediately. Never deferred. |
| 2 — conversation | `VOZ`, `OLHAR`, local commands, `OK` | Interrupts an AVISO in progress; never cut off by AVISO. |
| 1 — courtesy | `AVISO` | Only speaks when nobody is speaking. If it arrives in the middle of an answer, it is **deferred** (expires in 20 s) and plays when the answer finishes; if something higher priority arrives first, it is dropped. |

- Each audio's duration is estimated from the WAV (or from the text when there is no file) + 0.35 s margin; a timer releases the turn and plays the deferred item if still valid.
- An answer arriving during a PARE is also deferred (up to 45 s) — it is not lost.
- The "Silêncio" command (`Voice.cancel_current`) cancels the active audio, the deferred one and the timer, and tells the page to pause.
- While an alert/answer plays, the microphone is muted (`VoiceListener.on_alert`) so it does not transcribe its own voice.

### Voice conversation mode

1. `VoiceListener` opens `sox -t coreaudio <input>` (16 kHz mono PCM), measures energy in 100 ms frames and detects speech with an adaptive VAD (threshold = background noise + 6 dB; 350 ms minimum speech; cuts after 900 ms silence; 15 s maximum).
2. The utterance is amplified (+18 dB with limiter) and transcribed locally: **Parakeet TDT 0.6B v3 int8** through `tools/parakeet_transcribe.mjs --worker` (persistent Node process with sherpa-onnx, ~0.15 s per utterance). If Parakeet is unavailable or returns empty, it falls back to `whisper-cli` with `ggml-small`.
3. Empty text/noise/interjections are ignored. Known commands are handled locally (`match_voice_command` → `Hub.run_local_command`) without any cloud: **Tá ouvindo?** (are you listening?), **Olhar agora / O que tem na minha frente? / O que é isso?** (look now / what is in front of me?), **Qual é a distância? / Tem algum obstáculo?** (distance / obstacle?), **Que horas são?** (time), **Repetir** (repeat), **Ajuda** (help), **Silêncio** (silence).
4. Anything else becomes `zone: "VOZ"` and goes to the agent (`Hub.voice_ask`): it requests a fresh photo from the camera (waits up to 2 s) and calls the bridge.
5. Local commands answer with **offline Supertonic TTS** (`tools/supertonic_tts.mjs`, ~1–1.7 s) and go through the same `Voice.emit`. Without local TTS, it uses macOS `say` or `speechSynthesis` on the phone.
6. While the agent is "thinking", the microphone is not reopened (`state = thinking`); it listens again when the answer arrives (or when the fallback plays). The 🎙 button on the page or `POST /voice/listen {"on":false}` pauses listening.
7. `--voice-always` (default) keeps the microphone listening from boot, even without an open page; `--no-voice-always` only enables it with "Ligar voz" on `/phone`.

### Experimental local vision (`--vision-gate`, off by default)

For AVISO, it waits for the fresh photo and asks Apple Vision (`tools/vision_check`; build with `swiftc -O tools/vision_check.swift -o tools/vision_check`) to classify the scene. If the top labels are ceiling/sky/floor/window/curtain with no person, the AVISO is suppressed; anything else — or an error/3 s timeout — confirms and speaks. PARE and FALHA never wait. The heuristic is still weak (calibrate with real photos or replace it with a VLM).

## Hub HTTP API (port 8787 by default)

| Method | Path | Body / query | Response |
|---|---|---|---|
| GET | `/phone` | — | mobile HTML page to hear answers, talk, ask "Olhar agora" and pause the microphone |
| GET | `/events-stream?cid=<id>` | `cid` identifies the page (only the active page plays audio) | SSE with alerts, states, `voice_state` and `cmd` (`stop_audio`) |
| GET | `/status` | — | hub state JSON (last telemetry, camera, voice, triggers, last audio…) |
| GET | `/latest.jpg` | — | latest JPEG |
| GET | `/voice/<name>.wav` | clips in `voice/` | WAV |
| GET | `/voice-agent/<agent-*.wav>` | audio received via `/say` | WAV |
| POST | `/event` | EVENT JSON (same as serial) | 202 accepted |
| POST | `/snapshot` | JPEG bytes (`ff d8…`) | 200 `{"saved":true}` — path for future Wi-Fi firmware |
| POST | `/look` | — | 200 `{ok,event_id,zone:"OLHAR",distance_cm}` or 409 (capture in progress / no board) |
| POST | `/mode` | `{"mode":"andando"\|"parado"}` | 200 `{ok,mode,old}` (switches usage mode live) |
| POST | `/voice/listen` | `{"on":true\|false}` | listening state |
| POST | `/say` | `{"event_id","zone","text","audio_path"?}` | 200 `{ok,clip,zone}` — the agent delivers the ready speech |

### SSE — message examples

```json
{"type":"alert","ts":"…","epoch":1798155252.3,"zone":"VOZ","text":"Olhando agora.","clip":"/voice-agent/agent-cmd-….wav","local":true,"intent":"olhar","event_id":"cmd-…"}
{"type":"alert","ts":"…","epoch":1798156177.1,"zone":"OLHAR","distance_cm":null,"text":"Vejo um monitor…","clip":"/voice-agent/agent-look-….wav","agent":true,"event_id":"look-…"}
{"type":"state","ts":"…","zone":"LIVRE","distance_cm":null,"text":""}
{"type":"voice_state","state":"listening","active":true,…}
{"type":"cmd","action":"stop_audio","target":"<cid>"}
```

The `/phone` page only plays messages whose `target` is its own `cid` (or with no `target`); this way two open tabs do not double the voice. When no page with a `cid` is connected, the hub plays on the computer via `afplay` (or `say` if the clip is missing).

## Folder structure

```
.
├── docs/                      hardware, architecture, voice/agent, roadmap (pt-BR + en/)
├── firmware/
│   ├── fase0-esp32/           Phase 0 (classic ESP32): sensor + offline I2S voice + host tests
│   ├── cam-test-esp32s3/      camera test + camera_shot.py
│   └── bench-hub-esp32s3/     bench firmware (sensor + camera + EVENT)
└── hub/
    ├── relay.py               the hub
    ├── tools/                 parakeet_transcribe.mjs, supertonic_tts.mjs, vision_check.swift
    ├── examples/local_bridge.py  example agent (bridge contract)
    ├── tests/test_hub_voice.py   tests
    └── voice/*.wav            alert and fallback clips (pt-BR)
```
