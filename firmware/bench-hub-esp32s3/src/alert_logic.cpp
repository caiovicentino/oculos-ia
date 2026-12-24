#include "alert_logic.h"

AlertZone AlertLogic::update(float distanceCm) {
  // Timeout, zero, negativo ou NaN: nada no alcance.
  if (!(distanceCm > 0.0f) || distanceCm > cfg_.maxValidCm) {
    distanceCm = 1.0e9f;
  }

  switch (zone_) {
    case ZONE_CLEAR:
      if (distanceCm <= cfg_.stopEnterCm) {
        zone_ = ZONE_STOP;
      } else if (distanceCm <= cfg_.warnEnterCm) {
        zone_ = ZONE_WARN;
      }
      break;

    case ZONE_WARN:
      if (distanceCm <= cfg_.stopEnterCm) {
        zone_ = ZONE_STOP;
      } else if (distanceCm > cfg_.warnExitCm) {
        zone_ = ZONE_CLEAR;
      }
      break;

    case ZONE_STOP:
      if (distanceCm > cfg_.warnExitCm) {
        zone_ = ZONE_CLEAR;
      } else if (distanceCm > cfg_.stopExitCm) {
        zone_ = ZONE_WARN;
      }
      break;
  }
  return zone_;
}

float echoUsToCm(uint32_t echoUs, float tempC) {
  if (echoUs == 0) return -1.0f;
  const float speedCmPerUs = (331.3f + 0.606f * tempC) * 100.0f * 1.0e-6f;
  return static_cast<float>(echoUs) * speedCmPerUs * 0.5f;
}

float median3(float a, float b, float c) {
  if (a > b) {
    const float t = a;
    a = b;
    b = t;
  }
  if (b > c) {
    const float t = b;
    b = c;
    c = t;
  }
  if (a > b) {
    const float t = a;
    a = b;
    b = t;
  }
  return b;
}
