# Voice and agent: recognition, commands, synthesis and the bridge contract

**English** · [Português](../voz-e-agente.md)

The hub separates two things:

1. **What must be fast and safe is local:** microphone capture (VAD), speech recognition, quick commands, alert clips and fallbacks. None of it depends on the cloud.
2. **What needs intelligence goes to an external agent**, through an HTTP bridge you configure. The agent can be a cloud LLM, a local model, a script — anything that accepts the POST and answers by calling `/say`.

## Speech recognition (local)

| Piece | Role | Environment variables | Default |
|---|---|---|---|
| `sox` | capture and energy-based VAD (CoreAudio on macOS; change the device with `--voice-input`) | `GLASSES_SOX_BIN` | `sox` in PATH |
| `tools/parakeet_transcribe.mjs` + `sherpa-onnx.node` + **Parakeet TDT 0.6B v3 int8** model | main recognizer (~0.15 s per utterance; persistent Node worker) | `SHERPA_ONNX_ADDON` (or `GLASSES_PARAKEET_ADDON`), `PARAKEET_MODEL_DIR` (or `GLASSES_PARAKEET_MODEL`) | — (must configure) |
| `whisper-cli` + `ggml-small.bin` | fallback when Parakeet is unavailable or returns empty | `GLASSES_WHISPER_BIN`, `GLASSES_WHISPER_MODEL`, `--whisper-model` | `$HOME/.cache/oculos-ia/ggml-small.bin` |
| `ffmpeg` | amplifies speech (+18 dB, limiter) before the recognizer | `GLASSES_ASR_GAIN_DB` | 18 dB |

Expected files in the Parakeet model directory: `encoder.int8.onnx`, `decoder.int8.onnx`, `joiner.int8.onnx`, `tokens.txt`. The addon is a `sherpa-onnx.node` built for Node (the official sherpa-onnx/k2-fsa project publishes the addon and int8 models; the hub only uses whatever you point it to).

If no recognizer is available, the hub still works: clips, `/phone`, `/look` and `/say` remain valid (voice listening stays unavailable with a warning in the state).

## Local commands (no cloud, ~1–3 s)

| Intent | Example phrases (pt-BR) | Response |
|---|---|---|
| `ping` | "Tá ouvindo?", "Consegue ouvir?", "Teste de voz" | "Tô ouvindo, sim. Pode falar." |
| `olhar` | "Olhar agora", "O que tem na minha frente?", "O que é isso?", "Você consegue ver a câmera?", "Descreva a cena" | takes a fresh photo, triggers `OLHAR` and answers "Olhando agora."; the description comes from the agent |
| `distancia` | "Qual é a distância?", "Tem algum obstáculo?", "O que o sensor está vendo?" | speaks the current sonar distance/zone |
| `hora` | "Que horas são?" | speaks the local time |
| `repetir` | "Repetir", "O que você disse?" | replays the last agent speech (same clip) |
| `ajuda` | "Ajuda", "O que você pode fazer?" | lists the commands |
| `silenciar` | "Silêncio", "Para de falar" | cuts the audio immediately (active and deferred) |

Matching is done on normalized text (lowercase, no accents, keywords). See all patterns in `match_voice_command` (`hub/relay.py`). Any other speech goes to the agent as `zone: "VOZ"`. Short noise ("uh", "hmm", "ah") and empty transcriptions are ignored.

### Speech synthesis

- **Local commands:** `tools/supertonic_tts.mjs` (**Supertonic 3 int8** model via sherpa-onnx, ~1–1.7 s per sentence) writes a WAV per command to `out/agent_voice/agent-cmd-<ms>.wav`. Variables: `SHERPA_ONNX_ADDON` (or `GLASSES_TTS_ADDON`), `SUPERTONIC_MODEL_DIR` (or `GLASSES_TTS_MODEL`). Expected files: `duration_predictor.int8.onnx`, `text_encoder.int8.onnx`, `vector_estimator.int8.onnx`, `vocoder.int8.onnx`, `tts.json`, `unicode_indexer.bin`, `voice.bin`. Without it (or with `--no-local-tts`), it uses macOS `say` / `speechSynthesis` on the phone.
- **Agent answers:** the agent generates the audio; the hub only plays the WAV received via `/say` (or the text, if no audio comes).
- **Alert/fallback clips:** `hub/voice/*.wav` (pt-BR neural voice, 24 kHz mono, normalized), already in the repository.

## Bridge contract

Environment variables (or files with the same names plus a `_FILE` suffix, read at runtime and never written into the code):

| Variable | Example | Meaning |
|---|---|---|
| `OCULOS_BRIDGE_URL` | `http://<YOUR-COMPUTER>:9017` | base URL of the agent service |
| `OCULOS_BRIDGE_AGENT_ID` | `my-agent` | agent id (goes in the path) |
| `OCULOS_BRIDGE_ROUTINE_ID` | `my-routine` | routine/endpoint id (goes in the path) |
| `OCULOS_BRIDGE_TOKEN` | — (optional) | sent as `Authorization: Bearer <token>` |

For every event that needs a decision, the hub sends:

```
POST {OCULOS_BRIDGE_URL}/v1/agents/{AGENT_ID}/routines/{ROUTINE_ID}/run
Content-Type: application/json
Authorization: Bearer <token>            (when OCULOS_BRIDGE_TOKEN is set)

{"payload": "<JSON string of the event>"}
```

The body is `{"payload": "<json>"}`, where `<json>` is the serialized event:

```json
{
  "device": "oculos-ia-bench",
  "zone": "AVISO",
  "distance_cm": 136.4,
  "raw_cm": 136.4,
  "ms": 12345,
  "ts": 1798155261,
  "hub_ts": "2026-12-24T20:34:21-03:00",
  "snapshot": "/absolute/path/out/snap-1798155266.jpg",
  "event_id": "1798155265903-AVISO"
}
```

Fields per zone:

| Zone | Extra fields | What is expected from the agent |
|---|---|---|
| `PARE` | `distance_cm`, `snapshot`, `event_id` | short safety sentence (e.g. "Pare! Monitor logo à frente."); optionally describe what it saw. Local fallback in 6 s. |
| `FALHA` | `event_id` (no snapshot) | sensor-without-reading warning. Fallback in 8 s. |
| `AVISO` | `distance_cm`, `snapshot`, `event_id` | contextual warning (e.g. "Atenção: bancada com monitor e teclado à frente, a mais ou menos um metro e quarenta."). Fallback in 10 s. |
| `OLHAR` | `event_id` (`look-<ms>`), `user_request`, `distance_cm`, `snapshot` | describe **one short, practical sentence** about what is in front of the user. Fallback in 35 s (`limitado.wav`). |
| `VOZ` | `event_id` (`voz-<ms>`), `user_text`, `distance_cm`, `snapshot` (fresh if `snapshot_fresh: true`) | answer **1–2 sentences** to what the user said, in pt-BR. Fallback in 45 s (`voz_falhou.wav`). |

### How the agent answers: `POST /say`

```http
POST http://<HUB>:8787/say
Content-Type: application/json

{"event_id":"look-1798155251312","zone":"OLHAR","text":"Vejo um monitor à sua frente…","audio_path":"/absolute/path/answer.wav"}
```

- `event_id` must be **the same** received in the payload (the hub matches it against pending events and names the file with it).
- `audio_path` is optional: a PCM WAV (`RIFF` header) generated by the agent (any voice/TTS). The hub copies it to `out/agent_voice/agent-<event_id>.wav` and plays it. Without `audio_path`, the hub broadcasts only the text and speaks through `say`/`speechSynthesis`.
- Response: `200 {"ok":true,"clip":"/voice-agent/agent-….wav","zone":"OLHAR"}`.

Hub rules when it arrives:
- the `event_id` leaves the pending queue; a delay longer than the zone fallback means the local clip already spoke (for `AVISO`, the late answer is dropped; for other zones it still plays, respecting audio priority);
- the speech enters priority arbitration (`Voice.emit`) — it never cuts a PARE and is never cut by an AVISO;
- the microphone stays muted while it plays.

### Example agent (local, no dependencies)

`hub/examples/local_bridge.py` implements the minimal contract in pure Python. It has no vision or LLM: it returns a canned sentence to exercise the flow (and can record a WAV with macOS `say` to test real audio).

```bash
# terminal 1 — example agent (no vision/LLM; returns canned sentences)
# replace <HUB> with the address of the computer running the hub (e.g. its local Wi-Fi IP)
cd hub
python3 examples/local_bridge.py --port 9017 --hub http://<HUB>:8787

# terminal 2 — hub without board (--no-serial), calling the example bridge
OCULOS_BRIDGE_URL=http://<HUB>:9017 OCULOS_BRIDGE_AGENT_ID=demo OCULOS_BRIDGE_ROUTINE_ID=eco \
  python3 relay.py --no-serial --no-voice-always --http-port 8787 --out-dir /tmp/oculos-demo

# terminal 3 — synthetic event (no board): the hub asks the bridge and speaks whatever comes back via /say
curl -s -X POST http://<HUB>:8787/event -H 'Content-Type: application/json' \
     -d '{"zone":"AVISO","distance_cm":95}'
```

(Tested: the example receives the event, calls `POST /say`, and the hub logs `AGENTE FALOU {"zone":"AVISO","text":"Atenção: obstáculo à frente, a 95 centímetros."}`.)

The example can be replaced by any service (n8n, Make, your own endpoint, a script with an LLM): just accept the POST in this format and call `/say`.

## Jev fast layer (optional)

Besides the local rules (sonar, ms) and the LLM (OLHAR/VOZ, ~15–25 s), the hub can use a **decision model** to classify the scene quickly:

- **Model:** `typesafe-ai/jev-1.16.0` (TypeSafe System One, accepts text + image) through the **Vercel AI Gateway** at `POST https://ai-gateway.vercel.sh/v1/decisions` (OpenAI-compatible Decisions API). Measured latency on the bench: ~1.1–1.6 s per photo (text + image), cost ~US$ 0.00002–0.00004 per call.
- **What it answers:** three typed questions in one call — `tem_obstaculo` (probability), `tipo` (parede / movel / pessoa / degrau_buraco / objeto / veiculo / vazio) and `risco` (pare / aviso / livre).
- **How the hub uses it:** PARE and AVISO no longer call the LLM when Jev is active. PARE plays the local clip at once and, when Jev confirms the type with `tem_obstaculo ≥ 0.55` and confidence ≥ 0.40, speaks the short complement through local TTS (e.g. "Parece uma parede logo à frente."). AVISO speaks "Atenção: parece uma parede à frente, a mais ou menos 1 metro e 45 centímetros." — the sonar distance (median of the last 0.9 s, rounded to 5 cm) is included in the sentence; if Jev is uncertain/fails, the generic clip plays. **OLHAR and VOZ remain with the LLM** (full description, reading, conversation).
- **Where it acts:** in `andando` mode, PARE/AVISO/FALHA use Jev; in `parado` mode (seated work) the sonar stays quiet on its own and "Olhar agora" uses the agent (LLM) to describe the environment. For PARE, Jev only complements the local clip (without repeating "Pare!" or the distance).
- **Configuration:** `OCULOS_JEV_KEY_FILE` (private file with the AI Gateway key, `chmod 600`, outside the repository) or `OCULOS_JEV_KEY`, or `AI_GATEWAY_API_KEY`; model in `OCULOS_JEV_MODEL` (default `typesafe-ai/jev-1.16.0`); disable with `--no-jev` or `OCULOS_JEV=0`.
- **Isolated test:** `python3 tools/jev_check.py photo.jpg --zone PARE --dist 40` prints type, confidence, risk, latency, cost and the sentence.

### How the ultrasonic distance is used (and what is discarded)

- **Zone and safety decisions:** always from the local sonar (PARE ≤ 60 cm, AVISO 60–150 cm, LIVRE above, hysteresis 72/165 cm, 400 cm maximum). Jev never replaces that decision; its `risco` field is informative and does not change the zone.
- **Valid reading:** a number between **3 and 400 cm** from the current telemetry. Short echoes of 0.0–0.2 cm (crosstalk), `-` (no echo) and readings outside PARE/AVISO are discarded for OLHAR, VOZ, Jev and the "Qual é a distância?" command — previously a 0.1 cm noise value could be sent as "0 centímetros" to the agent or make the command say "nothing in range" while in PARE.
- **Speech:** PARE speaks the distance in the immediate local clip ("Pare! Obstáculo a 39 centímetros.") and the Jev complement does not repeat it; AVISO speaks through Jev with ", a mais ou menos …" (or, without Jev, the agent/generic clip with the distance). With no numeric reading, the distance command says there is an obstacle but no exact reading, instead of "path clear".
- **Firmware:** median of 3 valid samples (with 2 valid samples it uses the larger one, conservative against an isolated short echo), temperature compensation fixed at 20 °C, ~17 Hz update; HC-SR04 typical range 2–400 cm with a ~15° beam (does not see glass, thin curtains, foam, steps down or objects outside the cone).

## Operating tips

- The agent's response time is the bottleneck for open questions (on the bench, ~15–25 s in the cloud). Quick commands and alerts do not wait for the agent.
- In noisy places (TV/radio), speak close to the microphone or pause listening with the 🎙 button (it stays paused until you resume; `POST /voice/listen {"on":true}`).
- The 👁 **Olhar agora** button on `/phone` and the spoken command do the same as `POST /look`.
- Secrets: use environment variables or the `*_FILE` files; never put tokens in the repository.
