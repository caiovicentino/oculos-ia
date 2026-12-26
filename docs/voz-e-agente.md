# Voz e agente: reconhecimento, comandos, síntese e o contrato da ponte

**Português** · [English](en/voice-and-agent.md)

O hub separa duas coisas:

1. **O que precisa ser rápido e seguro é local:** captura do microfone (VAD), reconhecimento de fala, comandos rápidos, clipes de alerta e fallback. Nada disso depende de nuvem.
2. **O que precisa de inteligência vai para um agente externo**, através de uma ponte HTTP que você configura. O agente pode ser um LLM na nuvem, um modelo local, um script — qualquer coisa que aceite o POST e responda chamando `/say`.

## Reconhecimento de fala (local)

| Peça | Papel | Variáveis de ambiente | Padrão |
|---|---|---|---|
| `sox` | captura e VAD por energia (CoreAudio no macOS; troque o dispositivo com `--voice-input`) | `GLASSES_SOX_BIN` | `sox` no PATH |
| `tools/parakeet_transcribe.mjs` + `sherpa-onnx.node` + modelo **Parakeet TDT 0.6B v3 int8** | reconhecedor principal (~0,15 s por fala; worker Node persistente) | `SHERPA_ONNX_ADDON` (ou `GLASSES_PARAKEET_ADDON`), `PARAKEET_MODEL_DIR` (ou `GLASSES_PARAKEET_MODEL`) | — (precisa configurar) |
| `whisper-cli` + `ggml-small.bin` | reserva quando o Parakeet está indisponível ou devolve vazio | `GLASSES_WHISPER_BIN`, `GLASSES_WHISPER_MODEL`, `--whisper-model` | `$HOME/.cache/oculos-ia/ggml-small.bin` |
| `ffmpeg` | amplifica a fala (+18 dB, limitador) antes do reconhecedor | `GLASSES_ASR_GAIN_DB` | 18 dB |

Arquivos esperados no diretório do modelo do Parakeet: `encoder.int8.onnx`, `decoder.int8.onnx`, `joiner.int8.onnx`, `tokens.txt`. O addon é um `sherpa-onnx.node` compilado para Node (o projeto oficial sherpa-onnx/k2-fsa publica o addon e os modelos int8; o hub só usa o que você apontar).

Se nenhum reconhecedor estiver disponível, o hub continua funcionando: clipes, `/phone`, `/look` e `/say` seguem valendo (a escuta por voz fica indisponível com aviso no estado).

## Comandos locais (sem nuvem, ~1–3 s)

| Intent | Exemplos de frases | Resposta |
|---|---|---|
| `ping` | "Tá ouvindo?", "Consegue ouvir?", "Teste de voz" | "Tô ouvindo, sim. Pode falar." |
| `olhar` | "Olhar agora", "O que tem na minha frente?", "O que é isso?", "Você consegue ver a câmera?", "Descreva a cena" | tira foto fresca, dispara `OLHAR` e responde "Olhando agora."; a descrição vem do agente |
| `distancia` | "Qual é a distância?", "Tem algum obstáculo?", "O que o sensor está vendo?" | fala a distância/zona atual do sonar |
| `hora` | "Que horas são?" | fala a hora local |
| `repetir` | "Repetir", "O que você disse?" | repete a última fala do agente (mesmo clipe) |
| `ajuda` | "Ajuda", "O que você pode fazer?" | lista os comandos |
| `silenciar` | "Silêncio", "Para de falar" | corta o áudio na hora (ativo e adiado) |

O casamento é por texto normalizado (minúsculas, sem acento, palavras-chave). Veja todos os padrões em `match_voice_command` (`hub/relay.py`). Qualquer outra fala vai para o agente como `zone: "VOZ"`. Ruídos curtos ("uh", "hmm", "ah") e transcrições vazias são ignorados.

### Síntese de voz

- **Comandos locais:** `tools/supertonic_tts.mjs` (modelo **Supertonic 3 int8** via sherpa-onnx, ~1–1,7 s por frase) gera um WAV por comando em `out/agent_voice/agent-cmd-<ms>.wav`. Variáveis: `SHERPA_ONNX_ADDON` (ou `GLASSES_TTS_ADDON`), `SUPERTONIC_MODEL_DIR` (ou `GLASSES_TTS_MODEL`). Arquivos esperados: `duration_predictor.int8.onnx`, `text_encoder.int8.onnx`, `vector_estimator.int8.onnx`, `vocoder.int8.onnx`, `tts.json`, `unicode_indexer.bin`, `voice.bin`. Sem isso (ou com `--no-local-tts`), usa `say` do macOS / `speechSynthesis` no celular.
- **Respostas do agente:** quem gera o áudio é o agente; o hub só toca o WAV recebido em `/say` (ou o texto, se não vier áudio).
- **Clipes de alerta/fallback:** `hub/voice/*.wav` (voz neural pt-BR, 24 kHz mono, normalizados), já no repositório.

## Contrato da ponte

Variáveis de ambiente (ou arquivos com os mesmos nomes + sufixo `_FILE`, lidos em runtime e nunca gravados no código):

| Variável | Exemplo | O que é |
|---|---|---|
| `OCULOS_BRIDGE_URL` | `http://<SEU-COMPUTADOR>:9017` | URL base do serviço do agente |
| `OCULOS_BRIDGE_AGENT_ID` | `meu-agente` | id do agente (vai no caminho) |
| `OCULOS_BRIDGE_ROUTINE_ID` | `minha-rotina` | id da rotina/endpoint (vai no caminho) |
| `OCULOS_BRIDGE_TOKEN` | — (opcional) | enviado como `Authorization: Bearer <token>` |

Para cada evento que precisa de decisão, o hub faz:

```
POST {OCULOS_BRIDGE_URL}/v1/agents/{AGENT_ID}/routines/{ROUTINE_ID}/run
Content-Type: application/json
Authorization: Bearer <token>            (se OCULOS_BRIDGE_TOKEN existir)

{"payload": "<string JSON do evento>"}
```

O corpo é `{"payload": "<json>"}`, onde `<json>` é o evento serializado:

```json
{
  "device": "oculos-ia-bench",
  "zone": "AVISO",
  "distance_cm": 136.4,
  "raw_cm": 136.4,
  "ms": 12345,
  "ts": 1798155261,
  "hub_ts": "2026-12-24T20:34:21-03:00",
  "snapshot": "/caminho/absoluto/out/snap-1798155266.jpg",
  "event_id": "1798155265903-AVISO"
}
```

Campos por zona:

| Zona | Campos extras | O que se espera do agente |
|---|---|---|
| `PARE` | `distance_cm`, `snapshot`, `event_id` | frase curta de segurança (ex.: "Pare! Monitor logo à frente."); opcional descrever o que viu. Fallback local em 6 s. |
| `FALHA` | `event_id` (sem snapshot) | aviso de sensor sem leitura. Fallback em 8 s. |
| `AVISO` | `distance_cm`, `snapshot`, `event_id` | aviso com contexto (ex.: "Atenção: bancada com monitor e teclado à frente, a mais ou menos um metro e quarenta."). Fallback em 10 s. |
| `OLHAR` | `event_id` (`look-<ms>`), `user_request`, `distance_cm`, `snapshot` | descrever em **1 frase curta e prática** o que está à frente. Fallback em 35 s (`limitado.wav`). |
| `VOZ` | `event_id` (`voz-<ms>`), `user_text`, `distance_cm`, `snapshot` (fresco se `snapshot_fresh: true`) | responder em **1–2 frases** ao que o usuário falou, em pt-BR. Fallback em 45 s (`voz_falhou.wav`). |

### Como o agente responde: `POST /say`

```http
POST http://<HUB>:8787/say
Content-Type: application/json

{"event_id":"look-1798155251312","zone":"OLHAR","text":"Vejo um monitor à sua frente…","audio_path":"/caminho/absoluto/resposta.wav"}
```

- `event_id` deve ser **o mesmo** recebido no payload (o hub usa para casar com o pendente e para nomear o arquivo).
- `audio_path` é opcional: um WAV PCM (cabeçalho `RIFF`) gerado pelo agente (qualquer voz/TTS). O hub copia para `out/agent_voice/agent-<event_id>.wav` e toca. Sem `audio_path`, o hub transmite só o texto e fala pelo `say`/`speechSynthesis`.
- Resposta: `200 {"ok":true,"clip":"/voice-agent/agent-….wav","zone":"OLHAR"}`.

Regras do hub na chegada:
- o `event_id` sai da fila de pendentes; atraso maior que o fallback da zona significa que o clipe local já falou (para `AVISO`, a resposta tardia é descartada; para as outras zonas ela ainda toca, respeitando a prioridade de áudio);
- a fala entra na arbitragem de prioridade (`Voice.emit`) — nunca corta um PARE e nunca é cortada por um AVISO;
- o microfone fica mudo enquanto ela toca.

### Agente de exemplo (local, sem dependências)

`hub/examples/local_bridge.py` implementa o contrato mínimo em Python puro. Ele não tem visão nem LLM: devolve uma frase pronta para exercitar o fluxo (e pode gravar um WAV com `say` do macOS para testar áudio de verdade).

```bash
# terminal 1 — agente de exemplo (não tem visão/LLM; devolve frases prontas)
# troque <HUB> pelo endereço do computador que roda o hub (ex.: o IP local dele na Wi-Fi)
cd hub
python3 examples/local_bridge.py --port 9017 --hub http://<HUB>:8787

# terminal 2 — hub sem placa (--no-serial), chamando a ponte de exemplo
OCULOS_BRIDGE_URL=http://<HUB>:9017 OCULOS_BRIDGE_AGENT_ID=demo OCULOS_BRIDGE_ROUTINE_ID=eco \
  python3 relay.py --no-serial --no-voice-always --http-port 8787 --out-dir /tmp/oculos-demo

# terminal 3 — evento sintético (sem placa): o hub pede resposta à ponte e fala o que voltar no /say
curl -s -X POST http://<HUB>:8787/event -H 'Content-Type: application/json' \
     -d '{"zone":"AVISO","distance_cm":95}'
```

(Testado: o exemplo recebe o evento, chama `POST /say` e o hub registra `AGENTE FALOU {"zone":"AVISO","text":"Atenção: obstáculo à frente, a 95 centímetros."}`.)

O exemplo pode ser trocado por qualquer serviço (n8n, Make, um endpoint próprio, um script com LLM): basta aceitar o POST nesse formato e chamar `/say`.

## Camada rápida Jev (opcional)

Além das regras locais (sonar, ms) e da LLM (OLHAR/VOZ, ~15–25 s), o hub pode usar um **modelo de decisão** para classificar a cena rapidamente:

- **Modelo:** `typesafe-ai/jev-1.16.0` (TypeSafe System One, aceita texto + imagem), via **Vercel AI Gateway** em `POST https://ai-gateway.vercel.sh/v1/decisions` (API compatível com OpenAI Decisions). Latência medida na bancada: ~1,1–1,6 s por foto (texto+imagem), custo ~US$ 0,00002–0,00004 por chamada.
- **O que responde:** três perguntas tipadas na mesma chamada — `tem_obstaculo` (probabilidade), `tipo` (parede / móvel / pessoa / degrau_buraco / objeto / veículo / vazio) e `risco` (pare / aviso / livre).
- **Como o hub usa:** PARE e AVISO não chamam mais a LLM quando o Jev está ativo. PARE fala o clipe local na hora e, quando o Jev confirma tipo com `tem_obstaculo ≥ 0,55` e confiança ≥ 0,40, fala o complemento curto pelo TTS local (ex.: "Parece uma parede logo à frente."). AVISO fala "Atenção: parece uma parede à frente, a mais ou menos 1 metro e 45 centímetros." — a distância do sonar (mediana dos últimos 0,9 s, arredondada a 5 cm) entra na frase; se o Jev estiver incerto/com erro, toca o clipe genérico. **OLHAR e VOZ continuam com a LLM** (descrição completa, leitura, conversa).
- **Onde atua:** em modo `andando`, PARE/AVISO/FALHA usam o Jev; em modo `parado` (trabalho sentado) o sonar não fala sozinho e "Olhar agora" usa o agente (LLM) para descrever o ambiente. No PARE o Jev só complementa o clipe local (sem repetir "Pare!" nem distância).
- **Configuração:** `OCULOS_JEV_KEY_FILE` (arquivo privado com a chave do AI Gateway, `chmod 600`, fora do repositório) ou `OCULOS_JEV_KEY`, ou ainda `AI_GATEWAY_API_KEY`; modelo em `OCULOS_JEV_MODEL` (padrão `typesafe-ai/jev-1.16.0`); desliga com `--no-jev` ou `OCULOS_JEV=0`.
- **Teste isolado:** `python3 tools/jev_check.py foto.jpg --zone PARE --dist 40` imprime tipo, confiança, risco, latência, custo e a frase.
- **Modos:** `andando` × `parado` (ver `docs/arquitetura.md` e `hub/README.md`); o Jev é a camada rápida do modo `andando`.

### Como a distância do ultrassom é usada (e o que é descartado)

- **Decisão de zona e segurança:** é sempre do sonar local (PARE ≤ 60 cm, AVISO 60–150 cm, LIVRE acima, com histerese de 72/165 cm e limite de 400 cm). O Jev nunca substitui essa decisão; o campo `risco` dele é informativo e não muda a zona.
- **Leitura válida:** número entre **3 e 400 cm** vindo da telemetria atual. Ecos curtos de 0,0–0,2 cm (crosstalk), `-` (sem eco) e leituras fora de PARE/AVISO são descartados para OLHAR, VOZ, Jev e para o comando "Qual é a distância?" — antes um 0,1 cm de ruído podia ir como "0 centímetros" para o agente ou fazer o comando dizer "nada ao alcance" estando em PARE.
- **Fala:** PARE fala a distância no clipe local imediato ("Pare! Obstáculo a 39 centímetros.") e o complemento do Jev não repete; AVISO fala pelo Jev com ", a mais ou menos …" (ou, sem Jev, o agente/clipe genérico com a distância). Sem leitura numérica, o comando de distância diz que há obstáculo mas sem leitura exata, em vez de "caminho livre".
- **Firmware:** mediana de 3 amostras válidas (com 2 válidas usa a maior, conservadora contra eco curto isolado), compensação de temperatura fixa em 20 °C, atualização ~17 Hz; o alcance típico do HC-SR04 é 2–400 cm com feixe de ~15° (não vê vidro, cortina fina, espuma, degrau para baixo ou objetos fora do cone).

## Dicas de operação

- O tempo de resposta do agente é o gargalo das perguntas abertas (na bancada, ~15–25 s na nuvem). Comandos rápidos e alertas não esperam o agente.
- Em ambiente com TV/rádio, fale perto do microfone ou pause a escuta no botão 🎙 (ela continua pausada até você religar; `POST /voice/listen {"on":true}`).
- O botão 👁 **Olhar agora** na página `/phone` e o comando falado fazem o mesmo que `POST /look`.
- Segredos: use as variáveis de ambiente ou os arquivos `*_FILE`; nada de token no repositório.
