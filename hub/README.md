# Hub (`hub/`)

**Português** · [English](README.en.md)

`relay.py` é o centro do protótipo: lê a ESP32-S3 pela USB (ou recebe eventos por HTTP), pede fotos à câmera, guarda eventos, fala alertas e respostas, conversa por voz e conversa com o agente pela ponte. Visão geral da arquitetura: [`../docs/arquitetura.md`](../docs/arquitetura.md). Contrato da ponte e da voz: [`../docs/voz-e-agente.md`](../docs/voz-e-agente.md).

## Arquivos

| Arquivo | Papel |
|---|---|
| `relay.py` | o hub (Python 3.9+, biblioteca padrão; `pyserial` para a USB; `ffmpeg` para imagem) |
| `requirements.txt` | dependência Python (`pyserial`) |
| `voice/*.wav` | clipes de alerta e fallback em pt-BR (PARE, AVISO, FALHA, sem sinal, reconectado, limitado, voz falhou) |
| `tools/parakeet_transcribe.mjs` | transcrição local com NVIDIA Parakeet TDT 0.6B v3 int8 (sherpa-onnx) |
| `tools/supertonic_tts.mjs` | TTS local offline (Supertonic 3 int8, sherpa-onnx) para os comandos rápidos |
| `tools/vision_check.swift` | classificador de cena opcional (Apple Vision, macOS) para `--vision-gate` |
| `jev_client.py` + `tools/jev_check.py` | **camada rápida Jev** (TypeSafe System One via Vercel AI Gateway): classifica a foto em ~1 s (parede, móvel, pessoa, degrau/buraco, objeto, veículo) e devolve a frase curta para o TTS local; sem chave, fica desligada |
| `examples/local_bridge.py` | agente de exemplo mínimo para a ponte (testa o fluxo sem nuvem/LLM) |
| `tests/test_hub_voice.py` | testes (rotação, VAD/transcrição, comandos, fallback, arbitragem de áudio, AVISO sem repetição) |

## Requisitos

Obrigatórios para o hub com placa: **Python 3.9+**, **`pyserial`**, **`ffmpeg`** no PATH (rotação/realce das fotos; sem ffmpeg o JPEG original é mantido).

Opcionais (o hub funciona sem eles, com fallbacks):

| Para | Precisa de |
|---|---|
| Conversa por voz (VAD + microfone) | `sox` (macOS: CoreAudio; `--voice-input` escolhe o dispositivo de entrada) |
| Reconhecimento principal | `node` (18+) + addon `sherpa-onnx.node` + modelo Parakeet TDT 0.6B v3 int8 |
| Reconhecimento reserva | `whisper-cli` (whisper.cpp) + modelo `ggml-small.bin` |
| Voz dos comandos locais | mesmo addon `sherpa-onnx.node` + modelo Supertonic 3 int8 |
| Saída no computador | `afplay`/`say` (macOS) |
| Filtro de visão `--vision-gate` | macOS + `swiftc -O tools/vision_check.swift -o tools/vision_check` |

```bash
cd hub
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python3 -m unittest discover -s tests -v
```

## Variáveis de ambiente

| Variável | Para quê | Padrão |
|---|---|---|
| `OCULOS_BRIDGE_URL` (+ `_FILE`) | URL base do serviço do agente | — (ponte desligada) |
| `OCULOS_BRIDGE_AGENT_ID`, `OCULOS_BRIDGE_ROUTINE_ID` | caminho da rotina na URL da ponte | — |
| `OCULOS_BRIDGE_TOKEN` (+ `_FILE`) | token Bearer da ponte (nunca no código) | — |
| `SHERPA_ONNX_ADDON` (ou `GLASSES_PARAKEET_ADDON` / `GLASSES_TTS_ADDON`) | caminho do `sherpa-onnx.node` | — |
| `PARAKEET_MODEL_DIR` (ou `GLASSES_PARAKEET_MODEL`) | pasta do modelo `parakeet-tdt-0.6b-v3-int8` | — |
| `SUPERTONIC_MODEL_DIR` (ou `GLASSES_TTS_MODEL`) | pasta do modelo `supertonic-3-int8` | — |
| `GLASSES_NODE_BIN` | executável do Node | `node` no PATH |
| `GLASSES_WHISPER_BIN` / `GLASSES_WHISPER_MODEL` | whisper.cpp e modelo ggml (reserva) | `whisper-cli` / `$HOME/.cache/oculos-ia/ggml-small.bin` |
| `GLASSES_SOX_BIN` | executável do sox | `sox` no PATH |
| `GLASSES_VOICE_INPUT` | dispositivo de entrada (CoreAudio) | `default` |
| `GLASSES_ASR_GAIN_DB` | ganho digital antes do reconhecedor | `18` |
| `GLASSES_VISION_BIN` | binário do `vision_check` compilado | `tools/vision_check` |
| `OCULOS_MODE` | modo inicial: `andando` (avisos automáticos do sonar) ou `parado` (trabalho sentado: sonar não fala sozinho; OLHAR/VOZ continuam) | `andando` |
| `OCULOS_JEV` | `0` desliga a camada rápida Jev | ligado se houver chave |
| `OCULOS_JEV_KEY` / `OCULOS_JEV_KEY_FILE` | chave do Vercel AI Gateway (ou arquivo com ela) — precedência sobre `AI_GATEWAY_API_KEY` | — |
| `VERCEL_AI_GATEWAY_KEY_FILE` / `AI_GATEWAY_API_KEY` | alternativas para a mesma chave do gateway | — |
| `OCULOS_JEV_MODEL` | modelo de decisão (precisa ter visão) | `typesafe-ai/jev-1.16.0` |
| `OCULOS_JEV_URL` | endpoint do gateway | `https://ai-gateway.vercel.sh/v1/decisions` |

## Modos de uso: andando × parado

| | **andando** (locomoção, padrão) | **parado** (trabalho/estudo sentado) |
|---|---|---|
| Avisos automáticos do sonar (PARE/AVISO/FALHA) | **ligados** — PARE imediato local; AVISO pelo Jev/agente com distância | **desligados** — mesa, monitor e cadeira não interrompem nem gastam cota |
| "Olhar agora" / "o que tem na minha frente?" | descrição completa pelo agente (LLM) | **idem — é o modo principal de descrição do ambiente** |
| Perguntas por voz (VOZ) | respondidas pelo agente | respondidas pelo agente |
| Comando "Qual é a distância?" | fala a distância atual válida | idem |

Troca de modo: voz (**"modo parado"**, **"estou sentado"**, **"modo andando"**, **"vamos andar"**), botões **🚶 Andando / 🪑 Parado** na página `/phone`, `POST /mode {"mode":"andando"|"parado"}` ou `--mode` na inicialização. Trocar de modo zera os estados do sonar (o próximo PARE/AVISO já começa limpo).

## Camada rápida Jev (opcional, recomendada)

Com uma chave do **Vercel AI Gateway** configurada (`OCULOS_JEV_KEY_FILE` apontando para um arquivo privado com a chave, ou `AI_GATEWAY_API_KEY`), o hub usa o modelo de decisão **Jev** (`typesafe-ai/jev-1.16.0`, com visão) para classificar a cena em ~1–1,6 s e responder os alertas **PARE** e **AVISO** sem chamar a LLM:

- PARE confirmado → clipe local imediato `voice/pare.wav` (prioridade 3) + foto vai para o Jev, que devolve `parede` / `movel` / `pessoa` / `degrau_buraco` / `objeto` / `veiculo` / `vazio` e probabilidades; se `tem_obstaculo ≥ 0,55` e a confiança do tipo ≥ 0,40, o hub fala a frase curta pelo TTS local (ex.: "Parece uma parede logo à frente.") logo depois do clipe, sem repetir "Pare!". O PARE confirma com 3 quadros de telemetria (~180 ms) ou com 1 quadro já a ≥ 20 cm (obstáculo real com eco instável não some); picos de 3–12 cm da mesa continuam ignorados.
- AVISO → o Jev classifica a foto e o hub fala **com a distância do sonar**: "Atenção: parece uma parede à frente, a mais ou menos 1 metro e 35 centímetros." (ou móvel/pessoa/…); se o Jev estiver incerto, com erro ou sem foto, toca o clipe genérico `voice/aviso.wav`.
- **A LLM/agente continua responsável por OLHAR e VOZ** (descrição completa, leitura, conversa). FALHA nunca chama nuvem.
- Sem chave (ou com `--no-jev` / `OCULOS_JEV=0`), o comportamento é o anterior: PARE/AVISO chamam a ponte do agente.

A chave nunca vai para o código nem para o repositório. Salve-a num arquivo com permissão restrita (ex.: `chmod 600`) fora do repositório, aponte a variável `OCULOS_JEV_KEY_FILE` para esse arquivo e suba o hub normalmente:

```bash
python3 relay.py --agent-voice --http-port 8787
# teste isolado numa foto (com a variável OCULOS_JEV_KEY_FILE já apontando para o arquivo da chave):
python3 tools/jev_check.py foto.jpg --zone PARE --dist 40
```

## Como rodar

```bash
cd hub
python3 relay.py                               # escuta a placa na USB + HTTP :8787 (modo local, clipes)
python3 relay.py --no-trigger                  # sem agente: só registra eventos/fotos e alertas locais
python3 relay.py --agent-voice --http-port 8787  # agente decide e gera o áudio via POST /say
python3 relay.py --no-serial --agent-voice     # sem placa: sobe só o HTTP (demo/testes com POST /event)
python3 relay.py --simulate '{"test":true,"zone":"PARE","distance_cm":38}'   # injeta um evento e sai
```

| Flag | Efeito |
|---|---|
| `--port` | porta serial; `auto` (padrão) procura `/dev/cu.usbmodem*`, `/dev/ttyACM*`, `/dev/ttyUSB*` |
| `--http-port` | porta HTTP (padrão 8787; `0` desliga) |
| `--out-dir` | pasta de saída (padrão `hub/out/`) |
| `--no-serial` | não abre a serial; mantém só o HTTP |
| `--no-trigger` | não chama a ponte (dry-run) — os clipes locais continuam falando |
| `--agent-voice` | quem fala é o agente (clipes locais viram só fallback de segurança) |
| `--no-voice-mac` | não toca no alto-falante do computador (a página `/phone` continua) |
| `--rotate {0,90,180,270}` | rotação da foto (padrão 180: câmera montada de cabeça para baixo) |
| `--no-enhance` | não aplica o realce de brilho/contraste/gamma |
| `--vision-gate` | experimental: AVISO só fala se o Apple Vision confirmar a cena |
| `--no-jev` | não usa o Jev mesmo com chave configurada |
| `--mode {andando,parado}` | modo inicial (padrão `andando`); dá para trocar na hora por voz ("modo parado"/"modo andando"), no botão da página `/phone` ou `POST /mode` |
| `--voice-input` | dispositivo de entrada do microfone |
| `--no-parakeet` | usa só o whisper.cpp como reconhecedor |
| `--whisper-model` | caminho do `ggml-small.bin` |
| `--no-local-tts` | comandos locais usam `say`/`speechSynthesis` em vez do Supertonic |
| `--no-voice-always` | microfone só liga com a página `/phone` em "Ligar voz" (padrão: escuta desde o boot) |
| `--simulate JSON` | injeta um evento sintético e sai |

Ao subir, tudo fica em `out/`: `relay.log`, `events.jsonl`, `snap-*.jpg`, `latest.jpg`, `agent_voice/`, `voice_in/`.

## Página `/phone` (celular)

1. Computador e celular na mesma rede Wi-Fi.
2. Abra `http://<ip-do-computador>:8787/phone` (o IP local do computador na Wi-Fi).
3. Toque em **Ligar voz** (no iPhone, conecte o Bluetooth antes; o Safari exige um toque para tocar áudio).
4. Botões: **👁 Olhar agora** (tira foto e pede descrição) e **🎙 Microfone (Mac): ligado/desligado** (pausa/retoma a escuta).
5. A página mais recente é a "voz ativa": quando há uma página conectada, o computador fica mudo; se outra aba entrar, a anterior para. Sem página conectada, o computador fala.

Mantenha a tela acesa durante o uso. A página pede wake lock ao primeiro toque quando o navegador suporta.

## API HTTP (resumo)

`GET /phone`, `GET /events-stream?cid=<id>` (SSE), `GET /status`, `GET /latest.jpg`, `GET /voice/<clip>.wav`, `GET /voice-agent/<agent-*.wav>`, `POST /event`, `POST /snapshot`, `POST /look`, `POST /voice/listen`, `POST /say`. Formatos e exemplos em [`../docs/arquitetura.md`](../docs/arquitetura.md).

## Testes

```bash
cd hub
python3 -m unittest discover -s tests -v
```

- **43 testes**: 42 rodam sempre (precisam de `ffmpeg` para gerar um JPEG sintético; sem ffmpeg os 3 de rotação são pulados) e 1 é opcional do Parakeet real. Resultado na bancada: `OK (skipped=1)` sem os modelos; com `SHERPA_ONNX_ADDON`, `PARAKEET_MODEL_DIR` e `OCULOS_TEST_VOICE_WAV` apontando para um WAV 16 kHz mono de fala em pt-BR, o 25º também passa.
- O teste usa um JPEG sintético (barras de teste do ffmpeg) e os WAVs de `voice/`; nenhuma foto ou gravação real de usuário entra no repositório.
- Os testes do Jev usam um cliente falso (`OCULOS_JEV=0` no módulo de teste); nenhuma chamada real ao gateway é feita na suíte. Para testar de verdade, rode `python3 tools/jev_check.py foto.jpg --zone PARE --dist 40` com a variável `OCULOS_JEV_KEY_FILE` apontando para o arquivo privado da chave.

## Solução de problemas

| Sintoma | Causa provável / o que fazer |
|---|---|
| "nenhuma placa serial encontrada" | placa desconectada ou sem cabo de dados; confira a porta com `--port /dev/cu.usbmodemXXXX` (macOS) ou `/dev/ttyACM0` (Linux) |
| `MODULE_NOT_FOUND` / worker não carrega | faltam `SHERPA_ONNX_ADDON` ou o diretório do modelo; veja a mensagem no log |
| Voz não sai pelo celular | toque em "Ligar voz" (gesto obrigatório no iOS); outra aba pode ser a voz ativa; conferir volume/BT |
| Voz dobrada | só deve haver uma página `/phone` com `cid`; recarregue a página para pegar o player novo |
| Microfone surdo | escolha a entrada certa em `--voice-input`; aumente `GLASSES_ASR_GAIN_DB` se a entrada for fraca |
| Respostas "Não consegui responder agora…" | o agente/ponte não respondeu no prazo (ou recusou); veja `out/relay.log` |
| Foto escura, girada ou rosada | ajuste `--rotate`/`--no-enhance`; a OV5640 em luz baixa rende pouco — ilumine a cena |
| PARE falso com 0–0,3 cm | crosstalk do HC-SR04: o hub ignora < 3 cm; no hardware, separe/torça fios, 100 µF no 5 V e 100 nF no nó do divisor (veja `docs/hardware.md`) |
| AVISO do mesmo obstáculo não repete mais | é intencional: só redispara se mudar ≥ 20 cm, houver LIVRE contínuo por 30 s ou um PARE real |
| `HTTP 429` / limite de uso | o serviço do agente recusou por cota — o problema é do lado da ponte; o hub fala o fallback local |
