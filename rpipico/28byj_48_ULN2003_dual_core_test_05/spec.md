# Pico firmware

Specification of the firmware of the Raspberry Pi Pico H that controls the mechanism of the Smart Tilting Bin. The CM4 only says which container to use. The Pico moves the mechanism, keeps it safe and reports back.

> Draft specification, written before the firmware. Numeric values are starting points to be tuned on the real mechanism. Items marked **(verify)** depend on documents I have not checked yet.

## Hardware connected to the Pico

| Device | Interface | Pico pins | Connector | Notes |
|---|---|---|---|---|
| Raspberry Pi CM4 (CM4-NANO-A) | UART0, 115200 baud, 8N1, 3.3 V | GP0 (TX), GP1 (RX) | J2 | Command and event link |
| 28BYJ-48 stepper (5 V) with ULN2003 board | 4 digital outputs | GP2, GP3, GP4, GP5 | J3 | Rotation of the tray, 0 to 90 degrees |
| SG90 servo | 1 PWM output | GP6 | J4 | Tilt of the tray, +/-45 degrees |
| CamdenBoss CSM40500A microswitch A | Digital input, internal pull-up | GP7 | J5 | Home position, 0 degrees (NC contact) |
| CamdenBoss CSM40500A microswitch B | Digital input, internal pull-up | GP8 | J5 | End position, 90 degrees (NC contact) |
| Analog Devices EVAL-ADXL372Z | SPI0 + interrupt | GP16 (MISO), GP17 (CS), GP18 (SCK), GP19 (MOSI), GP20 (INT1), 3V3 | J6 | Impact detection |
| 5 V supply | Power | VSYS (through a Schottky diode) | J1 | Also powers the ULN2003 and the servo |
| Pico on-board LED | Digital output | GP25 | - | Status blinking |
| USB (micro-B) | USB | - | - | Programming and optional debug console |
| Support components | - | - | - | 470-1000 uF at the servo, 100 nF at each switch input, Schottky diode |

Not connected to the Pico: camera, microphone, OLED, IR gesture sensor and status LEDs. They belong to the CM4. The detailed wiring is in [WIRING.md](WIRING.md).

## Functions

### 1. Motion

- **Container positioning:** receives a container (0 to 3) and decides whether to tilt only or to rotate first.
- **Rotation:** drives the 28BYJ-48 in half steps (1024 half steps for 90 degrees) with an acceleration ramp, and switches the coils off when it stops.
- **Tilt:** drives the SG90 with hardware PWM, with speed ramps, a calibration offset and a limited range (45 to 135 degrees of servo angle).
- **Full sequence:** rotate if needed and stop, tilt to the correct side, wait for the object to slide, return to 0 degrees, and report that it is done.
- **Rest:** after returning to 0 degrees the servo PWM can be released, so the counterweight centres the tray and there is no jitter.

### 2. Homing and calibration

- **Finding zero:** on start-up and on request, moves the rotation slowly towards switch A, stops as soon as it triggers and sets the origin. Switch B is checked at 90 degrees.
- **Switch filtering:** software debounce. The NC contact makes a broken wire read as "pressed", so it stops the motion.
- **Settings in flash:** servo offset, step offset after the switch triggers and the dwell time survive a reset.
- **Service moves:** move the rotation a few steps or set the servo to an angle, to calibrate from a terminal.

### 3. Safety

- **Impact stop:** if the accelerometer exceeds a configurable threshold, it switches off the motors and the servo, tells the CM4 and locks until it gets a re-arm command.
- **Link watchdog:** if the CM4 is silent for a few hundred milliseconds during a move, it stops and releases the coils.
- **Processor watchdog:** resets the Pico if the program hangs.
- **Motion errors:** switch not triggered where expected, triggered when it should not be, or both triggered together.
- **Defined states:** a new move is never accepted while another is running.

### 4. Accelerometer (ADXL372)

- **Start-up:** configures SPI and reads the identification register. **(verify)** the register map in the datasheet.
- **Impact detection:** uses the INT1 line and the threshold features of the chip, or reads samples and computes the peak in software. Reports the peak value in g.
- **Capture trigger:** sends an impact event with a timestamp, so the CM4 can cut the audio window from its circular buffer.
- **Event types:** a very strong hit (vandalism, or a very heavy object) causes the emergency stop. A normal falling object only sends a notice.

### 5. Communication with the CM4

- **Commands:** `MOVE`, `HOME`, `TILT`, `YAW`, `STOP`, `RELEASE`, `ARM`, `GET`, `SET`, `SAVE`, `STATUS`, `TEST`, `PING`, `VERSION`.
- **Responses and events:** `OK`, `ERR`, and asynchronous events that start with `!`.
- **Plain text:** easy to test with a serial terminal.

### 6. Diagnostics and tasks

- **Self-test:** reads the switches and the ADXL372 ID and does a short test move.
- **On-board LED:** one blink pattern for each state.
- **Two cores:** core 0 handles the protocol, the state machine, the servo and the settings. Core 1 generates the steps and watches the accelerometer with strict timing.
- **Two UARTs:** listens for instructions via both UART ports (Serial and Serial1). This allows the CM4 to communicate while simultaneously connecting to a PC for debugging tasks.

## Containers and positions

Container `n` is at the angle `90 x n` degrees around the axis, as in the OpenSCAD model.

| Container | Fraction | Rotation (yaw) | Tilt |
|---|---|---|---|
| 0 | Packaging | 90 degrees | +45 |
| 1 | Paper | 0 degrees | -45 |
| 2 | Organic | 90 degrees | -45 |
| 3 | General waste | 0 degrees | +45 |

Positive tilt raises the +Y side of the tray, and the refuse falls towards the other side. The servo direction depends on the yoke style (it is reversed in the compact yoke), so keep the sign in a setting.

## State machine

```
BOOT -> SELFTEST -> UNHOMED -> HOMING -> IDLE <-> MOVING
                                           |
              any state ------------------>+--> ALARM (locked) --ARM, HOME--> UNHOMED
              fault ----------------------> ERROR  --RESET--> BOOT
```

- `MOVE` is only accepted in `IDLE`.
- `STOP` in `MOVING` releases the coils, so the rotation position is unknown and the state goes to `UNHOMED`.
- `ALARM` is left only with `ARM`, followed by `HOME`.

## Protocol

Text lines ending in `\n`, 115200 baud, 8N1. Every command gets exactly one immediate response. Events that start with `!` can arrive at any time.

### Commands

| Command | Response | Description |
|---|---|---|
| `PING` | `OK PONG` | Link check |
| `VERSION` | `OK fw=0.1 proto=1` | Firmware and protocol versions |
| `STATUS` | `OK state=IDLE yaw=0 tilt=0 homed=1 swA=1 swB=0 peak=0.0 locked=0` | Current state |
| `HOME` | `OK`, then `! HOMED` | Finds the zero of the rotation |
| `MOVE n` | `OK`, then `! DONE n` | Moves to container `n` (0 to 3) |
| `TILT deg` | `OK`, then `! DONE` | Manual tilt, -45 to 45 |
| `YAW deg` | `OK`, then `! DONE` | Manual rotation, only 0 or 90 |
| `STOP` | `OK` | Stops at once and releases the motors |
| `RELEASE` | `OK` | Releases the coils and the servo |
| `ARM` | `OK` | Clears an alarm (then `HOME` is needed) |
| `GET key` | `OK key=value` | Reads a setting |
| `SET key value` | `OK` | Changes a setting in RAM |
| `SAVE` | `OK` | Writes the settings to flash (only in `IDLE`) |
| `TEST` | `OK selftest=pass` or `ERR code` | Self-test |

### Events

| Event | Meaning |
|---|---|
| `! HOMED` | Homing finished |
| `! DONE n` | Move to container `n` finished |
| `! LIMIT A` or `! LIMIT B` | A switch triggered |
| `! IMPACT g t_ms` | Impact with peak value `g`, `t_ms` milliseconds after boot |
| `! ALARM reason` | The mechanism has locked (`IMPACT`, `LINK`, `LIMIT`) |
| `! ERR code` | An error happened during a move |

### Error codes

| Code | Meaning |
|---|---|
| `BAD_CMD` | Unknown command |
| `BAD_ARG` | Missing or out of range argument |
| `BUSY` | A move is already running |
| `LOCKED` | In `ALARM`: use `ARM` |
| `NOT_HOMED` | Homing needed first |
| `HOME_TIMEOUT` | Switch not reached in the expected steps |
| `LIMIT_UNEXPECTED` | A switch triggered where it should not |
| `LIMIT_BOTH` | Both switches read "pressed" (wire fault) |
| `LINK_LOST` | No contact with the CM4 during a move |
| `ACCEL_FAIL` | The ADXL372 does not answer |
| `SERVO_RANGE` | Angle outside the allowed range |
| `FLASH_FAIL` | Settings could not be saved |

### Example

```
CM4:  HOME
Pico: OK
Pico: ! HOMED
CM4:  MOVE 2
Pico: OK
Pico: ! DONE 2
Pico: ! IMPACT 18.4 123456
```

## Settings (`GET` and `SET`)

| Key | Default | Meaning |
|---|---|---|
| `servo_offset` | 0 | Offset of the servo centre, degrees |
| `servo_sign` | 1 | Direction of the tilt (1 or -1) |
| `tilt_angle` | 45 | Tilt used when sorting, degrees |
| `servo_speed` | 90 | Tilt speed, degrees per second |
| `dwell_ms` | 1200 | Time with the tray tilted, for the object to slide |
| `home_hz` | 120 | Step rate while homing |
| `move_hz` | 400 | Cruise step rate, about 2.6 s for 90 degrees |
| `accel_hz_s` | 600 | Acceleration of the steps |
| `home_offset` | 0 | Steps to move after switch A triggers to reach the true zero |
| `impact_g` | 15 | Threshold of the emergency stop, g |
| `link_ms` | 500 | Link watchdog time during a move |

The values are starting points. Take the real ones from the tests. Hold the stepper below about 120 Hz when it needs its full torque, and keep homing slow.

## Implementation notes

- **Tooling:** Arduino IDE with the arduino-pico core, board "Raspberry Pi Pico". MicroPython is an option, but it is less deterministic for stopping at the switches.
- **Step timing:** a hardware timer interrupt on core 1 generates the steps. It never waits for the UART.
- **Servo:** hardware PWM. The ramps are computed in the main loop.
- **Flash:** the settings are stored in a flash sector. A flash write stops both cores for a moment, so `SAVE` is only accepted in `IDLE`.
- **Watchdog:** enable the processor watchdog and feed it only from the main loop, so a frozen loop resets the Pico.
- **Resets:** after a reset the position is unknown, so the Pico starts in `UNHOMED` with the coils and the servo released.

## Test plan

1. Link: `PING`, `VERSION`, `STATUS` from a terminal.
2. Stepper alone: 1024 steps and compare with 90 degrees measured.
3. Servo alone: 90, 45 and 135 degrees, centre offset, speed ramps.
4. Switches: reading, debounce and the NC fail-safe (unplug one).
5. Homing: repeatability of the zero over 50 runs.
6. Accelerometer: ID read, noise level and impact threshold with known hits.
7. Full sequence: `MOVE 0` to `MOVE 3` in all orders, with the stopwatch.
8. Faults: cut the UART during a move, unplug a switch, hit the base.
9. Long run: a few thousand cycles, watching the temperature of the motor and the driver.
FIRMWARE.md