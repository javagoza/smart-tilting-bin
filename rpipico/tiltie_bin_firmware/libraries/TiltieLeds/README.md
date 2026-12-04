# TiltieLeds

Non-blocking animation engine for a small LED panel (up to 8 LEDs), RP2040 / arduino-pico.

Chase animations (clockwise / counter-clockwise), corner selection, traffic light, alert flash
and a playful sparkle, each with an optional duration and a callback when it ends.
Animations are layout-driven, so the same code works with a different LED arrangement.

## Installation

Copy the `TiltieLeds` folder into your Arduino `libraries` folder and restart the IDE.

## Default hardware layout

Two vertical columns of three LEDs (top to bottom: red, amber, green). Together they form a
square outline whose top-middle and bottom-middle LEDs are missing.

```
 LED 0 (red)    .   LED 3 (red)        <- corner 1 (top-left)  /  corner 2 (top-right)
 LED 1 (amber)      LED 4 (amber)
 LED 2 (green)  .   LED 5 (green)      <- corner 4 (bottom-left) / corner 3 (bottom-right)
```

LED indexes are positions in the pin array passed to `begin()`
(Tiltie firmware: GP9..GP11 = left column, GP12..GP14 = right column).

## Quick start

```cpp
#include <TiltieLeds.h>

const uint8_t kPins[6] = {9, 10, 11, 12, 13, 14};
tiltie::LedPanel leds;

static void onFinished(tiltie::LedAnimation which, void*) { /* timed animation ended */ }

void setup() {
  leds.begin(kPins, 6);                       // default layout: LedLayout::twoColumns()
  leds.setFinishedCallback(onFinished);
  leds.startCorner(2, 3000);                  // container 2 for 3 s
}

void loop() {
  leds.update();                              // non-blocking, call on every pass
}
```

## Animations

| Enum | Name | Behaviour |
|---|---|---|
| `Clockwise` | `CW` | One LED plus a one-LED tail runs around the outline (turn right). |
| `CounterClockwise` | `CCW` | Same, turning left. |
| `Corner1`..`Corner4` | `C1`..`C4` | Steady corner LED: top-left, top-right, bottom-right, bottom-left. |
| `Red`, `Amber`, `Green` | `RED`, `AMBER`, `GREEN` | Traffic light: the LEDs of that colour, steady. |
| `Flash` | `FLASH` | Every LED blinks together (alert). |
| `Play` | `PLAY` | Random sparkle to attract attention. |

Default frame intervals: chase 120 ms, flash 250 ms, play 100 ms (`setIntervals()`).

## API

| Member | Description |
|---|---|
| `bool begin(pins, count, layout = LedLayout::twoColumns(), activeHigh = true)` | Configures pins (1..8 LEDs) and switches all LEDs off. |
| `void update()` | Advances the animation. Call on every `loop()` pass. |
| `bool start(LedAnimation, uint32_t durationMs = 0)` | Starts an animation (replaces the current one). `0` = until `stop()`. |
| `bool startCorner(uint8_t container, durationMs = 0)` | Container 1..4. |
| `void stop()` | Stops and turns everything off. **Does not** fire the callback. |
| `void setLed(index, on)` / `void setMask(mask)` | Direct control; cancels any animation. |
| `running()`, `current()`, `mask()`, `ledCount()` | State. |
| `setFinishedCallback(cb, user)` | `void cb(LedAnimation finished, void* user)`, fired once when a **timed** animation ends (LEDs already off). |
| `setIntervals(chaseMs, flashMs, playMs)` | Frame timing. |
| `static const char* name(LedAnimation)` | `"CW"`, `"C1"`, ... (`"NONE"` for none). |
| `static bool parse(const char*, LedAnimation&)` | Case-insensitive name lookup (used by command handlers). |

## Custom layouts

`LedLayout` holds the indexes used by the animations (all `-1` = none):

```cpp
tiltie::LedLayout layout;
layout.ringSize = 4;                         // outline positions, clockwise from the first corner
layout.ring[0] = 0; layout.ring[1] = 1; layout.ring[2] = 2; layout.ring[3] = 3;
layout.corner[0] = 0; layout.corner[1] = 1; layout.corner[2] = 2; layout.corner[3] = 3;
layout.red[0] = 0;  layout.red[1] = -1;
layout.amber[0] = 1; layout.amber[1] = -1;
layout.green[0] = 2; layout.green[1] = -1;
leds.begin(pins, 4, layout);
```

Use `-1` in `ring[]` for outline positions that have no LED (the default layout does this for the
two missing middle LEDs, which makes the chase "pause" there).

## Notes

- `update()` only reads `millis()` and writes pins when the pattern changes, so it is safe to call
  from a loop that also samples a sensor at several kHz.
- Switching LEDs adds current steps on the supply. Steady animations (corner, traffic light) do not
  switch while they run; if the same board hosts a sensitive accelerometer, prefer them while the
  sensor is armed.
- Active-low panels: pass `activeHigh = false`.
