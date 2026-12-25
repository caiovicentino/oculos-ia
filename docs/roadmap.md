# Roteiro e pendências conhecidas

**Português** · [English](en/roadmap.md)

O que já funciona está descrito no `README.md` e em `docs/arquitetura.md`. Abaixo, o que ainda falta para sair da bancada e virar um vestível utilizável.

## Curto prazo (deixar o protótipo de bancada redondo)

- [ ] **Alinhar a câmera** com o eixo do sonar e para a frente (hoje está ~90° fora e de cabeça para baixo; o hub gira 180°).
- [ ] **Iluminação / balanço de branco** da OV5640: a imagem sai escura e arroxa em luz baixa; testar exposição/ganho no firmware ou LED auxiliar.
- [ ] **Fixar os fios** do HC-SR04 e da câmera (fita/cola quente), separar Trig do divisor do Echo e soldar o divisor (100 µF no 5 V, 100 nF no nó do GPIO47).
- [ ] **Teste acústico no celular**: página `/phone` no iPhone via Bluetooth, com ruído de ambiente.
- [ ] **Retomar respostas após cota/limite**: quando o agente recusa (HTTP 429), o hub já fala o aviso de indisponibilidade; falta um botão "tentar de novo" na página.

## Médio prazo (vestível)

- [ ] **Voz embarcada nos óculos:** MAX98357A + alto-falante oval na armação (o firmware da Fase 0 já toca PCM por I2S; o firmware da bancada ainda não tem I2S). O ESP32-S3 só tem BLE (sem A2DP): alternativas são o amplificador ou um módulo Bluetooth separado.
- [ ] **Microfone nos óculos:** MAX9814 ou microfone I2S; hoje a escuta usa o microfone do computador ou do celular. O `VoiceListener` já aceita outra fonte de PCM (`--voice-input`), então entra sem refazer o fluxo.
- [ ] **Bateria e alívio de tensão:** power bank/LiPo com carregador, chave liga/desliga, strain relief no cabo; medir autonomia e consumo.
- [ ] **Suporte impresso em 3D** para prender sensor + câmera + placa na armação laranja (medidas a tirar).
- [ ] **Wi-Fi na placa:** o hub já aceita `POST /event` e `POST /snapshot` (JPEG); falta o firmware enviar por Wi-Fi (e definir SSID/senha fora do código).

## Longo prazo (inteligência)

- [ ] **IA onde roda:** hoje o agente é externo (nuvem ~15–25 s). Opções: modelo de visão/LLM local no computador ou na placa (latência menor, privacidade, funciona sem internet).
- [ ] **Visão mais robusta:** trocar a heurística `--vision-gate` (Apple Vision, fraca: confunde teto + braço) por um VLM ou detector de obstáculos; usar a câmera como motor principal ("o que é") e o sonar como avaliador de distância ("a que distância").
- [ ] **Modo navegação assistida:** falar só quando muda algo relevante (obstáculo novo, mais perto, mudança de lado), com histórico curto.
- [ ] **Leitura de texto e reconhecimento de lugares** (OCR / descrição de cena) via agente.
- [ ] **Acessibilidade:** wake word ou botão no braço, confirmação de comandos, volume adaptativo ao ruído, vozes mais naturais e ajuste de velocidade.
- [ ] **Privacidade:** botão de pausa física, indicador de câmera/microfone ativos, política de retenção de fotos e áudios.

## Ideias já descartadas ou adiadas

- Celular como câmera dos óculos: não aponta para onde o usuário olha e é pesado para prender.
- Ligar alto-falante direto em GPIO: o pino não fornece corrente; arrisca queimar.
- A2DP no ESP32-S3: o rádio é só BLE.
