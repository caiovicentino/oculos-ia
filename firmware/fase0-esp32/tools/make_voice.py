#!/usr/bin/env python3
"""Gera os avisos de voz da Fase 0 (pt-BR) e o cabeçalho C embutido no firmware.

Usa apenas ferramentas locais: `say` (voz do macOS) e `ffmpeg`.
Saída: WAV 16 kHz, mono, 16 bits com sinal (PCM), silêncio aparado e
amostras completadas com zero até múltiplo de 128 quadros (1 bloco I2S).

Uso (no macOS, precisa de say e ffmpeg): python3 tools/make_voice.py [--voice Luciana] [--rate 180]
"""
import argparse
import array
import pathlib
import shutil
import subprocess
import sys
import tempfile
import wave

CLIPS = [
    # id, texto, símbolo C
    ("aviso", "Atenção. Obstáculo à frente.", "VOICE_WARN_PCM"),
    ("pare", "Pare. Obstáculo muito perto.", "VOICE_STOP_PCM"),
]
SAMPLE_RATE = 16000
BLOCK_FRAMES = 128  # mesmo tamanho do bloco enviado ao I2S no firmware

ROOT = pathlib.Path(__file__).resolve().parent.parent   # fase0-esp32/
OUT_VOZ = ROOT / "out" / "voz"                          # WAV/PCM gerados (ignorado pelo git)
OUT_FW = ROOT / "src"                                   # cabeçalhos C embutidos no firmware

AF = (
    "silenceremove=start_periods=1:start_duration=0.02:start_threshold=-50dB,"
    "areverse,"
    "silenceremove=start_periods=1:start_duration=0.02:start_threshold=-50dB,"
    "areverse,"
    "adelay=delays=40:all=1,"
    "apad=pad_dur=0.08,"
    "loudnorm=I=-15:TP=-1.5:LRA=9,"
    "aresample=16000"
)


def run(cmd):
    subprocess.run(cmd, check=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--voice", default="Luciana")
    ap.add_argument("--rate", default="180")
    args = ap.parse_args()

    for binname in ("say", "ffmpeg"):
        if not shutil.which(binname):
            sys.exit(f"erro: {binname} não encontrado no PATH")

    OUT_VOZ.mkdir(parents=True, exist_ok=True)
    OUT_FW.mkdir(parents=True, exist_ok=True)

    packed = []
    with tempfile.TemporaryDirectory(prefix="ai-glasses-voz-") as tmp:
        tmp = pathlib.Path(tmp)
        for clip_id, text, symbol in CLIPS:
            aiff = tmp / f"{clip_id}.aiff"
            wav_path = OUT_VOZ / f"{clip_id}.wav"
            run(["say", "-v", args.voice, "-r", str(args.rate), "-o", str(aiff), text])
            run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(aiff), "-af", AF, "-ac", "1", "-ar", str(SAMPLE_RATE),
                "-map_metadata", "-1", "-fflags", "+bitexact",
                "-c:a", "pcm_s16le", str(wav_path),
            ])
            with wave.open(str(wav_path), "rb") as w:
                if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, SAMPLE_RATE):
                    sys.exit(f"erro: {wav_path} não saiu 16 kHz mono 16 bits")
                frames = w.readframes(w.getnframes())
            samples = list(memoryview(frames).cast("h"))
            pad = (-len(samples)) % BLOCK_FRAMES
            samples += [0] * pad
            raw = array.array("h", samples)
            if sys.byteorder != "little":
                raw.byteswap()
            raw = raw.tobytes()
            # regrava o WAV já completado, para o preview bater com o firmware
            with wave.open(str(wav_path), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(SAMPLE_RATE)
                w.writeframes(raw)
            pcm = OUT_VOZ / f"{clip_id}.pcm"
            pcm.write_bytes(raw)
            dur = len(samples) / SAMPLE_RATE
            print(f"{clip_id:6s} {len(samples):6d} amostras  {dur:4.2f} s  pico={max(abs(s) for s in samples)}  {wav_path.relative_to(ROOT)}")
            packed.append((symbol, samples))

    # Cabeçalho
    h = [
        "// GERADO por tools/make_voice.py — não edite à mão.",
        "#pragma once",
        "#include <stddef.h>",
        "#include <stdint.h>",
        "",
        f"static const uint32_t VOICE_SAMPLE_RATE = {SAMPLE_RATE};",
        f"static const size_t VOICE_BLOCK_FRAMES = {BLOCK_FRAMES};",
        "",
    ]
    for symbol, samples in packed:
        h.append(f"extern const int16_t {symbol}[];")
        h.append(f"extern const size_t {symbol.replace('_PCM', '_SAMPLES')};")
    h.append("")
    (OUT_FW / "voice_clips.h").write_text("\n".join(h), encoding="utf-8")

    cpp = [
        "// GERADO por tools/make_voice.py — não edite à mão.",
        '#include "voice_clips.h"',
        "",
    ]
    for symbol, samples in packed:
        cpp.append(f"// {len(samples)} amostras ({len(samples) / SAMPLE_RATE:.2f} s), PCM mono 16 kHz com sinal")
        cpp.append(f"extern const int16_t {symbol}[] = {{")
        for i in range(0, len(samples), 16):
            cpp.append("  " + ", ".join(str(s) for s in samples[i:i + 16]) + ",")
        cpp.append("};")
        cpp.append(f"extern const size_t {symbol.replace('_PCM', '_SAMPLES')} = {len(samples)};")
        cpp.append("")
    (OUT_FW / "voice_clips.cpp").write_text("\n".join(cpp), encoding="utf-8")
    print(f"gerados {OUT_FW / 'voice_clips.h'} e {OUT_FW / 'voice_clips.cpp'}")


if __name__ == "__main__":
    main()
