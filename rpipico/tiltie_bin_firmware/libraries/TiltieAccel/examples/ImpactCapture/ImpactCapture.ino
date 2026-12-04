// TiltieAccel example: arm the recorder, print the features of every impact and dump its trace.
// Drop something on the sensor's mounting plate. The recorder re-arms 3 s after each impact.
#include <SPI.h>
#include <TiltieAccel.h>

constexpr uint8_t PIN_MISO = 16, PIN_CS = 17, PIN_SCK = 18, PIN_MOSI = 19, PIN_INT1 = 20;

tiltie::ADXL372 accel(SPI, PIN_CS, PIN_INT1);
tiltie::ImpactRecorder recorder(accel, 6400.0f, tiltie::ADXL372::kGPerLsb);

volatile bool impactSeen = false;
uint32_t impactAt = 0;

static void onArmed(void*) { Serial.println("armed: waiting for an impact"); }

static void onImpact(const tiltie::ImpactResult& r, void*) {
  Serial.printf("impact #%u: peak %.1f g, decay %.0f ms, axis %c, ~%.0f Hz, missed %u, disturbed %d\n",
                (unsigned)r.id, (double)r.peakG, (double)r.decayMs, r.dominantAxis,
                (double)r.zeroCrossFreqHz, (unsigned)r.missedSamples, r.disturbed ? 1 : 0);
  impactSeen = true;
  impactAt = millis();
}

void setup() {
  Serial.begin(115200);
  while (!Serial && millis() < 3000) {}

  SPI.setRX(PIN_MISO);
  SPI.setTX(PIN_MOSI);
  SPI.setSCK(PIN_SCK);
  SPI.begin();

  if (!accel.begin()) {
    Serial.println("ADXL372 not found");
    while (true) delay(1000);
  }
  recorder.setThresholdG(2.0f);
  recorder.onArmed(onArmed);
  recorder.onImpact(onImpact);
  recorder.arm();
}

void loop() {
  recorder.update(true);                 // true = nothing else is shaking the sensor

  if (impactSeen && millis() - impactAt > 500) {
    impactSeen = false;
    tiltie::TraceCodec::writeTrace(Serial, recorder);   // header + base64 lines + END
    delay(3000);
    recorder.arm();
  }
}
