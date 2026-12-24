// GERADO por fase0/tools/make_voice.py — não edite à mão.
#pragma once
#include <stddef.h>
#include <stdint.h>

static const uint32_t VOICE_SAMPLE_RATE = 16000;
static const size_t VOICE_BLOCK_FRAMES = 128;

extern const int16_t VOICE_WARN_PCM[];
extern const size_t VOICE_WARN_SAMPLES;
extern const int16_t VOICE_STOP_PCM[];
extern const size_t VOICE_STOP_SAMPLES;
