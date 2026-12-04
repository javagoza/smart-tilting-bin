/**
 * @file TiltieServo.h
 * @brief Tilt servo driver: angle mapping, range validation and a non-blocking settle timer.
 */
#pragma once

#include <Arduino.h>
#include <Servo.h>
#include <stdint.h>

namespace tiltie {

/// Hardware and mapping parameters of the tilt servo.
struct TiltServoConfig {
  uint8_t pin = 6;               ///< GPIO connected to the servo signal wire.
  int16_t minTiltDeg = -45;      ///< Lowest accepted tilt angle (degrees).
  int16_t maxTiltDeg = 45;       ///< Highest accepted tilt angle (degrees).
  int16_t servoAtMinDeg = 45;    ///< Servo command (0..180) that produces minTiltDeg.
  int16_t servoAtMaxDeg = 135;   ///< Servo command (0..180) that produces maxTiltDeg.
  uint16_t minPulseUs = 500;     ///< Pulse width at 0 degrees (microseconds).
  uint16_t maxPulseUs = 2400;    ///< Pulse width at 180 degrees (microseconds).
  uint16_t settleMs = 300;       ///< Time the servo needs to reach the target.
};

/**
 * @brief Drives the tilt servo.
 *
 * moveTo() returns immediately. update() (called from loop()) fires the settled callback
 * once settleMs have elapsed, so the application never blocks with delay().
 */
class TiltServo {
 public:
  /// Called from update() when a move has settled. @p tiltDeg is the reached angle.
  using SettledCallback = void (*)(int16_t tiltDeg, void* user);

  /**
   * @brief Attaches the servo and moves it to @p initialTiltDeg without starting a settle timer
   *        (no callback is fired for the initial position).
   * @return false when the configuration is invalid or the initial angle is out of range.
   */
  bool begin(const TiltServoConfig& config = TiltServoConfig(), int16_t initialTiltDeg = 0);

  /**
   * @brief Starts a move to @p tiltDeg and re-attaches the servo if it was detached.
   * @return false (and does not move) when the angle is outside [minTiltDeg, maxTiltDeg].
   */
  bool moveTo(int16_t tiltDeg);

  /// Like moveTo() but clamps the angle into the valid range instead of rejecting it.
  void moveToClamped(int16_t tiltDeg);

  /// Fires the settled callback when due. Call on every loop() pass. Never blocks.
  void update();

  /// True between moveTo() and the settled callback.
  bool isSettling() const { return settling_; }

  /// Last commanded tilt angle in degrees.
  int16_t tiltDeg() const { return tiltDeg_; }

  /// True when the angle is inside the configured range.
  bool isValid(int16_t tiltDeg) const {
    return tiltDeg >= config_.minTiltDeg && tiltDeg <= config_.maxTiltDeg;
  }

  /// Stops the PWM signal (no holding torque, no jitter). moveTo() re-attaches automatically.
  void detach();
  /// Resumes the PWM signal at the last commanded angle.
  void attach();
  bool attached() { return servo_.attached(); }

  /// Registers the callback fired when a move settles.
  void onSettled(SettledCallback callback, void* user = nullptr);

  const TiltServoConfig& config() const { return config_; }

 private:
  int16_t toServoDeg(int16_t tiltDeg) const;
  void writeAngle(int16_t tiltDeg);

  Servo servo_;
  TiltServoConfig config_;
  int16_t tiltDeg_ = 0;
  bool settling_ = false;
  uint32_t settleDoneAt_ = 0;
  bool configured_ = false;
  SettledCallback callback_ = nullptr;
  void* callbackUser_ = nullptr;
};

}  // namespace tiltie
