#include "Motion.h"

#include <Arduino.h>

#include "Config.h"

// Stepper (28BYJ-48 + ULN2003) motion, homing and limit switches.
// Ported unchanged from the original dual-core sketch: begin() is the old setup1() and
// service() is the old loop1(). Both run on core 1; the request/take functions at the
// bottom are called from core 0 and communicate through the volatile flags below.

namespace motion {

namespace {

// Half-step sequence (8 steps)
constexpr int STEP_COUNT = 8;
constexpr byte HALF_STEPS[8][4] = {
  {1, 0, 0, 0},
  {1, 1, 0, 0},
  {0, 1, 0, 0},
  {0, 1, 1, 0},
  {0, 0, 1, 0},
  {0, 0, 1, 1},
  {0, 0, 0, 1},
  {1, 0, 0, 1}
};

// Motion & homing settings
constexpr long STEPS_PER_90_DEG = 1024;
// ~15 deg preventive offset from Switch A (-15 deg) to operational 0 deg:
// round(1024 * 15 / 90) = 171 half-steps
constexpr long HOME_OFFSET_STEPS = 171;
constexpr long MAX_HOME_STEPS = 1600;      // Safety budget before HOME_TIMEOUT
constexpr int HOME_STEP_DELAY_US = 8333;   // ~120 Hz slow homing speed
constexpr unsigned long DEBOUNCE_MS = 15;


enum class MotionMode : uint8_t {
  NONE = 0,
  RELATIVE_MOVE,
  HOMING
};

// [LED] Animation types. Declared here, before any function, so the Arduino

volatile MotionMode activeMode = MotionMode::NONE;
volatile long queuedSteps = 0;
volatile bool motionBusy = false;
volatile bool stopRequested = false;
volatile bool motionFinishedEvent = false;
volatile bool homingSucceededEvent = false;
volatile bool hasMotionError = false;
const char* motionErrorCode = nullptr;

volatile long currentYawSteps = 0;
volatile bool isHomed = false;
int currentYawDeg = 0;

// Debounced switch states (true = pressed / open on NC switch)
bool swAPressed = false;
bool swBPressed = false;
bool lastRawSwA = false;
bool lastRawSwB = false;
unsigned long lastDebounceTimeA = 0;
unsigned long lastDebounceTimeB = 0;

// NC microswitch with internal pull-up:
// Closed to GND -> LOW (inactive). Open (triggered or broken wire) -> HIGH (active).
inline bool readSwitchRawActive(int pin) {
  return digitalRead(pin) == HIGH;
}

inline void setMotionError(const char* code) {
  motionErrorCode = code;
  hasMotionError = true;
}

void releaseStepperCoils() {
  digitalWrite(PIN_IN1, LOW);
  digitalWrite(PIN_IN2, LOW);
  digitalWrite(PIN_IN3, LOW);
  digitalWrite(PIN_IN4, LOW);
}

void stepMotorOnce(int direction, int& stepPattern, int delayUs) {
  stepPattern = (stepPattern + direction + STEP_COUNT) % STEP_COUNT;
  digitalWrite(PIN_IN1, HALF_STEPS[stepPattern][0]);
  digitalWrite(PIN_IN2, HALF_STEPS[stepPattern][1]);
  digitalWrite(PIN_IN3, HALF_STEPS[stepPattern][2]);
  digitalWrite(PIN_IN4, HALF_STEPS[stepPattern][3]);
  delayMicroseconds(delayUs);
}

void updateSwitches() {
  unsigned long now = millis();

  bool rawA = readSwitchRawActive(PIN_SW_A);
  if (rawA != lastRawSwA) {
    lastDebounceTimeA = now;
    lastRawSwA = rawA;
  }
  if ((now - lastDebounceTimeA) >= DEBOUNCE_MS) {
    swAPressed = rawA;
  }

  if (!USE_SW_B) {
    swBPressed = false;
    lastRawSwB = false;
    return;
  }

  bool rawB = readSwitchRawActive(PIN_SW_B);
  if (rawB != lastRawSwB) {
    lastDebounceTimeB = now;
    lastRawSwB = rawB;
  }
  if ((now - lastDebounceTimeB) >= DEBOUNCE_MS) {
    swBPressed = rawB;
  }
}

}  // namespace

// ==========================================================================
// CORE 1 (unchanged logic)
// ==========================================================================
void begin() {
  pinMode(PIN_IN1, OUTPUT);
  pinMode(PIN_IN2, OUTPUT);
  pinMode(PIN_IN3, OUTPUT);
  pinMode(PIN_IN4, OUTPUT);
  releaseStepperCoils();

  pinMode(PIN_SW_A, INPUT_PULLUP);
  pinMode(PIN_SW_B, INPUT_PULLUP);

  bool initA = readSwitchRawActive(PIN_SW_A);
  bool initB = USE_SW_B ? readSwitchRawActive(PIN_SW_B) : false;
  swAPressed = initA;
  swBPressed = initB;
  lastRawSwA = initA;
  lastRawSwB = initB;
}

void service() {
  updateSwitches();

  if (activeMode != MotionMode::NONE && !motionBusy) {
    motionBusy = true;
    stopRequested = false;
    hasMotionError = false;
    motionErrorCode = nullptr;
    homingSucceededEvent = false;

    MotionMode mode = activeMode;
    long steps = queuedSteps;
    queuedSteps = 0;

    int stepPattern = 0;

    if (mode == MotionMode::HOMING) {
      isHomed = false;
      long stepsTaken = 0;

      if (USE_SW_B && swAPressed && swBPressed) {
        setMotionError("LIMIT_BOTH");
      } else {
        // Step toward preventive Switch A (-15 deg side)
        while (!swAPressed && stepsTaken < MAX_HOME_STEPS) {
          updateSwitches();

          if (stopRequested) {
            break;
          }

          if (USE_SW_B && swAPressed && swBPressed) {
            setMotionError("LIMIT_BOTH");
            break;
          }

          stepMotorOnce(-1, stepPattern, HOME_STEP_DELAY_US);
          stepsTaken++;
        }

        updateSwitches();

        if (!stopRequested && !hasMotionError) {
          if (USE_SW_B && swAPressed && swBPressed) {
            setMotionError("LIMIT_BOTH");
          } else if (!swAPressed) {
            setMotionError("HOME_TIMEOUT");
          } else {
            // Move forward by home_offset to reach operational 0 deg
            for (long k = 0; k < HOME_OFFSET_STEPS; k++) {
              updateSwitches();
              if (stopRequested) {
                break;
              }
              if (USE_SW_B && swAPressed && swBPressed) {
                setMotionError("LIMIT_BOTH");
                break;
              }
              stepMotorOnce(+1, stepPattern, HOME_STEP_DELAY_US);
            }

            updateSwitches();

            if (!stopRequested && !hasMotionError) {
              if (swAPressed) {
                // Switch A stayed active after moving home_offset steps
                setMotionError("HOME_OFFSET_CLEAR_ERR");
              } else {
                currentYawSteps = 0;
                currentYawDeg = 0;
                isHomed = true;
                homingSucceededEvent = true;
              }
            }
          }
        }
      }
    } else if (mode == MotionMode::RELATIVE_MOVE) {
      int direction = (steps > 0) ? 1 : -1;
      long absSteps = labs(steps);

      for (long i = 0; i < absSteps; i++) {
        updateSwitches();

        if (stopRequested) {
          isHomed = false;
          break;
        }

        if (USE_SW_B && swAPressed && swBPressed) {
          setMotionError("LIMIT_BOTH");
          isHomed = false;
          break;
        }

        // Switch A sits at a preventive margin (-15 deg), so normal moves
        // should not hit it once homed.
        if (swAPressed) {
          setMotionError("LIMIT_UNEXPECTED");
          isHomed = false;
          break;
        }

        // Prevent over-travel past Switch B when moving toward 90 deg
        if (USE_SW_B && direction > 0 && swBPressed) {
          currentYawSteps = STEPS_PER_90_DEG;
          break;
        }

        int delayUs = 2500; // ~400 Hz cruise rate
        if (i < 100) {
          delayUs = map(i, 0, 100, 8000, 2500);
        } else if ((absSteps - i) < 100) {
          delayUs = map(absSteps - i, 0, 100, 2500, 8000);
        }

        stepMotorOnce(direction, stepPattern, delayUs);
        currentYawSteps += direction;
      }

      if (!stopRequested && !hasMotionError) {
        currentYawDeg = (currentYawSteps >= STEPS_PER_90_DEG / 2) ? 90 : 0;
        motionFinishedEvent = true;
      }
    }

    releaseStepperCoils();
    activeMode = MotionMode::NONE;
    stopRequested = false;
    motionBusy = false;
  }

  delay(1);
}

// ==========================================================================
// CORE 0 API
// ==========================================================================
bool busy() { return motionBusy || activeMode != MotionMode::NONE; }
bool homed() { return isHomed; }
int yawDeg() { return currentYawDeg; }
bool switchA() { return swAPressed; }
bool switchB() { return swBPressed; }
bool hasError() { return hasMotionError; }
bool isHoming() { return activeMode == MotionMode::HOMING; }

bool requestHome() {
  if (busy()) return false;
  hasMotionError = false;
  motionErrorCode = nullptr;
  queuedSteps = 0;
  activeMode = MotionMode::HOMING;
  return true;
}

YawResult requestYaw(int targetYaw) {
  if (busy()) return YawResult::Busy;
  if (!isHomed) return YawResult::NotHomed;
  if (targetYaw != 0 && targetYaw != 90) return YawResult::BadArg;

  long targetSteps = (targetYaw == 90) ? STEPS_PER_90_DEG : 0;
  long deltaSteps = targetSteps - currentYawSteps;
  if (deltaSteps == 0) {
    currentYawDeg = targetYaw;
    return YawResult::AlreadyThere;
  }
  queuedSteps = deltaSteps;
  activeMode = MotionMode::RELATIVE_MOVE;
  return YawResult::Started;
}

void stop() {
  stopRequested = true;
  queuedSteps = 0;
  releaseStepperCoils();
}

bool takeHomedEvent() {
  if (!homingSucceededEvent) return false;
  homingSucceededEvent = false;
  return true;
}

bool takeFinishedEvent() {
  if (!motionFinishedEvent) return false;
  motionFinishedEvent = false;
  return true;
}

bool takeError(const char*& code) {
  if (!hasMotionError) return false;
  code = motionErrorCode;
  hasMotionError = false;
  return true;
}

}  // namespace motion
