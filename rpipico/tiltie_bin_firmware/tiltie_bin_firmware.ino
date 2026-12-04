/**
 * Tiltie smart bin firmware (Raspberry Pi Pico, arduino-pico core).
 *
 * This sketch is only glue:
 *   - library objects are created and wired to the pins in Config.h
 *   - library callbacks are turned into protocol events ("! NAME ...")
 *   - protocol commands are registered and translated into library calls
 *
 * Libraries (copy the four folders from ../../libraries into your Arduino libraries folder):
 *   TiltieCommand  command processor (USB + UART, callbacks, events)
 *   TiltieLeds     LED panel animations
 *   TiltieServo    tilt servo
 *   TiltieAccel    ADXL372 driver, impact recorder, trace codec
 *
 * Core 0 runs setup()/loop(): protocol, servo, LEDs and accelerometer sampling.
 * Core 1 runs setup1()/loop1(): stepper motion and limit switches (Motion.cpp).
 *
 * Wire protocol: see TILTIE_SERIAL_PROTOCOL.md (proto 2).
 */
#include <Arduino.h>
#include <SPI.h>
#include <TiltieAccel.h>
#include <TiltieCommand.h>
#include <TiltieLeds.h> 
#include <TiltieServo.h>

#include "Config.h"
#include "Motion.h"

// ---------------------------------------------------------------------------
// Library objects
// ---------------------------------------------------------------------------
tiltie::CommandProcessor cmd;
tiltie::LedPanel leds;
tiltie::TiltServo tilt;

const tiltie::Adxl372Config kAccelConfig = {};   // library defaults: 6400 Hz, 1600 Hz BW, low noise
tiltie::ADXL372 accel(SPI, PIN_ACC_CS, PIN_ACC_INT1);
tiltie::ImpactRecorder recorder(accel, tiltie::ADXL372::odrToHz(kAccelConfig.odr),
                                tiltie::ADXL372::kGPerLsb);
bool accelOk = false;

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------
// True while anything that shakes the sensor is moving.
static bool busyNow() { return motion::busy() || tilt.isSettling(); }

static const char* stateName() {
  if (motion::hasError()) return "ERROR";
  if (motion::busy()) return motion::isHoming() ? "HOMING" : "MOVING";
  if (tilt.isSettling()) return "MOVING";
  return motion::homed() ? "IDLE" : "UNHOMED";
}

// ---------------------------------------------------------------------------
// Library callbacks -> protocol events
// ---------------------------------------------------------------------------
static void onArmed(void*) { cmd.eventf("ARMED"); }

static void onImpact(const tiltie::ImpactResult& r, void*) {
  cmd.eventf("IMPACT id=%u peak=%.1f tpk=%.1f decay=%.1f energy=%.3f axis=%c fzc=%.0f miss=%u dist=%d trunc=%d",
             (unsigned)r.id, (double)r.peakG, (double)r.timeToPeakMs, (double)r.decayMs,
             (double)r.energyG2s, r.dominantAxis, (double)r.zeroCrossFreqHz,
             (unsigned)r.missedSamples, r.disturbed ? 1 : 0, r.truncated ? 1 : 0);
}

static void onTiltSettled(int16_t, void*) { cmd.eventf("DONE"); }

static void onAnimationFinished(tiltie::LedAnimation, void*) { cmd.eventf("ANIM_DONE"); }

// ---------------------------------------------------------------------------
// Command handlers
// ---------------------------------------------------------------------------
static void cmdVersion(tiltie::CommandContext& ctx, void*) {
  ctx.okf("fw=%s proto=%d odr=%d cap=%d pre=%d uart_baud=%lu", FW_VERSION, PROTO_VERSION,
          (int)accel.sampleRateHz(), tiltie::ImpactRecorder::kCaptureSamples,
          tiltie::ImpactRecorder::kPreSamples, (unsigned long)UART_BAUD);
}

static void cmdStatus(tiltie::CommandContext& ctx, void*) {
  ctx.okf("state=%s yaw=%d tilt=%d homed=%d swA=%d swB=%d peak=%.1f locked=%d", stateName(),
          motion::yawDeg(), (int)tilt.tiltDeg(), motion::homed() ? 1 : 0, motion::switchA() ? 1 : 0,
          motion::switchB() ? 1 : 0, (double)recorder.result().peakG,
          recorder.state() == tiltie::ImpactState::Hold ? 1 : 0);
}

static void cmdHome(tiltie::CommandContext& ctx, void*) {
  if (busyNow() || !motion::requestHome()) { ctx.err("BUSY"); return; }
  ctx.ok();                                              // "! HOMED" or "! ERR <code>" follows
}

static void cmdYaw(tiltie::CommandContext& ctx, void*) {
  if (busyNow()) { ctx.err("BUSY"); return; }
  long deg = -1;                                         // missing/garbage -> BAD_ARG
  ctx.argLong(0, deg);
  switch (motion::requestYaw((int)deg)) {
    case motion::YawResult::Busy:         ctx.err("BUSY"); break;
    case motion::YawResult::NotHomed:     ctx.err("NOT_HOMED"); break;
    case motion::YawResult::BadArg:       ctx.err("BAD_ARG"); break;
    case motion::YawResult::Started:      ctx.ok(); break;                  // "! DONE" follows
    case motion::YawResult::AlreadyThere: ctx.ok(); cmd.eventf("DONE"); break;
  }
}

static void cmdTilt(tiltie::CommandContext& ctx, void*) {
  if (busyNow()) { ctx.err("BUSY"); return; }
  long deg;
  if (!ctx.argLong(0, deg)) { ctx.err("BAD_ARG"); return; }
  if (deg < INT16_MIN || deg > INT16_MAX || !tilt.moveTo((int16_t)deg)) { ctx.err("SERVO_RANGE"); return; }
  ctx.ok();                                              // "! DONE" follows when the servo settles
}

static void cmdStop(tiltie::CommandContext& ctx, void*) {
  motion::stop();
  ctx.ok();
}

static void cmdLed(tiltie::CommandContext& ctx, void*) {
  long n, v;
  if (!ctx.argLong(0, n) || !ctx.argLong(1, v) || n < 0 || n >= leds.ledCount() || (v != 0 && v != 1)) {
    ctx.err("BAD_ARG");
    return;
  }
  leds.setLed((uint8_t)n, v != 0);
  ctx.ok();
}

static void cmdAnim(tiltie::CommandContext& ctx, void*) {
  if (ctx.argc() < 1) { ctx.err("BAD_ARG"); return; }
  if (ctx.argEquals(0, "STOP")) {
    leds.stop();
    ctx.ok();
    return;
  }
  tiltie::LedAnimation animation;
  long ms = 0;
  if (!tiltie::LedPanel::parse(ctx.arg(0), animation) ||
      (ctx.argc() >= 2 && (!ctx.argLong(1, ms) || ms < 0))) {
    ctx.err("BAD_ARG");
    return;
  }
  ctx.ok();
  leds.start(animation, (uint32_t)ms);
}

static void cmdAcc(tiltie::CommandContext& ctx, void*) {
  if (recorder.state() != tiltie::ImpactState::Off) { ctx.err("ARMED"); return; }
  accelOk = accel.begin(kAccelConfig);
  const uint8_t* id = accel.ids();
  if (accelOk) {
    ctx.okf("ids=%02X,%02X,%02X rev=0x%02X", id[0], id[1], id[2], id[3]);
  } else {
    char code[40];
    snprintf(code, sizeof(code), "ACCEL_INIT ids=%02X,%02X,%02X", id[0], id[1], id[2]);
    ctx.err(code);
  }
}

static void cmdAStatus(tiltie::CommandContext& ctx, void*) {
  ctx.okf("acc=%s ok=%d wanted=%d thr=%.1f have=%d id=%u miss=%u",
          tiltie::ImpactRecorder::stateName(recorder.state()), accelOk ? 1 : 0,
          recorder.state() != tiltie::ImpactState::Off ? 1 : 0, (double)recorder.thresholdG(),
          recorder.hasCapture() ? 1 : 0, (unsigned)recorder.captureId(), (unsigned)recorder.missedSamples());
}

static void cmdArm(tiltie::CommandContext& ctx, void*) {
  if (!accelOk) { ctx.err("ACCEL_NOT_READY"); return; }
  if (DETACH_SERVO_WHEN_ARMED) tilt.detach();
  recorder.arm();
  ctx.ok();                                              // "! ARMED" follows
}

static void cmdDisarm(tiltie::CommandContext& ctx, void*) {
  recorder.disarm();
  ctx.ok();
}

static void cmdThr(tiltie::CommandContext& ctx, void*) {
  if (ctx.argc() >= 1) {
    float g;
    if (!ctx.argFloat(0, g) || !recorder.setThresholdG(g)) { ctx.err("BAD_ARG"); return; }
  }
  ctx.okf("thr=%.1f", (double)recorder.thresholdG());
}

static void cmdNoise(tiltie::CommandContext& ctx, void*) {
  if (!accelOk) { ctx.err("ACCEL_NOT_READY"); return; }
  if (recorder.state() != tiltie::ImpactState::Off) { ctx.err("ARMED"); return; }
  if (busyNow()) { ctx.err("BUSY"); return; }
  tiltie::NoiseStats ns;
  if (!recorder.measureNoise(1000, ns)) { ctx.err("NO_DATA"); return; }
  ctx.okf("n=%u mean_g=%.2f,%.2f,%.2f rms_g=%.2f,%.2f,%.2f mag_rms_g=%.2f suggest_thr_g=%.1f",
          (unsigned)ns.samples, (double)ns.meanG[0], (double)ns.meanG[1], (double)ns.meanG[2],
          (double)ns.rmsG[0], (double)ns.rmsG[1], (double)ns.rmsG[2], (double)ns.magnitudeRmsG,
          (double)ns.suggestedThresholdG);
}

static void cmdTrace(tiltie::CommandContext& ctx, void*) {
  if (!recorder.hasCapture()) { ctx.err("NO_DATA"); return; }
  if (ctx.argc() >= 1) {
    long id;
    if (!ctx.argLong(0, id) || (uint32_t)id != recorder.captureId()) { ctx.err("STALE_ID"); return; }
  }
  tiltie::TraceCodec::writeTrace(ctx.out(), recorder);
}

static void cmdDump(tiltie::CommandContext& ctx, void*) {
  if (!tiltie::TraceCodec::writeCsv(ctx.out(), recorder)) ctx.err("NO_DATA");
}

// ---------------------------------------------------------------------------
// Core 0
// ---------------------------------------------------------------------------
void setup() {
  // Servo, LEDs
  tiltie::TiltServoConfig servoConfig;
  servoConfig.pin = PIN_SERVO;
  tilt.begin(servoConfig, 0);
  leds.begin(LED_PINS, sizeof(LED_PINS) / sizeof(LED_PINS[0]));
  randomSeed(micros());

  // Accelerometer (SPI0, chip select handled by the driver)
  SPI.setRX(PIN_ACC_MISO);
  SPI.setTX(PIN_ACC_MOSI);
  SPI.setSCK(PIN_ACC_SCK);
  SPI.begin();

  // Host links: USB CDC (PC) and hardware UART (CM4). No wait for a USB host at boot.
  Serial.begin(115200);
  Serial1.setTX(PIN_UART_TX);
  Serial1.setRX(PIN_UART_RX);
  Serial1.setFIFOSize(512);
  Serial1.begin(UART_BAUD);

  accelOk = accel.begin(kAccelConfig);

  // Callbacks
  recorder.onArmed(onArmed);
  recorder.onImpact(onImpact);
  tilt.onSettled(onTiltSettled);
  leds.setFinishedCallback(onAnimationFinished);

  // Protocol
  cmd.addPort(Serial);
  cmd.addPort(Serial1);
  cmd.addBuiltins();                                     // PING, HELP
  cmd.on("VERSION", cmdVersion);
  cmd.on("STATUS", cmdStatus);
  cmd.on("HOME", cmdHome);
  cmd.on("YAW", cmdYaw);
  cmd.on("TILT", cmdTilt);
  cmd.on("STOP", cmdStop);
  cmd.on("RELEASE", cmdStop);
  cmd.on("LED", cmdLed);
  cmd.on("ANIM", cmdAnim);
  cmd.on("ACC", cmdAcc);
  cmd.on("ASTATUS", cmdAStatus);
  cmd.on("ARM", cmdArm);
  cmd.on("DISARM", cmdDisarm);
  cmd.on("THR", cmdThr);
  cmd.on("NOISE", cmdNoise);
  cmd.on("TRACE", cmdTrace);
  cmd.on("DUMP", cmdDump);

  // Boot banner on both ports, then only on ports that have talked to us
  const uint8_t* id = accel.ids();
  cmd.setEventsToAllPorts(true);
  cmd.eventf("BOOT fw=%s proto=%d acc=%s ids=%02X,%02X,%02X", FW_VERSION, PROTO_VERSION,
             accelOk ? "OK" : "FAIL", id[0], id[1], id[2]);
  cmd.setEventsToAllPorts(false);
}

void loop() {
  // Events coming from the stepper core
  if (motion::takeHomedEvent()) cmd.eventf("HOMED");
  if (motion::takeFinishedEvent()) cmd.eventf("DONE");
  const char* motionError = nullptr;
  if (motion::takeError(motionError)) cmd.eventf("ERR %s", motionError);

  tilt.update();
  cmd.poll();
  leds.update();
  recorder.update(!busyNow());       // keep loop() free of blocking calls while armed
}

// ---------------------------------------------------------------------------
// Core 1
// ---------------------------------------------------------------------------
void setup1() { motion::begin(); }
void loop1() { motion::service(); }
