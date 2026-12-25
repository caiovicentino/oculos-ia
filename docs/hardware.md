# Hardware: peças, pinagem e montagem

**Português** · [English](en/hardware.md)

Este documento descreve o protótipo de bancada usado no desenvolvimento (dezembro de 2026). É um ponto de partida — adapte a pinagem se a sua placa for diferente.

## Lista de peças (BOM)

| Peça | Uso | Observações |
|---|---|---|
| ESP32-S3 WROOM CAM (clone N16R8 / Freenove-like), 16 MB flash, 8 MB PSRAM octal | Cérebro do protótipo (sensor + câmera + USB) | Duas USB-C (nativa "USB" e "TTL"), botões BOOT e RST/EN, LED onboard em IO2. A unidade usada inicializa a câmera com a configuração OV2640 e se identifica no boot como **OV5640** (`pid 0x5640`, 5 MP). |
| HC-SR04 | Sensor ultrassônico de distância | 5 V; nominal 2–400 cm; cone ~15°; pinos Vcc, Trig, Echo, GND. **Não** tolera 5 V no GPIO do ESP32: o Echo precisa de divisor. |
| 3 resistores de 1 kΩ (ou 1 kΩ + 2 kΩ) | Divisor do Echo | Eco → 1 kΩ → nó (GPIO) ; nó → 2 kΩ → GND. Com 1 kΩ e 2 kΩ: 5 V → ~3,3 V no GPIO. Resistores de 10 Ω **não** servem. |
| Jumpers, fios, solda ou conectores, isolamento | Montagem | Fios curtos e firmes; veja "Ruído e crosstalk". |
| Armação de óculos (laranja) | Estrutura | Suporte impresso em 3D é trabalho futuro. |
| ESP32 DevKit clássico (NodeMCU ESP-32S, 38 pinos) | Fase 0 (só sensor + voz offline) | Alternativa mais simples, sem câmera. |
| MAX98357A (amplificador I2S, ~3 W) | Voz embarcada da Fase 0 | **Ainda não montado** no protótipo. |
| Alto-falante oval passivo (conector JST 2 pinos) | Saída de voz | Impedância/potência não confirmadas na unidade; conferir no verso. Não tocar direto no GPIO. |
| MAX9814 (pré-amplificador de microfone electret com AGC) | Microfone nos óculos (futuro) | Vdd 2,7–5,5 V (usar 3,3 V); saída com offset de 1,25 V. Guardado para a Fase 1/vestível. |
| Bateria / power bank | Mobilidade | Ainda não definida. O protótipo fica ligado por USB ao computador. |

> O ESP32-S3 tem rádio **BLE**, não A2DP: não toca caixa Bluetooth diretamente. Para voz embarcada o caminho é MAX98357A + alto-falante (ou um módulo decodificador Bluetooth separado). No protótipo atual o som sai do alto-falante do computador ou do celular na página `/phone`.

## Pinagem — ESP32-S3 WROOM CAM (firmware de bancada)

| Sinal | ESP32-S3 | Observação |
|---|---|---|
| HC-SR04 Vcc | 5 V | Massa comum com a placa |
| HC-SR04 GND | GND | |
| HC-SR04 Trig | GPIO 21 | Pulsos de 10 µs; 3,3 V bastam para disparar |
| HC-SR04 Echo | **divisor**: Echo → 1 kΩ → nó → GPIO 47; nó → 2 kΩ → GND | Echo sai em 5 V; o divisor leva a ~3,3 V |
| LED de estado | GPIO 2 (LED onboard, "IO2") | Pisca em FALHA |
| Câmera OV2640/OV5640 (conector FFC da placa) | XCLK 15, SIOD 4, SIOC 5, D0..D7 = 11, 9, 8, 10, 12, 18, 17, 16, VSYNC 6, HREF 7, PCLK 13; sem PWDN/RESET | Pinagem dos clones N16R8/Freenove; usa PSRAM octal (8 MB) |

Esses pinos (21, 47, 2) ficam livres de câmera e da PSRAM octal nessa placa. Conferir com o multímetro, tudo desligado: Echo→GPIO47 = 1 kΩ; GPIO47→GND = 2 kΩ; Echo→GND = 3 kΩ.

## Pinagem — Fase 0 (ESP32 DevKit clássico, 30/38 pinos)

| Sinal | ESP32 | Observação |
|---|---|---|
| HC-SR04 Vcc | 5 V (VIN/5V) | Massa comum |
| HC-SR04 GND | GND | |
| HC-SR04 Trig | GPIO 5 | |
| HC-SR04 Echo | GPIO 18 via divisor 1 kΩ + 2 kΩ para GND | Mesma regra do S3 |
| LED | GPIO 2 (onboard) | |
| MAX98357A VIN / GND | 5 V / GND | **Não montado no protótipo** |
| MAX98357A BCLK / LRC / DIN | GPIO 26 / 25 / 22 | I2S |
| MAX98357A saída | Alto-falante | Conferir polaridade |

A pinagem do ESP32-S3 pode ser sobrescrita nos `build_flags` do `platformio.ini` (`PIN_TRIG`, `PIN_ECHO`, `PIN_LED`).

## Zonas de alerta

| Zona | Distância | Comportamento |
|---|---|---|
| LIVRE | > ~1,50 m (até 165 cm para sair) | Silêncio |
| AVISO | ~0,60–1,50 m | Aviso falado uma vez; não repete para o mesmo obstáculo parado |
| PARE | ≤ ~0,60 m (entra em 60, sai em 72 cm) | Aviso urgente; repete enquanto durar |
| FALHA | ruído curto dominante | "Atenção! Sensor sem leitura. Cuidado." |

Histerese: entra em PARE abaixo de 60 cm e só sai acima de 72 cm; entra em AVISO abaixo de 150 cm e só sai acima de 165 cm. Acima de 400 cm ou sem eco conta como "nada no alcance". A lógica está em `alert_logic.h/.cpp` e é testada no host (`firmware/fase0-esp32/test/`).

## Ruído e crosstalk do HC-SR04 (importante na montagem na cabeça)

Quando os fios do Trig e do Echo ficam juntos e a placa se mexe, o pulso do Trig acopla no Echo e gera ecos falsos de ~0–0,3 cm — o sensor "vê" um obstáculo colado e dispara PARE falso. O que já está feito no software:

- **Firmware de bancada:** descarta ecos < 150 µs (~2,6 cm); se ruído curto dominar 8 de 20 amostras (~1,2 s) entra em FALHA (LED pisca, fala e só volta com a janela limpa); timeout sem eco continua sendo LIVRE.
- **Hub:** ignora EVENT/TEL de PARE com < 3 cm (sem foto, sem fala, sem trigger).

O que ajuda no hardware:

- separar o fio do Trig do feixe do divisor do Echo (ou torcer Trig com GND);
- encurtar os fios e fixá-los (fita, cola quente) para não mexerem ao andar;
- **100 µF** entre 5 V e GND perto do HC-SR04 e **100 nF** entre o nó do divisor (GPIO47) e GND;
- manter a frente dos dois transdutores livre e o sensor firme apontando para a frente.

## Câmera: montagem e imagem

- No protótipo a câmera ficou montada **de cabeça para baixo** na armação: o hub gira **180°** (`hflip,vflip`) e aplica realce leve (`eq=gamma=1.45:contrast=1.08:brightness=0.02:saturation=0.65`) em todo JPEG por padrão (`--rotate`, `--no-enhance` mudam isso).
- A OV5640 em luz baixa entrega imagem escura/arroxeada; o realce ajuda mas não faz mágica — luz na cena importa.
- Na montagem atual a câmera ficou ~90° fora do eixo do sonar; o alinhamento físico (câmera olhando para onde o sonar aponta, para cima) é pendência conhecida.
- O campo de visão é bem mais largo que o cone do sonar (~15°): a descrição da foto pode incluir coisas que o sonar não "vê" e vice-versa.

## Gravação dos firmwares

### ESP32-S3 (USB nativo)

A porta nativa não reinicia sozinha pelo DTR/RTS em algumas placas; se o `esptool`/PlatformIO não conectar ("Failed to connect / No serial data received"), entre em modo download à mão:

1. segure **BOOT**;
2. aperte e solte **RST**;
3. solte **BOOT**;
4. grave (PlatformIO `-t upload` ou `esptool.py --chip esp32s3 write_flash 0x0 <bin>`) e reinicie.

No macOS a porta aparece como `/dev/cu.usbmodem*`; no Linux, `/dev/ttyACM*`. O monitor serial é 115200 baud.

### ESP32 clássico (Fase 0)

`pio run -e esp32dev_sensor -t upload` (só sensor, sem áudio) ou `pio run -e esp32dev -t upload` (com voz I2S). O monitor é `pio device monitor -b 115200`.

## Notas de energia e segurança

- O HC-SR04 e o amplificador pedem 5 V; o ESP32 fornece 5 V no pino VIN/5V quando alimentado por USB. A massa é comum.
- Nunca ligue o Echo (5 V) direto num GPIO de 3,3 V — use o divisor.
- Fios esgarçados, emendas expostas e conectores soltos são risco de curto: isole antes de energizar.
- O protótipo não é à prova d'água nem de impacto; não é dispositivo médico.
