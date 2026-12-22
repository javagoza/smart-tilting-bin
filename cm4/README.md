# Tiltie smart bin: Raspberry Pi CM4 application

The "main system" of Tiltie. It reads the **impact footprint** from the Pico, takes a **photo** with the
USB camera, asks the **classification API**, shows the answer on the **20 x 4 LCD** and with the **LEDs**,
lets you **override it with touch-free gestures**, and tells the Pico to move the tray.

```
                       USB camera (+ microphone)
                              |
 CN0569 gesture sensor --I2C3--+--- Raspberry Pi CM4 ---HTTPS---> classification API
 RW1063 20x4 LCD ------I2C1---+        |
                                      +--- UART (/dev/ttyAMA0, 921600) or USB ---> Raspberry Pi Pico
                                                                                    (ADXL372, stepper, servo, LEDs)
```

## One drop, step by step

1. The Pico is **armed** and the LEDs are steady **green**: the LCD says *Drop an item on the tray*.
2. An item lands. The Pico reports `! IMPACT` (about 0.3 s later, when its 323 ms capture is complete).
   With the default `detection.mode = "presence_impact"` the impact only counts if the gesture sensor saw
   something over the tray around that moment (see [How a drop is detected](#how-a-drop-is-detected)).
3. The CM4 takes a **photo**, downloads the **vibration footprint** (`TRACE`, CRC checked) and, if enabled,
   cuts the last second of **audio**. The LEDs turn **red** while it works.
4. It calls `POST /api/v1/classify`. The footprint is sent only if the capture is clean (no lost samples, no
   motor moving); otherwise the service gets the photo alone. Everything is stored in `data/drops/`.
5. The 4 x 20 text prepared by the API goes to the LCD and the LEDs light the destination **corner**
   (C1 Paper, C2 Packaging, C3 Organic Waste, C4 General Waste).
6. For `decision_window_s` (3 s) the user can intervene with a gesture. Then the bin moves the tray,
   re-arms and is ready again.

| Situation | What the bin does |
|---|---|
| `ACTUATE_COMPARTMENT` | Shows it, waits for the decision window, moves to the container |
| `REMOVE_ITEM` (unsupported waste) | LEDs flash, LCD says what to remove, waits `remove_wait_s` or a CLICK |
| `MANUAL_CLASSIFICATION_REQUIRED`, API error, camera error, timeout | Opens the **manual selection** (LEDs amber) |
| User disagrees | Gesture DOWN / LEFT / RIGHT opens the manual selection |
| Link lost, mechanical error | ERROR screen, LEDs flash, retries every 10 s or on CLICK |

### How a drop is detected

`[detection] mode` decides what starts an analysis:

| `mode` | Starts when | Vibration trace | Needs |
|---|---|---|---|
| `impact` | the Pico reports an impact | yes | Pico accelerometer |
| `presence` | the gesture sensor sees something appear over the tray, after `presence_settle_ms` | no (there is no impact) | gesture sensor |
| `presence_impact` (default) | an impact **and** presence over the tray at the moment of the impact or up to `presence_window_ms` before it | yes | both |

In `presence_impact` a knock on the bin that nobody put an item through is discarded: it is logged, the Pico
is armed again without touching the LCD or the LEDs, and nothing is sent to the API. The bin is deaf for
the short time (~0.1 s) that the Pico needs to measure its baseline again.

Details worth knowing:

- The Pico sends `! IMPACT` when its capture ends, ~312 ms *after* the hit. The controller subtracts
  `impact_latency_ms` (320) from the arrival time before comparing it with the presence, so
  `presence_window_ms` is measured from the real impact. `presence_tolerance_ms` allows for the error of that estimate.
- Presence is a state, not a moment: a hand that is still over the tray when the item lands also counts.
- In `presence` mode the Pico is not armed (the accelerometer is not used) and a new drop needs a fresh
  *appearance*: if something stays over the tray, nothing new starts until it leaves and something arrives again.
- Every drop in `drops.jsonl` records its `trigger` and, in `presence_impact`, `presence_lead_ms` (how long before
  the impact the presence began). Use it to tune `presence_window_ms` with real data.
- The range of the presence detection is set by `gesture.presence_on` / `presence_off`. The baseline is measured at
  start-up, so **start the bin with the tray empty**. `presence` and `presence_impact` need `gesture.enabled = true`
  (the configuration is rejected otherwise).

### Gestures

| State | Gesture | Effect |
|---|---|---|
| Decision window | UP or CLICK | confirm now |
| | DOWN, LEFT or RIGHT | "that is wrong": choose a container |
| Manual selection | LEFT / RIGHT | previous / next container (starts on the API's suggestion) |
| | UP or CLICK | confirm: sends the label to `POST /api/v1/samples` and moves there |
| | DOWN | cancel: take the item off the tray |
| Waiting for removal | CLICK | the item is gone |
| Error | CLICK | retry now |

Manual choices are what builds the training dataset: `source` is `user_correction` when the user overrode the
bin and `manual_unclassified` when the service asked for help. If the API is unreachable the label is kept in the
local `drops.jsonl` (`"saved": false`).

### The mirror LED panel

A second panel, identical to the Pico's (the same 6 LEDs in the same positions, through a ULN2003), can be
driven by the CM4. It repeats **everything sent to the Pico's panel**, so both always show the same state.
It is off by default (`[leds] enabled = false`).

| LED | Position | Pico | CM4 (BCM) | Header pin |
|---|---|---|---|---|
| 0 | left, red (container 1) | GP9 | 13 | 33 |
| 1 | left, amber | GP10 | 19 | 35 |
| 2 | left, green (container 4) | GP11 | 16 | 36 |
| 3 | right, red (container 2) | GP12 | 26 | 37 |
| 4 | right, amber | GP13 | 20 | 38 |
| 5 | right, green (container 3) | GP14 | 21 | 40 |

GND is on header pins 34 and 39. The pins are free on the Waveshare CM4-NANO-A (every header GPIO goes only to
the connector there) and do not clash with I2C1, UART0, the I2C3 bus, or the optional `backlight_gpio`, `cs_gpio`
and `int_gpio`; `[leds] pins` is checked at start-up and a conflict is reported with its reason. All six are
GPIO 9 or higher, which are pulled down at boot, so the LEDs stay off until the program drives them. Wire it with
the board switched off.

```
[leds]
enabled = true       # needs  pip install tiltie[gpio]  and the user in the "gpio" group
```

How it works:

- `PicoLink.command()` hands every command line to a **command observer** before sending it. The mirror
  accepts `ANIM <NAME> [ms]`, `ANIM STOP` and `LED <n> <0|1>` under the firmware's own parsing rules (what the
  Pico would answer `ERR` to is not applied here either), so nothing that reaches the Pico's panel can be missed,
  whoever sends it.
- It acts **when the command is sent, not when the Pico answers**: with the Pico unplugged or silent, an error is
  still flashed on the CM4's panel. (The Pico's panel keeps its last state then.)
- `drivers/led_engine.py` is a line-by-line port of the firmware's `TiltieLeds.cpp`. `tests/data/led_vectors.json`
  holds the LED masks that the real C++ produces for 20 scenarios; the tests demand identical output, and
  `python tools/gen_led_vectors.py --check` (needs `g++`) tells if the firmware code has changed since.
- Animations run on a thread of their own and start at the time the command was sent, so `FLASH` blinks in
  phase with the Pico's (a few milliseconds apart at most). `PLAY` is random on each panel, so it differs.
- With the mirror enabled, `ANIM STOP` is sent when the controller connects to the Pico and when the program
  exits, so both panels start and end dark. Without the mirror, the traffic to the Pico is exactly as before.
- If the GPIO cannot be opened (no libgpiod, no permission) the error is logged and the bin works without the
  mirror. `selftest` and `leds-demo` fail loudly instead.

`python -m tiltie leds-demo --config ...` lights each LED in turn (to check the wiring order) and then runs the 11
animations on both panels at once. `python -m tiltie simulate` with `[leds] enabled = true` prints the panel as
`cm4 leds  L[R..]  R[...]`.

## Repository layout

```
src/tiltie/
  app.py                  wiring and CLI (run | simulate | selftest | lcd-demo | leds-demo)
  controller.py           the state machine
  config.py, events.py    configuration (TOML) and the event bus
  drivers/
    pico_link.py          threaded client of the Pico protocol (reconnects, CRC-checked traces)
    lcdrw1063.py          improved version of your LCD library (see below)
    cn0569/               your gesture sensor driver, vendored unchanged
    camera.py             USB camera (OpenCV) and optional microphone ring buffer
    gpio.py               optional GPIO outputs (LCD backlight / chip select, the mirror LEDs)
    led_engine.py         the LED animations: a port of the Pico's TiltieLeds.cpp
    led_command.py        parser of ANIM / LED with the firmware's rules
    led_mirror.py         the CM4's mirror LED panel: queue, thread, GPIO / console outputs
  services/
    gesture_service.py    runs the sensor in a thread, merges both sensors, posts events
    presence.py           remembers recent presence intervals ("was something over the tray at time T?")
    display.py            the screens (only rewrites the rows that changed)
    classifier.py         client of the classification API
    datalog.py            one folder per drop for the dataset
  testing/fakes.py        simulated Pico / LCD / camera / classifier (tests and --simulate)
config/tiltie.toml        every setting, commented
deploy/tiltie.service     systemd unit
docs/                     architecture, Pico protocol, OpenAPI file, LCD data sheets
tools/gen_led_vectors.py  regenerates tests/data/led_vectors.json from the firmware's C++
tests/                    216 tests, no hardware needed
```

## Try it on a PC (no hardware)

```
python3 -m venv .venv && . .venv/bin/activate
pip install -e .[dev]
./run_tests.sh                      # 67 tests
python -m tiltie simulate           # the whole bin, driven from the keyboard
```

In `simulate` a fake Pico, camera and classifier run behind the real controller and the LCD is drawn in the
terminal. Keys (then Enter): `i` impact only (a knock: discarded in `presence_impact`), `i 9` a hard impact, `d` next
capture is dirty, `h` a hand drops an item (presence, then impact, then the hand leaves), `p` / `a` presence /
absence over the tray, `u n l r c` gestures UP / DOWN / LEFT / RIGHT / CLICK, `q` quit. The fake classifier answers Paper, Packaging, REMOVE, MANUAL and
Organic in turn.

## Install on the CM4

**1. Interfaces** (`/boot/firmware/config.txt`, then reboot):

```
dtparam=i2c_arm=on,i2c_arm_baudrate=100000  # LCD I2C1
dtoverlay=i2c-gpio,bus=3,i2c_gpio_sda=17,i2c_gpio_scl=27,i2c_gpio_delay_us=5  # gesture I2C3
enable_uart=1
dtoverlay=disable-bt                # only on CM4 variants with wireless: frees the PL011 UART for GPIO14/15
```

Remove every serial console option from `/boot/firmware/cmdline.txt`:

```
console=serial0,115200
console=ttyAMA0,115200
console=ttyS0,115200
```

Keep `console=tty1` and the real `root=PARTUUID=...` value for the SD card. Do not replace the
PARTUUID with literal dots. A recovered line must use `cfg80211.ieee80211_regdom=ES`. Check that
`ls -l /dev/serial*` shows `serial0 -> ttyAMA0`: a PL011 UART. Do not use the mini-UART at 921600 baud.

**2. Wiring** (everything is 3.3 V)

| CM4 | Pico | Notes |
|---|---|---|
| GPIO14 (TXD0, pin 8) | GP1 (RX) | |
| GPIO15 (RXD0, pin 10) | GP0 (TX) | |
| GND | GND | common ground |
| GPIO2 / GPIO3 (pins 3 / 5) | | I2C1 to the LCD (0x3C) |
| GPIO17 / GPIO27 (pins 11 / 13) | | I2C3 to the CN0569 Pmod (0x64), bit-banged bus |
| USB | | camera (and its microphone) |

**3. Software**

```
sudo apt install python3-venv python3-opencv i2c-tools libportaudio2 libgpiod2
sudo usermod -aG dialout,i2c,gpio,video,audio $USER      # log out and in again
sudo mkdir -p /opt/tiltie /etc/tiltie && sudo chown $USER /opt/tiltie
cp -r . /opt/tiltie && cd /opt/tiltie
python3 -m venv --system-site-packages venv              # reuses apt's OpenCV
./venv/bin/pip install -e .[audio,gpio]
sudo cp config/tiltie.toml /etc/tiltie/tiltie.toml       # edit it
```

**4. Check each device, one by one**

```
i2cdetect -y 1                                  # LCD: expect 3c
i2cdetect -y 3                                  # CN0569: expect 64
./venv/bin/python -m tiltie selftest --config /etc/tiltie/tiltie.toml
./venv/bin/python -m tiltie lcd-demo --config /etc/tiltie/tiltie.toml
./venv/bin/python -m tiltie leds-demo --config /etc/tiltie/tiltie.toml   # only with [leds] enabled
```

`selftest` checks the Pico (protocol 2), the LCD, the gesture sensor, the camera and the API health (and the
mirror LED panel when it is enabled), and prints PASS / FAIL for each.

**5. Run it as a service**

```
sudo cp deploy/tiltie.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now tiltie
journalctl -u tiltie -f
```

## The mechanics are switched off by default

`[actuation] enabled = false`: the bin shows its decision on the LCD and the LEDs but **does not move the
tray**. To enable it, give each container a list of Pico steps in `config/tiltie.toml`:

```toml
[actuation]
enabled = true
[actuation.steps]
1 = ["YAW 0",  "TILT -30", "WAIT 600", "TILT 0"]
```

Steps are `YAW 0|90`, `TILT -45..45`, `WAIT <ms>` and `HOME`; each move waits for the Pico's `! DONE` (and a
mechanical error stops the sequence and shows the ERROR screen). The angles in the example are placeholders:
the real values depend on your mechanism.

## What changed in the LCD library

`drivers/lcdrw1063.py` keeps the public names of https://github.com/javagoza/lcdrw1063 (`Lcd`,
`CustomCharacters`, `I2CDevice`, `lcd_display_string`, `lcd_display_buffer`, `lcd_clear`, ...) and fixes what
matters for a service that runs for months:

| Before | Now |
|---|---|
| a new `SMBus` opened for every write | one persistent bus handle, serialised with a lock, injectable for tests |
| `i2cdetect` sub-process and `RPi.GPIO` import at start-up | bus number is a parameter; no sub-process, no `RPi.GPIO` |
| any I2C hiccup raised or was ignored | transient errors retried, then reported as `LcdError` |
| Clear Display then Return Home back to back | each waits for its execution time (0.76 ms in the RW1063 data sheet, 1.5 ms used) |
| fixed 20 x 4, 1-based lines | `cols` / `rows` parameters, plus 0-based `set_cursor`, `cursor_pos`, `write_line`, `write_lines` |
| short text left old characters on the line, long text wrapped | lines are padded and truncated; non-ASCII text is transliterated (`n` for the n with tilde) |
| no progress bar | `CustomCharacters.load_progress_bar_characters()` and `progress_codes()` |
| TODO: backlight and CS ports | optional `backlight` / `chip_select` callables, wired to GPIO by `drivers/gpio.py` |

## Verification status

- **216 tests pass on a PC** with simulated hardware: configuration, the LCD driver (instruction sequence, row
  addresses, padding, retries, custom characters), the Pico link (replies, events, CRC-checked traces, corruption
  retry, timeouts, threads, reconnection), the gesture service (both-sensor merge, error retry, recalibration),
  the API client against the OpenAPI schema, the screens, and the whole state machine end to end (happy path,
  gestures, manual selection, API/camera failure, dirty captures, mechanical error and recovery, cable pulled,
  Pico reboot), the detection modes, and the mirror LED panel (its animations against masks generated from the
  Pico's real C++, the command parser, the libgpiod v1 and v2 paths with a fake `gpiod`, and the replication of
  a whole session). `python -m tiltie simulate` also runs as a real process.
- **The mirror LED panel has not been run on hardware yet**: `drivers/gpio.py` has only been exercised with a fake
  `gpiod`. Run `leds-demo` once wired.
- **Verified on the CM4.** The Pico firmware reports protocol 2 over `/dev/ttyAMA0` at 921600 baud, the LCD
  responds on I2C1 at address `0x3c`, the CN0569 responds on I2C3 at address `0x64`, and the USB camera
  provides a JPEG. A complete `selftest` pass includes Pico, LCD, gesture sensor, camera and API health.
- The API client follows `docs/tiltie-openapi.yaml`, and the live health endpoint has reported `ready=True` on the CM4.
- `[audio]` is off by default: it assumes the camera's microphone is an ordinary USB audio input.

## Open decisions

1. **Mechanics per container** (`actuation.steps`): needs the real YAW / TILT sequence for each of the four containers.
2. **Gesture roles** are a proposal (tables above); they are constants at the top of `controller.py`.
3. **LCD backlight / CS**: set `backlight_gpio` / `cs_gpio` only if they are wired to the CM4.
4. **INT line of the gesture sensor**: set `int_gpio` to wait for the FIFO interrupt instead of polling.
5. **Mirror LED panel**: wire it as in the table, set `[leds] enabled = true` and run `leds-demo` to confirm that
   LEDs 0..5 are in the same physical order as the Pico's panel.
