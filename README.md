# Tiltie: Smart Tilting Bin

A small office waste sorter that sees, feels and learns, built with reused materials.

A camera looks at the item on the tray, an accelerometer feels it land, an AI service decides where it belongs (Paper, Packaging, Organic Waste or General Waste) and a rotating, tilting tray drops it into the right container. Two small motors reach four containers. If Tiltie is wrong, you correct it with a hand wave.

Built for the element14 [My Project Is Trash](https://community.element14.com/challenges-projects/design-challenges/my-project-is-trash/) design challenge. The complete sorting cycle is working in an early test version: [see it in action](https://community.element14.com/challenges-projects/design-challenges/my-project-is-trash/f/forum/57591/tiltie---09-sorting-in-real-time).

See the final project blog: [Titie: A Smart Way to Sort Waste](https://community.element14.com/challenges-projects/design-challenges/my-project-is-trash/b/projects/posts/tiltie-a-smart-way-to-sort-waste).

![Sorting animation](docs/animation.gif)

## How it works

1. The LEDs are green and the Pico arms the accelerometer.
2. An item lands on the tray. By default, the gesture sensor must see it and the accelerometer must feel it, so a knock on the bin is ignored.
3. The Raspberry Pi CM4 takes a photo, downloads the vibration capture and, optionally, records the sound.
4. The [classification service](https://github.com/javagoza/Tiltie-Smart-Bin) returns a category, a confidence and a short reason.
5. The LCD and LEDs show the decision. You have 3 seconds to object with a gesture.
6. The tray rotates if needed, tilts and returns. Items the service rejects (glass, batteries, e-waste) must be removed, and uncertain ones are chosen by hand.

```
               [ PAPER ]
                   |
 [ PACKAGING ] --- O --- [ ORGANIC ]
                   |
            [ GENERAL WASTE ]

 O = tray axis. At rotation 0 the tray tilts towards PAPER or
 GENERAL WASTE, at rotation 90 towards PACKAGING or ORGANIC.
```

## Architecture

```
 USB camera + mic --+
 CN0569 ---- I2C3 --+
 20x4 LCD -- I2C1 --+-- Raspberry Pi CM4 -- HTTPS --> Classification API
 LED panel - GPIO --+          |
                        UART 921600 baud
                               |
                       Raspberry Pi Pico
          ADXL372 (SPI), stepper, servo, home switch, LEDs
```

## Repository

| Folder | Contents |
|---|---|
| [`cm4/`](cm4/README.md) | Main Python application: state machine, gestures, LCD, camera, API client, simulator and tests |
| [`rpipico/tiltie_bin_firmware/`](rpipico/tiltie_bin_firmware/README.md) | Pico firmware (v0.5), four Arduino libraries and the [serial protocol](rpipico/tiltie_bin_firmware/TILTIE_SERIAL_PROTOCOL.md) |
| [`cm4_webviewer/`](cm4_webviewer/README.md) | Tiltie Drop Viewer: photos, verdicts, sound and vibration for every drop |
| [`libs/`](libs/) | Stand-alone drivers and tests: [CN0569](libs/cn0569), [ADXL372](libs/adxl372z), stepper and servo |
| [`cad/`](cad/) | Parametric OpenSCAD models, including plywood versions |
| [`docs/`](docs/), [`scripts/`](scripts/) | Animation and the script that renders it |

The folders in `rpipico/` with `test` in their name are earlier experiments.

## Quick start

Try the whole bin on a PC (Linux or WSL), with no hardware:

```
cd cm4
python3 -m venv .venv && . .venv/bin/activate
pip install -e .[dev]
python -m tiltie simulate
```

For the real bin:

1. **Pico:** install the arduino-pico board package, copy the four folders in `rpipico/tiltie_bin_firmware/libraries/` to your Arduino libraries folder and upload `tiltie_bin_firmware.ino`. Pins are in `Config.h`.
2. **CM4:** follow the [installation guide](cm4/README.md#install-on-the-cm4) and run `python -m tiltie selftest --config config/tiltie.toml`.
3. **Mechanics:** movement is disabled by default. Set your own `[actuation.steps]` in `cm4/config/tiltie.toml` and enable it.
4. **Drop Viewer (optional):** see its [manual](cm4_webviewer/README.md). It has no password, so use it on a trusted network only.

## Mechanism

- **Base:** a fixed plate holds a 28BYJ-48 stepper (ULN2003 driver) with a vertical shaft. There is no solid disc under the tray, so objects fall freely.
- **Yoke:** a U-shaped yoke on the stepper shaft rotates between 0 and 90 degrees and carries the tilt axis and the servo.
- **Tilt axis:** a horizontal beam with a simple pivot at one end and the servo (SG90 or EMAX ES08MA II) at the other, for up to 45 degrees each way.
- **Tray:** 150 mm, concave, with two round bites on the rim.
- **Counterweight:** an adjustable weight under the beam that reduces the work of the servo.

## Homing

One CamdenBoss CSM40500A microswitch (normally closed, GP7) gives the stepper its home position, and a ramped cam on the yoke hub presses it. The firmware also supports a second switch at 90 degrees on GP8: wire it and set `USE_SW_B = true` in `Config.h`.

## Assembly of the compact yoke (`yoke_style = "compact"`)

Printed parts: `yoke`, `left_arm`, `beam`, `cradle`, `tray`, `counterweight` (export each one with the `part` parameter). The servo shaft is fixed to the right arm and the servo body rides with the tray, so the arm that holds the pivot pin has to be removable.

1. **Centre the servo.** Connect the SG90 and send it to 90 degrees (1500 us). Leave it powered.
2. **Servo into the cradle.** Slide the servo into the cradle from the open rear, boss first through the window, until its ears rest on the rear face of the plate. Fix the ears with two M2 self-tapping screws.
3. **Cradle onto the beam.** Slide the cradle over the end of the beam and clamp it with two M3 x 20 bolts (the nuts sit in the hex traps of the -y rail). Bolt the counterweight under the beam now, while it is easy to reach.
4. **Horn.** Press the single-arm horn into the pocket of the +x arm of the yoke.
5. **Beam into the yoke.** With the left arm removed, insert the beam from the -x side and hold the tray level (use a level). The spline enters the horn. Fix the horn with its M2 screw through the access hole of the arm.
6. **Left arm.** Slide it over the pivot pin and fix it to the end of the bar with two M3 screws.
7. **Tray.** Bolt the tray on top of the beam (two M3 screws).

Adjusting the neutral position: the servo spline has 21 teeth, so the horn can only be placed every 17 degrees, or every 8.6 degrees if you also try it rotated by 180 degrees (the horn is symmetric). Pick the position that leaves the tray closest to level at 90 degrees and trim the rest in software with an offset. As the shaft is fixed and the body moves, the direction is the opposite of the wide yoke: if the tray tilts the wrong way, flip the sign. Check with a level at 45 and 135 degrees that the tray reaches +/-45 degrees without touching the arms (the clearance is about 3 mm), and limit the software to that range.

Balance: before closing the yoke, rest the beam on two straight edges, under the pivot pin and under the servo boss. It should settle level, slightly heavy on the counterweight side. Adjust the length of the steel bar (the console prints an estimate).

Leave a service loop of about 6 cm in the servo cable and tie it to the cradle so it does not catch on the arm.

## Hardware

| Part | Role |
|---|---|
| Analog Devices EVAL-ADXL372Z | Impact trigger and vibration footprint |
| Analog Devices EVAL-CN0569-PMDZ | Presence detection, gestures and labelling |
| Hammond 1554X2GYCL (IP68) | Enclosure for the CM4 and user interface |
| CamdenBoss IND514113-LED | Six status LEDs (red, amber, green) |
| CamdenBoss CTBP92HD/4 and CTBP93HD/4 | LED panel connections |
| CamdenBoss CSM40500A | Home switch |

Also used (not in the kit): Raspberry Pi CM4 on a Waveshare CM4-NANO-A, Raspberry Pi Pico, Logitech C170, RW1063 20x4 LCD, 28BYJ-48 with ULN2003, micro servo and a ULN2003AN for the LEDs.

### Pico wiring

| Function | Pins |
|---|---|
| Stepper IN1 to IN4 | GP2 to GP5 |
| Tilt servo | GP6 |
| Home switch / optional 90 degree switch | GP7 / GP8 |
| LED panel | GP9 to GP14 |
| ADXL372 (MISO, CS, SCK, MOSI, INT1) | GP16 to GP20 |
| UART to the CM4 (TX, RX) | GP0, GP1 |

## OpenSCAD model

Open `cad/smart_tilting_bin.scad` with OpenSCAD 2021.01 or later. Every dimension is a variable, so you can adapt the model to the materials you find (a salad bowl as the tray, a curtain-rod tube as the beam, and so on).

Main parameters:

| Parameter | Meaning |
|---|---|
| `part` | `"assembly"`, `"tray"`, `"beam"`, `"yoke"`, `"base"`, `"counterweight"` or `"camera_support"` (to export single STL files) |
| `yoke_style` | `"wide"` (arms outside the tray, servo on the yoke) or `"compact"` (short yoke with arms under the tray, servo riding with the tray: lower rotating inertia) |
| `yaw` | Tray rotation, 0 to 90 degrees |
| `tilt` | Tray tilt, -45 to +45 degrees |
| `animate` | `true` runs the sorting simulation of the four refuse types (View > Animate) |
| `show_bins`, `show_hw`, `show_cam` | Show containers, electronics and the camera support |
| `cam_support` | `"L"` or `"arch"` |
| `tray_d`, `dish_depth`, `bite_r` | Tray diameter, concavity and bite radius |
| `cw_bar_len` | Counterweight bar length (the console prints an estimate of the balance) |
| `cam_view_d` | Diameter of the tray area the camera must see |

The console prints the estimated balance of the tray, the camera height and the aim angle of the IR sensor.

Dimensions of the commercial parts (28BYJ-48, SG90, Logitech C170, SSD1306) are typical values, so check them against your own parts.

## Render the animation

With OpenSCAD and ffmpeg installed:

```
./scripts/render_gif.sh
```

Or with the OpenSCAD GUI: set `animate = true`, open View > Animate with 160 steps and 20 FPS, check "Dump Pictures", and turn the PNG frames into a GIF with ffmpeg.

## Reusing materials

Most of the mechanism can be built from waste: a plastic bowl or wok lid as the tray, a curtain-rod tube as the tilt beam, a cutting board or pallet wood for the base, a bottle cap as the sliding washer, a paper tube as the sensor visor, a food container lid as the LED panel, and nuts and bolts as the counterweight. Motors, servo, sensors and electronics are new.

## Status

- [x] Parametric OpenSCAD model and sorting simulation
- [x] Mechanism built, with homing, rotation and tilt
- [x] Soldered electronics in the enclosure
- [x] Classification service (photo, sound and vibration features)
- [x] Gesture confirmation, correction and labelling
- [x] Drop log and web viewer
- [ ] Measured accuracy and benefit of sensor fusion (needs many more drops)
- [ ] Own model trained with the collected labels
- [ ] Offline classification
- [ ] Physical sorting game (a [terminal prototype](libs/cn0569) exists)
- [ ] Vandalism and heavy-object detection

## Build log

[All Tiltie posts](https://community.element14.com/challenges-projects/design-challenges/my-project-is-trash/f/forum/tags/tiltie) on element14, from the first idea to real-time sorting.

## License

- CC BY-SA 4.0 for the CAD files
- MIT for the code ([LICENSE](LICENSE))
