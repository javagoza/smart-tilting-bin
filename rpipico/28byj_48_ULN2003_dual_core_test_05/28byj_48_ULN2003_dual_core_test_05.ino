#include <Arduino.h>
#include <Servo.h>

// --- PINS ---
// 28BYJ-48 stepper with ULN2003 (GP2 - GP5)
constexpr int PIN_IN1 = 2;
constexpr int PIN_IN2 = 3;
constexpr int PIN_IN3 = 4;
constexpr int PIN_IN4 = 5;

// Tilt servo (GP6)
constexpr int PIN_SERVO = 6;
Servo tiltServo;

// Limit microswitches (GP7 = Switch A / preventive home, GP8 = Switch B / 90 deg)
constexpr int PIN_SW_A = 7;
constexpr int PIN_SW_B = 8;

// Set to true once Switch B is physically wired to GP8
constexpr bool USE_SW_B = false;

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

// --- SHARED STATE ACROSS CORES ---
enum class MotionMode : uint8_t {
  NONE = 0,
  RELATIVE_MOVE,
  HOMING
};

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
int currentTiltDeg = 0;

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

void setTiltAngle(int tiltDeg) {
  if (tiltDeg < -45) tiltDeg = -45;
  if (tiltDeg > 45) tiltDeg = 45;

  int servoAngle = map(tiltDeg, -45, 45, 45, 135);
  tiltServo.write(servoAngle);
  currentTiltDeg = tiltDeg;
}

// ==========================================================================
// CORE 1: REAL-TIME STEPPER & LIMIT SWITCH MONITORING
// ==========================================================================
void setup1() {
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

void loop1() {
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
// CORE 0: PROTOCOL & SERVO CONTROL
// ==========================================================================
void setup() {
  tiltServo.attach(PIN_SERVO, 500, 2400);
  setTiltAngle(0);

  Serial.begin(115200);
  while (!Serial) {
    ;
  }
}

const char* getStateName() {
  if (hasMotionError) return "ERROR";
  if (motionBusy) {
    return (activeMode == MotionMode::HOMING) ? "HOMING" : "MOVING";
  }
  return isHomed ? "IDLE" : "UNHOMED";
}

void handleCommand(const String& cmd) {
  if (cmd == "PING") {
    Serial.println("OK PONG");
  } else if (cmd == "VERSION") {
    Serial.println("OK fw=0.1 proto=1");
  } else if (cmd == "STATUS") {
    Serial.print("OK state=");
    Serial.print(getStateName());
    Serial.print(" yaw=");
    Serial.print(currentYawDeg);
    Serial.print(" tilt=");
    Serial.print(currentTiltDeg);
    Serial.print(" homed=");
    Serial.print(isHomed ? 1 : 0);
    Serial.print(" swA=");
    Serial.print(swAPressed ? 1 : 0);
    Serial.print(" swB=");
    Serial.print(swBPressed ? 1 : 0);
    Serial.println(" peak=0.0 locked=0");
  } else if (cmd == "HOME") {
    if (motionBusy || activeMode != MotionMode::NONE) {
      Serial.println("ERR BUSY");
      return;
    }
    hasMotionError = false;
    motionErrorCode = nullptr;
    queuedSteps = 0;
    activeMode = MotionMode::HOMING;
    Serial.println("OK");
  } else if (cmd.startsWith("YAW ")) {
    if (motionBusy || activeMode != MotionMode::NONE) {
      Serial.println("ERR BUSY");
      return;
    }
    if (!isHomed) {
      Serial.println("ERR NOT_HOMED");
      return;
    }

    int targetYaw = cmd.substring(4).toInt();
    if (targetYaw != 0 && targetYaw != 90) {
      Serial.println("ERR BAD_ARG");
      return;
    }

    long targetSteps = (targetYaw == 90) ? STEPS_PER_90_DEG : 0;
    long deltaSteps = targetSteps - currentYawSteps;

    Serial.println("OK");
    if (deltaSteps != 0) {
      queuedSteps = deltaSteps;
      activeMode = MotionMode::RELATIVE_MOVE;
    } else {
      currentYawDeg = targetYaw;
      Serial.println("! DONE");
    }
  } else if (cmd.startsWith("TILT ")) {
    if (motionBusy || activeMode != MotionMode::NONE) {
      Serial.println("ERR BUSY");
      return;
    }

    int targetTilt = cmd.substring(5).toInt();
    if (targetTilt < -45 || targetTilt > 45) {
      Serial.println("ERR SERVO_RANGE");
      return;
    }

    Serial.println("OK");
    setTiltAngle(targetTilt);
    delay(300);
    Serial.println("! DONE");
  } else if (cmd == "STOP" || cmd == "RELEASE") {
    stopRequested = true;
    queuedSteps = 0;
    releaseStepperCoils();
    Serial.println("OK");
  } else {
    Serial.println("ERR BAD_CMD");
  }
}

void loop() {
  if (homingSucceededEvent) {
    homingSucceededEvent = false;
    Serial.println("! HOMED");
  }

  if (motionFinishedEvent) {
    motionFinishedEvent = false;
    Serial.println("! DONE");
  }

  if (hasMotionError) {
    const char* err = motionErrorCode;
    hasMotionError = false;
    Serial.print("! ERR ");
    Serial.println(err);
  }

  if (Serial.available() > 0) {
    String cmd = Serial.readStringUntil('\n');
    cmd.trim();
    if (cmd.length() > 0) {
      handleCommand(cmd);
    }
  }
}