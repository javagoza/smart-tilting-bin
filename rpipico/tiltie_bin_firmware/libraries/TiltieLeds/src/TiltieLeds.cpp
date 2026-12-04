#include "TiltieLeds.h"

#include <string.h>

namespace tiltie {

namespace {

char upperChar(char c) { return (c >= 'a' && c <= 'z') ? (char)(c - 'a' + 'A') : c; }

bool equalsIgnoreCase(const char* a, const char* b) {
  while (*a && *b) {
    if (upperChar(*a) != upperChar(*b)) return false;
    ++a;
    ++b;
  }
  return *a == *b;
}

struct NameEntry {
  const char* text;
  LedAnimation animation;
};

const NameEntry kNames[] = {
    {"CW", LedAnimation::Clockwise}, {"CCW", LedAnimation::CounterClockwise},
    {"C1", LedAnimation::Corner1},   {"C2", LedAnimation::Corner2},
    {"C3", LedAnimation::Corner3},   {"C4", LedAnimation::Corner4},
    {"RED", LedAnimation::Red},      {"AMBER", LedAnimation::Amber},
    {"GREEN", LedAnimation::Green},  {"FLASH", LedAnimation::Flash},
    {"PLAY", LedAnimation::Play},
};

}  // namespace

LedLayout LedLayout::twoColumns() {
  LedLayout l;
  // Clockwise from top-left: TL, (top-middle missing), TR, right-middle, BR, (bottom-middle missing), BL, left-middle
  const int8_t ring[kMaxRing] = {0, -1, 3, 4, 5, -1, 2, 1};
  for (uint8_t i = 0; i < kMaxRing; i++) l.ring[i] = ring[i];
  l.ringSize = 8;
  l.corner[0] = 0;  // container 1: top-left      (left red)
  l.corner[1] = 3;  // container 2: top-right     (right red)
  l.corner[2] = 5;  // container 3: bottom-right  (right green)
  l.corner[3] = 2;  // container 4: bottom-left   (left green)
  l.red[0] = 0;   l.red[1] = 3;
  l.amber[0] = 1; l.amber[1] = 4;
  l.green[0] = 2; l.green[1] = 5;
  return l;
}

const char* LedPanel::name(LedAnimation animation) {
  for (const NameEntry& e : kNames) {
    if (e.animation == animation) return e.text;
  }
  return "NONE";
}

bool LedPanel::parse(const char* text, LedAnimation& out) {
  if (!text) return false;
  for (const NameEntry& e : kNames) {
    if (equalsIgnoreCase(e.text, text)) {
      out = e.animation;
      return true;
    }
  }
  return false;
}

bool LedPanel::begin(const uint8_t* pins, uint8_t count, const LedLayout& layout, bool activeHigh) {
  if (!pins || count == 0 || count > kMaxLeds) return false;
  count_ = count;
  layout_ = layout;
  activeHigh_ = activeHigh;
  for (uint8_t i = 0; i < count_; i++) {
    pins_[i] = pins[i];
    pinMode(pins_[i], OUTPUT);
    digitalWrite(pins_[i], activeHigh_ ? LOW : HIGH);
  }
  mask_ = 0;
  animation_ = LedAnimation::None;
  nextAt_ = 0;
  endAt_ = 0;
  return true;
}

uint8_t LedPanel::maskOf(int8_t index) const {
  return (index < 0 || index >= (int8_t)count_) ? 0 : (uint8_t)(1u << index);
}

uint8_t LedPanel::ringBit(int position) const {
  if (position < 0 || position >= (int)layout_.ringSize) return 0;
  return maskOf(layout_.ring[position]);
}

void LedPanel::apply(uint8_t mask) {
  uint8_t diff = mask ^ mask_;
  if (!diff) return;
  for (uint8_t i = 0; i < count_; i++) {
    if (diff & (1u << i)) {
      bool on = (mask >> i) & 1u;
      digitalWrite(pins_[i], (on == activeHigh_) ? HIGH : LOW);
    }
  }
  mask_ = mask;
}

void LedPanel::setFinishedCallback(FinishedCallback callback, void* user) {
  callback_ = callback;
  callbackUser_ = user;
}

void LedPanel::setIntervals(uint16_t chaseMs, uint16_t flashMs, uint16_t playMs) {
  chaseMs_ = chaseMs ? chaseMs : 1;
  flashMs_ = flashMs ? flashMs : 1;
  playMs_ = playMs ? playMs : 1;
}

void LedPanel::stop() {
  animation_ = LedAnimation::None;
  nextAt_ = 0;
  endAt_ = 0;
  apply(0);
}

void LedPanel::setLed(uint8_t index, bool on) {
  if (index >= count_) return;
  animation_ = LedAnimation::None;
  nextAt_ = 0;
  endAt_ = 0;
  uint8_t m = mask_;
  if (on) m |= (uint8_t)(1u << index);
  else    m &= (uint8_t)~(1u << index);
  apply(m);
}

void LedPanel::setMask(uint8_t mask) {
  animation_ = LedAnimation::None;
  nextAt_ = 0;
  endAt_ = 0;
  apply(count_ >= 8 ? mask : (uint8_t)(mask & ((1u << count_) - 1u)));
}

bool LedPanel::start(LedAnimation animation, uint32_t durationMs) {
  if (animation == LedAnimation::None || count_ == 0) return false;
  uint32_t now = millis();
  animation_ = animation;
  step_ = 0;
  if (durationMs == 0) {
    endAt_ = 0;
  } else {
    endAt_ = now + durationMs;
    if (endAt_ == 0) endAt_ = 1;
  }
  frame(now);
  return true;
}

bool LedPanel::startCorner(uint8_t container, uint32_t durationMs) {
  switch (container) {
    case 1: return start(LedAnimation::Corner1, durationMs);
    case 2: return start(LedAnimation::Corner2, durationMs);
    case 3: return start(LedAnimation::Corner3, durationMs);
    case 4: return start(LedAnimation::Corner4, durationMs);
    default: return false;
  }
}

void LedPanel::frame(uint32_t now) {
  uint8_t mask = 0;
  uint32_t interval = 0;
  const uint8_t ring = layout_.ringSize ? layout_.ringSize : 1;

  switch (animation_) {
    case LedAnimation::Clockwise: {
      int head = step_ % ring;
      mask = ringBit(head) | ringBit((head + ring - 1) % ring);   // head + one tail LED
      interval = chaseMs_;
      break;
    }
    case LedAnimation::CounterClockwise: {
      int head = (ring - (step_ % ring)) % ring;
      mask = ringBit(head) | ringBit((head + 1) % ring);
      interval = chaseMs_;
      break;
    }
    case LedAnimation::Corner1: mask = maskOf(layout_.corner[0]); break;
    case LedAnimation::Corner2: mask = maskOf(layout_.corner[1]); break;
    case LedAnimation::Corner3: mask = maskOf(layout_.corner[2]); break;
    case LedAnimation::Corner4: mask = maskOf(layout_.corner[3]); break;
    case LedAnimation::Red:   mask = maskOf(layout_.red[0])   | maskOf(layout_.red[1]);   break;
    case LedAnimation::Amber: mask = maskOf(layout_.amber[0]) | maskOf(layout_.amber[1]); break;
    case LedAnimation::Green: mask = maskOf(layout_.green[0]) | maskOf(layout_.green[1]); break;
    case LedAnimation::Flash:
      mask = (step_ & 1u) ? 0x00 : (uint8_t)((1u << count_) - 1u);
      interval = flashMs_;
      break;
    case LedAnimation::Play:
      mask = (uint8_t)random(1, (long)(1u << count_));
      interval = playMs_;
      break;
    default:
      break;
  }

  apply(mask);
  step_++;
  nextAt_ = interval ? (now + interval) : 0;
  if (interval && nextAt_ == 0) nextAt_ = 1;
}

void LedPanel::update() {
  if (animation_ == LedAnimation::None) return;
  uint32_t now = millis();

  if (endAt_ != 0 && (int32_t)(now - endAt_) >= 0) {
    LedAnimation finished = animation_;
    stop();
    if (callback_) callback_(finished, callbackUser_);
    return;
  }
  if (nextAt_ == 0) return;                          // static pattern
  if ((int32_t)(now - nextAt_) < 0) return;
  frame(now);
}

}  // namespace tiltie
