// Teste de host da lógica pura (sem ESP32). Compile com clang++/g++.
#include <cmath>
#include <cstdio>
#include <cstdlib>

#include "alert_logic.h"

static int g_checks = 0;
static int g_failures = 0;

#define CHECK(cond)                                                           \
  do {                                                                        \
    ++g_checks;                                                               \
    if (!(cond)) {                                                            \
      ++g_failures;                                                           \
      std::printf("FALHA %s:%d: %s\n", __FILE__, __LINE__, #cond);            \
    }                                                                         \
  } while (0)

#define CHECK_NEAR(actual, expected, tol)                                     \
  do {                                                                        \
    ++g_checks;                                                               \
    const double a_ = (actual);                                               \
    const double e_ = (expected);                                             \
    if (std::fabs(a_ - e_) > (tol)) {                                         \
      ++g_failures;                                                           \
      std::printf("FALHA %s:%d: %s = %.4f, esperado %.4f (+-%.4f)\n",         \
                  __FILE__, __LINE__, #actual, a_, e_, (double)(tol));        \
    }                                                                         \
  } while (0)

static void testEchoConversion() {
  // 343,42 m/s a 20 °C; 5800 us de eco = ida e volta de ~99,59 cm.
  CHECK_NEAR(echoUsToCm(5800, 20.0f), 99.59f, 0.02f);
  CHECK_NEAR(echoUsToCm(5800), 99.59f, 0.02f);
  CHECK_NEAR(echoUsToCm(3500, 0.0f), 57.98f, 0.02f);   // 331,3 m/s
  CHECK_NEAR(echoUsToCm(23300, 20.0f), 400.1f, 0.2f);  // limite do alcance
  CHECK(echoUsToCm(0) == -1.0f);
}

static void testMedian3() {
  CHECK(median3(1, 2, 3) == 2);
  CHECK(median3(3, 2, 1) == 2);
  CHECK(median3(2, 1, 3) == 2);
  CHECK(median3(2, 3, 1) == 2);
  CHECK(median3(1, 3, 2) == 2);
  CHECK(median3(3, 1, 2) == 2);
  CHECK(median3(5, 5, 1) == 5);
  CHECK(median3(100, 100, 100) == 100);
  CHECK(median3(100, 1, 100) == 100);
}

static void testClearBoundaries() {
  AlertLogic l;
  CHECK(l.zone() == ZONE_CLEAR);
  CHECK(l.update(400.0f) == ZONE_CLEAR);
  CHECK(l.update(165.0f) == ZONE_CLEAR);
  CHECK(l.update(160.0f) == ZONE_CLEAR);
  CHECK(l.update(150.1f) == ZONE_CLEAR);
  CHECK(l.update(150.0f) == ZONE_WARN);
  CHECK(l.update(60.1f) == ZONE_WARN);
  CHECK(l.update(60.0f) == ZONE_STOP);
  CHECK(l.update(0.5f) == ZONE_STOP);  // colado no sensor também é PARE
}

static void testWarnHysteresis() {
  AlertLogic l;
  CHECK(l.update(120.0f) == ZONE_WARN);
  CHECK(l.update(160.0f) == ZONE_WARN);  // ainda não passou de 165
  CHECK(l.update(165.0f) == ZONE_WARN);
  CHECK(l.update(165.1f) == ZONE_CLEAR);
  CHECK(l.update(150.0f) == ZONE_WARN);
  CHECK(l.update(60.0f) == ZONE_STOP);
  CHECK(l.update(100.0f) == ZONE_WARN);
}

static void testStopHysteresis() {
  AlertLogic l;
  CHECK(l.update(45.0f) == ZONE_STOP);
  CHECK(l.update(71.9f) == ZONE_STOP);
  CHECK(l.update(72.0f) == ZONE_STOP);
  CHECK(l.update(72.1f) == ZONE_WARN);
  CHECK(l.update(160.0f) == ZONE_WARN);  // continua AVISO até 165
  CHECK(l.update(166.0f) == ZONE_CLEAR);

  // Salto direto de PARE para longe.
  CHECK(l.update(50.0f) == ZONE_STOP);
  CHECK(l.update(160.0f) == ZONE_WARN);
  CHECK(l.update(166.0f) == ZONE_CLEAR);

  // PARE pode ir direto para LIVRE se o obstáculo sumir.
  CHECK(l.update(55.0f) == ZONE_STOP);
  CHECK(l.update(-1.0f) == ZONE_CLEAR);
}

static void testInvalidReadingsAreFar() {
  AlertLogic l;
  CHECK(l.update(50.0f) == ZONE_STOP);
  CHECK(l.update(401.0f) == ZONE_CLEAR);
  CHECK(l.update(50.0f) == ZONE_STOP);
  CHECK(l.update(0.0f) == ZONE_CLEAR);
  CHECK(l.update(50.0f) == ZONE_STOP);
  CHECK(l.update(NAN) == ZONE_CLEAR);
  CHECK(l.update(-50.0f) == ZONE_CLEAR);
  CHECK(l.update(INFINITY) == ZONE_CLEAR);
  CHECK(l.update(5000.0f) == ZONE_CLEAR);
}

static void testApproachSequence() {
  struct Step {
    float cm;
    AlertZone expected;
  };
  const Step steps[] = {
      {300, ZONE_CLEAR}, {200, ZONE_CLEAR}, {160, ZONE_CLEAR},
      {150, ZONE_WARN},  {120, ZONE_WARN},  {90, ZONE_WARN},
      {61, ZONE_WARN},   {60, ZONE_STOP},   {50, ZONE_STOP},
      {55, ZONE_STOP},   {70, ZONE_STOP},   {72, ZONE_STOP},
      {73, ZONE_WARN},   {100, ZONE_WARN},  {150, ZONE_WARN},
      {160, ZONE_WARN},  {165, ZONE_WARN},  {166, ZONE_CLEAR},
  };
  AlertLogic l;
  for (const Step& s : steps) {
    const AlertZone got = l.update(s.cm);
    ++g_checks;
    if (got != s.expected) {
      ++g_failures;
      std::printf("FALHA sequencia: %.1f cm -> zona %d, esperado %d\n", s.cm,
                  static_cast<int>(got), static_cast<int>(s.expected));
    }
  }
}

static void testJitterDoesNotChatter() {
  // Obstáculo parado a ~120 cm com ruído de +-15 cm: não pode piscar PARE.
  AlertLogic l;
  bool everStop = false;
  for (int i = 0; i < 200; ++i) {
    const float cm = 120.0f + ((i % 2 == 0) ? 15.0f : -15.0f);
    if (l.update(cm) == ZONE_STOP) everStop = true;
  }
  CHECK(!everStop);

  // Parado a ~155 cm: uma leitura em 148 não pode virar ciclo de AVISO.
  AlertLogic l2;
  CHECK(l2.update(156.0f) == ZONE_CLEAR);
  CHECK(l2.update(149.0f) == ZONE_WARN);
  CHECK(l2.update(156.0f) == ZONE_WARN);  // histerese segura
  CHECK(l2.update(160.0f) == ZONE_WARN);
  CHECK(l2.update(170.0f) == ZONE_CLEAR);
  CHECK(l2.update(160.0f) == ZONE_CLEAR);
}

static void testCustomConfig() {
  AlertConfig cfg = {30.0f, 40.0f, 100.0f, 120.0f, 300.0f};
  AlertLogic l(cfg);
  CHECK(l.update(110.0f) == ZONE_CLEAR);  // >100
  CHECK(l.update(90.0f) == ZONE_WARN);
  CHECK(l.update(30.0f) == ZONE_STOP);
  CHECK(l.update(45.0f) == ZONE_WARN);
  CHECK(l.update(130.0f) == ZONE_CLEAR);
  CHECK(l.update(310.0f) == ZONE_CLEAR);  // acima de maxValid
  CHECK(l.config().warnExitCm == 120.0f);
}

int main() {
  testEchoConversion();
  testMedian3();
  testClearBoundaries();
  testWarnHysteresis();
  testStopHysteresis();
  testInvalidReadingsAreFar();
  testApproachSequence();
  testJitterDoesNotChatter();
  testCustomConfig();
  if (g_failures == 0) {
    std::printf("OK: %d verificacoes, 0 falhas\n", g_checks);
    return EXIT_SUCCESS;
  }
  std::printf("FALHOU: %d de %d verificacoes\n", g_failures, g_checks);
  return EXIT_FAILURE;
}
