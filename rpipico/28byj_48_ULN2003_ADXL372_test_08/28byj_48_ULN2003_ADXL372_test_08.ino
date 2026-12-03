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
// Core 0: serial protocol (USB + UART) + servo + LED animations + accelerometer (INT1 polling)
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


// [COM] Serial links. The same protocol is served on BOTH ports at the same time:
//   - USB CDC (Serial)   : PC. Baud rate is ignored.
//   - Hardware UART (Serial1, UART0): Raspberry Pi CM4 or any UART host.
// Replies go to the port that sent the command; asynchronous events ("! ...")
// go to every port that has talked to us since boot.
constexpr int PIN_UART_TX = 0;              // GP0 -> client RX
constexpr int PIN_UART_RX = 1;              // GP1 <- client TX
constexpr uint32_t UART_BAUD = 921600;      // 8N1, no flow control
constexpr uint8_t PORT_USB  = 0x01;
constexpr uint8_t PORT_UART = 0x02;
#define FW_VERSION "0.4"
constexpr int PROTO_VERSION = 2;

class PortMux : public Print {
 public:
  uint8_t mask = 0;
  using Print::write;
  size_t write(uint8_t c) override {
    if (mask & PORT_USB)  Serial.write(c);
    if (mask & PORT_UART) Serial1.write(c);
    return 1;
  }
  size_t write(const uint8_t* buf, size_t n) override {
    if (mask & PORT_USB)  Serial.write(buf, n);
    if (mask & PORT_UART) Serial1.write(buf, n);
    return n;
  }
};

PortMux reply;   // answers to the command being processed
PortMux evt;     // asynchronous events

struct LinePort {
  Stream* s;
  uint8_t bit;
  char buf[64];
  uint8_t len;
  bool overflow;
};
LinePort ports[2] = {
  { &Serial,  PORT_USB,  {0}, 0, false },
  { &Serial1, PORT_UART, {0}, 0, false }
};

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
    evt.println("! ANIM_DONE");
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
uint32_t captureId = 0;                   // increments on every completed capture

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
  captureId++;
  accelState = ACC_HOLD;
  evt.printf("! IMPACT id=%u peak=%.1f tpk=%.1f decay=%.1f energy=%.3f axis=%c fzc=%.0f miss=%u dist=%d trunc=%d\r\n",
                (unsigned)captureId, lastPeakG, impTpkMs, impDecayMs, impEnergy, impAxis, impFzc,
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
        evt.println("! ARMED");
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
  if (!accelOK) { reply.println("ERR ACCEL_NOT_READY"); return; }
  if (accelWanted) { reply.println("ERR ARMED"); return; }
  if (!systemIdle()) { reply.println("ERR BUSY"); return; }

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
  if (n < 100) { reply.println("ERR NO_DATA"); return; }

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
  reply.printf("OK n=%u mean_g=%.2f,%.2f,%.2f rms_g=%.2f,%.2f,%.2f mag_rms_g=%.2f suggest_thr_g=%.1f\n",
                (unsigned)n, mean[0], mean[1], mean[2], rms[0], rms[1], rms[2],
                magRms, 3.0f * magRms);
}

// --------------------------------------------------------------------------
// [COM] TRACE transfer: the full 3-axis capture as base64 lines + CRC32
// --------------------------------------------------------------------------
constexpr int TRACE_LINE_SAMPLES = 16;      // 16 samples * 6 bytes = 96 bytes = 128 base64 chars

uint32_t crc32Update(uint32_t crc, const uint8_t* d, size_t n) {   // zlib-compatible CRC32
  crc = ~crc;
  while (n--) {
    crc ^= *d++;
    for (int k = 0; k < 8; k++) crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
  }
  return ~crc;
}

// Packs samples [first, first+count) as interleaved little-endian int16: X0 Y0 Z0 X1 Y1 Z1 ...
size_t packSamples(int first, int count, uint8_t* out) {
  size_t o = 0;
  for (int i = first; i < first + count; i++) {
    const int16_t v[3] = { capX[i], capY[i], capZ[i] };
    for (int k = 0; k < 3; k++) {
      out[o++] = (uint8_t)(v[k] & 0xFF);
      out[o++] = (uint8_t)((v[k] >> 8) & 0xFF);
    }
  }
  return o;
}

size_t b64Encode(const uint8_t* in, size_t n, char* out) {
  static const char T[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  size_t o = 0;
  for (size_t i = 0; i < n; i += 3) {
    uint32_t v = (uint32_t)in[i] << 16;
    if (i + 1 < n) v |= (uint32_t)in[i + 1] << 8;
    if (i + 2 < n) v |= in[i + 2];
    out[o++] = T[(v >> 18) & 63];
    out[o++] = T[(v >> 12) & 63];
    out[o++] = (i + 1 < n) ? T[(v >> 6) & 63] : '=';
    out[o++] = (i + 2 < n) ? T[v & 63] : '=';
  }
  return o;
}

// TRACE [id]  ->  OK trace ... lines=N / N x "D <k> <base64>" / END
void cmdTrace(const String& cmd) {
  if (!haveImpact || accelState == ACC_CAPTURING) { reply.println("ERR NO_DATA"); return; }
  if (cmd.length() > 6) {
    uint32_t want = (uint32_t)cmd.substring(6).toInt();
    if (want != captureId) { reply.println("ERR STALE_ID"); return; }
  }

  uint8_t raw[TRACE_LINE_SAMPLES * 6];
  char line[176];
  int lines = (capLen + TRACE_LINE_SAMPLES - 1) / TRACE_LINE_SAMPLES;

  // Pass 1: CRC32 of the exact byte stream that is about to be sent
  uint32_t crc = 0;
  for (int i = 0; i < capLen; i += TRACE_LINE_SAMPLES) {
    int cnt = min(TRACE_LINE_SAMPLES, capLen - i);
    crc = crc32Update(crc, raw, packSamples(i, cnt, raw));
  }

  reply.printf("OK trace id=%u n=%d ch=XYZ fmt=i16le odr=%d scale_g=%.1f trig=%d "
               "base=%.2f,%.2f,%.2f axis=%c miss=%u dist=%d bytes=%d crc32=%08X lines=%d\r\n",
               (unsigned)captureId, capLen, (int)ODR_HZ, G_PER_LSB, trigIdx,
               capBase[0], capBase[1], capBase[2], impAxis, (unsigned)impMiss,
               impDist ? 1 : 0, capLen * 6, (unsigned)crc, lines);

  // Pass 2: data. Nothing else is printed between the header and END.
  int k = 0;
  for (int i = 0; i < capLen; i += TRACE_LINE_SAMPLES, k++) {
    int cnt = min(TRACE_LINE_SAMPLES, capLen - i);
    size_t nb = packSamples(i, cnt, raw);
    int h = snprintf(line, sizeof(line), "D %d ", k);
    h += (int)b64Encode(raw, nb, line + h);
    line[h++] = '\r';
    line[h++] = '\n';
    reply.write((const uint8_t*)line, (size_t)h);
  }
  reply.println("END");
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

  Serial.begin(115200);                // USB CDC (baud ignored). No wait: must boot without a PC.
  Serial1.setTX(PIN_UART_TX);
  Serial1.setRX(PIN_UART_RX);
  Serial1.setFIFOSize(512);
  Serial1.begin(UART_BAUD);

  accelOK = accelInit();
  evt.mask = PORT_USB | PORT_UART;     // boot banner on both ports
  evt.printf("! BOOT fw=%s proto=%d acc=%s ids=%02X,%02X,%02X\r\n", FW_VERSION, PROTO_VERSION,
             accelOK ? "OK" : "FAIL", accIds[0], accIds[1], accIds[2]);
  evt.mask = 0;                        // from now on: only ports that have talked to us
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
  if (n < 1) { reply.println("ERR BAD_ARG"); return; }
  for (char* p = name; *p; p++) *p = (char)toupper((unsigned char)*p);

  Anim type = Anim::NONE;
  int8_t arg = 0;

  if (!strcmp(name, "STOP"))       { stopAnim(); reply.println("OK"); return; }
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
  else { reply.println("ERR BAD_ARG"); return; }

  reply.println("OK");
  startAnim(type, arg, dur);
}

void handleCommand(const String& cmd) {
  if (cmd == "PING") {
    reply.println("OK PONG");
  } else if (cmd == "VERSION") {
    reply.printf("OK fw=%s proto=%d odr=%d cap=%d pre=%d uart_baud=%lu\r\n", FW_VERSION, PROTO_VERSION,
                 (int)ODR_HZ, CAP_N, PRE_N, (unsigned long)UART_BAUD);
  } else if (cmd == "STATUS") {
    reply.print("OK state=");
    reply.print(getStateName());
    reply.print(" yaw=");
    reply.print(currentYawDeg);
    reply.print(" tilt=");
    reply.print(currentTiltDeg);
    reply.print(" homed=");
    reply.print(isHomed ? 1 : 0);
    reply.print(" swA=");
    reply.print(swAPressed ? 1 : 0);
    reply.print(" swB=");
    reply.print(swBPressed ? 1 : 0);
    reply.print(" peak=");
    reply.print(lastPeakG, 1);
    reply.print(" locked=");
    reply.println(accelState == ACC_HOLD ? 1 : 0);
  } else if (cmd == "HOME") {
    if (busyNow()) {
      reply.println("ERR BUSY");
      return;
    }
    hasMotionError = false;
    motionErrorCode = nullptr;
    queuedSteps = 0;
    activeMode = MotionMode::HOMING;
    reply.println("OK");
  } else if (cmd.startsWith("YAW ")) {
    if (busyNow()) {
      reply.println("ERR BUSY");
      return;
    }
    if (!isHomed) {
      reply.println("ERR NOT_HOMED");
      return;
    }

    int targetYaw = cmd.substring(4).toInt();
    if (targetYaw != 0 && targetYaw != 90) {
      reply.println("ERR BAD_ARG");
      return;
    }

    long targetSteps = (targetYaw == 90) ? STEPS_PER_90_DEG : 0;
    long deltaSteps = targetSteps - currentYawSteps;

    reply.println("OK");
    if (deltaSteps != 0) {
      queuedSteps = deltaSteps;
      activeMode = MotionMode::RELATIVE_MOVE;
    } else {
      currentYawDeg = targetYaw;
      evt.println("! DONE");
    }
  } else if (cmd.startsWith("TILT ")) {
    if (busyNow()) {
      reply.println("ERR BUSY");
      return;
    }

    int targetTilt = cmd.substring(5).toInt();
    if (targetTilt < -45 || targetTilt > 45) {
      reply.println("ERR SERVO_RANGE");
      return;
    }

    reply.println("OK");
    if (!tiltServo.attached()) tiltServo.attach(PIN_SERVO, 500, 2400);
    setTiltAngle(targetTilt);
    tiltSettling = true;                       // "! DONE" is emitted from loop()
    tiltDoneAt = millis() + TILT_SETTLE_MS;
  } else if (cmd == "STOP" || cmd == "RELEASE") {
    stopRequested = true;
    queuedSteps = 0;
    releaseStepperCoils();
    reply.println("OK");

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
      reply.println("OK");
    } else {
      reply.println("ERR BAD_ARG");
    }
  } else if (cmd.startsWith("ANIM")) {
    handleAnimCommand(cmd);

  // ---------------- [ACC] ----------------
  } else if (cmd == "ACC") {                   // re-initialise and show the IDs
    if (accelWanted) { reply.println("ERR ARMED"); return; }
    accelOK = accelInit();
    if (accelOK) reply.printf("OK ids=%02X,%02X,%02X rev=0x%02X\n", accIds[0], accIds[1], accIds[2], accIds[3]);
    else reply.printf("ERR ACCEL_INIT ids=%02X,%02X,%02X\n", accIds[0], accIds[1], accIds[2]);
  } else if (cmd == "ASTATUS") {
    reply.printf("OK acc=%s ok=%d wanted=%d thr=%.1f have=%d id=%u miss=%u\r\n",
                  accelStateName(), accelOK ? 1 : 0, accelWanted ? 1 : 0, thrG,
                  haveImpact ? 1 : 0, (unsigned)captureId, (unsigned)missedSamples);
  } else if (cmd == "ARM") {
    if (!accelOK) { reply.println("ERR ACCEL_NOT_READY"); return; }
    haveImpact = false;
    lastPeakG = 0;
    accelWanted = true;
    accelState = ACC_WAIT_SETTLE;
    settleUntil = 0;
    reply.println("OK");
  } else if (cmd == "DISARM") {
    accelWanted = false;
    accelState = ACC_OFF;
    reply.println("OK");
  } else if (cmd == "THR") {
    reply.printf("OK thr=%.1f\n", thrG);
  } else if (cmd.startsWith("THR ")) {
    float g = cmd.substring(4).toFloat();
    if (g < 0.2f || g > 150.0f) { reply.println("ERR BAD_ARG"); return; }
    setThreshold(g);
    reply.printf("OK thr=%.1f\n", thrG);
  } else if (cmd == "NOISE") {
    cmdNoise();
  } else if (cmd == "TRACE" || cmd.startsWith("TRACE ")) {
    cmdTrace(cmd);
  } else if (cmd == "DUMP") {
    if (!haveImpact || accelState == ACC_CAPTURING) { reply.println("ERR NO_DATA"); return; }
    reply.printf("OK dump id=%u n=%d trig=%d odr=%d base=%.2f,%.2f,%.2f cols=i,x,y,z lines=%d\r\n",
                 (unsigned)captureId, capLen, trigIdx, (int)ODR_HZ,
                 capBase[0], capBase[1], capBase[2], capLen);
    for (int i = 0; i < capLen; i++) {
      reply.printf("%d,%d,%d,%d\r\n", i, capX[i], capY[i], capZ[i]);
    }
    reply.println("END");
  } else {
    reply.println("ERR BAD_CMD");
  }
}

// Non-blocking line reader for both ports (readStringUntil can block and drop samples)
void pollSerial() {
  for (int pi = 0; pi < 2; pi++) {
    LinePort& p = ports[pi];
    while (p.s->available() > 0) {
      char c = (char)p.s->read();
      if (c == '\r') continue;
      if (c == '\n') {
        p.buf[p.len] = 0;
        uint8_t n = p.len;
        bool bad = p.overflow;
        p.len = 0;
        p.overflow = false;
        reply.mask = p.bit;
        evt.mask |= p.bit;
        if (bad) {
          reply.println("ERR LINE_TOO_LONG");
        } else if (n > 0) {
          String cmd(p.buf);
          cmd.trim();
          if (cmd.length() > 0) handleCommand(cmd);
        }
      } else if (p.len < sizeof(p.buf) - 1) {
        p.buf[p.len++] = c;
      } else {
        p.overflow = true;
      }
    }
  }
}

void loop() {
  if (homingSucceededEvent) {
    homingSucceededEvent = false;
    evt.println("! HOMED");
  }

  if (motionFinishedEvent) {
    motionFinishedEvent = false;
    evt.println("! DONE");
  }

  if (hasMotionError) {
    const char* err = motionErrorCode;
    hasMotionError = false;
    evt.print("! ERR ");
    evt.println(err);
  }

  if (tiltSettling && (long)(millis() - tiltDoneAt) >= 0) {
    tiltSettling = false;
    evt.println("! DONE");
  }

  pollSerial();
  serviceLeds();
  serviceAccel();
}
