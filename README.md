# Óculos IA

Assistente vestível de apoio à mobilidade para pessoas com deficiência visual: um sensor ultrassônico avisa por voz, na hora e sem internet, quando há obstáculo à frente; uma câmera descreve o que está na frente do usuário quando ele pergunta; e um agente de IA conversa por voz em português.

> **Aviso importante:** é um projeto de protótipo aberto (pesquisa e desenvolvimento). **Não é dispositivo médico**, não substitui bengala, cão-guia ou treinamento de orientação e mobilidade, e pode errar leituras e descrições. Use com supervisão e bom senso.

## Em uma frase

**ESP32-S3 (HC-SR04 + câmera) → USB → hub em Python → voz** (clipes locais de segurança + respostas de um agente de IA configurável).

```
                    ┌──────────────────────── Óculos (protótipo de bancada) ───────────────────────┐
 HC-SR04 (ultrassom) ──► ESP32-S3 ──USB CDC──►  hub/relay.py  ──HTTP──►  agente de IA (ponte configurável)
 OV2640/OV5640 (câmera) ──►  │  TEL / EVENT / JPEG        │                    │
 LED de estado               │                            │ ◄───── POST /say ──┘  (frase + áudio pronto)
                             ▼                            ▼
                        zonas PARE/AVISO/LIVRE       alto-falante do Mac e/ou página /phone (celular)
```

## O que é cada parte

| Pasta | O que faz | Placa |
|---|---|---|
| [`firmware/fase0-esp32/`](firmware/fase0-esp32/) | **Fase 0 — detector de obstáculo falante.** Mede a distância, aplica zonas com histerese, pisca LED e toca avisos pré-gerados num amplificador I2S. Funciona 100% offline. Tem testes de host da lógica de zonas. | ESP32 DevKit clássico (NodeMCU ESP-32S) |
| [`firmware/cam-test-esp32s3/`](firmware/cam-test-esp32s3/) | **Teste de câmera.** Captura JPEG (OV5640 identificada como OV2640, 800×600) sob comando pela USB serial. | ESP32-S3 WROOM CAM (N16R8) |
| [`firmware/bench-hub-esp32s3/`](firmware/bench-hub-esp32s3/) | **Firmware de bancada:** sensor + câmera + telemetria e eventos em tempo real pela USB, com proteção contra ecos falsos do HC-SR04. | ESP32-S3 WROOM CAM (N16R8) |
| [`hub/`](hub/) | **Hub em Python:** lê a placa pela USB, decide quando pedir foto, guarda os eventos, fala alertas (clipes neurais pt-BR), conversa por voz (VAD + Parakeet local + comandos rápidos), serve a página `/phone`, e conversa com o agente pela ponte HTTP. | Mac/Linux com Python 3.9+ |
| [`docs/`](docs/) | Hardware, arquitetura e guia de voz/agente. | — |

## Como funciona a segurança

- **Ultrassom é o alerta imediato.** Zonas com histerese: acima de 1,5 m silêncio; 0,6–1,5 m **AVISO**; até 0,6 m **PARE**. O firmware da ESP32-S3 descarta ecos falsos (< 3 cm, crosstalk) e entra em **FALHA** se o ruído curto dominar.
- **O agente é consultivo, não é o freio.** Se o agente não responder a tempo, o hub fala o clipe local de segurança (PARE em 6 s, FALHA em 8 s, AVISO em 10 s).
- **Prioridade de áudio:** PARE/FALHA/SEM_SINAL interrompem qualquer coisa; respostas ao usuário (voz, "olhar agora", comandos) nunca são cortadas por AVISO; AVISO espera a resposta acabar.
- **AVISO de obstáculo parado não repete.** Só chama o agente de novo se o obstáculo mudar de distância ≥ 20 cm, houver caminho livre por 30 s ou ocorrer um PARE real. Isso evita tagarelice, interrupções e gasto de cota.
- **Privacidade por padrão:** a placa não tem internet; a foto só sai do hub para o agente que **você** configurar. Reconhecimento de voz e comandos rápidos rodam locais.

Detalhes em [`docs/arquitetura.md`](docs/arquitetura.md).

## Hardware

Resumo (pinagem completa e montagem em [`docs/hardware.md`](docs/hardware.md)):

- **ESP32-S3 WROOM CAM (N16R8, 8 MB PSRAM octal)** com câmera **OV5640 5 MP** (o firmware usa a configuração OV2640 e a placa se identifica como `pid 0x5640` no boot) e dois USB-C (nativo + TTL).
- **HC-SR04** em 5 V; `Trig` em GPIO21; `Echo` via **divisor 1 kΩ + 2 kΩ para GND** em GPIO47; LED em GPIO2.
- **Câmera:** pinagem dos clones N16R8/Freenove — XCLK 15, SIOD 4, SIOC 5, D0..D7 = 11,9,8,10,12,18,17,16, VSYNC 6, HREF 7, PCLK 13.
- Fase 0 (ESP32 clássico): `Trig` GPIO5, `Echo` GPIO18 via divisor 1 kΩ + 2 kΩ, `LED` GPIO2; amplificador MAX98357A em `BCLK` 26, `LRC` 25, `DIN` 22.
- **Ainda não embarcado:** alto-falante/amplificador na armação, bateria, microfone nos óculos. No protótipo atual o som sai pelo alto-falante do computador ou pelo celular aberto na página `/phone`; o microfone é o do computador.

## Começo rápido

### 1) Hub sem placa nenhuma (testes e dry-run)

```bash
cd hub
python3 -m unittest discover -s tests -v      # 25 testes (24 rodam com ffmpeg no PATH; 1 opcional do Parakeet)
python3 relay.py --no-trigger --simulate '{"test":true,"zone":"PARE","distance_cm":38}'
```

Requisitos do hub: Python 3.9+ (só stdlib no núcleo), `pyserial` para a USB, `ffmpeg` para endireitar/clarear as fotos. Para voz: `sox` (captura), `node` + runtime `sherpa-onnx` + modelos (`Parakeet TDT 0.6B v3 int8` e `Supertonic 3 int8`) — todos opcionais, com fallback para `whisper-cli` e `say` do macOS. Lista completa em [`hub/README.md`](hub/README.md).

### 2) Firmware (PlatformIO)

```bash
cd firmware/bench-hub-esp32s3
pio run -e esp32s3_bench                      # compila
pio run -e esp32s3_bench -t upload            # grava (na ESP32-S3: segure BOOT, toque RST, solte BOOT antes de gravar)
pio device monitor -b 115200
```

Os outros dois firmwares (Fase 0 no ESP32 clássico e `cam-test`) seguem o mesmo padrão; veja [`firmware/README.md`](firmware/README.md).

### 3) Ligar o hub ao seu agente (opcional)

O hub só precisa de um serviço HTTP que aceite `POST {OCULOS_BRIDGE_URL}/v1/agents/{AGENT_ID}/routines/{ROUTINE_ID}/run` com `{"payload":"<json>"}` e responda chamando `POST http://<hub>:8787/say` com a frase e (opcionalmente) o caminho de um WAV gerado. Sem ponte, use `--no-trigger` e o hub funciona local.

Há um agente de exemplo mínimo (só stdlib) em [`hub/examples/local_bridge.py`](hub/examples/local_bridge.py) — ele mostra o contrato completo recebendo os eventos e respondendo por `/say`.

Contrato, payloads de cada zona e configuração de reconhecimento/síntese: [`docs/voz-e-agente.md`](docs/voz-e-agente.md).

## Testes e o que já foi validado

| O quê | Como foi verificado |
|---|---|
| Lógica de zonas e histerese (Fase 0) | testes de host em `firmware/fase0-esp32/test/` (82 verificações) |
| HC-SR04 na ESP32-S3 | bancada: LIVRE em sala aberta (312–367 cm), AVISO no teto (~129 cm), PARE com a mão (38→23 cm); transições estáveis a ~17 Hz |
| Câmera na ESP32-S3 (OV5640 via config OV2640) | JPEG 800×600 (~20–50 KB) pela USB; pinagem dos clones N16R8 confirmada |
| Pipeline ponta a ponta | eventos → foto → agente → áudio tocado no Mac e no celular; latência real do agente ~15–25 s (depende do serviço) |
| Hub | `hub/tests/test_hub_voice.py`: **25 testes** — rotação/melhoria da foto, VAD + transcrição (fakes), comandos locais, fallback, escuta contínua, arbitragem de prioridade do áudio, AVISO sem repetição, exclusividade de saída |

## Limitações conhecidas (honestas)

- O **protótipo é de bancada**: placa e sensor presos à armação com fios aparentes; sem bateria, sem amplificador embarcado e sem microfone nos óculos.
- A **câmera precisa de ajuste físico** (montada de cabeça para baixo no protótipo; o hub gira 180° e clareia a foto por padrão) e tem ~90° de desalinhamento em relação ao eixo do sonar na montagem atual.
- O **sonar** não vê vidro, cortina fina, espuma nem objetos muito baixos/altos fora do cone (~15°), e com fios juntos pode gerar ecos curtos falsos (já filtrados no firmware e no hub; veja dicas em `docs/hardware.md`).
- **Latência de perguntas abertas**: o agente responde em ~15–25 s quando roda na nuvem; comandos rápidos ("Tá ouvindo?", "Que horas são?", "Qual é a distância?", "Repetir", "Ajuda", "Silêncio", "Olhar agora") são locais e levam ~1–3 s.
- A **visão** é feita pelo agente que você plugar (o hub não embute modelo de imagem). Existe um filtro experimental local (`--vision-gate`, Apple Vision) para suprimir AVISO de teto/céu/chão — desligado por padrão e ainda fraco.
- Em ambiente com TV/rádio ou conversa de fundo, fala que não é comando pode virar pergunta ao agente; a página `/phone` tem botão para pausar o microfone.

## Roteiro

Veja [`docs/roadmap.md`](docs/roadmap.md): voz embarcada (MAX98357A), microfone nos óculos, bateria e alívio de tensão, Wi-Fi na placa (o hub já aceita `POST /event` e `/snapshot`), IA local/offline, visão mais robusta, suporte impresso em 3D.

## Contribuindo

Issues e pull requests são bem-vindos. Rode `python3 -m unittest discover -s tests -v` dentro de `hub/` antes de abrir um PR e mantenha textos/código em português ou inglês (o projeto adota pt-BR na documentação). Não envie fotos, gravações de voz, logs nem tokens reais — `out/` já está no `.gitignore`.

## Licença

[MIT](LICENSE) © 2026 Caio Vicentino.

---

### English overview

**Óculos IA** ("AI Glasses") is an open-source assistive wearable prototype for blind and low-vision users. An ESP32-S3 reads an HC-SR04 ultrasonic sensor and an OV2640 camera; a Python hub streams real-time zone events (STOP/NEAR/FAR), captures photos on demand, speaks pt-BR alerts and local voice commands, and bridges to any HTTP agent that can answer via `POST /say`. See `docs/` (Portuguese) for architecture, hardware wiring, and the protocol.
