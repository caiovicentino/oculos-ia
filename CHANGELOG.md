# Changelog

**Português** · [English](CHANGELOG.en.md)

Formato inspirado em [Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/). Datas no padrão AAAA-MM-DD.

## [0.1.0] — 2026-12-24

Primeira versão pública do protótipo.

### Adicionado

- **Fase 0 (ESP32 clássico):** firmware detector de obstáculo falante offline (HC-SR04 + zonas com histerese + LED + avisos PCM via MAX98357A), com testes de host da lógica.
- **Teste de câmera (ESP32-S3 WROOM CAM):** firmware `cam-test` + `camera_shot.py` (JPEG 800×600 pela USB).
- **Firmware de bancada (ESP32-S3):** sensor + câmera + telemetria/eventos pela USB; filtro de ecos curtos falsos (crosstalk), estado FALHA com recuperação.
- **Hub (`hub/relay.py`):**
  - leitura serial + servidor HTTP embarcado (`/phone`, `/events-stream`, `/status`, `/latest.jpg`, `/event`, `/snapshot`, `/look`, `/voice/listen`, `/say`, clipes);
  - captura de foto em eventos/OLHAR/VOZ, com rotação 180° e realce (OV5640 montada de cabeça para baixo);
  - alertas por voz com clipes neurais pt-BR e fallback local por zona;
  - modo conversa: VAD + reconhecimento local Parakeet TDT 0.6B v3 (reserva whisper.cpp) + comandos locais (Tá ouvindo?, Olhar agora, distância, horas, repetir, ajuda, silêncio) com TTS local Supertonic;
  - **arbitragem de prioridade do áudio:** PARE/FALHA/SEM_SINAL > respostas (VOZ/OLHAR/comandos) > AVISO; AVISO no meio de resposta é adiado, nunca corta a resposta;
  - **AVISO sem repetição:** só chama o agente se a distância mudar ≥ 20 cm, houver LIVRE contínuo por 30 s ou um PARE real; AVISO não dispara nem fala com pergunta em andamento; resposta AVISO tardia após fallback local é ignorada;
  - página `/phone` com "Ligar voz", "👁 Olhar agora" e botão de pausa do microfone; só a página ativa toca (evita voz dobrada);
  - filtro de visão experimental `--vision-gate` (Apple Vision) desligado por padrão.
- **Ponte opcional com agente de IA** via HTTP (`OCULOS_BRIDGE_*`) + agente de exemplo `examples/local_bridge.py`.
- **Documentação:** README raiz, `docs/hardware.md`, `docs/arquitetura.md`, `docs/voz-e-agente.md`, `docs/roadmap.md`, READMEs de `hub/` e `firmware/`.
- **Testes:** `hub/tests/test_hub_voice.py` com 25 casos (24 fixos + 1 opcional do Parakeet real) e testes de host da lógica de zonas.
- **Licença:** MIT.

### Limitações conhecidas nesta versão

- Protótipo de bancada: sem bateria, sem amplificador nem microfone embarcados; som pelo computador ou pelo celular na página `/phone`.
- Câmera ~90° fora do eixo do sonar; imagem escura em luz baixa.
- Perguntas abertas dependem do agente externo (~15–25 s na bancada).
- `--vision-gate` ainda fraco; desligado por padrão.
