# Changelog

**Português** · [English](CHANGELOG.en.md)

Formato inspirado em [Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/). Datas no padrão AAAA-MM-DD.

## [0.3.0] — 2026-12-26

### Adicionado

- **Modos de uso `andando` × `parado`:** em `parado` (trabalho/estudo sentado) o sonar não fala nem chama nuvem sozinho (mesa, monitor e cadeira são obstáculos esperados); "Olhar agora" / "o que tem na minha frente?" continua descrevendo o ambiente pelo agente (LLM) e perguntas por voz seguem funcionando. Troca por voz ("modo parado", "estou sentado", "modo andando", "vamos andar"), botões 🚶/🪑 na página `/phone`, `POST /mode` ou `--mode`/`OCULOS_MODE` (padrão `andando`). Trocar de modo zera os estados do sonar.
- **Rotina OLHAR:** o agente passa a descrever o ambiente em 1–2 frases (objetos principais, posição relativa, o que está mais próximo) em vez de só uma frase genérica.

### Corrigido

- **PARE com eco instável:** confirma com 3 quadros de telemetria (~180 ms) **ou 1 quadro já a ≥ 20 cm**; um obstáculo real a ~50 cm com eco sumindo não é mais descartado como transitório (picos de mesa 3–12 cm continuam ignorados). A distância falada é a mediana das leituras da janela.
- **Distância mais estável e honesta:** no AVISO a distância é a mediana da telemetria válida dos últimos 0,9 s (incluindo o EVENT) e arredondada a 5 cm na fala ("a mais ou menos 1 metro e 45 centímetros"); intervalo mínimo de 8 s entre AVISOs automáticos evita tagarelice com eco oscilante.
- **Frases do Jev mais cautelosas:** "Parece um móvel/pessoa/objeto à frente" em vez de afirmar o tipo; o Jev não repete a distância no PARE.
- Testes do hub: **43** (5 novos em `TestModesAndStableDistance`).

## [0.2.1] — 2026-12-26

### Corrigido

- **Distância do ultrassom na fala do Jev:** o AVISO falado pelo Jev agora inclui a distância do sonar ("Atenção: parece uma parede à frente, a mais ou menos 1 metro e 35 centímetros."); o PARE continua com a distância no clipe local imediato e o complemento não a repete.
- **Distância sanitizada em todo o hub:** só entra leitura numérica entre 3 e 400 cm da telemetria atual em PARE/AVISO. Ruído de 0,1 cm (crosstalk) ou `-` não vão mais como distância para OLHAR/VOZ/Jev nem para o comando "Qual é a distância?"; nesse caso o comando diz que há obstáculo mas sem leitura exata (antes podia dizer "nada ao alcance" estando em PARE).
- Testes do hub: **38** (3 novos em `TestDistanceSanitized`).

## [0.2.0] — 2026-12-26

### Adicionado

- **Camada rápida Jev (opcional):** com uma chave do Vercel AI Gateway (`OCULOS_JEV_KEY_FILE` ou `AI_GATEWAY_API_KEY`), o hub usa o modelo de decisão `typesafe-ai/jev-1.16.0` (TypeSafe System One, com visão) via `POST /v1/decisions` para classificar a foto dos alertas **PARE** e **AVISO** em ~1–1,6 s (parede, móvel, pessoa, degrau/buraco, objeto, veículo, vazio; risco; probabilidades). O hub fala a frase curta pelo TTS local (ex.: "É uma parede logo à frente.") e **não chama a LLM** para esses alertas; a LLM continua para OLHAR/VOZ (descrição completa, leitura, conversa). Sem chave, ou com `--no-jev` / `OCULOS_JEV=0`, o comportamento anterior continua.
- `hub/jev_client.py` (cliente stdlib do `/v1/decisions`, perguntas tipadas e frases por zona, com trava de confiança: `tem_obstaculo ≥ 0,55` e confiança do tipo ≥ 0,40) e `hub/tools/jev_check.py` (teste isolado numa foto).
- Falha/incerteza do Jev cai no clipe local: AVISO usa `voice/aviso.wav`; PARE já falou o clipe local na hora.
- Testes do hub: **35** (4 novos em `TestJevFastLayer`, com cliente falso; a suíte não chama o gateway).

## [0.1.1] — 2026-12-26

### Corrigido

- **PARE e FALHA imediatos no modo `--agent-voice`:** o clipe local de segurança fala na hora (prioridade 3), sem esperar os 6 s/8 s de fallback nem a nuvem. O agente é chamado uma única vez por obstáculo PARE, só para complementar com o contexto visual; a resposta é limpa do "Pare!" repetido e descartada se o obstáculo já saiu do PARE ou se é velha.
- **PARE transitório (3–10 cm) ignorado:** o PARE só é aceito se persistir ~200 ms (3 quadros de telemetria). Picos de eco da mesa/fios não falam nem chamam o agente; antes, com o óculos parado na mesa, disparavam "Pare! Obstáculo muito perto" e rearmavam o AVISO a cada ~2 min.
- **PARE de obstáculo parado não tagarela nem gasta cota:** aviso imediato + no máximo 2 lembretes espaçados 4 s; volta a falar na hora se ficar ≥ 10 cm mais perto; a nuvem é chamada só uma vez por encontro (novo obstáculo depois de 2 s fora de PARE).
- **FALHA não chama mais o agente** (não há foto a descrever): só o clipe local, na hora.
- Testes do hub: **31** (6 novos em `TestPareLocalImmediateAndNatural`).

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
