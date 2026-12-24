// Lógica pura da Fase 0: sem Arduino, sem hardware. Testada no host.
#pragma once
#include <stdint.h>

enum AlertZone : uint8_t {
  ZONE_CLEAR = 0,  // livre: silêncio
  ZONE_WARN = 1,   // aviso: obstáculo entre ~60 e ~150 cm
  ZONE_STOP = 2,   // pare: obstáculo a ~60 cm ou menos
};

struct AlertConfig {
  float stopEnterCm;  // entra em PARE abaixo disto
  float stopExitCm;   // sai de PARE acima disto (histerese)
  float warnEnterCm;  // entra em AVISO abaixo disto
  float warnExitCm;   // sai de AVISO acima disto (histerese)
  float maxValidCm;   // acima disto a leitura é tratada como "nada no alcance"
};

// Zonas do projeto: acima de 1,5 m silêncio; 0,6–1,5 m aviso; até 0,6 m pare.
// Histerese evita piscar entre zonas quando a distância oscila perto do limiar.
constexpr AlertConfig kDefaultAlertConfig = {60.0f, 72.0f, 150.0f, 165.0f, 400.0f};

class AlertLogic {
 public:
  explicit AlertLogic(const AlertConfig& cfg = kDefaultAlertConfig)
      : cfg_(cfg), zone_(ZONE_CLEAR) {}

  // Recebe uma distância em cm. Leitura inválida (<= 0, NaN ou acima de
  // maxValidCm) significa "nada dentro do alcance" e conta como muito longe.
  // Devolve a zona atual.
  AlertZone update(float distanceCm);

  AlertZone zone() const { return zone_; }
  const AlertConfig& config() const { return cfg_; }

 private:
  AlertConfig cfg_;
  AlertZone zone_;
};

// Converte a largura do pulso de Echo (µs) em cm. 0 (timeout) devolve -1.
// Velocidade do som: 331,3 + 0,606 * temperatura (°C) m/s.
float echoUsToCm(uint32_t echoUs, float tempC = 20.0f);

// Mediana de três valores (rejeita um pico isolado).
float median3(float a, float b, float c);
