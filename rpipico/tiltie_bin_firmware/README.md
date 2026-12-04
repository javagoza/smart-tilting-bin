# Tiltie smart bin — Pico firmware and libraries

The Raspberry Pi Pico side of the bin, split into four reusable Arduino libraries plus a thin
sketch that wires them together.

```
tiltie_bin/
├── libraries/                      copy these four folders to Documents\Arduino\libraries
│   ├── TiltieCommand/              command processor: USB + UART, callbacks, events
│   ├── TiltieLeds/                 LED panel animations
│   ├── TiltieServo/                tilt servo with settle callback
│   └── TiltieAccel/                ADXL372 driver + impact recorder + trace codec
├── firmware/tiltie_bin_firmware/   the sketch
│   ├── tiltie_bin_firmware.ino     glue: objects, callbacks -> events, commands -> library calls
│   ├── Config.h                    every pin and project switch
│   ├── Motion.h / Motion.cpp       stepper, homing and limit switches (core 1)
│   └── (libraries are not duplicated here)
├── docs/
│   ├── TILTIE_SERIAL_PROTOCOL.md   wire protocol (proto 2) for the CM4 / PC client
│   └── tiltie_client.py            reference client (pyserial + requests)
└── tools/host_tests/               tests that run on a PC, no Arduino needed
```

Each library has its own `README.md` (API, behaviour, notes) and `examples/`.

## Installing

1. Install the **Raspberry Pi Pico/RP2040** board package by Earle Philhower (arduino-pico; your build log shows 6.4.0), board *Raspberry Pi Pico*.
2. Copy the four folders in `libraries/` into `Documents\Arduino\libraries` and restart the IDE.
3. Open `firmware/tiltie_bin_firmware/tiltie_bin_firmware.ino` and upload.

## How the pieces fit

```
                 ┌──────────────────────── tiltie_bin_firmware.ino (glue) ───────────────────────┐
 USB / UART ───► │ CommandProcessor ──handlers──► TiltServo   LedPanel   ImpactRecorder  motion::  │
 (replies +      │        ▲                           │           │            │             │      │
  events)  ◄──── │        └──────── eventf("...") ◄── callbacks ──┴────────────┘             │      │
                 └─────────────────────────────────────────────────────────────────────────┼──────┘
                                                                                          core 1
```

- **Commands in:** `CommandProcessor` parses a line and calls the handler registered with `cmd.on()`.
- **Events out:** libraries never print. They call callbacks (`onImpact`, `onSettled`,
  `setFinishedCallback`, ...) and the sketch turns them into `cmd.eventf(...)`.
- **Nothing blocks** except two deliberate, user-triggered calls: `NOISE` (1 s) and sending a trace
  (≈0.2 s at 921600 baud). Everything else is polled from `loop()`.

### Adding a command (3 steps)

1. Write the handler in the sketch:
   ```cpp
   static void cmdBeep(tiltie::CommandContext& ctx, void*) {
     long ms;
     if (!ctx.argLong(0, ms)) { ctx.err("BAD_ARG"); return; }
     buzzer.start(ms);
     ctx.ok();
   }
   ```
2. Register it in `setup()`: `cmd.on("BEEP", cmdBeep);`
3. If it finishes later, report it with `cmd.eventf("BEEP_DONE")` from a callback.

### Changing hardware

Pins and switches are in `Config.h`. A different LED arrangement only needs a `LedLayout`
(see `TiltieLeds/README.md`); a different sensor only needs a `SampleSource` (see
`TiltieAccel/README.md`).

## Differences from the monolithic sketch (v0.4)

| Area | Change |
|---|---|
| `TILT` | A non-numeric argument now answers `ERR BAD_ARG` (before it moved to 0). Out of range is still `ERR SERVO_RANGE`. |
| `YAW` | Same checks and order as before (`BUSY`, `NOT_HOMED`, `BAD_ARG`); the argument is parsed strictly. |
| `STATUS` | Reports `MOVING`/`HOMING` as soon as a move is queued (before: `IDLE` until core 1 picked it up). |
| `HELP` | New: lists the registered commands. |
| Servo detach | `DETACH_SERVO_WHEN_ARMED` (Config.h) now detaches when `ARM` is received. |
| Stepper | Same code, moved to `Motion.cpp`; `setup1()`/`loop1()` just call `motion::begin()` / `motion::service()`. |
| Wire protocol | Unchanged (proto 2). Firmware version is `0.5`. |

## Tests

```
sh tools/host_tests/run_tests.sh      # needs g++ (C++17); Linux, macOS or WSL
```

It compiles the four libraries and the **whole firmware** against small stubs of the Arduino API and
checks command parsing and routing, LED sequences, servo settling, ADXL372 register writes, impact
detection, trace encoding (CRC32/base64) and a full session: boot, commands over USB and UART,
homing, yaw, tilt, LEDs, arm → impact → `TRACE`.

## Verification status

- Host tests above pass (libraries and firmware, `-Wall -Wextra` clean).
- **Not yet compiled with the arduino-pico toolchain and not run on hardware.** If the first build
  reports something, the likeliest places are `Serial1.setFIFOSize()` (needs a recent core) and the
  `decltype(SPI)` alias used by the ADXL372 driver; both are one-line fixes.
- The stepper code is a mechanical move of the previous core-1 code. Its behaviour (homing, yaw) is
  exercised in the host simulation with a simulated limit switch, not with a motor.
- Assumed LED wiring: GP9..GP11 = left column top→bottom (red, amber, green), GP12..GP14 = right
  column. Change `LED_PINS` or the layout if yours differs.
