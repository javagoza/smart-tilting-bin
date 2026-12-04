// TiltieServo example: sweeps the tilt servo between -45 and +45 degrees without delay().
// The settled callback fires when the servo has had time to reach each target.
#include <TiltieServo.h>

tiltie::TiltServo tilt;
const int16_t kTargets[] = {-45, -20, 0, 20, 45, 20, 0, -20};
size_t targetIndex = 0;

static void onSettled(int16_t reached, void*) {
  Serial.printf("reached %d deg\n", (int)reached);
  targetIndex = (targetIndex + 1) % (sizeof(kTargets) / sizeof(kTargets[0]));
  tilt.moveTo(kTargets[targetIndex]);
}

void setup() {
  Serial.begin(115200);

  tiltie::TiltServoConfig config;        // defaults: -45..45 deg mapped to servo 45..135 deg
  config.pin = 6;
  config.settleMs = 400;
  tilt.begin(config, 0);
  tilt.onSettled(onSettled);
  tilt.moveTo(kTargets[0]);
}

void loop() {
  tilt.update();                         // fires the callback when a move has settled
}
