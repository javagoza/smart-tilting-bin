# TiltieServo

Tilt servo driver for RP2040 / arduino-pico. It maps a signed tilt angle in degrees onto the
servo range, validates it, and reports completion through a **callback** instead of blocking
with `delay()`.

Depends on the `Servo` library that ships with the arduino-pico core.

## Installation

Copy the `TiltieServo` folder into your Arduino `libraries` folder and restart the IDE.

## Quick start

```cpp
#include <TiltieServo.h>

tiltie::TiltServo tilt;

static void onSettled(int16_t reachedDeg, void*) { /* the tray has stopped moving */ }

void setup() {
  tiltie::TiltServoConfig config;     // -45..45 deg  ->  servo 45..135 deg
  config.pin = 6;
  tilt.begin(config, 0);              // attach and go to 0 deg (no callback for this one)
  tilt.onSettled(onSettled);
  tilt.moveTo(20);                    // returns immediately
}

void loop() {
  tilt.update();                      // fires onSettled once settleMs have elapsed
}
```

## Configuration (`TiltServoConfig`)

| Field | Default | Meaning |
|---|---|---|
| `pin` | 6 | Signal GPIO |
| `minTiltDeg` / `maxTiltDeg` | -45 / 45 | Accepted tilt range (degrees) |
| `servoAtMinDeg` / `servoAtMaxDeg` | 45 / 135 | Servo command (0..180) at each end of the range |
| `minPulseUs` / `maxPulseUs` | 500 / 2400 | Pulse widths passed to `Servo::attach()` |
| `settleMs` | 300 | Time after `moveTo()` before the settled callback fires |

The tilt angle is linearly mapped: `servo = map(tilt, minTilt, maxTilt, servoAtMin, servoAtMax)`.
To invert the direction swap `servoAtMinDeg` and `servoAtMaxDeg`.

## API

| Member | Description |
|---|---|
| `bool begin(config, initialTiltDeg = 0)` | Attaches and moves to the initial angle **without** a settle timer. False if the config is invalid or the angle is out of range. |
| `bool moveTo(int16_t tiltDeg)` | Starts a move; re-attaches if detached. Returns **false and does not move** if the angle is out of range. |
| `void moveToClamped(int16_t)` | Same but clamps into range. |
| `void update()` | Fires the settled callback when due. Call on every `loop()` pass. |
| `bool isSettling()` | True between `moveTo()` and the callback. |
| `int16_t tiltDeg()` | Last commanded angle. |
| `bool isValid(int16_t)` | Range check. |
| `void detach()` / `void attach()` / `bool attached()` | Stop / resume the PWM signal (no holding torque, no jitter while detached). |
| `void onSettled(cb, user)` | `void cb(int16_t tiltDeg, void* user)`. |

## Notes

- The library does not know whether the servo has really arrived: `settleMs` is a time budget.
  Choose it for the largest move.
- `moveTo()` can be called while a move is settling; the timer restarts. If you want to refuse
  that, check `isSettling()` first (the Tiltie firmware answers `ERR BUSY`).
- A holding servo can add vibration noise to an accelerometer on the same chassis. Call `detach()`
  while sensing; the next `moveTo()` re-attaches automatically (the tray is then no longer held).
