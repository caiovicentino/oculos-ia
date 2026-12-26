# Hub (`hub/`)

**English** · [Português](README.md)

`relay.py` is the heart of the prototype: it reads the ESP32-S3 over USB (or receives events over HTTP), requests photos from the camera, stores events, speaks alerts and answers, handles voice conversation and talks to the agent through the bridge. Architecture overview: [`../docs/en/architecture.md`](../docs/en/architecture.md). Bridge and voice contract: [`../docs/en/voice-and-agent.md`](../docs/en/voice-and-agent.md).

## Files

| File | Role |
|---|---|
| `relay.py` | the hub (Python 3.9+, standard library; `pyserial` for USB; `ffmpeg` for images) |
| `requirements.txt` | Python dependency (`pyserial`) |
| `voice/*.wav` | pt-BR alert and fallback clips (PARE, AVISO, FALHA, no signal, reconnected, limited, voice failed) |
| `tools/parakeet_transcribe.mjs` | local transcription with NVIDIA Parakeet TDT 0.6B v3 int8 (sherpa-onnx) |
| `tools/supertonic_tts.mjs` | local offline TTS (Supertonic 3 int8, sherpa-onnx) for quick commands |
| `tools/vision_check.swift` | optional scene classifier (Apple Vision, macOS) for `--vision-gate` |
| `jev_client.py` + `tools/jev_check.py` | **Jev fast layer** (TypeSafe System One via Vercel AI Gateway): classifies the photo in ~1 s (wall, furniture, person, step/hole, object, vehicle) and returns the short sentence for local TTS; disabled without a key |
| `examples/local_bridge.py` | minimal example agent for the bridge (tests the flow without cloud/LLM) |
| `tests/test_hub_voice.py` | tests (rotation, VAD/transcription, commands, fallback, audio arbitration, AVISO anti-repeat) |

## Requirements

Mandatory for the hub with a board: **Python 3.9+**, **`pyserial`**, **`ffmpeg`** in PATH (photo rotation/enhancement; without ffmpeg the original JPEG is kept).

Optional (the hub works without them, with fallbacks):

| For | Needs |
|---|---|
| Voice conversation (VAD + microphone) | `sox` (macOS: CoreAudio; `--voice-input` selects the input device) |
| Main recognition | `node` (18+) + `sherpa-onnx.node` addon + Parakeet TDT 0.6B v3 int8 model |
| Fallback recognition | `whisper-cli` (whisper.cpp) + `ggml-small.bin` model |
| Local command voice | same `sherpa-onnx.node` addon + Supertonic 3 int8 model |
| Output on the computer | `afplay`/`say` (macOS) |
| Vision filter `--vision-gate` | macOS + `swiftc -O tools/vision_check.swift -o tools/vision_check` |

```bash
cd hub
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python3 -m unittest discover -s tests -v
```

## Environment variables

| Variable | Purpose | Default |
|---|---|---|
| `OCULOS_BRIDGE_URL` (+ `_FILE`) | base URL of the agent service | — (bridge disabled) |
| `OCULOS_BRIDGE_AGENT_ID`, `OCULOS_BRIDGE_ROUTINE_ID` | routine path in the bridge URL | — |
| `OCULOS_BRIDGE_TOKEN` (+ `_FILE`) | bridge Bearer token (never in code) | — |
| `SHERPA_ONNX_ADDON` (or `GLASSES_PARAKEET_ADDON` / `GLASSES_TTS_ADDON`) | path to `sherpa-onnx.node` | — |
| `PARAKEET_MODEL_DIR` (or `GLASSES_PARAKEET_MODEL`) | folder of the `parakeet-tdt-0.6b-v3-int8` model | — |
| `SUPERTONIC_MODEL_DIR` (or `GLASSES_TTS_MODEL`) | folder of the `supertonic-3-int8` model | — |
| `GLASSES_NODE_BIN` | Node executable | `node` in PATH |
| `GLASSES_WHISPER_BIN` / `GLASSES_WHISPER_MODEL` | whisper.cpp and ggml model (fallback) | `whisper-cli` / `$HOME/.cache/oculos-ia/ggml-small.bin` |
| `GLASSES_SOX_BIN` | sox executable | `sox` in PATH |
| `GLASSES_VOICE_INPUT` | input device (CoreAudio) | `default` |
| `GLASSES_ASR_GAIN_DB` | digital gain before the recognizer | `18` |
| `GLASSES_VISION_BIN` | compiled `vision_check` binary | `tools/vision_check` |
| `OCULOS_MODE` | initial mode: `andando` (automatic sonar alerts) or `parado` (seated work: sonar stays quiet; OLHAR/VOZ keep working) | `andando` |
| `OCULOS_JEV` | `0` disables the Jev fast layer | on when a key exists |
| `OCULOS_JEV_KEY` / `OCULOS_JEV_KEY_FILE` | Vercel AI Gateway key (or file containing it) — takes precedence over `AI_GATEWAY_API_KEY` | — |
| `VERCEL_AI_GATEWAY_KEY_FILE` / `AI_GATEWAY_API_KEY` | alternatives for the same gateway key | — |
| `OCULOS_JEV_MODEL` | decision model (must support vision) | `typesafe-ai/jev-1.16.0` |
| `OCULOS_JEV_URL` | gateway endpoint | `https://ai-gateway.vercel.sh/v1/decisions` |

## Usage modes: walking vs seated

| | **andando** (walking, default) | **parado** (seated work/study) |
|---|---|---|
| Automatic sonar alerts (PARE/AVISO/FALHA) | **on** — immediate local PARE; AVISO via Jev/agent with distance | **off** — desk, monitor and chair neither interrupt nor spend quota |
| "Olhar agora" / "o que tem na minha frente?" | full description by the agent (LLM) | **same — this is the main environment-description mode** |
| Spoken questions (VOZ) | answered by the agent | answered by the agent |
| "Qual é a distância?" command | speaks the current valid distance | same |

Switching: voice (**"modo parado"**, **"estou sentado"**, **"modo andando"**, **"vamos andar"**), the **🚶 Andando / 🪑 Parado** buttons on `/phone`, `POST /mode {"mode":"andando"|"parado"}` or `--mode` at startup. Switching resets the sonar states (the next PARE/AVISO starts clean).

## Jev fast layer (optional, recommended)

With a **Vercel AI Gateway** key configured (`OCULOS_JEV_KEY_FILE` pointing to a private file holding the key, or `AI_GATEWAY_API_KEY`), the hub uses the **Jev** decision model (`typesafe-ai/jev-1.16.0`, vision-capable) to classify the scene in ~1–1.6 s and answer **PARE** and **AVISO** alerts without calling the LLM:

- Confirmed PARE → immediate local clip `voice/pare.wav` (priority 3) + the photo goes to Jev, which returns `parede` / `movel` / `pessoa` / `degrau_buraco` / `objeto` / `veiculo` / `vazio` and probabilities; if `tem_obstaculo ≥ 0.55` and type confidence ≥ 0.40, the hub speaks the short sentence through local TTS (e.g. "Parece uma parede logo à frente.") right after the clip, without repeating "Pare!". PARE is confirmed by 3 telemetry frames (~180 ms) or by 1 frame already at ≥ 20 cm (a real obstacle with an unstable echo is not lost); 3–12 cm table spikes remain ignored.
- AVISO → Jev classifies the photo and the hub speaks **with the sonar distance**: "Atenção: parece uma parede à frente, a mais ou menos 1 metro e 35 centímetros." (or furniture/person/…); if Jev is uncertain, errors or there is no photo, the generic clip `voice/aviso.wav` plays.
- **The LLM/agent remains responsible for OLHAR and VOZ** (full description, reading, conversation). FALHA never calls the cloud.
- Without a key (or with `--no-jev` / `OCULOS_JEV=0`), behaviour is as before: PARE/AVISO call the agent bridge.

The key never goes into code or the repository. Store it in a file with restricted permissions (e.g. `chmod 600`) outside the repo, point the `OCULOS_JEV_KEY_FILE` variable to that file and start the hub as usual:

```bash
python3 relay.py --agent-voice --http-port 8787
# isolated test on a photo (with OCULOS_JEV_KEY_FILE already pointing to the key file):
python3 tools/jev_check.py photo.jpg --zone PARE --dist 40
```

## Running

```bash
cd hub
python3 relay.py                               # reads the board over USB + HTTP :8787 (local mode, clips)
python3 relay.py --no-trigger                  # no agent: only logs events/photos and local alerts
python3 relay.py --agent-voice --http-port 8787  # the agent decides and generates audio via POST /say
python3 relay.py --no-serial --agent-voice     # no board: HTTP only (demo/tests with POST /event)
python3 relay.py --simulate '{"test":true,"zone":"PARE","distance_cm":38}'   # inject one event and exit
```

| Flag | Effect |
|---|---|
| `--port` | serial port; `auto` (default) looks for `/dev/cu.usbmodem*`, `/dev/ttyACM*`, `/dev/ttyUSB*` |
| `--http-port` | HTTP port (default 8787; `0` disables it) |
| `--out-dir` | output folder (default `hub/out/`) |
| `--no-serial` | do not open serial; keep HTTP only |
| `--no-trigger` | do not call the bridge (dry-run) — local clips still speak |
| `--agent-voice` | the agent speaks (local clips become safety fallback only) |
| `--no-voice-mac` | do not play on the computer speaker (the `/phone` page still works) |
| `--rotate {0,90,180,270}` | photo rotation (default 180: camera mounted upside down) |
| `--no-enhance` | do not apply brightness/contrast/gamma enhancement |
| `--vision-gate` | experimental: AVISO only speaks if Apple Vision confirms the scene |
| `--no-jev` | do not use Jev even with a key configured |
| `--mode {andando,parado}` | initial mode (default `andando`); switch live by voice ("modo parado"/"modo andando"), the `/phone` button or `POST /mode` |
| `--voice-input` | microphone input device |
| `--no-parakeet` | use only whisper.cpp as recognizer |
| `--whisper-model` | path to `ggml-small.bin` |
| `--no-local-tts` | local commands use `say`/`speechSynthesis` instead of Supertonic |
| `--no-voice-always` | microphone only starts with the `/phone` page on "Ligar voz" (default: listens from boot) |
| `--simulate JSON` | inject a synthetic event and exit |

On startup everything goes to `out/`: `relay.log`, `events.jsonl`, `snap-*.jpg`, `latest.jpg`, `agent_voice/`, `voice_in/`.

## `/phone` page (smartphone)

1. Computer and phone on the same Wi-Fi network.
2. Open `http://<computer-ip>:8787/phone` (the computer's local Wi-Fi IP).
3. Tap **Ligar voz** (on iPhone, connect Bluetooth first; Safari requires a tap to play audio).
4. Buttons: **👁 Olhar agora** (takes a photo and asks for a description) and **🎙 Microfone (Mac): ligado/desligado** (pauses/resumes listening).
5. The most recent page is the "active voice": when a page is connected, the computer stays silent; if another tab joins, the previous one stops. With no page connected, the computer speaks.

Keep the screen on while using it. The page requests a wake lock on first tap when the browser supports it.

## HTTP API (summary)

`GET /phone`, `GET /events-stream?cid=<id>` (SSE), `GET /status`, `GET /latest.jpg`, `GET /voice/<clip>.wav`, `GET /voice-agent/<agent-*.wav>`, `POST /event`, `POST /snapshot`, `POST /look`, `POST /voice/listen`, `POST /say`. Formats and examples in [`../docs/en/architecture.md`](../docs/en/architecture.md).

## Tests

```bash
cd hub
python3 -m unittest discover -s tests -v
```

- **43 tests**: 42 always run (they need `ffmpeg` to generate a synthetic JPEG; without ffmpeg the 3 rotation tests are skipped) and 1 is optional with the real Parakeet. Result on the bench: `OK (skipped=1)` without the models; with `SHERPA_ONNX_ADDON`, `PARAKEET_MODEL_DIR` and `OCULOS_TEST_VOICE_WAV` pointing to a 16 kHz mono WAV of pt-BR speech, the 25th passes too.
- The test uses a synthetic JPEG (ffmpeg test bars) and the WAVs in `voice/`; no real user photo or recording enters the repository.
- Jev tests use a fake client (`OCULOS_JEV=0` in the test module); no real gateway call is made by the suite. To test for real, run `python3 tools/jev_check.py photo.jpg --zone PARE --dist 40` with the `OCULOS_JEV_KEY_FILE` variable pointing to the private key file.

## Troubleshooting

| Symptom | Likely cause / what to do |
|---|---|
| "nenhuma placa serial encontrada" (no serial board found) | board disconnected or charge-only cable; check the port with `--port /dev/cu.usbmodemXXXX` (macOS) or `/dev/ttyACM0` (Linux) |
| `MODULE_NOT_FOUND` / worker does not load | missing `SHERPA_ONNX_ADDON` or model directory; see the message in the log |
| No voice on the phone | tap "Ligar voz" (mandatory gesture on iOS); another tab may be the active voice; check volume/Bluetooth |
| Doubled voice | there should be only one `/phone` page with a `cid`; reload the page to get the new player |
| Microphone deaf | choose the right input with `--voice-input`; raise `GLASSES_ASR_GAIN_DB` if the input is weak |
| Answers "Não consegui responder agora…" (could not answer now) | the agent/bridge did not answer in time (or refused); check `out/relay.log` |
| Photo dark, rotated or purplish | adjust `--rotate`/`--no-enhance`; OV5640 performs poorly in low light — light the scene |
| False PARE at 0–0.3 cm | HC-SR04 crosstalk: the hub ignores < 3 cm; in hardware, separate/twist wires, 100 µF at 5 V and 100 nF at the divider node (see `docs/en/hardware.md`) |
| AVISO for the same obstacle no longer repeats | intentional: it only re-triggers if distance changes ≥ 20 cm, there is continuous LIVRE for 30 s, or a real PARE happens |
| `HTTP 429` / usage limit | the agent service refused due to quota — that is on the bridge side; the hub speaks the local fallback |
