/**
 * @file TiltieLeds.h
 * @brief Non-blocking LED panel animations.
 *
 * Call LedPanel::update() on every loop() pass. Animations are time-sliced with millis(),
 * so the panel never blocks and costs a couple of microseconds per call.
 */
#pragma once

#include <Arduino.h>
#include <stdint.h>

namespace tiltie {

/// Animations available on the panel.
enum class LedAnimation : uint8_t {
  None = 0,
  Clockwise,         ///< "CW"    chase around the outline, turning right
  CounterClockwise,  ///< "CCW"   chase around the outline, turning left
  Corner1,           ///< "C1"    steady corner 1 (container 1)
  Corner2,           ///< "C2"    steady corner 2 (container 2)
  Corner3,           ///< "C3"    steady corner 3 (container 3)
  Corner4,           ///< "C4"    steady corner 4 (container 4)
  Red,               ///< "RED"   traffic light, steady
  Amber,             ///< "AMBER" traffic light, steady
  Green,             ///< "GREEN" traffic light, steady
  Flash,             ///< "FLASH" alert: every LED blinks together
  Play               ///< "PLAY"  playful random sparkle to attract attention
};

/**
 * @brief Describes how LED indexes map to the physical arrangement.
 *
 * All values are indexes into the pin array given to LedPanel::begin(); -1 means "none".
 */
struct LedLayout {
  static constexpr uint8_t kMaxRing = 8;

  /// Positions around the outline, clockwise from the top-left corner. -1 = position without LED.
  int8_t ring[kMaxRing];
  uint8_t ringSize;
  /// LED used for corner 1..4 (index 0..3). Default order: top-left, top-right, bottom-right, bottom-left.
  int8_t corner[4];
  /// Up to two LEDs per traffic light colour.
  int8_t red[2];
  int8_t amber[2];
  int8_t green[2];

  /**
   * @brief Two vertical columns of three LEDs (top to bottom: red, amber, green).
   *
   * LED indexes: 0..2 = left column, 3..5 = right column. Together they form a square outline
   * whose top-middle and bottom-middle positions have no LED.
   */
  static LedLayout twoColumns();
};

/**
 * @brief Drives a small LED panel with timed animations.
 */
class LedPanel {
 public:
  static constexpr uint8_t kMaxLeds = 8;

  /// Called once when a timed animation reaches its duration. The LEDs are already off.
  using FinishedCallback = void (*)(LedAnimation finished, void* user);

  /**
   * @brief Configures the pins and switches every LED off.
   * @param pins       GPIO numbers, one per LED (LED index = position in the array).
   * @param count      Number of LEDs (1..kMaxLeds).
   * @param layout     Arrangement description (defaults to LedLayout::twoColumns()).
   * @param activeHigh true when a HIGH level lights the LED.
   * @return false when @p count is out of range.
   */
  bool begin(const uint8_t* pins, uint8_t count, const LedLayout& layout = LedLayout::twoColumns(),
             bool activeHigh = true);

  /// Advances the running animation. Call on every loop() pass. Never blocks.
  void update();

  /**
   * @brief Starts an animation, replacing the current one.
   * @param durationMs 0 = run until stop(); otherwise stop automatically and fire the callback.
   * @return false for LedAnimation::None.
   */
  bool start(LedAnimation animation, uint32_t durationMs = 0);

  /// Starts the steady corner animation for container 1..4. Returns false for other values.
  bool startCorner(uint8_t container, uint32_t durationMs = 0);

  /// Stops any animation and turns every LED off. Does not fire the finished callback.
  void stop();

  /// Sets one LED directly. Cancels any running animation.
  void setLed(uint8_t index, bool on);

  /// Sets all LEDs at once (bit i = LED i). Cancels any running animation.
  void setMask(uint8_t mask);

  bool running() const { return animation_ != LedAnimation::None; }
  LedAnimation current() const { return animation_; }
  uint8_t mask() const { return mask_; }
  uint8_t ledCount() const { return count_; }

  /// Registers the callback fired when a timed animation ends.
  void setFinishedCallback(FinishedCallback callback, void* user = nullptr);

  /// Changes the frame intervals in milliseconds (defaults: 120, 250, 100).
  void setIntervals(uint16_t chaseMs, uint16_t flashMs, uint16_t playMs);

  /// Canonical upper-case name ("CW", "C1", "FLASH", ...). "NONE" for LedAnimation::None.
  static const char* name(LedAnimation animation);

  /// Parses a name (case-insensitive). Returns false when unknown. "STOP" is not an animation.
  static bool parse(const char* text, LedAnimation& out);

 private:
  uint8_t maskOf(int8_t index) const;
  uint8_t ringBit(int position) const;
  void apply(uint8_t mask);
  void frame(uint32_t now);

  uint8_t pins_[kMaxLeds] = {0};
  uint8_t count_ = 0;
  bool activeHigh_ = true;
  LedLayout layout_;

  LedAnimation animation_ = LedAnimation::None;
  uint32_t endAt_ = 0;     // 0 = no end time
  uint32_t nextAt_ = 0;    // 0 = static pattern, no more frames
  uint16_t step_ = 0;
  uint8_t mask_ = 0;

  uint16_t chaseMs_ = 120;
  uint16_t flashMs_ = 250;
  uint16_t playMs_ = 100;

  FinishedCallback callback_ = nullptr;
  void* callbackUser_ = nullptr;
};

}  // namespace tiltie
