// TiltieAccel example: measures the sensor noise at rest and suggests a trigger threshold.
// Keep the bin still (motors off) while it runs. Wiring: SPI0 on GP16..GP19, INT1 on GP20.
#include <SPI.h>
#include <TiltieAccel.h>

constexpr uint8_t PIN_MISO = 16, PIN_CS = 17, PIN_SCK = 18, PIN_MOSI = 19, PIN_INT1 = 20;

tiltie::ADXL372 accel(SPI, PIN_CS, PIN_INT1);
tiltie::ImpactRecorder recorder(accel, 6400.0f, tiltie::ADXL372::kGPerLsb);

void setup() {
  Serial.begin(115200);
  while (!Serial && millis() < 3000) {}

  SPI.setRX(PIN_MISO);
  SPI.setTX(PIN_MOSI);
  SPI.setSCK(PIN_SCK);
  SPI.begin();

  if (!accel.begin()) {
    const uint8_t* id = accel.ids();
    Serial.printf("ADXL372 not found (ids %02X %02X %02X)\n", id[0], id[1], id[2]);
    return;
  }
  Serial.println("ADXL372 ready, measuring 1 s of noise...");
}

void loop() {
  tiltie::NoiseStats ns;
  if (recorder.measureNoise(1000, ns)) {
    Serial.printf("mean g: %.2f %.2f %.2f | rms g: %.2f %.2f %.2f | magnitude rms %.2f g -> suggested threshold %.1f g\n",
                  (double)ns.meanG[0], (double)ns.meanG[1], (double)ns.meanG[2], (double)ns.rmsG[0],
                  (double)ns.rmsG[1], (double)ns.rmsG[2], (double)ns.magnitudeRmsG,
                  (double)ns.suggestedThresholdG);
  } else {
    Serial.println("no samples (check wiring / INT1)");
  }
  delay(1000);
}
