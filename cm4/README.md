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

**Contents:**
[One drop, step by step](#one-drop-step-by-step) ·
[How a drop is detected](#how-a-drop-is-detected) ·
[Gestures](#gestures) ·
[The mirror LED panel](#the-mirror-led-panel) ·
[Repository layout](#repository-layout) ·
[Try it on a PC](#try-it-on-a-pc-no-hardware) ·
[**Command line**](#command-line) ·
[Install on the CM4](#install-on-the-cm4) ·
[**Configuration reference**](#configuration-reference) ·
[The mechanics](#the-mechanics-are-switched-off-by-default) ·
[Verification status](#verification-status) ·
[Open decisions](#open-decisions).
Architecture diagrams: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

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
tests/                    the test suite, no hardware needed
```

## Try it on a PC (no hardware)

```
python3 -m venv .venv && . .venv/bin/activate
pip install -e .[dev]
./run_tests.sh                      # the whole test suite
python -m tiltie simulate           # the whole bin, driven from the keyboard
```

In `simulate` a fake Pico, camera and classifier run behind the real controller and the LCD is drawn in the
terminal. Keys (then Enter): `i` impact only (a knock: discarded in `presence_impact`), `i 9` a hard impact, `d` next
capture is dirty, `h` a hand drops an item (presence, then impact, then the hand leaves), `p` / `a` presence /
absence over the tray, `u n l r c` gestures UP / DOWN / LEFT / RIGHT / CLICK, `q` quit. The fake classifier answers Paper, Packaging, REMOVE, MANUAL and
Organic in turn.

## Command line

```
python -m tiltie <command> [--config FILE] [-v]
tiltie <command> [--config FILE] [-v]          # the same: pip installs a "tiltie" script
```

| Command | What it does | Hardware |
|---|---|---|
| `run` | Starts every service and the controller and runs until Ctrl-C or SIGTERM, then closes the devices (and, with the mirror LED panel enabled, turns both panels off). This is what the systemd unit runs. | everything configured |
| `simulate` | The real controller with a fake Pico, camera and classifier; the LCD (and the mirror LED panel, if `[leds] enabled`) is drawn in the terminal. Driven from the keyboard, see below. Without `--config` the drop log goes to `/tmp/tiltie-sim-drops`; with it, to that file's `data.dir`. | none |
| `selftest` | Checks each device on its own and prints `PASS`, `FAIL` or `SKIP` for each: Pico (protocol 2), LCD, gesture sensor, mirror LEDs, camera and API health. `lcd`, `gesture` and `leds` are skipped when disabled in the configuration. Exit status 1 if any check fails. | the devices |
| `lcd-demo` | Draws the splash, idle, classification and manual-selection screens (and a progress bar on the real LCD). | LCD |
| `leds-demo` | Lights each LED in turn, to check the wiring order, then runs the 11 animations on the Pico's panel and on the CM4's at once. The Pico is optional: the mirror panel acts either way. Needs `[leds] enabled = true`, otherwise it prints why and exits with 1. | mirror LED panel |

| Option | Meaning |
|---|---|
| `--config FILE` | TOML configuration file (see the [Configuration reference](#configuration-reference)). Without it the built-in defaults are used, which are **not** the wiring of this project (for example `gesture.bus` is 1, not 3): use `config/tiltie.toml`. A missing or invalid file stops the program with the error as the last line of a traceback and exit status 1. |
| `-v`, `--verbose` | Log at DEBUG level instead of INFO. |
| `-h`, `--help` | Usage and the list of commands. |

Exit status: `0` ok, `1` configuration error, failed `selftest` check or disabled `leds-demo`, `2` wrong
arguments. Logs go to stderr as `time LEVEL logger: message`; under systemd read them with
`journalctl -u tiltie -f`. There are no environment variables. `SIGTERM` and Ctrl-C stop `run` and `simulate`
cleanly.

**Keys of `simulate`** (type the key, then Enter):

| Key | Effect |
|---|---|
| `i` / `i 9` | an impact only, of 4 g / of 9 g (in `presence_impact` mode a knock like this is discarded) |
| `d` | the next capture is dirty (the trace is not sent) |
| `h` | a hand drops an item: presence, then the impact, then the hand leaves |
| `p` / `a` | presence / absence over the tray |
| `u` `n` `l` `r` `c` | gesture UP / DOWN / LEFT / RIGHT / CLICK |
| `q` | quit |

**Other scripts**

| Script | Purpose |
|---|---|
| `./run_tests.sh [pytest options]` | runs the test suite on a PC (`pip install -e .[dev]` first) |
| `python tools/gen_led_vectors.py [--check]` | regenerates `tests/data/led_vectors.json` from the firmware's C++ (needs `g++`); `--check` only reports whether it is up to date |
| `deploy/deploy.ps1 -HostName HOST -User USER [-RemotePath /opt/tiltie]` | from Windows: packs the project, uploads it with `scp` and runs `setup_cm4.sh` on the CM4 over `ssh` (sudo asks for a password) |
| `deploy/setup_cm4.sh [REMOTE_PATH] [USER]` | on the CM4, as root (`REMOTE_PATH` defaults to `/opt/tiltie`, `USER` to `$SUDO_USER`): installs the apt packages, creates `REMOTE_PATH/.venv`, runs `pip install -e .[camera,gpio]` and writes and enables `/etc/systemd/system/tiltie.service` for `REMOTE_PATH/config/tiltie.toml` |

**Optional dependencies** (`pip install -e .[extra]`)

| Extra | Installs | Needed for |
|---|---|---|
| *(none)* | `pyserial`, `smbus2`, `requests` | the Pico link, the I2C devices and the API |
| `camera` | `opencv-python-headless` | the USB camera (or use apt's `python3-opencv`) |
| `audio` | `sounddevice` | the microphone (`[audio] enabled`) |
| `gpio` | `gpiod>=2.0` | `lcd.backlight_gpio`, `lcd.cs_gpio`, `gesture.int_gpio` and the `[leds]` panel; the code also works with the libgpiod 1.x Python bindings if those are what is installed |
| `dev` | `pytest` | the tests |
| `all` | `camera` + `audio` + `gpio` | everything on the bin |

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
sudo cp tiltie.service /etc/systemd/system/    # edit User, paths and config location first
sudo systemctl daemon-reload && sudo systemctl enable --now tiltie
journalctl -u tiltie -f
```

The service user needs the groups `dialout` (serial port), `i2c` (LCD and gesture sensor), `gpio` (INT, backlight and
the mirror LEDs), `video` (camera) and `audio` (microphone). `tiltie.service` lists them; the unit that
`deploy/setup_cm4.sh` writes for itself lists only `i2c,dialout,video,render`, so with that script add the user to
`gpio` (and `audio` if used) yourself: `sudo usermod -aG gpio,audio USER`.

## Configuration reference

The configuration is a [TOML](https://toml.io) file passed with `--config`. **Every key is optional**: what is
missing keeps the default in the tables below. A key that does not exist, or a table where a value is expected, is an
error (`unknown configuration key: detection.mod`), so a typo never goes unnoticed. Values are not type-checked when the
file is read, so use the types shown. Hexadecimal integers (`0x3C`) are allowed. Suffixes: `_s` seconds, `_ms`
milliseconds, `_hz` hertz; every `*_gpio`, `gpio` number and `pins` entry is a **BCM** number. TOML has no null: where the
default is `none`, leave the key out (or comment it).

Two files are shipped, both with every setting commented:

- **`config/tiltie.toml`**: the one to use, for the wiring of this project (the gesture sensor on the bit-banged
  I2C3: `gesture.bus = 3`). Deploying copies it to `/etc/tiltie/tiltie.toml` or uses it in place.
- `tiltie.toml` (project root): the same keys with the gesture sensor on the LCD's bus (`gesture.bus = 1`), which is
  also the built-in default.

Combinations rejected when the file is loaded (the message says how to fix them):

- `detection.mode` must be `impact`, `presence` or `presence_impact`; the last two need `gesture.enabled = true`.
- The four `detection.*_ms` values must not be negative.
- With `leds.enabled = true`: exactly 6 different integers in `leds.pins`, in `0..27`, none of them GPIO 0, 1, 2, 3, 14,
  15, 17 or 27 (ID EEPROM, I2C1, UART0, I2C3), none equal to `lcd.backlight_gpio`, `lcd.cs_gpio` or `gesture.int_gpio`;
  and `chase_ms`, `flash_ms` and `play_ms` above 0. A disabled panel is not checked.

### `[bin]`

| Key | Type | Default | Meaning |
|---|---|---|---|
| `bin.bin_id` | string | `"tiltie-office-3f-01"` | Identifier of this bin. Sent with every classification and every training sample so the service can tell bins apart. |

### `[pico]`: the link to the Raspberry Pi Pico

| Key | Type | Default | Meaning |
|---|---|---|---|
| `pico.port` | string | `"/dev/ttyAMA0"` | Serial port. UART0 of the CM4 (GPIO14/15) is `/dev/ttyAMA0` once the console is disabled; use `/dev/ttyACM0` for the Pico's USB cable (`COMx` on Windows). |
| `pico.baudrate` | int | `921600` | UART speed. Ignored over USB. |
| `pico.command_timeout_s` | float | `3.0` | How long to wait for the reply to a command before giving up with a timeout. |
| `pico.reconnect_s` | float | `2.0` | Pause between attempts to open the port again after a failure or a disconnection. |
| `pico.home_on_start` | bool | `true` | Re-home the tray whenever the controller connects to the Pico (start-up, reconnection, Pico reset). With `false` it skips homing and goes straight to arming: the tray must already be at home. |

### `[lcd]`: the 20x4 LCD (RW1063, I2C)

| Key | Type | Default | Meaning |
|---|---|---|---|
| `lcd.enabled` | bool | `true` | With `false` no LCD is used and the screens are printed in the terminal (as in `simulate`). |
| `lcd.bus` | int | `1` | I2C bus number (`/dev/i2c-N`). Bus 1 is GPIO2 (SDA) / GPIO3 (SCL). |
| `lcd.address` | int | `0x3C` | 7-bit I2C address. |
| `lcd.cols` | int | `20` | Characters per row. The screens are laid out for 20. |
| `lcd.rows` | int | `4` | Rows. The screens are laid out for 4. |
| `lcd.backlight_gpio` | int | `none` | GPIO that switches the backlight, driven high at start. Leave out when it is not wired. Needs the `gpio` extra. |
| `lcd.cs_gpio` | int | `none` | GPIO wired to the controller's CS / mode pin, driven high at start. Leave out when it is not wired. |
| `lcd.gpio_chip` | string | `"/dev/gpiochip0"` | GPIO controller that the two pins above belong to. |

### `[gesture]`: touch-free input and presence (EVAL-CN0569-PMDZ)

The levels below are the sum of the 4 channels of one of the two sensors above a baseline that is measured at
start-up: **start the bin with the tray empty and your hands away**.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `gesture.enabled` | bool | `true` | With `false` there are no gestures: a decision is confirmed after its window, a manual selection times out, and `detection.mode` must be `impact`. |
| `gesture.bus` | int | `1` | I2C bus of the Pmod. Set `3` for the bit-banged bus of this project's wiring (`config/tiltie.toml` does). |
| `gesture.address` | int | `0x64` | 7-bit I2C address. |
| `gesture.fs_hz` | int | `512` | Sampling rate of the sensor, 1 to 2000. |
| `gesture.l_thresh` | int | `1000` | A sensor counts as "touched" while its level is above this. Lower = more sensitive. |
| `gesture.d_thresh` | float | `0.07` | Distance that the hand must travel, in the sensor's normalised position, between the start and the end of a gesture. Shorter is a CLICK, longer is a swipe whose direction is the dominant axis. |
| `gesture.int_gpio` | int | `none` | GPIO of the Pmod's INT pin: wait for the FIFO interrupt instead of polling. Needs the `gpio` extra. |
| `gesture.int_active_low` | bool | `false` | Polarity of the INT pin. |
| `gesture.gpio_chip` | string | `"/dev/gpiochip0"` | GPIO controller that `int_gpio` belongs to. |
| `gesture.merge_window_s` | float | `0.35` | Both sensors usually see the same swipe: detections closer than this become one gesture. |
| `gesture.presence_on` | int | `600` | Level above which something is "over the tray". Higher = shorter range; this is how the sensor's range (about 20 cm) is tuned. |
| `gesture.presence_off` | int | `300` | Level below which it has left. Keep it lower than `presence_on` (hysteresis). |
| `gesture.presence_on_frames` | int | `2` | Consecutive samples above `presence_on` needed to report presence. |
| `gesture.presence_off_frames` | int | `10` | Consecutive samples below `presence_off` needed to report absence. |

### `[camera]`: the USB camera

| Key | Type | Default | Meaning |
|---|---|---|---|
| `camera.device` | string | `"/dev/video0"` | V4L2 device path, or a camera index as text (`"0"`). |
| `camera.width` | int | `1280` | Requested capture width, in pixels. |
| `camera.height` | int | `720` | Requested capture height, in pixels. |
| `camera.warmup_frames` | int | `5` | Frames read and discarded before each photo, because a UVC camera buffers and would return an old picture. |
| `camera.max_side` | int | `512` | The photo is downscaled so that its longest side is at most this many pixels (the API recommends 512 or less). |
| `camera.jpeg_quality` | int | `72` | JPEG quality of the photo that is sent and saved. |

### `[audio]`: the impact sound (optional)

| Key | Type | Default | Meaning |
|---|---|---|---|
| `audio.enabled` | bool | `false` | Keep the last second of microphone audio and send it with the photo as `impact_audio`. Needs the `audio` extra. |
| `audio.device` | string | `none` | `sounddevice` input name (text) or index (an integer); leave out for the default input. |
| `audio.sample_rate_hz` | int | `16000` | Sample rate of the recording and of the clip sent. |
| `audio.seconds` | float | `1.0` | Length of the clip: the most recent seconds before the analysis starts, which contain the impact. |

### `[api]`: the classification service

| Key | Type | Default | Meaning |
|---|---|---|---|
| `api.base_url` | string | `"https://tiltie-smart-bin-waste-classification-service.ai.studio"` | Address of the service; `/api/v1/...` is appended. |
| `api.model` | string | `"gemini-3.1-flash-lite"` | Model the service should use. The OpenAPI file lists `gemini-3.1-flash-lite`, `gemini-4-hydrogen`, `gemini-2.5-flash-lite` and `gemini-2.5-flash`. |
| `api.confidence_threshold` | float | `0.72` | Below it the service answers "manual classification required". The bin does not re-check the confidence. The service accepts 0.3 to 0.98. |
| `api.enable_grounding` | bool | `false` | Ask the service to add up to 5 recent human-labelled samples to its prompt. Off by default to save tokens. |
| `api.include_mfcc_features` | bool | `true` | Let the service extract MFCC features from the audio and the vibration trace; the summary it returns is kept with the manual training samples. |
| `api.timeout_s` | float | `30.0` | HTTP timeout of a request. Keep it below `behavior.analysis_timeout_s`. |

### `[detection]`: what starts an analysis

See [How a drop is detected](#how-a-drop-is-detected) for the three modes and the timing.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `detection.mode` | string | `"presence_impact"` | `"impact"` (accelerometer only), `"presence"` (gesture sensor only, no vibration trace) or `"presence_impact"` (an impact counts only with presence over the tray around it). |
| `detection.presence_window_ms` | float | `500.0` | `presence_impact`: how long before the impact the presence may have been seen. |
| `detection.presence_tolerance_ms` | float | `50.0` | `presence_impact`: slack for the error of the estimated impact time (presence seen up to this long after it still counts). |
| `detection.impact_latency_ms` | float | `320.0` | The Pico reports an impact when its 2000-sample capture ends (about 312 ms after the hit); this is subtracted from the arrival time. |
| `detection.presence_settle_ms` | float | `600.0` | `presence`: wait this long after something appears so that the item has settled on the tray. |

### `[leds]`: the CM4's mirror LED panel

See [The mirror LED panel](#the-mirror-led-panel) for the wiring and how it works.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `leds.enabled` | bool | `false` | Drive a second LED panel that repeats everything the Pico's panel shows. Needs the `gpio` extra. |
| `leds.pins` | array of int | `[13, 19, 16, 26, 20, 21]` | BCM number of each LED, in the order of the Pico's `LED_PINS` (GP9 to GP14): left column red, amber, green, then right column red, amber, green. |
| `leds.active_high` | bool | `true` | A high level lights the LED (ULN2003 driver, as on the Pico). With `false` the lines rest high, but once the program exits they are released to their pull-down, which would light an active-low panel. |
| `leds.gpio_chip` | string | `"/dev/gpiochip0"` | GPIO controller of the pins. |
| `leds.chase_ms` | int | `120` | Frame interval of the `CW` and `CCW` animations (same default as the Pico's). |
| `leds.flash_ms` | int | `250` | Half-period of `FLASH`. |
| `leds.play_ms` | int | `100` | Frame interval of `PLAY`. |

### `[behavior]`: timings of the cycle

| Key | Type | Default | Meaning |
|---|---|---|---|
| `behavior.use_vibration` | bool | `true` | Send the vibration trace to the API when the capture is clean. With `false` it is never requested. |
| `behavior.decision_window_s` | float | `3.0` | Time to object (any gesture except UP / CLICK) before the bin acts on the API's answer. Silence confirms. |
| `behavior.manual_timeout_s` | float | `20.0` | Time to choose a container by hand; after it the selection is cancelled. |
| `behavior.remove_wait_s` | float | `10.0` | Time to take an unsupported or cancelled item off the tray (CLICK ends it early). |
| `behavior.analysis_timeout_s` | float | `45.0` | Longest the whole analysis (photo, trace, API) may take before the bin falls back to manual selection. |

### `[actuation]`: the mechanics

Switched off by default, see [The mechanics are switched off by default](#the-mechanics-are-switched-off-by-default).

| Key | Type | Default | Meaning |
|---|---|---|---|
| `actuation.enabled` | bool | `false` | With `false` the bin shows its decision and moves nothing (it pauses `dry_run_s` instead). |
| `actuation.steps` | table | `{}` | `[actuation.steps]`: for each container number (1 to 4) a list of steps, for example `1 = ["YAW 0", "TILT -30", "WAIT 600", "TILT 0"]`. Steps are `YAW 0\|90`, `TILT -45..45`, `WAIT <ms>` and `HOME`. A container without steps is a dry run. |
| `actuation.step_timeout_s` | float | `20.0` | Longest a single move may take to report done before the sequence fails. |
| `actuation.dry_run_s` | float | `1.0` | The pause that stands in for the moves while actuation is disabled. |

### `[data]`: what is stored for every drop

| Key | Type | Default | Meaning |
|---|---|---|---|
| `data.dir` | string | `"data/drops"` | Folder of the per-drop data and `drops.jsonl`. A relative path is relative to the working directory (`/opt/tiltie` under systemd). |
| `data.save_images` | bool | `true` | With `false` the photos are not written to disk (they are still sent to the API). |

**Examples**

```toml
# A PC with the Pico on its USB cable and no gesture sensor: only the accelerometer starts a drop
[pico]
port = "/dev/ttyACM0"
[lcd]
enabled = false
[gesture]
enabled = false
[detection]
mode = "impact"
```

```toml
# The bin with the mirror LED panel, a microphone and the gesture sensor's interrupt line
[gesture]
bus = 3
int_gpio = 24
[audio]
enabled = true
[leds]
enabled = true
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

- **293 tests pass on a PC** with simulated hardware: configuration, the LCD driver (instruction sequence, row
  addresses, padding, retries, custom characters), the Pico link (replies, events, CRC-checked traces, corruption
  retry, timeouts, threads, reconnection), the gesture service (both-sensor merge, error retry, recalibration),
  the API client against the OpenAPI schema, the screens, and the whole state machine end to end (happy path,
  gestures, manual selection, API/camera failure, dirty captures, mechanical error and recovery, cable pulled,
  Pico reboot), the detection modes, and the mirror LED panel (its animations against masks generated from the
  Pico's real C++, the command parser, the libgpiod v1 and v2 paths with a fake `gpiod`, and the replication of
  a whole session). `tests/test_docs.py` keeps this README honest: every configuration key and its default,
  every command, option and extra, and every internal link are checked against the code.
  `python -m tiltie simulate` also runs as a real process.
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
