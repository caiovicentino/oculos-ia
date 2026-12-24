#!/usr/bin/env node
// TTS local offline com o runtime Supertonic (addon sherpa-onnx).
// Variáveis de ambiente:
//   SHERPA_ONNX_ADDON    caminho do sherpa-onnx.node (ou GLASSES_TTS_ADDON)
//   SUPERTONIC_MODEL_DIR pasta do modelo supertonic-3-int8 (ou GLASSES_TTS_MODEL)
// Uso: node tools/supertonic_tts.mjs "texto em pt-BR" /caminho/saida.wav [lang=pt] [sid=0]
// Saída: WAV mono 16 bits (44,1 kHz por padrão do modelo). Imprime o caminho e a duração em ms no stderr.
import fs from "node:fs";

const [text, outPath, lang = "pt", sidArg = "0"] = process.argv.slice(2);
if (!text || !outPath) {
  process.stderr.write("uso: node supertonic_tts.mjs <texto> <saida.wav> [lang] [sid]\n");
  process.exit(2);
}
const addonPath = process.env.SHERPA_ONNX_ADDON || process.env.GLASSES_TTS_ADDON || "";
const modelDir = process.env.SUPERTONIC_MODEL_DIR || process.env.GLASSES_TTS_MODEL || "";
if (!addonPath || !modelDir) {
  process.stderr.write("faltam SHERPA_ONNX_ADDON e SUPERTONIC_MODEL_DIR (veja hub/README.md)\n");
  process.exit(2);
}

function writeWav(file, samples, sampleRate) {
  const n = samples.length;
  const buf = Buffer.alloc(44 + n * 2);
  buf.write("RIFF", 0);
  buf.writeUInt32LE(36 + n * 2, 4);
  buf.write("WAVE", 8);
  buf.write("fmt ", 12);
  buf.writeUInt32LE(16, 16);
  buf.writeUInt16LE(1, 20);
  buf.writeUInt16LE(1, 22);
  buf.writeUInt32LE(sampleRate, 24);
  buf.writeUInt32LE(sampleRate * 2, 28);
  buf.writeUInt16LE(2, 32);
  buf.writeUInt16LE(16, 34);
  buf.write("data", 36);
  buf.writeUInt32LE(n * 2, 40);
  for (let i = 0; i < n; i += 1) {
    const v = Math.max(-1, Math.min(1, samples[i] ?? 0));
    buf.writeInt16LE(Math.round(v < 0 ? v * 32768 : v * 32767), 44 + i * 2);
  }
  fs.writeFileSync(file, buf);
}

try {
  const t0 = Date.now();
  const m = { exports: {} };
  process.dlopen(m, addonPath);
  const addon = m.exports;
  const f = (name) => `${modelDir}/${name}`;
  const cfg = {
    model: {
      supertonic: {
        durationPredictor: f("duration_predictor.int8.onnx"),
        textEncoder: f("text_encoder.int8.onnx"),
        vectorEstimator: f("vector_estimator.int8.onnx"),
        vocoder: f("vocoder.int8.onnx"),
        ttsJson: f("tts.json"),
        unicodeIndexer: f("unicode_indexer.bin"),
        voiceStyle: f("voice.bin"),
      },
      numThreads: 4,
      provider: "cpu",
      debug: 0,
    },
    maxNumSentences: 1,
  };
  const tts = await addon.createOfflineTtsAsync(cfg);
  const sid = Number.parseInt(sidArg, 10) || 0;
  const audio = await addon.offlineTtsGenerateAsyncWithConfig(tts, {
    text,
    generationConfig: { sid, speed: 1, numSteps: 8, extra: { lang }, enableExternalBuffer: false },
    enableExternalBuffer: false,
  });
  if (!audio || !audio.samples || audio.samples.length === 0) throw new Error("sem áudio");
  const tmp = outPath + ".tmp";
  writeWav(tmp, audio.samples, audio.sampleRate);
  fs.renameSync(tmp, outPath);
  process.stderr.write(`supertonic ${Date.now() - t0} ms, ${audio.samples.length} amostras @ ${audio.sampleRate} Hz\n`);
  process.stdout.write(outPath + "\n");
} catch (e) {
  process.stderr.write("supertonic erro: " + (e && e.stack ? e.stack : e) + "\n");
  process.exit(1);
}
