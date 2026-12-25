# Firmwares (PlatformIO / Arduino)

**Português** · [English](README.en.md)

Três firmwares contam a evolução do protótipo. Todos usam PlatformIO com o framework Arduino para ESP32 (`platform = espressif32@6.9.0`). Instale o [PlatformIO Core](https://platformio.org/install/cli) e rode os comandos dentro da pasta de cada firmware.

| Pasta | Placa | Ambiente PlatformIO | O que faz |
|---|---|---|---|
| [`fase0-esp32/`](fase0-esp32/) | ESP32 DevKit clássico (ESP-WROOM-32, 38 pinos) | `esp32dev` (sensor + voz I2S) ou `esp32dev_sensor` (só sensor) | **Fase 0 offline:** HC-SR04 → zonas com histerese → LED + avisos de voz pré-gravados via MAX98357A. Funciona sem internet. |
| [`cam-test-esp32s3/`](cam-test-esp32s3/) | ESP32-S3 WROOM CAM (N16R8) | `esp32s3_cam_test` | Teste da câmera: captura JPEG 800×600 sob comando pela USB serial (`tools/camera_shot.py`). |
| [`bench-hub-esp32s3/`](bench-hub-esp32s3/) | ESP32-S3 WROOM CAM (N16R8) | `esp32s3_bench` | **Firmware de bancada:** HC-SR04 + câmera + telemetria (`TEL`) e eventos (`EVENT`) em tempo real pela USB, com filtro de eco curto/crosstalk e FALHA. É o que o `hub/relay.py` lê. |

Pinagem, montagem e dicas de ruído: [`../docs/hardware.md`](../docs/hardware.md). Protocolo serial: [`../docs/arquitetura.md`](../docs/arquitetura.md).

## Compilar, gravar e monitorar

```bash
# Fase 0 (ESP32 clássico)
cd fase0-esp32
pio run -e esp32dev_sensor -t upload      # só sensor (dá para testar o HC-SR04 sem o amplificador)
pio run -e esp32dev -t upload             # com voz I2S (precisa do MAX98357A)
pio device monitor -b 115200

# Câmera (ESP32-S3)
cd ../cam-test-esp32s3
pio run -e esp32s3_cam_test -t upload
python3 tools/camera_shot.py -o foto.jpg  # pede uma foto pela USB (precisa de pyserial)

# Bancada (ESP32-S3) — o firmware usado pelo hub
cd ../bench-hub-esp32s3
pio run -e esp32s3_bench -t upload
pio device monitor -b 115200
```

### Gravação na ESP32-S3 (USB nativo)

Se o upload não conectar ("Failed to connect / No serial data received"), entre em modo download à mão: **segure BOOT → toque e solte RST → solte BOOT** e grave de novo. No macOS a porta é `/dev/cu.usbmodem*`; no Linux, `/dev/ttyACM*`. O monitor serial é 115200 baud. Também é possível gravar com `esptool.py --chip esp32s3 write_flash 0x0 firmware.bin` usando a imagem combinada.

## Protocolo resumido

O firmware de bancada fala por linhas e quadros na serial (USB CDC):

- `TEL ms=<n> zone=<LIVRE|AVISO|PARE|FALHA> med=<cm|-> bruta=<cm|->` a cada ~60 ms;
- `EVENT {"device":"oculos-ia-bench","zone":"PARE","distance_cm":38.2,"raw_cm":38.4,"ms":12345}` quando a zona muda;
- `IMG_BEGIN <n> <w>x<h> fmt=<n> grab_ms=<n>` + `n` bytes de JPEG + `IMG_END <n>` quando o host manda `c`;
- `CAM_OK …`, `GLASSES_READY`, `FAULT …`, `FAULT_RECOVERED …`, `CAP_FAIL …`.

O `cam-test` usa o mesmo quadro `IMG_BEGIN`/`IMG_END` e aceita `c` (captura), `r` (VGA), `s` (SVGA) e `q` (qualidade 8).

## Lógica de zonas (compartilhada)

`alert_logic.h/.cpp` é C++ puro (sem Arduino), usado pela Fase 0 e pela bancada:

- entra em **PARE** abaixo de 60 cm, sai acima de 72 cm;
- entra em **AVISO** abaixo de 150 cm, sai acima de 165 cm;
- acima de 400 cm, leitura ≤ 0 ou sem eco = **LIVRE**;
- `median3` rejeita um pico isolado; `echoUsToCm` converte o pulso do Echo em cm (331,3 + 0,606·T °C).

Testes de host da lógica (não precisam de placa):

```bash
cd fase0-esp32
c++ -std=c++11 -I src test/test_alert_logic.cpp src/alert_logic.cpp -o /tmp/test_alert_logic && /tmp/test_alert_logic
```

## Fase 0: voz offline

`fase0-esp32/src/voice_clips.cpp` (gerado) embute os dois avisos em PCM 16 kHz mono. Para regerar os clipes e o cabeçalho C no macOS (usa `say` + `ffmpeg`):

```bash
cd fase0-esp32
python3 tools/make_voice.py                 # avisos em out/voz/ (WAV + PCM) e src/voice_clips.{h,cpp}
pio run -e esp32dev -t upload
```

O firmware `esp32dev` toca os clipes pelo MAX98357A (I2S: BCLK 26, LRC 25, DIN 22). Sem o amplificador, use `esp32dev_sensor` e acompanhe pelo LED/Serial.
