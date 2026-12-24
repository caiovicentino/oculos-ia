#!/usr/bin/env node
// Transcrição local grátis com NVIDIA Parakeet TDT 0.6B v3 (int8, sherpa-onnx).
// Precisa do addon sherpa-onnx.node e do diretório do modelo int8 (encoder/decoder/joiner/tokens.txt).
// Configure por variáveis de ambiente:
//   SHERPA_ONNX_ADDON   caminho do sherpa-onnx.node (ou GLASSES_PARAKEET_ADDON)
//   PARAKEET_MODEL_DIR  pasta do parakeet-tdt-0.6b-v3-int8 (ou GLASSES_PARAKEET_MODEL)
//
// Uso (um arquivo):
//   node tools/parakeet_transcribe.mjs caminho/audio.wav
// Modo worker (mantém o modelo carregado; uma linha JSON por pedido no stdin, uma resposta por linha no stdout):
//   node tools/parakeet_transcribe.mjs --worker
//   {"id":"1","wav":"/caminho/audio.wav"}  ->  {"id":"1","ok":true,"text":"...","ms":123}
import fs from "node:fs";
import readline from "node:readline";

const SAMPLE_RATE = 16000;
const addonPath = process.env.SHERPA_ONNX_ADDON || process.env.GLASSES_PARAKEET_ADDON || "";
const modelDir = process.env.PARAKEET_MODEL_DIR || process.env.GLASSES_PARAKEET_MODEL || "";
if (!addonPath || !modelDir) {
  process.stderr.write("faltam SHERPA_ONNX_ADDON e PARAKEET_MODEL_DIR (veja hub/README.md)\n");
  process.exit(2);
}

function loadAddon() {
  const module = { exports: {} };
  process.dlopen(module, addonPath);
  return module.exports;
}

function readWavPcm16(file) {
  const buf = fs.readFileSync(file);
  if (buf.length < 44 || buf.toString("ascii", 0, 4) !== "RIFF" || buf.toString("ascii", 8, 12) !== "WAVE") {
    throw new Error("não é WAV");
  }
  let offset = 12;
  let fmt = null;
  let data = null;
  while (offset + 8 <= buf.length) {
    const id = buf.toString("ascii", offset, offset + 4);
    const size = buf.readUInt32LE(offset + 4);
    const start = offset + 8;
    const end = Math.min(start + size, buf.length);
    if (id === "fmt ") {
      fmt = {
        format: buf.readUInt16LE(start),
        channels: buf.readUInt16LE(start + 2),
        rate: buf.readUInt32LE(start + 4),
        bits: buf.readUInt16LE(start + 14),
      };
    } else if (id === "data") {
      data = buf.subarray(start, end);
      break;
    }
    offset = start + size + (size & 1);
  }
  if (!fmt || !data) throw new Error("WAV sem fmt/data");
  if (fmt.format !== 1 || fmt.bits !== 16) throw new Error(`WAV precisa ser PCM 16 bits (formato=${fmt.format}, bits=${fmt.bits})`);
  if (fmt.channels !== 1 || fmt.rate !== SAMPLE_RATE) throw new Error(`WAV precisa ser mono 16 kHz (canais=${fmt.channels}, taxa=${fmt.rate})`);
  const n = data.length >> 1;
  const samples = new Float32Array(n);
  for (let i = 0; i < n; i += 1) samples[i] = data.readInt16LE(i * 2) / 32768;
  return samples;
}

async function makeRecognizer() {
  const addon = loadAddon();
  const file = (name) => `${modelDir}/${name}`;
  const config = {
    featConfig: { sampleRate: SAMPLE_RATE, featureDim: 80 },
    modelConfig: {
      transducer: {
        encoder: file("encoder.int8.onnx"),
        decoder: file("decoder.int8.onnx"),
        joiner: file("joiner.int8.onnx"),
      },
      tokens: file("tokens.txt"),
      numThreads: 4,
      provider: "cpu",
      debug: 0,
      modelType: "nemo_transducer",
    },
  };
  const recognizer = await addon.createOfflineRecognizerAsync(config);
  return { addon, recognizer };
}

async function transcribe(loaded, wavPath) {
  const t0 = Date.now();
  const samples = readWavPcm16(wavPath);
  if (samples.length < 160) return { text: "", ms: Date.now() - t0 };
  const { addon, recognizer } = loaded;
  const stream = addon.createOfflineStream(recognizer);
  addon.acceptWaveformOffline(stream, { samples, sampleRate: SAMPLE_RATE });
  await addon.decodeOfflineStreamAsync(recognizer, stream);
  const result = JSON.parse(addon.getOfflineStreamResultAsJson(stream));
  return { text: typeof result.text === "string" ? result.text.trim() : "", ms: Date.now() - t0 };
}

const isWorker = process.argv.includes("--worker");
const oneShot = process.argv.slice(2).find((a) => !a.startsWith("--"));

if (isWorker) {
  let loaded = null;
  let loadError = null;
  const ready = makeRecognizer()
    .then((x) => { loaded = x; })
    .catch((e) => { loadError = String(e && e.message ? e.message : e); })
    .then(() => {
      process.stdout.write(JSON.stringify({ type: "ready", ok: !!loaded, error: loadError }) + "\n");
    });
  const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
  const pending = new Set();
  const handle = async (line) => {
    line = line.trim();
    if (!line) return;
    let req;
    try { req = JSON.parse(line); } catch { req = { wav: line }; }
    await ready;
    if (!loaded) {
      process.stdout.write(JSON.stringify({ id: req.id ?? null, ok: false, error: loadError || "modelo não carregou" }) + "\n");
      return;
    }
    try {
      const t0 = Date.now();
      const { text } = await transcribe(loaded, req.wav);
      process.stdout.write(JSON.stringify({ id: req.id ?? null, ok: true, text, ms: Date.now() - t0 }) + "\n");
    } catch (e) {
      process.stdout.write(JSON.stringify({ id: req.id ?? null, ok: false, error: String(e && e.message ? e.message : e) }) + "\n");
    }
  };
  rl.on("line", (line) => {
    const p = handle(line);
    pending.add(p);
    p.finally(() => pending.delete(p));
  });
  rl.on("close", async () => {
    await ready;
    await Promise.allSettled([...pending]);
    process.exit(0);
  });
} else if (oneShot) {
  try {
    const loaded = await makeRecognizer();
    const { text, ms } = await transcribe(loaded, oneShot);
    process.stdout.write(text + "\n");
    if (process.env.GLASSES_PARAKEET_VERBOSE) process.stderr.write(`parakeet ${ms} ms\n`);
  } catch (e) {
    process.stderr.write("parakeet erro: " + (e && e.stack ? e.stack : e) + "\n");
    process.exit(1);
  }
} else {
  process.stderr.write("uso: node parakeet_transcribe.mjs <audio.wav> | --worker\n");
  process.exit(2);
}
