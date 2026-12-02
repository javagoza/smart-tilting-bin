#include <Arduino.h>
#include <Servo.h>
#include <SPI.h>
#include <math.h>
#include <string.h>
#include <ctype.h>

// 28BYJ-48 stepper + servo + limit switches + LED animations + ADXL372 impact signature
// Based on 28byj_48_ULN2003_dual_core_test_05.ino
// The CORE 1 code (stepper + limit switches) is unchanged.
// Additions are marked with [ACC] and [LED].
//
// Core 0: serial protocol + servo + LED animations + accelerometer (INT1 polling)
// Core 1: stepper + limit switches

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

// [LED] Layout: two vertical columns of 3 LEDs, top to bottom = red, amber, green.
// Together they form a square outline whose top-middle and bottom-middle LEDs are missing.
//
//   LEFT column         RIGHT column
//   GP9  red   (TL)     GP12 red   (TR)
//   GP10 amber          GP13 amber
//   GP11 green (BL)     GP14 green (BR)
//
// NOTE: PIN_LED is a macro defined by the board core, so the array is called PIN_LEDS.
// If the wiring differs, only this table and the logical indices below need to change.
constexpr int NUM_LEDS = 6;
constexpr int PIN_LEDS[NUM_LEDS] = {9, 10, 11, 12, 13, 14};

// Logical LED indices (position in PIN_LEDS)
constexpr int8_t LED_L_RED   = 0;
constexpr int8_t LED_L_AMBER = 1;
constexpr int8_t LED_L_GREEN = 2;
constexpr int8_t LED_R_RED   = 3;
constexpr int8_t LED_R_AMBER = 4;
constexpr int8_t LED_R_GREEN = 5;

// Clockwise ring of the 3x3 square outline, starting at the top-left corner.
// -1 = position without LED (top-middle and bottom-middle).
constexpr int RING_SIZE = 8;
constexpr int8_t RING[RING_SIZE] = {
  LED_L_RED,    // top-left
  -1,           // top-middle (missing)
  LED_R_RED,    // top-right
  LED_R_AMBER,  // right-middle
  LED_R_GREEN,  // bottom-right
  -1,           // bottom-middle (missing)
  LED_L_GREEN,  // bottom-left
  LED_L_AMBER   // left-middle
};

// [ACC] ADXL372 on SPI0
constexpr int PIN_MISO = 16;
constexpr int PIN_CS   = 17;
constexpr int PIN_SCK  = 18;
constexpr int PIN_MOSI = 19;
constexpr int PIN_INT1 = 20;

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

// [LED] Animation types. Declared here, before any function, so the Arduino
// auto-generated prototypes can see the type.
enum class Anim : uint8_t {
  NONE = 0,
  CW,       // chase clockwise (turn right)
  CCW,      // chase counter-clockwise (turn left)
  CORNER,   // one corner selected (bin 1..4), steady
  RED,      // traffic light: both red LEDs, steady
  AMBER,    // traffic light: both amber LEDs, steady
  GREEN,    // traffic light: both green LEDs, steady
  FLASH,    // alert: all LEDs blink together
  PLAY      // playful random sparkle to attract attention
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

// [ACC] TILT no longer blocks for 300 ms with delay(): it uses a timer instead
bool tiltSettling = false;
unsigned long tiltDoneAt = 0;
constexpr unsigned long TILT_SETTLE_MS = 300;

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
// CORE 1: REAL-TIME STEPPER & LIMIT SWITCH MONITORING   (unchanged)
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
// [LED] NON-BLOCKING LED ANIMATIONS (run from loop() on core 0)
// ==========================================================================
constexpr unsigned long ANIM_CHASE_MS = 120;
constexpr unsigned long ANIM_FLASH_MS = 250;
constexpr unsigned long ANIM_PLAY_MS  = 100;

Anim animType = Anim::NONE;
int8_t animArg = 0;                 // LED index for CORNER
unsigned long animEnd = 0;          // 0 = run until ANIM STOP
unsigned long animNext = 0;         // 0 = static pattern, no more frames
uint16_t animStep = 0;
uint8_t ledMask = 0;                // current output state, bit i = LED i

inline uint8_t ledBit(int8_t idx) { return (idx < 0) ? 0 : (uint8_t)(1u << idx); }
inline uint8_t ringBit(int pos)   { return ledBit(RING[pos]); }

void setLedMask(uint8_t mask) {
  uint8_t diff = mask ^ ledMask;
  if (!diff) return;
  for (int i = 0; i < NUM_LEDS; i++) {
    if (diff & (1u << i)) digitalWrite(PIN_LEDS[i], (mask >> i) & 1);
  }
  ledMask = mask;
}

void stopAnim() {
  animType = Anim::NONE;
  animNext = 0;
  setLedMask(0);
}

void animFrame(unsigned long now) {
  uint8_t mask = 0;
  unsigned long interval = 0;

  switch (animType) {
    case Anim::CW: {
      int head = animStep % RING_SIZE;
      mask = ringBit(head) | ringBit((head + RING_SIZE - 1) % RING_SIZE);   // head + 1 tail LED
      interval = ANIM_CHASE_MS;
      break;
    }
    case Anim::CCW: {
      int head = (RING_SIZE - (animStep % RING_SIZE)) % RING_SIZE;
      mask = ringBit(head) | ringBit((head + 1) % RING_SIZE);
      interval = ANIM_CHASE_MS;
      break;
    }
    case Anim::CORNER:
      mask = ledBit(animArg);
      break;
    case Anim::RED:
      mask = ledBit(LED_L_RED) | ledBit(LED_R_RED);
      break;
    case Anim::AMBER:
      mask = ledBit(LED_L_AMBER) | ledBit(LED_R_AMBER);
      break;
    case Anim::GREEN:
      mask = ledBit(LED_L_GREEN) | ledBit(LED_R_GREEN);
      break;
    case Anim::FLASH:
      mask = (animStep & 1) ? 0x00 : 0x3F;
      interval = ANIM_FLASH_MS;
      break;
    case Anim::PLAY:
      mask = (uint8_t)random(1, 64);
      interval = ANIM_PLAY_MS;
      break;
    default:
      break;
  }

  setLedMask(mask);
  animStep++;
  animNext = interval ? (now + interval) : 0;
}

// durationMs = 0 means "until stopped"
void startAnim(Anim type, int8_t arg, unsigned long durationMs) {
  unsigned long now = millis();
  animType = type;
  animArg = arg;
  animStep = 0;
  if (durationMs == 0) {
    animEnd = 0;
  } else {
    animEnd = now + durationMs;
    if (animEnd == 0) animEnd = 1;
  }
  animFrame(now);
}

// Call on every loop() pass. Non-blocking.
void serviceLeds() {
  if (animType == Anim::NONE) return;
  unsigned long now = millis();

  if (animEnd != 0 && (long)(now - animEnd) >= 0) {
    stopAnim();
    Serial.println("! ANIM_DONE");
    return;
  }
  if (animNext == 0) return;                    // static pattern
  if ((long)(now - animNext) < 0) return;
  animFrame(now);
}

// ==========================================================================
// [ACC] ADXL372
// ==========================================================================

// --- Registers ---
constexpr uint8_t REG_DEVID_AD  = 0x00;
constexpr uint8_t REG_DEVID_MST = 0x01;
constexpr uint8_t REG_PARTID    = 0x02;
constexpr uint8_t REG_REVID     = 0x03;
constexpr uint8_t REG_XDATA_H   = 0x08;
constexpr uint8_t REG_INT1_MAP  = 0x3B;
constexpr uint8_t REG_TIMING    = 0x3D;
constexpr uint8_t REG_MEASURE   = 0x3E;
constexpr uint8_t REG_POWER_CTL = 0x3F;
constexpr uint8_t REG_RESET     = 0x41;

// --- Sensor configuration ---
constexpr uint8_t ADXL_TIMING_VAL  = 0x80;  // ODR 6400 Hz
constexpr uint8_t ADXL_MEASURE_VAL = 0x0B;  // low noise + 1600 Hz bandwidth (0x0C = 3200 Hz)
constexpr uint8_t ADXL_POWER_VAL   = 0x1F;  // measurement mode, HPF and LPF off, 16 ms settling
constexpr float   ODR_HZ    = 6400.0f;
constexpr float   G_PER_LSB = 0.1f;         // 100 mg/LSB
const SPISettings adxlSPI(5000000, MSBFIRST, SPI_MODE0);  // raise to 10 MHz if the wiring is short

// --- Detection / capture parameters ---
constexpr unsigned long SETTLE_MS = 500;  // wait after any motion before measuring the baseline
constexpr int  BASE_N   = 512;            // samples used for the baseline (~80 ms)
constexpr int  PRE_N    = 64;             // pre-trigger samples (~10 ms)
constexpr int  POST_N   = 2000;           // post-trigger samples (~312 ms)
constexpr int  CAP_N    = PRE_N + POST_N;
constexpr int  CONSEC_N = 2;              // consecutive over-threshold samples needed to trigger
constexpr uint32_t MISS_US = 240;         // gap > 1.5 sample periods => missed sample
constexpr bool DETACH_SERVO_WHEN_ARMED = false;  // test whether the holding servo adds noise

enum AccelState : uint8_t {
  ACC_OFF = 0, ACC_WAIT_SETTLE, ACC_BASELINE, ACC_ARMED, ACC_CAPTURING, ACC_HOLD
};

bool accelOK = false;
bool accelWanted = false;
AccelState accelState = ACC_OFF;
uint8_t accIds[4] = {0, 0, 0, 0};

float thrG = 1.5f;                        // trigger threshold (g above baseline)
float thrLsb2 = (1.5f / G_PER_LSB) * (1.5f / G_PER_LSB);

unsigned long settleUntil = 0;
uint32_t lastSampleUs = 0;
uint32_t missedSamples = 0;

// baseline
float base[3] = {0, 0, 0};
int32_t baseSum[3] = {0, 0, 0};
int baseN = 0;
int overCount = 0;

// pre-trigger (circular buffer)
int16_t preX[PRE_N], preY[PRE_N], preZ[PRE_N];
int preHead = 0;

// capture
int16_t capX[CAP_N], capY[CAP_N], capZ[CAP_N];
int capLen = 0;
int trigIdx = 0;
float capBase[3] = {0, 0, 0};
bool captureDisturbed = false;
bool haveImpact = false;

// features of the last impact
float lastPeakG = 0;
float impTpkMs = 0, impDecayMs = 0, impEnergy = 0, impFzc = 0;
char  impAxis = 'X';
bool  impTrunc = false, impDist = false;
uint32_t impMiss = 0;

void adxlWrite(uint8_t reg, uint8_t val) {
  uint8_t buf[2] = { (uint8_t)(reg << 1), val };     // R/W = 0
  SPI.beginTransaction(adxlSPI);
  digitalWrite(PIN_CS, LOW);
  SPI.transfer(buf, 2);
  digitalWrite(PIN_CS, HIGH);
  SPI.endTransaction();
}

uint8_t adxlRead(uint8_t reg) {
  uint8_t buf[2] = { (uint8_t)((reg << 1) | 1), 0 }; // R/W = 1
  SPI.beginTransaction(adxlSPI);
  digitalWrite(PIN_CS, LOW);
  SPI.transfer(buf, 2);
  digitalWrite(PIN_CS, HIGH);
  SPI.endTransaction();
  return buf[1];
}

// Multibyte X,Y,Z read in a single transaction (12-bit left-justified two's complement)
inline void adxlReadXYZ(int16_t& x, int16_t& y, int16_t& z) {
  uint8_t b[7] = { (uint8_t)((REG_XDATA_H << 1) | 1), 0, 0, 0, 0, 0, 0 };
  SPI.beginTransaction(adxlSPI);
  digitalWrite(PIN_CS, LOW);
  SPI.transfer(b, 7);
  digitalWrite(PIN_CS, HIGH);
  SPI.endTransaction();
  x = (int16_t)(((uint16_t)b[1] << 8) | b[2]) >> 4;
  y = (int16_t)(((uint16_t)b[3] << 8) | b[4]) >> 4;
  z = (int16_t)(((uint16_t)b[5] << 8) | b[6]) >> 4;
}

bool accelInit() {
  for (int attempt = 0; attempt < 3; attempt++) {
    adxlWrite(REG_RESET, 0x52);
    delay(100);
    accIds[0] = adxlRead(REG_DEVID_AD);
    accIds[1] = adxlRead(REG_DEVID_MST);
    accIds[2] = adxlRead(REG_PARTID);
    if (accIds[0] == 0xAD && accIds[1] == 0x1D && accIds[2] == 0xFA) {
      accIds[3] = adxlRead(REG_REVID);
      adxlWrite(REG_TIMING,    ADXL_TIMING_VAL);
      adxlWrite(REG_MEASURE,   ADXL_MEASURE_VAL);
      adxlWrite(REG_INT1_MAP,  0x01);              // DATA_RDY on INT1
      adxlWrite(REG_POWER_CTL, ADXL_POWER_VAL);
      delay(50);
      return true;
    }
    delay(100);
  }
  return false;
}

inline bool sampleReady() { return digitalRead(PIN_INT1); }

inline bool systemIdle() {
  return !motionBusy && activeMode == MotionMode::NONE && !tiltSettling;
}

const char* accelStateName() {
  switch (accelState) {
    case ACC_OFF:         return "OFF";
    case ACC_WAIT_SETTLE: return "SETTLING";
    case ACC_BASELINE:    return "BASELINE";
    case ACC_ARMED:       return "ARMED";
    case ACC_CAPTURING:   return "CAPTURING";
    case ACC_HOLD:        return "HOLD";
  }
  return "?";
}

void setThreshold(float g) {
  thrG = g;
  float l = g / G_PER_LSB;
  thrLsb2 = l * l;
}

inline void pushRing(int16_t x, int16_t y, int16_t z) {
  preX[preHead] = x; preY[preHead] = y; preZ[preHead] = z;
  preHead = (preHead + 1) % PRE_N;
}

inline float devMag2(int i) {
  float dx = capX[i] - capBase[0];
  float dy = capY[i] - capBase[1];
  float dz = capZ[i] - capBase[2];
  return dx * dx + dy * dy + dz * dz;
}

void computeFeatures() {
  const int16_t* ax[3] = {capX, capY, capZ};

  // Peak (magnitude of the 3D deviation) and per-axis peak
  float pk2 = 0; int pkIdx = 0;
  float axPk[3] = {0, 0, 0};
  for (int i = 0; i < capLen; i++) {
    float m2 = devMag2(i);
    if (m2 > pk2) { pk2 = m2; pkIdx = i; }
    for (int k = 0; k < 3; k++) {
      float a = fabsf(ax[k][i] - capBase[k]);
      if (a > axPk[k]) axPk[k] = a;
    }
  }
  float pkL = sqrtf(pk2);

  // Energy and end of decay (last sample above 20% of the peak,
  // with a floor at half of the trigger threshold)
  float decThr = fmaxf(0.2f * pkL, 0.5f * sqrtf(thrLsb2));
  float decThr2 = decThr * decThr;
  int endIdx = pkIdx;
  float e2 = 0;
  for (int i = 0; i < capLen; i++) {
    float m2 = devMag2(i);
    e2 += m2;
    if (i > pkIdx && m2 > decThr2) endIdx = i;
  }

  // Rough dominant frequency from zero crossings on the main axis (peak -> end of decay)
  int a = 0;
  if (axPk[1] > axPk[a]) a = 1;
  if (axPk[2] > axPk[a]) a = 2;
  float hyst = 0.15f * axPk[a];
  int crossings = 0, lastSign = 0;
  for (int i = pkIdx; i <= endIdx; i++) {
    float v = ax[a][i] - capBase[a];
    int s = (v > hyst) ? 1 : ((v < -hyst) ? -1 : 0);
    if (s != 0) {
      if (lastSign != 0 && s != lastSign) crossings++;
      lastSign = s;
    }
  }
  float span = (endIdx - pkIdx) / ODR_HZ;

  lastPeakG  = pkL * G_PER_LSB;
  impTpkMs   = (pkIdx - trigIdx) * 1000.0f / ODR_HZ;
  impDecayMs = (endIdx - pkIdx) * 1000.0f / ODR_HZ;
  impEnergy  = e2 * G_PER_LSB * G_PER_LSB / ODR_HZ;   // g^2 * s
  impFzc     = (crossings >= 2 && span > 0) ? crossings / (2.0f * span) : 0;
  impAxis    = "XYZ"[a];
  impTrunc   = (endIdx >= capLen - 8);
  impDist    = captureDisturbed;
  impMiss    = missedSamples;
}

void startCapture() {
  for (int k = 0; k < PRE_N; k++) {
    int idx = (preHead + k) % PRE_N;           // the oldest sample is at preHead
    capX[k] = preX[idx]; capY[k] = preY[idx]; capZ[k] = preZ[idx];
  }
  capLen = PRE_N;
  trigIdx = PRE_N - 1;
  for (int k = 0; k < 3; k++) capBase[k] = base[k];
  captureDisturbed = false;
  missedSamples = 0;
  accelState = ACC_CAPTURING;
}

void finishCapture() {
  computeFeatures();
  haveImpact = true;
  accelState = ACC_HOLD;
  Serial.printf("! IMPACT peak=%.1f tpk=%.1f decay=%.1f energy=%.3f axis=%c fzc=%.0f miss=%u dist=%d trunc=%d\n",
                lastPeakG, impTpkMs, impDecayMs, impEnergy, impAxis, impFzc,
                (unsigned)impMiss, impDist ? 1 : 0, impTrunc ? 1 : 0);
}

// Call on every loop() pass. Non-blocking.
void serviceAccel() {
  if (!accelWanted) return;
  if (accelState == ACC_HOLD || accelState == ACC_OFF) return;

  bool idle = systemIdle();
  if (accelState == ACC_CAPTURING) {
    if (!idle) captureDisturbed = true;
  } else if (!idle) {
    accelState = ACC_WAIT_SETTLE;     // motion happened: restart the wait
    settleUntil = 0;
    return;
  }

  if (accelState == ACC_WAIT_SETTLE) {
    unsigned long now = millis();
    if (settleUntil == 0) {
      settleUntil = now + SETTLE_MS;
      if (DETACH_SERVO_WHEN_ARMED && tiltServo.attached()) tiltServo.detach();
    }
    if ((long)(now - settleUntil) >= 0) {
      baseN = 0;
      baseSum[0] = baseSum[1] = baseSum[2] = 0;
      lastSampleUs = 0;
      accelState = ACC_BASELINE;
    }
    return;
  }

  if (!sampleReady()) return;

  uint32_t t = micros();
  int16_t x, y, z;
  adxlReadXYZ(x, y, z);
  if (lastSampleUs && (t - lastSampleUs) > MISS_US) missedSamples++;
  lastSampleUs = t;

  switch (accelState) {
    case ACC_BASELINE:
      pushRing(x, y, z);
      baseSum[0] += x; baseSum[1] += y; baseSum[2] += z;
      if (++baseN >= BASE_N) {
        for (int k = 0; k < 3; k++) base[k] = (float)baseSum[k] / BASE_N;
        overCount = 0;
        missedSamples = 0;
        accelState = ACC_ARMED;
        Serial.println("! ARMED");
      }
      break;

    case ACC_ARMED: {
      pushRing(x, y, z);
      float dx = x - base[0], dy = y - base[1], dz = z - base[2];
      float m2 = dx * dx + dy * dy + dz * dz;
      if (m2 > thrLsb2) {
        if (++overCount >= CONSEC_N) startCapture();
      } else {
        overCount = 0;
        // the baseline follows slow drift (temperature, etc.)
        const float alpha = 1.0f / 1024.0f;
        base[0] += (x - base[0]) * alpha;
        base[1] += (y - base[1]) * alpha;
        base[2] += (z - base[2]) * alpha;
      }
      break;
    }

    case ACC_CAPTURING:
      capX[capLen] = x; capY[capLen] = y; capZ[capLen] = z;
      if (++capLen >= CAP_N) finishCapture();
      break;

    default: break;
  }
}

// Measures 1 s of noise at rest (sensor disarmed, motors stopped)
void cmdNoise() {
  if (!accelOK) { Serial.println("ERR ACCEL_NOT_READY"); return; }
  if (accelWanted) { Serial.println("ERR ARMED"); return; }
  if (!systemIdle()) { Serial.println("ERR BUSY"); return; }

  int64_t s[3] = {0, 0, 0}, q[3] = {0, 0, 0};
  uint32_t n = 0;
  unsigned long t0 = millis();
  while (millis() - t0 < 1000) {
    if (!sampleReady()) continue;
    int16_t v[3];
    adxlReadXYZ(v[0], v[1], v[2]);
    for (int k = 0; k < 3; k++) { s[k] += v[k]; q[k] += (int64_t)v[k] * v[k]; }
    n++;
  }
  if (n < 100) { Serial.println("ERR NO_DATA"); return; }

  float mean[3], rms[3], magRms2 = 0;
  for (int k = 0; k < 3; k++) {
    float m = (float)s[k] / n;
    float var = (float)q[k] / n - m * m;
    if (var < 0) var = 0;
    mean[k] = m * G_PER_LSB;
    rms[k] = sqrtf(var) * G_PER_LSB;
    magRms2 += rms[k] * rms[k];
  }
  float magRms = sqrtf(magRms2);
  Serial.printf("OK n=%u mean_g=%.2f,%.2f,%.2f rms_g=%.2f,%.2f,%.2f mag_rms_g=%.2f suggest_thr_g=%.1f\n",
                (unsigned)n, mean[0], mean[1], mean[2], rms[0], rms[1], rms[2],
                magRms, 3.0f * magRms);
}

// ==========================================================================
// CORE 0: PROTOCOL & SERVO CONTROL
// ==========================================================================
void setup() {
  tiltServo.attach(PIN_SERVO, 500, 2400);
  setTiltAngle(0);

  // [LED]
  for (int i = 0; i < NUM_LEDS; i++) {
    pinMode(PIN_LEDS[i], OUTPUT);
    digitalWrite(PIN_LEDS[i], LOW);
  }
  randomSeed(micros());

  // [ACC]
  pinMode(PIN_INT1, INPUT);
  pinMode(PIN_CS, OUTPUT);
  digitalWrite(PIN_CS, HIGH);
  SPI.setRX(PIN_MISO);
  SPI.setTX(PIN_MOSI);
  SPI.setSCK(PIN_SCK);
  SPI.begin();                         // CS is driven manually

  Serial.begin(115200);
  while (!Serial) {
    ;
  }

  accelOK = accelInit();
  if (accelOK) Serial.println("! ACCEL_OK");
  else Serial.printf("! ERR ACCEL_INIT ids=%02X,%02X,%02X\n", accIds[0], accIds[1], accIds[2]);
}

const char* getStateName() {
  if (hasMotionError) return "ERROR";
  if (motionBusy) {
    return (activeMode == MotionMode::HOMING) ? "HOMING" : "MOVING";
  }
  if (tiltSettling) return "MOVING";
  return isHomed ? "IDLE" : "UNHOMED";
}

inline bool busyNow() {
  return motionBusy || activeMode != MotionMode::NONE || tiltSettling;
}

// [LED] ANIM <NAME> [duration_ms]   (no duration or 0 = until "ANIM STOP")
void handleAnimCommand(const String& cmd) {
  char name[12] = {0};
  unsigned long dur = 0;
  int n = sscanf(cmd.c_str() + 4, "%11s %lu", name, &dur);
  if (n < 1) { Serial.println("ERR BAD_ARG"); return; }
  for (char* p = name; *p; p++) *p = (char)toupper((unsigned char)*p);

  Anim type = Anim::NONE;
  int8_t arg = 0;

  if (!strcmp(name, "STOP"))       { stopAnim(); Serial.println("OK"); return; }
  else if (!strcmp(name, "CW"))    type = Anim::CW;
  else if (!strcmp(name, "CCW"))   type = Anim::CCW;
  else if (!strcmp(name, "C1"))  { type = Anim::CORNER; arg = LED_L_RED;   }  // top-left
  else if (!strcmp(name, "C2"))  { type = Anim::CORNER; arg = LED_R_RED;   }  // top-right
  else if (!strcmp(name, "C3"))  { type = Anim::CORNER; arg = LED_R_GREEN; }  // bottom-right
  else if (!strcmp(name, "C4"))  { type = Anim::CORNER; arg = LED_L_GREEN; }  // bottom-left
  else if (!strcmp(name, "RED"))   type = Anim::RED;
  else if (!strcmp(name, "AMBER")) type = Anim::AMBER;
  else if (!strcmp(name, "GREEN")) type = Anim::GREEN;
  else if (!strcmp(name, "FLASH")) type = Anim::FLASH;
  else if (!strcmp(name, "PLAY"))  type = Anim::PLAY;
  else { Serial.println("ERR BAD_ARG"); return; }

  Serial.println("OK");
  startAnim(type, arg, dur);
}

void handleCommand(const String& cmd) {
  if (cmd == "PING") {
    Serial.println("OK PONG");
  } else if (cmd == "VERSION") {
    Serial.println("OK fw=0.3 proto=1");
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
    Serial.print(" peak=");
    Serial.print(lastPeakG, 1);
    Serial.print(" locked=");
    Serial.println(accelState == ACC_HOLD ? 1 : 0);
  } else if (cmd == "HOME") {
    if (busyNow()) {
      Serial.println("ERR BUSY");
      return;
    }
    hasMotionError = false;
    motionErrorCode = nullptr;
    queuedSteps = 0;
    activeMode = MotionMode::HOMING;
    Serial.println("OK");
  } else if (cmd.startsWith("YAW ")) {
    if (busyNow()) {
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
    if (busyNow()) {
      Serial.println("ERR BUSY");
      return;
    }

    int targetTilt = cmd.substring(5).toInt();
    if (targetTilt < -45 || targetTilt > 45) {
      Serial.println("ERR SERVO_RANGE");
      return;
    }

    Serial.println("OK");
    if (!tiltServo.attached()) tiltServo.attach(PIN_SERVO, 500, 2400);
    setTiltAngle(targetTilt);
    tiltSettling = true;                       // "! DONE" is emitted from loop()
    tiltDoneAt = millis() + TILT_SETTLE_MS;
  } else if (cmd == "STOP" || cmd == "RELEASE") {
    stopRequested = true;
    queuedSteps = 0;
    releaseStepperCoils();
    Serial.println("OK");

  // ---------------- [LED] ----------------
  } else if (cmd.startsWith("LED ")) {         // direct control: LED <0-5> <0|1> (cancels any animation)
    int n = -1, v = -1;
    if (sscanf(cmd.c_str() + 4, "%d %d", &n, &v) == 2 && n >= 0 && n < NUM_LEDS && (v == 0 || v == 1)) {
      animType = Anim::NONE;
      animNext = 0;
      uint8_t mask = ledMask;
      if (v) mask |= (uint8_t)(1u << n);
      else   mask &= (uint8_t)~(1u << n);
      setLedMask(mask);
      Serial.println("OK");
    } else {
      Serial.println("ERR BAD_ARG");
    }
  } else if (cmd.startsWith("ANIM")) {
    handleAnimCommand(cmd);

  // ---------------- [ACC] ----------------
  } else if (cmd == "ACC") {                   // re-initialise and show the IDs
    if (accelWanted) { Serial.println("ERR ARMED"); return; }
    accelOK = accelInit();
    if (accelOK) Serial.printf("OK ids=%02X,%02X,%02X rev=0x%02X\n", accIds[0], accIds[1], accIds[2], accIds[3]);
    else Serial.printf("ERR ACCEL_INIT ids=%02X,%02X,%02X\n", accIds[0], accIds[1], accIds[2]);
  } else if (cmd == "ASTATUS") {
    Serial.printf("OK acc=%s ok=%d wanted=%d thr=%.1f have=%d miss=%u\n",
                  accelStateName(), accelOK ? 1 : 0, accelWanted ? 1 : 0, thrG,
                  haveImpact ? 1 : 0, (unsigned)missedSamples);
  } else if (cmd == "ARM") {
    if (!accelOK) { Serial.println("ERR ACCEL_NOT_READY"); return; }
    haveImpact = false;
    lastPeakG = 0;
    accelWanted = true;
    accelState = ACC_WAIT_SETTLE;
    settleUntil = 0;
    Serial.println("OK");
  } else if (cmd == "DISARM") {
    accelWanted = false;
    accelState = ACC_OFF;
    Serial.println("OK");
  } else if (cmd == "THR") {
    Serial.printf("OK thr=%.1f\n", thrG);
  } else if (cmd.startsWith("THR ")) {
    float g = cmd.substring(4).toFloat();
    if (g < 0.2f || g > 150.0f) { Serial.println("ERR BAD_ARG"); return; }
    setThreshold(g);
    Serial.printf("OK thr=%.1f\n", thrG);
  } else if (cmd == "NOISE") {
    cmdNoise();
  } else if (cmd == "DUMP") {
    if (!haveImpact || accelState == ACC_CAPTURING) { Serial.println("ERR NO_DATA"); return; }
    Serial.printf("OK n=%d trig=%d odr=%d base=%.1f,%.1f,%.1f\n",
                  capLen, trigIdx, (int)ODR_HZ, capBase[0], capBase[1], capBase[2]);
    Serial.println("i,x,y,z");
    for (int i = 0; i < capLen; i++) {
      Serial.printf("%d,%d,%d,%d\n", i, capX[i], capY[i], capZ[i]);
    }
    Serial.println("! DUMP_END");
  } else {
    Serial.println("ERR BAD_CMD");
  }
}

// Non-blocking line reader (readStringUntil can block for up to 1 s and drop samples)
char lineBuf[64];
uint8_t lineLen = 0;

void pollSerial() {
  while (Serial.available() > 0) {
    char c = (char)Serial.read();
    if (c == '\r') continue;
    if (c == '\n') {
      lineBuf[lineLen] = 0;
      if (lineLen > 0) {
        String cmd(lineBuf);
        cmd.trim();
        if (cmd.length() > 0) handleCommand(cmd);
      }
      lineLen = 0;
    } else if (lineLen < sizeof(lineBuf) - 1) {
      lineBuf[lineLen++] = c;
    }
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

  if (tiltSettling && (long)(millis() - tiltDoneAt) >= 0) {
    tiltSettling = false;
    Serial.println("! DONE");
  }

  pollSerial();
  serviceLeds();
  serviceAccel();
}
