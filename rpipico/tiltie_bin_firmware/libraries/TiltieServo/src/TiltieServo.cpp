#include "TiltieServo.h"

namespace tiltie {

int16_t TiltServo::toServoDeg(int16_t tiltDeg) const {
  return (int16_t)map(tiltDeg, config_.minTiltDeg, config_.maxTiltDeg, config_.servoAtMinDeg,
                      config_.servoAtMaxDeg);
}

void TiltServo::writeAngle(int16_t tiltDeg) {
  if (!servo_.attached()) servo_.attach(config_.pin, config_.minPulseUs, config_.maxPulseUs);
  servo_.write(toServoDeg(tiltDeg));
  tiltDeg_ = tiltDeg;
}

bool TiltServo::begin(const TiltServoConfig& config, int16_t initialTiltDeg) {
  if (config.minTiltDeg >= config.maxTiltDeg) return false;
  if (config.servoAtMinDeg < 0 || config.servoAtMinDeg > 180) return false;
  if (config.servoAtMaxDeg < 0 || config.servoAtMaxDeg > 180) return false;
  config_ = config;
  configured_ = true;
  if (!isValid(initialTiltDeg)) return false;
  settling_ = false;
  writeAngle(initialTiltDeg);
  return true;
}

bool TiltServo::moveTo(int16_t tiltDeg) {
  if (!configured_ || !isValid(tiltDeg)) return false;
  writeAngle(tiltDeg);
  settling_ = true;
  settleDoneAt_ = millis() + config_.settleMs;
  return true;
}

void TiltServo::moveToClamped(int16_t tiltDeg) {
  if (tiltDeg < config_.minTiltDeg) tiltDeg = config_.minTiltDeg;
  if (tiltDeg > config_.maxTiltDeg) tiltDeg = config_.maxTiltDeg;
  moveTo(tiltDeg);
}

void TiltServo::update() {
  if (settling_ && (int32_t)(millis() - settleDoneAt_) >= 0) {
    settling_ = false;
    if (callback_) callback_(tiltDeg_, callbackUser_);
  }
}

void TiltServo::detach() {
  if (servo_.attached()) servo_.detach();
}

void TiltServo::attach() {
  if (configured_ && !servo_.attached()) writeAngle(tiltDeg_);
}

void TiltServo::onSettled(SettledCallback callback, void* user) {
  callback_ = callback;
  callbackUser_ = user;
}

}  // namespace tiltie
