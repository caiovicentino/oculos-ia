// Óculos com IA — Fase 2 (teste de bancada da câmera OV2640 na ESP32-S3 WROOM CAM).
//
// Protocolo pela USB CDC (Serial):
//   o host manda 'c'  -> a placa captura um JPEG e responde:
//      "IMG_BEGIN <n>\n" + n bytes do JPEG + "\nIMG_END <n>\n"
//   'r' -> reduz a resolução para VGA (640x480), 's' -> SVGA (800x600), 'q' -> qualidade 8
//   qualquer outro byte é ignorado.
//
// Pinagem DVP: a mesma dos clones "ESP32-S3 WROOM CAM N16R8" / Freenove ESP32-S3-WROOM CAM
// (board esp32cam_s3_wroom_n16r8 do projeto esp32cam-rtsp): XCLK=15, SIOD=4, SIOC=5,
// D0..D7 = 11,9,8,10,12,18,17,16, VSYNC=6, HREF=7, PCLK=13; sem PWDN/RESET.
// AINDA NÃO CONFIRMADA nesta unidade — se a câmera não inicializar, o teste é a prova.

#include <Arduino.h>
#include "esp_camera.h"
#include "sensor.h"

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

static framesize_t g_size = FRAMESIZE_SVGA;
static int g_quality = 12;

static void printSensorInfo() {
  sensor_t *s = esp_camera_sensor_get();
  if (!s) { Serial.println(F("sensor: ponteiro nulo")); return; }
  camera_sensor_info_t *info = esp_camera_sensor_get_info(&s->id);
  Serial.printf("SENSOR pid=0x%04x ver=0x%02x name=%s\n", s->id.PID, s->id.VER,
                info ? info->name : "?");
  Serial.printf("CAM_OK size=%d quality=%d psram=%u bytes\n", (int)g_size, g_quality,
                (unsigned)ESP.getPsramSize());
}

void setup() {
  Serial.begin(115200);
  delay(400);
  Serial.println();
  Serial.println(F("=== Oculos IA - teste de camera (OV2640 na ESP32-S3) ==="));
  Serial.printf("PSRAM: %u bytes | heap livre: %u\n", (unsigned)ESP.getPsramSize(),
                (unsigned)ESP.getFreeHeap());

  camera_config_t cfg = {};
  cfg.ledc_channel = LEDC_CHANNEL_0;
  cfg.ledc_timer = LEDC_TIMER_0;
  cfg.pin_pwdn = CAM_PIN_PWDN;
  cfg.pin_reset = CAM_PIN_RESET;
  cfg.pin_xclk = CAM_PIN_XCLK;
  cfg.pin_sccb_sda = CAM_PIN_SIOD;
  cfg.pin_sccb_scl = CAM_PIN_SIOC;
  cfg.pin_d7 = CAM_PIN_D7;
  cfg.pin_d6 = CAM_PIN_D6;
  cfg.pin_d5 = CAM_PIN_D5;
  cfg.pin_d4 = CAM_PIN_D4;
  cfg.pin_d3 = CAM_PIN_D3;
  cfg.pin_d2 = CAM_PIN_D2;
  cfg.pin_d1 = CAM_PIN_D1;
  cfg.pin_d0 = CAM_PIN_D0;
  cfg.pin_vsync = CAM_PIN_VSYNC;
  cfg.pin_href = CAM_PIN_HREF;
  cfg.pin_pclk = CAM_PIN_PCLK;
  cfg.xclk_freq_hz = 20000000;
  cfg.pixel_format = PIXFORMAT_JPEG;
  cfg.frame_size = g_size;
  cfg.jpeg_quality = g_quality;
  cfg.fb_count = 2;
  cfg.fb_location = CAMERA_FB_IN_PSRAM;
  cfg.grab_mode = CAMERA_GRAB_LATEST;
  cfg.sccb_i2c_port = -1;

  esp_err_t err = esp_camera_init(&cfg);
  if (err != ESP_OK) {
    Serial.printf("CAM_INIT_FAIL 0x%x\n", (unsigned)err);
    return;
  }
  printSensorInfo();
}

static void captureAndSend() {
  uint32_t t0 = millis();
  camera_fb_t *fb = esp_camera_fb_get();
  if (!fb) {
    Serial.println(F("CAP_FAIL fb=null"));
    return;
  }
  Serial.printf("IMG_BEGIN %u %dx%d fmt=%d grab_ms=%lu\n", (unsigned)fb->len, (int)fb->width,
                (int)fb->height, (int)fb->format, (unsigned long)(millis() - t0));
  Serial.write(fb->buf, fb->len);
  Serial.printf("\nIMG_END %u\n", (unsigned)fb->len);
  esp_camera_fb_return(fb);
}

void loop() {
  while (Serial.available() > 0) {
    int c = Serial.read();
    if (c == 'c') {
      captureAndSend();
    } else if (c == 'r' || c == 's' || c == 'q') {
      sensor_t *s = esp_camera_sensor_get();
      if (!s) continue;
      if (c == 'r') { s->set_framesize(s, FRAMESIZE_VGA); g_size = FRAMESIZE_VGA; }
      if (c == 's') { s->set_framesize(s, FRAMESIZE_SVGA); g_size = FRAMESIZE_SVGA; }
      if (c == 'q') { g_quality = 8; s->set_quality(s, g_quality); }
      Serial.printf("OK size=%d quality=%d\n", (int)g_size, g_quality);
    }
  }
  delay(5);
}
