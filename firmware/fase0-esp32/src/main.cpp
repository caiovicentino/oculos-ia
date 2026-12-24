// Óculos com IA — Fase 0: detector de obstáculo com voz (ESP32 DevKit clássico).
//
// HC-SR04 mede a frente; a lógica aplica zonas com histerese; o alto-falante
// toca avisos pré-gerados pelo MAX98357A (I2S). Funciona sem internet.
//
// Dois builds:
//   esp32dev        -> sensor + voz (precisa do MAX98357A e do divisor no Echo)
//   esp32dev_sensor -> só sensor: LED da placa + Serial (dá para testar já a trena)
//
// Pinagem (ver README da Fase 0):
//   HC-SR04 Vcc -> 5V/VIN, GND -> GND, Trig -> GPIO5, Echo -> GPIO18 via 1k+2k
//   MAX98357A VIN -> 5V/VIN, GND -> GND, BCLK -> GPIO26, LRC -> GPIO25, DIN -> GPIO22
//   LED onboard -> GPIO2

#include <Arduino.h>
#include "alert_logic.h"
#include "voice_clips.h"

#if AI_GLASSES_AUDIO
#include "driver/i2s.h"
#endif

#ifndef PIN_TRIG
#define PIN_TRIG 5
#endif
#ifndef PIN_ECHO
#define PIN_ECHO 18
#endif
#ifndef PIN_LED
#define PIN_LED 2
#endif
#ifndef PIN_I2S_BCLK
#define PIN_I2S_BCLK 26
#endif
#ifndef PIN_I2S_LRC
#define PIN_I2S_LRC 25
#endif
#ifndef PIN_I2S_DIN
#define PIN_I2S_DIN 22
#endif

#ifndef AI_GLASSES_AUDIO
#define AI_GLASSES_AUDIO 1
#endif

// Tempo entre disparos. O HC-SR04 suporta ~20 Hz; 60 ms = 16,7 medições/s.
static const uint32_t SAMPLE_PERIOD_MS = 60;
// 25 ms de eco = ~4,3 m. Acima de 400 cm já não interessa para o alerta.
static const uint32_t ECHO_TIMEOUT_US = 25000;
static const float AIR_TEMP_C = 20.0f;
static const float DIST_MAX_VALIDA_CM = 400.0f;
// Quantas falas seguidas no mesmo estado antes de repetir (pausa entre falas).
// O aviso tem ~2,4 s; o pare tem ~2,3 s.
static const uint32_t WARN_GAP_MS = 1800;
static const uint32_t STOP_GAP_MS = 500;

// 0 = livre, 1 = aviso, 2 = pare. Escrito no loop (core 1), lido pela tarefa de áudio (core 0).
static volatile uint8_t g_zone = ZONE_CLEAR;
static AlertLogic g_logic;

// ---------------------------------------------------------------------------
// Sensor
// ---------------------------------------------------------------------------

static float readEchoOnceCm() {
  digitalWrite(PIN_TRIG, LOW);
  delayMicroseconds(2);
  digitalWrite(PIN_TRIG, HIGH);
  delayMicroseconds(10);
  digitalWrite(PIN_TRIG, LOW);

  const unsigned long echoUs = pulseIn(PIN_ECHO, HIGH, ECHO_TIMEOUT_US);
  if (echoUs == 0) return -1.0f;
  return echoUsToCm(static_cast<uint32_t>(echoUs), AIR_TEMP_C);
}

// Mediana das 3 últimas medições válidas (rejeita um eco isolado).
// Timeout conta como ausência de obstáculo no alcance; com menos de 2 leituras
// válidas na janela, devolve -1 (nada no alcance).
static float filteredDistanceCm(float rawCm) {
  static float recent[3] = {-1.0f, -1.0f, -1.0f};
  static uint8_t next = 0;

  recent[next] = (rawCm > 0.0f && rawCm <= DIST_MAX_VALIDA_CM) ? rawCm : -1.0f;
  next = static_cast<uint8_t>((next + 1) % 3);

  float valid[3];
  int n = 0;
  for (int i = 0; i < 3; ++i) {
    if (recent[i] > 0.0f) valid[n++] = recent[i];
  }
  if (n < 2) return -1.0f;
  if (n == 2) return valid[0] > valid[1] ? valid[0] : valid[1];  // o mais perto
  return median3(valid[0], valid[1], valid[2]);
}

// ---------------------------------------------------------------------------
// LED da placa (retorno visual para teste de bancada)
// ---------------------------------------------------------------------------

static void updateLed(AlertZone zone, uint32_t nowMs) {
  bool on = false;
  switch (zone) {
    case ZONE_WARN:
      on = (nowMs % 600) < 180;  // pisca lento
      break;
    case ZONE_STOP:
      on = (nowMs % 200) < 100;  // pisca rápido
      break;
    default:
      on = false;                // livre: apagado
      break;
  }
  digitalWrite(PIN_LED, on ? HIGH : LOW);
}

static const char* zoneLabel(AlertZone zone) {
  switch (zone) {
    case ZONE_WARN:
      return "AVISO";
    case ZONE_STOP:
      return "PARE";
    default:
      return "LIVRE";
  }
}

// ---------------------------------------------------------------------------
// Voz: MAX98357A por I2S (16 kHz, mono 16 bits, quadros estéreo duplicados)
// ---------------------------------------------------------------------------

#if AI_GLASSES_AUDIO

struct VoiceClip {
  const int16_t* pcm;
  size_t samples;
  uint32_t gapMs;
};

static const VoiceClip kClips[3] = {
    {nullptr, 0, 0},
    {VOICE_WARN_PCM, VOICE_WARN_SAMPLES, WARN_GAP_MS},
    {VOICE_STOP_PCM, VOICE_STOP_SAMPLES, STOP_GAP_MS},
};

static bool initAudio() {
  i2s_config_t cfg = {};
  cfg.mode = static_cast<i2s_mode_t>(I2S_MODE_MASTER | I2S_MODE_TX);
  cfg.sample_rate = VOICE_SAMPLE_RATE;
  cfg.bits_per_sample = I2S_BITS_PER_SAMPLE_16BIT;
  cfg.channel_format = I2S_CHANNEL_FMT_RIGHT_LEFT;
  cfg.communication_format = I2S_COMM_FORMAT_STAND_I2S;
  cfg.intr_alloc_flags = ESP_INTR_FLAG_LEVEL1;
  cfg.dma_buf_count = 6;
  cfg.dma_buf_len = 160;
  cfg.use_apll = false;
  cfg.tx_desc_auto_clear = true;
  cfg.fixed_mclk = 0;

  esp_err_t err = i2s_driver_install(I2S_NUM_0, &cfg, 0, nullptr);
  if (err != ESP_OK) {
    Serial.printf("I2S: falha ao instalar o driver (%d)\n", static_cast<int>(err));
    return false;
  }

  i2s_pin_config_t pins = {};
  pins.mck_io_num = I2S_PIN_NO_CHANGE;
  pins.bck_io_num = PIN_I2S_BCLK;
  pins.ws_io_num = PIN_I2S_LRC;
  pins.data_out_num = PIN_I2S_DIN;
  pins.data_in_num = I2S_PIN_NO_CHANGE;
  err = i2s_set_pin(I2S_NUM_0, &pins);
  if (err != ESP_OK) {
    Serial.printf("I2S: falha ao configurar os pinos (%d)\n", static_cast<int>(err));
    return false;
  }
  i2s_set_clk(I2S_NUM_0, VOICE_SAMPLE_RATE, I2S_BITS_PER_SAMPLE_16BIT, I2S_CHANNEL_STEREO);
  i2s_zero_dma_buffer(I2S_NUM_0);
  return true;
}

// Toca o clipe inteiro; devolve false se a zona mudar no meio (para abre já).
static bool playClip(const VoiceClip& clip, uint8_t zone) {
  int16_t stereo[VOICE_BLOCK_FRAMES * 2];
  size_t pos = 0;
  while (pos < clip.samples) {
    if (g_zone != zone) return false;
    size_t n = clip.samples - pos;
    if (n > VOICE_BLOCK_FRAMES) n = VOICE_BLOCK_FRAMES;
    for (size_t i = 0; i < n; ++i) {
      const int16_t s = clip.pcm[pos + i];
      stereo[2 * i] = s;
      stereo[2 * i + 1] = s;
    }
    size_t written = 0;
    const esp_err_t err = i2s_write(I2S_NUM_0, stereo, n * 2 * sizeof(int16_t), &written, portMAX_DELAY);
    if (err != ESP_OK || written != n * 2 * sizeof(int16_t)) return false;
    pos += n;
  }
  return true;
}

// Tarefa própria no core 0: o sensor continua medindo no loop (core 1) enquanto fala.
// Regras:
//   - PARE interrompe AVISO na hora (bloco de 8 ms);
//   - LIVRE cala na hora;
//   - enquanto o estado durar, repete a fala depois da pausa configurada.
static void audioTask(void*) {
  uint8_t playing = ZONE_CLEAR;
  bool waitingGap = false;
  uint32_t nextPlayAt = 0;

  for (;;) {
    const uint8_t zone = g_zone;
    if (zone == ZONE_CLEAR) {
      if (playing != ZONE_CLEAR) {
        i2s_zero_dma_buffer(I2S_NUM_0);
        playing = ZONE_CLEAR;
      }
      waitingGap = false;
      vTaskDelay(pdMS_TO_TICKS(5));
      continue;
    }
    if (zone != playing) {
      if (playing != ZONE_CLEAR) i2s_zero_dma_buffer(I2S_NUM_0);
      playing = zone;
      waitingGap = false;
    }
    if (waitingGap) {
      if (static_cast<int32_t>(millis() - nextPlayAt) < 0) {
        vTaskDelay(pdMS_TO_TICKS(5));
        continue;
      }
      waitingGap = false;
    }
    const VoiceClip& clip = kClips[playing];
    if (playClip(clip, playing)) {
      nextPlayAt = millis() + clip.gapMs;
      waitingGap = true;
    } else {
      // A zona mudou durante a fala: descarta o resto e reavalia no próximo laço.
      i2s_zero_dma_buffer(I2S_NUM_0);
      playing = ZONE_CLEAR;
      waitingGap = false;
    }
  }
}

#endif  // AI_GLASSES_AUDIO

// ---------------------------------------------------------------------------
// Setup / loop
// ---------------------------------------------------------------------------

void setup() {
  Serial.begin(115200);
  pinMode(PIN_TRIG, OUTPUT);
  digitalWrite(PIN_TRIG, LOW);
  pinMode(PIN_ECHO, INPUT);
  pinMode(PIN_LED, OUTPUT);
  digitalWrite(PIN_LED, LOW);
  delay(50);

  Serial.println();
  Serial.println(F("=== Oculos IA - Fase 0 ==="));
  Serial.printf("HC-SR04: TRIG=GPIO%d ECHO=GPIO%d | zonas: PARE<=60cm AVISO<=150cm LIVRE>150cm\n",
                PIN_TRIG, PIN_ECHO);

#if AI_GLASSES_AUDIO
  if (initAudio()) {
    Serial.printf("Audio I2S: LIGADO (BCLK=GPIO%d LRC=GPIO%d DIN=GPIO%d, 16 kHz)\n",
                  PIN_I2S_BCLK, PIN_I2S_LRC, PIN_I2S_DIN);
    const BaseType_t ok = xTaskCreatePinnedToCore(audioTask, "audio", 4096, nullptr, 3, nullptr, 0);
    if (ok != pdPASS) {
      Serial.println(F("Audio I2S: falha ao criar a tarefa de audio; segue sem voz"));
    }
  } else {
    Serial.println(F("Audio I2S: INDISPONIVEL; segue so com sensor, LED e Serial"));
  }
#else
  Serial.println(F("Audio: DESLIGADO (build sensor: LED da placa + Serial)"));
#endif
}

void loop() {
  const uint32_t t0 = millis();

  const float raw = readEchoOnceCm();
  const float dist = filteredDistanceCm(raw);
  const AlertZone zone = g_logic.update(dist);
  g_zone = static_cast<uint8_t>(zone);
  updateLed(zone, t0);

  char medStr[12];
  char rawStr[12];
  if (dist > 0.0f) {
    snprintf(medStr, sizeof(medStr), "%6.1f", dist);
  } else {
    snprintf(medStr, sizeof(medStr), "   ---");
  }
  if (raw > 0.0f) {
    snprintf(rawStr, sizeof(rawStr), "%6.1f", raw);
  } else {
    snprintf(rawStr, sizeof(rawStr), "   ---");
  }
  Serial.printf("med=%s cm  bruta=%s cm  zona=%s\n", medStr, rawStr, zoneLabel(zone));

  const uint32_t elapsed = millis() - t0;
  if (elapsed < SAMPLE_PERIOD_MS) {
    vTaskDelay(pdMS_TO_TICKS(SAMPLE_PERIOD_MS - elapsed));
  }
}
