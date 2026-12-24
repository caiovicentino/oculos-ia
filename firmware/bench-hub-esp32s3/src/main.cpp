// Óculos IA — protótipo de bancada (ESP32-S3 WROOM CAM): sensor + câmera + eventos em tempo real.
//
// Pela USB CDC (Serial, 115200) o firmware fala um protocolo de linhas + quadros:
//   TEL ms=<n> zone=<LIVRE|AVISO|PARE> med=<cm|-> bruta=<cm|->      (a cada ~60 ms)
//   EVENT {"device":"oculos-ia-bench","zone":"PARE","distance_cm":38.2,"raw_cm":38.4,"ms":12345}
//          (só quando a zona muda — é o gatilho que o hub relay.py encaminha ao agente)
//   IMG_BEGIN <n> <w>x<h> fmt=<n>\n  +  n bytes de JPEG  +  "\nIMG_END <n>\n"   (quando o host manda 'c')
//   CAM_INIT_FAIL 0x<err> / CAP_FAIL / GLASSES_READY
//
// Pinagem: HC-SR04 Vcc=5V GND=GND TRIG=GPIO21 ECHO=divisor 1k+2k->GPIO47; LED=GPIO2 (IO2).
// Câmera OV2640: pinagem dos clones N16R8/Freenove (XCLK=15 SIOD=4 SIOC=5, D0..D7=11,9,8,10,12,18,17,16,
// VSYNC=6 HREF=7 PCLK=13) — validada no cam-test em 24/12/2026.

#include <Arduino.h>
#include "esp_camera.h"
#include "sensor.h"
#include "alert_logic.h"

#define PIN_TRIG 21
#define PIN_ECHO 47
#define PIN_LED  2

#define CAM_PIN_PWDN  -1
#define CAM_PIN_RESET -1
#define CAM_PIN_XCLK  15
#define CAM_PIN_SIOD  4
#define CAM_PIN_SIOC  5
#define CAM_PIN_D7    16
#define CAM_PIN_D6    17
#define CAM_PIN_D5    18
#define CAM_PIN_D4    12
#define CAM_PIN_D3    10
#define CAM_PIN_D2    8
#define CAM_PIN_D1    9
#define CAM_PIN_D0    11
#define CAM_PIN_VSYNC 6
#define CAM_PIN_HREF  7
#define CAM_PIN_PCLK  13

static const uint32_t SAMPLE_PERIOD_MS = 60;
static const uint32_t ECHO_TIMEOUT_US = 25000;
static const float DIST_MAX_VALIDA_CM = 400.0f;

static bool g_cam_ok = false;
static AlertLogic g_logic;

// Robustez (24/12, montado na cabeça): o HC-SR04 não mede abaixo de ~2 cm; quando os fios
// ficam juntos na haste, o pulso do Trig acopla no Echo e gera micro-ecos de 0–0,3 cm que
// faziam o óculos gritar "PARE" à toa. Eco mais curto que 150 µs (~2,6 cm) é descartado
// como ruído. Se o ruído curto dominar ~1,2 s (8+ de 20 amostras), entra em FALHA (LED
// pisca, TEL/EVENT zone=FALHA) e só volta quando a janela ficar limpa.
// Timeout sem eco continua sendo "nada dentro do alcance" (LIVRE) — normal em espaço aberto.
static const uint32_t MIN_ECHO_VALID_US = 150;  // ~2,6 cm; abaixo disso é crosstalk/eco curto
static const int NOISE_WINDOW = 20;             // ~1,2 s a 60 ms
static const int NOISE_FAULT_N = 8;             // 40% da janela com ruído curto => FALHA
static bool g_fault = false;
static uint8_t g_noiseHist[NOISE_WINDOW] = {0};
static int g_noiseIdx = 0;
static int g_noiseCount = 0;

// ---------------- sensor ----------------
static float readEchoOnceCm() {
  digitalWrite(PIN_TRIG, LOW);
  delayMicroseconds(2);
  digitalWrite(PIN_TRIG, HIGH);
  delayMicroseconds(10);
  digitalWrite(PIN_TRIG, LOW);
  const unsigned long echoUs = pulseIn(PIN_ECHO, HIGH, ECHO_TIMEOUT_US);
  if (echoUs == 0) return -1.0f;                 // timeout: nada no alcance (ou sem eco)
  if (echoUs < MIN_ECHO_VALID_US) return -2.0f;  // eco curto espúrio: crosstalk, não obstáculo
  return echoUsToCm(static_cast<uint32_t>(echoUs), 20.0f);
}

static float filteredDistanceCm(float rawCm) {
  static float recent[3] = {-1.0f, -1.0f, -1.0f};
  static uint8_t next = 0;
  recent[next] = (rawCm > 0.0f && rawCm <= DIST_MAX_VALIDA_CM) ? rawCm : -1.0f;
  next = static_cast<uint8_t>((next + 1) % 3);
  float valid[3];
  int n = 0;
  for (int i = 0; i < 3; ++i)
    if (recent[i] > 0.0f) valid[n++] = recent[i];
  if (n < 2) return -1.0f;
  if (n == 2) return valid[0] > valid[1] ? valid[0] : valid[1];
  return median3(valid[0], valid[1], valid[2]);
}

static const char* zoneLabel(AlertZone z) {
  return z == ZONE_STOP ? "PARE" : (z == ZONE_WARN ? "AVISO" : "LIVRE");
}

static void updateLed(AlertZone zone, uint32_t nowMs) {
  bool on = false;
  if (zone == ZONE_WARN) on = (nowMs % 600) < 180;       // pisca lento
  else if (zone == ZONE_STOP) on = (nowMs % 200) < 100;  // pisca rápido
  digitalWrite(PIN_LED, on ? HIGH : LOW);
}

// ---------------- câmera ----------------
static bool initCamera() {
  camera_config_t cfg = {};
  cfg.ledc_channel = LEDC_CHANNEL_0;
  cfg.ledc_timer = LEDC_TIMER_0;
  cfg.pin_pwdn = CAM_PIN_PWDN;
  cfg.pin_reset = CAM_PIN_RESET;
  cfg.pin_xclk = CAM_PIN_XCLK;
  cfg.pin_sccb_sda = CAM_PIN_SIOD;
  cfg.pin_sccb_scl = CAM_PIN_SIOC;
  cfg.pin_d7 = CAM_PIN_D7; cfg.pin_d6 = CAM_PIN_D6; cfg.pin_d5 = CAM_PIN_D5; cfg.pin_d4 = CAM_PIN_D4;
  cfg.pin_d3 = CAM_PIN_D3; cfg.pin_d2 = CAM_PIN_D2; cfg.pin_d1 = CAM_PIN_D1; cfg.pin_d0 = CAM_PIN_D0;
  cfg.pin_vsync = CAM_PIN_VSYNC; cfg.pin_href = CAM_PIN_HREF; cfg.pin_pclk = CAM_PIN_PCLK;
  cfg.xclk_freq_hz = 20000000;
  cfg.pixel_format = PIXFORMAT_JPEG;
  cfg.frame_size = FRAMESIZE_SVGA;
  cfg.jpeg_quality = 12;
  cfg.fb_count = 2;
  cfg.fb_location = CAMERA_FB_IN_PSRAM;
  cfg.grab_mode = CAMERA_GRAB_LATEST;
  cfg.sccb_i2c_port = -1;
  esp_err_t err = esp_camera_init(&cfg);
  if (err != ESP_OK) {
    Serial.printf("CAM_INIT_FAIL 0x%x\n", (unsigned)err);
    return false;
  }
  sensor_t *s = esp_camera_sensor_get();
  if (s) {
    camera_sensor_info_t *info = esp_camera_sensor_get_info(&s->id);
    Serial.printf("CAM_OK pid=0x%04x name=%s psram=%u\n", s->id.PID, info ? info->name : "?", (unsigned)ESP.getPsramSize());
  }
  return true;
}

static void sendJpeg() {
  if (!g_cam_ok) { Serial.println(F("CAP_FAIL no_cam")); return; }
  uint32_t t0 = millis();
  camera_fb_t *fb = esp_camera_fb_get();
  if (!fb) { Serial.println(F("CAP_FAIL fb_null")); return; }
  Serial.printf("IMG_BEGIN %u %dx%d fmt=%d grab_ms=%lu\n", (unsigned)fb->len, (int)fb->width, (int)fb->height, (int)fb->format, (unsigned long)(millis() - t0));
  Serial.write(fb->buf, fb->len);
  Serial.printf("\nIMG_END %u\n", (unsigned)fb->len);
  esp_camera_fb_return(fb);
}

// ---------------- setup / loop ----------------
void setup() {
  Serial.begin(115200);
  delay(400);
  pinMode(PIN_TRIG, OUTPUT);
  digitalWrite(PIN_TRIG, LOW);
  pinMode(PIN_ECHO, INPUT);
  pinMode(PIN_LED, OUTPUT);
  digitalWrite(PIN_LED, LOW);

  Serial.println();
  Serial.println(F("=== Oculos IA - bancada sensor+camera (ESP32-S3) ==="));
  Serial.printf("HC-SR04: TRIG=GPIO%d ECHO=GPIO%d | LED=GPIO%d | zonas: PARE<=60 AVISO<=150 LIVRE>150\n", PIN_TRIG, PIN_ECHO, PIN_LED);
  g_cam_ok = initCamera();
  Serial.println(F("GLASSES_READY"));
}

void loop() {
  static uint32_t lastSample = 0;
  static AlertZone lastZone = ZONE_CLEAR;
  static bool first = true;
  static bool forceEvent = false;
  const uint32_t now = millis();

  if (first || now - lastSample >= SAMPLE_PERIOD_MS) {
    first = false;
    lastSample = now;
    const float raw = readEchoOnceCm();
    const bool noise = (raw == -2.0f);                       // eco curto espúrio
    const float med = filteredDistanceCm(raw);               // descarta raw <= 0

    // janela deslizante de ruído curto
    g_noiseCount -= g_noiseHist[g_noiseIdx];
    g_noiseHist[g_noiseIdx] = noise ? 1 : 0;
    g_noiseCount += g_noiseHist[g_noiseIdx];
    g_noiseIdx = (g_noiseIdx + 1) % NOISE_WINDOW;

    if (!g_fault && g_noiseCount >= NOISE_FAULT_N) {
      g_fault = true;
      Serial.printf("FAULT ruido_eco_curto ms=%lu n=%d/%d\n", (unsigned long)now, g_noiseCount, NOISE_WINDOW);
      Serial.printf("EVENT {\"device\":\"oculos-ia-bench\",\"zone\":\"FALHA\",\"distance_cm\":null,\"raw_cm\":null,\"ms\":%lu}\n", (unsigned long)now);
    }

    if (g_fault) {
      // LED pisca 150 ms/150 ms enquanto houver ruído curto dominante
      digitalWrite(PIN_LED, ((now % 300) < 150) ? HIGH : LOW);
      Serial.printf("TEL ms=%lu zone=FALHA med=- bruta=-\n", (unsigned long)now);
      if (g_noiseCount == 0) {
        g_fault = false;
        g_logic = AlertLogic();  // recomeça limpo depois da falha
        lastZone = ZONE_CLEAR;
        forceEvent = true;
        Serial.printf("FAULT_RECOVERED ms=%lu\n", (unsigned long)now);
      }
    } else {
      const AlertZone zone = g_logic.update(med);
      updateLed(zone, now);

      char medStr[10], rawStr[10];
      if (med > 0.0f) snprintf(medStr, sizeof(medStr), "%.1f", med); else snprintf(medStr, sizeof(medStr), "-");
      if (raw > 0.0f) snprintf(rawStr, sizeof(rawStr), "%.1f", raw); else snprintf(rawStr, sizeof(rawStr), "-");
      Serial.printf("TEL ms=%lu zone=%s med=%s bruta=%s\n", (unsigned long)now, zoneLabel(zone), medStr, rawStr);

      if (zone != lastZone || forceEvent) {
        char dcm[12];
        if (med > 0.0f) snprintf(dcm, sizeof(dcm), "%.1f", med); else snprintf(dcm, sizeof(dcm), "null");
        char rcm[12];
        if (raw > 0.0f) snprintf(rcm, sizeof(rcm), "%.1f", raw); else snprintf(rcm, sizeof(rcm), "null");
        Serial.printf("EVENT {\"device\":\"oculos-ia-bench\",\"zone\":\"%s\",\"distance_cm\":%s,\"raw_cm\":%s,\"ms\":%lu}\n",
                      zoneLabel(zone), dcm, rcm, (unsigned long)now);
        lastZone = zone;
        forceEvent = false;
      }
    }
  }

  while (Serial.available() > 0) {
    const int c = Serial.read();
    if (c == 'c') sendJpeg();
    else if (c == 'i') Serial.printf("INFO cam=%d psram=%u heap=%u\n", g_cam_ok ? 1 : 0, (unsigned)ESP.getPsramSize(), (unsigned)ESP.getFreeHeap());
  }
  delay(2);
}
