# Arquitetura

**Português** · [English](en/architecture.md)

## Visão geral

```
┌────────────────────────────── ESP32-S3 (firmware de bancada) ──────────────────────────────┐
│ HC-SR04 ──► AlertLogic (zonas + histerese + filtro de eco curto + FALHA)                    │
│ OV2640/OV5640 ──► esp_camera (JPEG 800×600)                                                │
│ USB CDC 115200:  TEL …  |  EVENT {json}  |  IMG_BEGIN n … bytes … IMG_END  (sob comando 'c')│
└────────────────────────────────────────────────────────────────────────────────────────────┘
                                         │ USB
                                         ▼
┌──────────────────────────────────────── hub/relay.py ─────────────────────────────────────┐
│ leitura serial (ou POST /event + /snapshot)                                               │
│   ├─ telemetria ─► estado + detecção de LIVRE contínuo (rearma AVISO)                       │
│   ├─ EVENT PARE/FALHA/AVISO ─► cooldown + regras anti-repetição ─► pede foto ─► trigger    │
│   │                                                                     └─► ponte do agente │
│   ├─ câmera ─► JPEG salvo em out/ (rotação 180° + realce)                                  │
│   ├─ voz ─► sox (VAD) ─► Parakeet (ou whisper) ─► comandos locais / pergunta ao agente     │
│   └─ Voice.emit (arbitragem de prioridade) ─► SSE /phone + afplay/say no Mac               │
│                                                                                             │
│ HTTP :8787  /phone  /status  /latest.jpg  /events-stream  /say  /look  /voice/listen …      │
└────────────────────────────────────────────────────────────────────────────────────────────┘
                                         │ HTTP (ponte opcional)
                                         ▼
                            agente de IA / LLM (externo ao repositório)
                            recebe {payload} e responde POST /say
```

O hub não embute modelo de linguagem nem de visão. Ele **fala** com um agente através de uma ponte HTTP configurável (veja `docs/voz-e-agente.md`) ou funciona sozinho em modo local (`--no-trigger` + clipes + comandos).

## Firmware de bancada (ESP32-S3)

Arquivos: `firmware/bench-hub-esp32s3/src/main.cpp`, `alert_logic.h/.cpp`.

### Protocolo serial (USB CDC, 115200 baud)

| Linha / quadro | Quando | Conteúdo |
|---|---|---|
| `TEL ms=<n> zone=<LIVRE\|AVISO\|PARE\|FALHA> med=<cm\|-> bruta=<cm\|->` | a cada ~60 ms (~16,7 Hz) | telemetria contínua |
| `EVENT {"device":"oculos-ia-bench","zone":"PARE","distance_cm":38.2,"raw_cm":38.4,"ms":12345}` | quando a zona muda (ou após FALHA) | `PARE`, `AVISO`, `FALHA`; `distance_cm` pode ser `null` |
| `IMG_BEGIN <n> <w>x<h> fmt=<n> grab_ms=<n>` + `\n` + `n` bytes JPEG + `\nIMG_END <n>` | ao receber `'c'` | captura JPEG (800×600, ~20–50 KB) |
| `CAM_OK …`, `GLASSES_READY`, `FAULT …`, `FAULT_RECOVERED …`, `CAP_FAIL`, `CAM_INIT_FAIL` | boot / diagnóstico | texto |

Comandos do host: `c` captura e envia um JPEG; `i` imprime INFO (câmera, PSRAM, heap).

### Sensor

- Leitura a cada 60 ms; pulso do Trig de 10 µs; `pulseIn` com timeout de 25 ms (~4,3 m). Distância = tempo de eco × velocidade do som (331,3 + 0,606 × T °C; 20 °C).
- Filtro de mediana 3 e descarte de leituras ≤ 0. Sem eco (timeout) = LIVRE.
- **Ruído curto (crosstalk):** eco < 150 µs (~2,6 cm) vira `-2` e é descartado. Janela dos últimos 20 quadros (~1,2 s): se ≥ 8 forem ruído curto, entra em **FALHA** (LED pisca 150 ms, TEL/EVENT `FALHA`); volta quando a janela fica limpa (`FAULT_RECOVERED`, `forceEvent`).
- LED onboard (IO2) acompanha a zona (pisca em FALHA).

A lógica de zonas (`AlertLogic`) é pura, sem Arduino, e reaproveitada nos dois firmwares (testes de host em `firmware/fase0-esp32/test/test_alert_logic.cpp`).

## Hub

Arquivo: `hub/relay.py` (só stdlib no núcleo; `pyserial` para a USB; `ffmpeg` para imagem).

### Entrada e saída de arquivos

Tudo é gravado em `out/` (ignorado pelo git):

| Arquivo | Conteúdo |
|---|---|
| `out/relay.log` | log textual de tudo |
| `out/events.jsonl` | um JSON por EVENT recebido |
| `out/snap-<ts>.jpg` | foto capturada para um evento/OLHAR/VOZ |
| `out/latest.jpg` | sempre a última foto (endireitada e clareada) |
| `out/agent_voice/agent-<event_id>.wav` | áudio recebido em `POST /say` (servido em `/voice-agent/…`) |
| `out/voice_in/utt-<ms>.wav` | gravação de cada fala captada pelo microfone |

### Zonas, cooldown e fallback (modo agente: `--agent-voice`)

| Zona | Gatilho | Cooldown entre disparos | Fallback local se o agente não responder |
|---|---|---|---|
| PARE | EVENT `PARE` com ≥ 3 cm que **persiste ~200 ms** (3 quadros TEL) | 1 chamada ao agente por obstáculo | **clipe local imediato** (`voice/pare.wav`); o agente só complementa com contexto visual |
| FALHA | EVENT `FALHA` | 10 s entre avisos | **clipe local imediato** (`voice/falha.wav`); o agente não é chamado |
| AVISO | EVENT `AVISO` com ≥ 3 cm e regras anti-repetição | 45 s | 10 s (`voice/aviso.wav`) |
| OLHAR | `POST /look`, botão 👁 ou comando "Olhar agora" | — | 35 s (`voice/limitado.wav`) |
| VOZ | pergunta falada que não é comando local | — | 45 s (`voice/voz_falhou.wav`) |

Quando o fallback dispara e depois a resposta do agente chega para o mesmo `event_id`, uma resposta de AVISO tardia é ignorada (o clipe local já avisou); respostas de VOZ/OLHAR ainda tocam.

### Modos de uso: `andando` × `parado`

- **`andando` (padrão):** avisos automáticos do sonar ligados (PARE local imediato, FALHA local, AVISO pelo Jev/agente com distância). É o modo de locomoção.
- **`parado` (trabalho/estudo sentado):** eventos PARE/AVISO/FALHA do sonar são registrados no log mas **não falam nem chamam nuvem** — mesa, monitor e cadeira são obstáculos esperados. "Olhar agora" / "o que tem na minha frente?" continua descrevendo o ambiente pelo agente (LLM), e perguntas por voz continuam funcionando.
- Troca: voz ("modo parado", "estou sentado", "modo andando", "vamos andar"), botões 🚶/🪑 na página `/phone`, `POST /mode {"mode":"andando"|"parado"}`, ou `--mode` / `OCULOS_MODE` na inicialização (padrão `andando`). Trocar zera os estados do sonar.

### PARE e FALHA locais e imediatos (modo agente)

- **PARE só é aceito se persistir:** o hub junta o EVENT `PARE` com a telemetria (`TEL`) e exige 3 quadros em PARE (~180 ms, janela máxima de 0,45 s). Um pico isolado de 3–10 cm (eco da mesa ou dos fios) é registrado como `PARE transitório ignorado`: não fala, não chama o agente e não rearma o AVISO.
- **PARE confirmado fala na hora** pelo clipe local (prioridade 3, interrompe qualquer áudio) e o agente é chamado **uma vez por encontro** apenas para complementar com o contexto visual (ex.: "Parece uma parede logo à frente."). A confirmação aceita 3 quadros de telemetria (~180 ms) **ou 1 quadro já a ≥ 20 cm** — com eco instável um obstáculo real a 50 cm não some; picos de mesa/fios (3–12 cm, 1–2 quadros) continuam ignorados. A distância falada é a mediana das leituras da janela. A resposta do agente tem o "Pare!" inicial removido (se necessário, o complemento é resintetizado pelo TTS local) e é descartada se o obstáculo já saiu do PARE ou se passou de 30 s.
- **Obstáculo parado não tagarela:** depois do aviso imediato, no máximo 2 lembretes espaçados 4 s; só volta a falar antes disso se ficar ≥ 10 cm mais perto. O encontro termina após 2 s fora de PARE (aí um novo PARE fala e chama o agente de novo).
- **FALHA** fala o clipe local na hora e não chama o agente (não há foto a descrever).
- **Distância suavizada e arredondada:** para AVISO, a distância falada é a mediana da telemetria válida dos últimos 0,9 s (incluindo a leitura do EVENT) e é arredondada a 5 cm na fala ("a mais ou menos 1 metro e 45 centímetros"); há um intervalo mínimo de 8 s entre AVISOs automáticos para o eco oscilante não tagarelar.
- **Camada rápida Jev (opcional):** com uma chave do Vercel AI Gateway configurada, PARE e AVISO não chamam a LLM: a foto vai para o modelo de decisão `typesafe-ai/jev-1.16.0` (~1–1,6 s), que devolve o tipo de obstáculo e o risco; o hub fala a frase curta pelo TTS local (ex.: "É uma parede logo à frente.") e cai no clipe genérico se a classificação for incerta/erro. OLHAR e VOZ continuam com o agente. Detalhes em `voz-e-agente.md`.

### AVISO sem repetição

Obstáculo parado não pode gerar chamadas ao agente a cada 45 s nem cortar respostas. O hub guarda o último AVISO anunciado (`_aviso_announced`: distância, instante, event_id) e só aceita um novo AVISO se:

1. a distância mudou **≥ 20 cm** (`AVISO_CHANGE_CM`) em relação à anunciada; ou
2. o sensor ficou em **LIVRE contínuo por 30 s** (`AVISO_CLEAR_SECONDS`) na telemetria — ruído `PARE < 3 cm` não quebra o LIVRE; ou
3. houve um **PARE real** (≥ 3 cm) desde o último AVISO (passou bem perto de algo).

Além disso, AVISO **não dispara** e **não fala** enquanto há pergunta/resposta (`VOZ`/`OLHAR`) em andamento. Os limiares ficam no topo de `relay.py`.

O limiar de 30 s foi calibrado em bancada: com o obstáculo parado o sonar perde o eco por até ~15 s e o sensor reporta LIVRE; com 3 s o AVISO rearmava sozinho a cada ~45 s.

### Arbitragem de prioridade do áudio (`Voice.emit`)

Todo som falado — resposta do agente, comando local, fallback, alerta — passa por uma porta única:

| Prioridade | Zonas | Regra |
|---|---|---|
| 3 — segurança | `PARE`, `FALHA`, `SEM_SINAL` | Interrompe qualquer áudio na hora. Nunca é adiado. |
| 2 — conversa | `VOZ`, `OLHAR`, comandos locais, `OK` | Interrompe um AVISO em curso; nunca é cortado por AVISO. |
| 1 — cortesia | `AVISO` | Só fala quando ninguém está falando. Se chegar no meio de uma resposta, é **adiado** (expira em 20 s) e toca quando ela termina; se chegar algo mais prioritário antes, é descartado. |

- Cada áudio tem duração estimada pelo WAV (ou pelo texto, quando não há arquivo) + 0,35 s de margem; um timer libera a vez e toca o adiado, se ainda válido.
- Resposta que chega durante um PARE também é adiada (até 45 s) — não é perdida.
- O comando "Silêncio" (`Voice.cancel_current`) cancela o áudio ativo, o adiado e o timer, e manda a página pausar.
- Enquanto um alerta/resposta toca, o microfone fica mudo (`VoiceListener.on_alert`) para não transcrever a própria voz.

### Modo conversa por voz

1. `VoiceListener` abre `sox -t coreaudio <entrada>` (PCM 16 kHz mono), mede energia por quadros de 100 ms e detecta fala por VAD (limiar adaptativo = ruído de fundo + 6 dB; 350 ms mínimos de fala; corta após 900 ms de silêncio; máximo 15 s).
2. A fala é amplificada (+18 dB com limitador) e transcrita localmente: **Parakeet TDT 0.6B v3 int8** via `tools/parakeet_transcribe.mjs --worker` (processo Node persistente com sherpa-onnx, ~0,15 s por fala). Se o Parakeet não estiver disponível ou devolver vazio, tenta `whisper-cli` com `ggml-small` (reserva).
3. Texto vazio/ruído/interjeição é ignorado. Comandos conhecidos são resolvidos localmente (`match_voice_command` → `Hub.run_local_command`) sem nuvem: **Tá ouvindo?**, **Olhar agora / O que tem na minha frente? / O que é isso?**, **Qual é a distância? / Tem algum obstáculo?**, **Que horas são?**, **Repetir**, **Ajuda**, **Silêncio**.
4. Qualquer outra frase vira `zone: "VOZ"` e vai para o agente (`Hub.voice_ask`): pede uma foto fresca à câmera (espera até 2 s) e chama a ponte.
5. Comandos locais respondem com **TTS offline Supertonic** (`tools/supertonic_tts.mjs`, ~1–1,7 s) e caem no mesmo `Voice.emit`. Sem TTS local disponível, usa `say` do macOS ou `speechSynthesis` no celular.
6. Enquanto o agente "pensa", o microfone não é reaberto (`state = thinking`); ele volta a ouvir quando a resposta chega (ou quando o fallback toca). O botão 🎙 da página ou `POST /voice/listen {"on":false}` pausa a escuta.
7. `--voice-always` (padrão) mantém o microfone ouvindo desde o boot, mesmo sem página aberta; `--no-voice-always` só liga com "Ligar voz" no `/phone`.

### Visão local experimental (`--vision-gate`, desligado por padrão)

Para AVISO, espera a foto fresca e pede ao Apple Vision (`tools/vision_check`, compilar com `swiftc -O tools/vision_check.swift -o tools/vision_check`) a classificação da cena. Se os rótulos principais forem teto/céu/chão/janela/cortina sem pessoa, suprime o AVISO; qualquer outra coisa — ou erro/demora de 3 s — confirma e fala. PARE e FALHA nunca esperam. A heurística ainda é fraca (calibrar com fotos reais ou trocar por um VLM).

## HTTP do hub (porta 8787 por padrão)

| Método | Caminho | Corpo / query | Resposta |
|---|---|---|---|
| GET | `/phone` | — | página HTML mobile para ouvir as respostas, falar, pedir "Olhar agora" e pausar o microfone |
| GET | `/events-stream?cid=<id>` | `cid` identifica a página (só a página ativa toca áudio) | SSE com alertas, estados, `voice_state` e `cmd` (`stop_audio`) |
| GET | `/status` | — | estado JSON do hub (última telemetria, câmera, voz, triggers, último áudio…) |
| GET | `/latest.jpg` | — | último JPEG |
| GET | `/voice/<nome>.wav` | clipes de `voice/` | WAV |
| GET | `/voice-agent/<agent-*.wav>` | áudios recebidos por `/say` | WAV |
| POST | `/event` | JSON de EVENT (igual ao serial) | 202 aceito |
| POST | `/snapshot` | bytes de um JPEG (`ff d8…`) | 200 `{"saved":true}` — caminho para firmware Wi-Fi |
| POST | `/look` | — | 200 `{ok,event_id,zone:"OLHAR",distance_cm}` ou 409 (captura em andamento / sem placa) |
| POST | `/mode` | `{"mode":"andando"\|"parado"}` | 200 `{ok,mode,old}` (troca o modo de uso na hora) |
| POST | `/voice/listen` | `{"on":true\|false}` | estado da escuta |
| POST | `/say` | `{"event_id","zone","text","audio_path"?}` | 200 `{ok,clip,zone}` — o agente entrega a fala pronta |

### SSE — exemplos de mensagens

```json
{"type":"alert","ts":"…","epoch":1798155252.3,"zone":"VOZ","text":"Olhando agora.","clip":"/voice-agent/agent-cmd-….wav","local":true,"intent":"olhar","event_id":"cmd-…"}
{"type":"alert","ts":"…","epoch":1798156177.1,"zone":"OLHAR","distance_cm":null,"text":"Vejo um monitor…","clip":"/voice-agent/agent-look-….wav","agent":true,"event_id":"look-…"}
{"type":"state","ts":"…","zone":"LIVRE","distance_cm":null,"text":""}
{"type":"voice_state","state":"listening","active":true,…}
{"type":"cmd","action":"stop_audio","target":"<cid>"}
```

A página `/phone` só toca mensagens cujo `target` seja o próprio `cid` (ou sem `target`); assim duas abas abertas não dobram a voz. Quando nenhuma página com `cid` está conectada, o hub toca no Mac via `afplay` (ou `say` se faltar o clipe).

## Estrutura de pastas

```
.
├── docs/                      hardware, arquitetura, voz/agente, roteiro
├── firmware/
│   ├── fase0-esp32/           Fase 0 (ESP32 clássico): sensor + voz I2S offline + testes de host
│   ├── cam-test-esp32s3/      teste de câmera + camera_shot.py
│   └── bench-hub-esp32s3/     firmware de bancada (sensor + câmera + EVENT)
└── hub/
    ├── relay.py               o hub
    ├── tools/                 parakeet_transcribe.mjs, supertonic_tts.mjs, vision_check.swift
    ├── examples/local_bridge.py  agente de exemplo (contrato da ponte)
    ├── tests/test_hub_voice.py   testes
    └── voice/*.wav            clipes de alerta e fallback (pt-BR)
```
