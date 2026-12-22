# Tiltie smart bin: architecture

How the distributed system fits together, how the CM4 state machine works, and what happens to an item from
the moment it lands on the tray until the mechanism drops it into the right container (or until a person
teaches the bin the right answer).

All diagrams are [Mermaid](https://mermaid.js.org/) and render on GitHub. Every statement was written from the
code (the function names are given so the document can be checked and kept in sync), not from memory.

**Contents**

1. [The distributed system](#1-the-distributed-system)
2. [One drop, end to end](#2-one-drop-end-to-end)
3. [Software inside the CM4](#3-software-inside-the-cm4)
4. [The Pico side](#4-the-pico-side)
5. [The CM4 state machine](#5-the-cm4-state-machine)
6. [Detecting a drop](#6-detecting-a-drop)
7. [Analysis: photo, vibration, audio, classification](#7-analysis-photo-vibration-audio-classification)
8. [Decision, manual selection and training data](#8-decision-manual-selection-and-training-data)
9. [Actuation: sending the item to its container](#9-actuation-sending-the-item-to-its-container)
10. [Errors and recovery](#10-errors-and-recovery)
11. [What is stored for every drop](#11-what-is-stored-for-every-drop)
12. [Reference: timings and code map](#12-reference-timings-and-code-map)

---

## 1. The distributed system

The bin is three cooperating computers plus the people using it. The **CM4 is the master**: it owns the photo,
the audio, the HTTP call and every decision. The **Pico** only measures vibration and drives the mechanics.
The **cloud service** only classifies and stores the training samples.

```mermaid
flowchart LR
    USER(["Person<br/>drops an item,<br/>waves a hand"])

    subgraph BIN["The bin"]
        direction TB
        subgraph CM4["Raspberry Pi CM4 - Python app 'tiltie' - MASTER"]
            CTRL["Controller<br/>(state machine)"]
            SVC["Services: PicoLink, GestureService,<br/>Classifier client, Display, DropLog"]
        end
        subgraph PICO["Raspberry Pi Pico - firmware 0.5, protocol 2"]
            C0["Core 0: command processor,<br/>impact recorder, tilt servo, LEDs"]
            C1["Core 1: stepper motion,<br/>homing, limit switches"]
        end
        CAM["USB camera<br/>+ microphone (optional)"]
        GES["EVAL-CN0569-PMDZ<br/>gesture sensor<br/>(2 x ADPD2140)"]
        LCD["20x4 LCD<br/>(RW1063)"]
        MIRROR["Mirror LED panel<br/>6 LEDs + ULN2003<br/>(same as the Pico's)"]
        ADXL["ADXL372<br/>accelerometer"]
        MECH["Stepper (yaw)<br/>Servo (tilt)<br/>Limit switches"]
        LEDS["6 LEDs"]
    end

    subgraph CLOUD["Classification service (Tiltie-Smart-Bin repo)"]
        API["REST API /api/v1<br/>classify, samples, health"]
        GEM["Gemini model<br/>+ MFCC pipeline"]
        DB[("SQLite<br/>sample dataset")]
    end

    USER -- "item lands on tray" --> ADXL
    USER -- "hand over the tray / gestures" --> GES

    GES -- "I2C3 (software)<br/>GPIO17 SDA, GPIO27 SCL" --> CM4
    CM4 -- "I2C1<br/>GPIO2 SDA, GPIO3 SCL" --> LCD
    CM4 -- "6 x GPIO (libgpiod)<br/>13, 19, 16, 26, 20, 21" --> MIRROR
    CAM -- "USB (V4L2)" --> CM4
    CM4 <== "UART0 /dev/ttyAMA0<br/>921600 8N1 (or USB CDC)<br/>text protocol v2" ==> PICO
    ADXL -- "SPI<br/>GP16-19, INT1 GP20" --> C0
    C0 --- LEDS
    C0 -- "servo GP6" --> MECH
    C1 -- "stepper GP2-5<br/>switches GP7, GP8" --> MECH

    CM4 <== "HTTPS<br/>POST /classify<br/>POST /samples" ==> API
    API --- GEM
    API --- DB
```

| Node | Responsibility | Talks to |
|---|---|---|
| **CM4** (`cm4/`, Python) | State machine, photo, audio, calls the API, LCD, gestures, per-drop data log, tells the Pico what to move | Pico (UART), API (HTTPS), camera (USB), LCD (I2C1), gesture sensor (I2C3) |
| **Pico** (`rpipico/`, C++/Arduino-Pico) | Measures the impact with the ADXL372 and keeps the capture, moves the yaw stepper and tilt servo, homing, LED animations. No LCD | CM4 only (UART/USB), plus its own sensors and motors |
| **Classification service** (`Tiltie-Smart-Bin`, TypeScript) | Turns photo + audio + vibration into `{compartment, action}`; stores human-labelled samples | CM4 (HTTPS), Gemini |
| **Gesture sensor** | Swipes and a click (touch-free input) and *presence* over the tray | CM4 (I2C3) |
| **Mirror LED panel** (optional) | Repeats the Pico's LED panel, driven by the CM4 | CM4 (6 GPIO) |

Design rules that follow from this split:

- **One master.** The Pico answers each command on the port that sent it but broadcasts events to every active
  port, so only the CM4 should command it.
- **The Pico never decides.** It reports facts (`! IMPACT`, `! DONE`, `! ERR`) and executes primitives (`ARM`,
  `YAW`, `TILT`, `ANIM`). What an impact *means* is decided on the CM4 (see [section 6](#6-detecting-a-drop)).
- **The cloud is optional for moving, not for classifying.** If it is unreachable the bin falls back to manual
  selection (see [section 8](#8-decision-manual-selection-and-training-data)).

The wire contract with the Pico is in [`TILTIE_SERIAL_PROTOCOL.md`](TILTIE_SERIAL_PROTOCOL.md); the HTTP contract is in
[`tiltie-openapi.yaml`](tiltie-openapi.yaml).

---

## 2. One drop, end to end

The whole life of an item in one picture. Each box is detailed in the sections that follow.

```mermaid
flowchart TD
    START(["IDLE: Pico armed, LEDs green,<br/>LCD 'Drop an item'"])
    START --> DET{"Detection mode<br/>(section 6)"}
    DET -- "impact" --> A1["Impact reported by the Pico"]
    DET -- "presence" --> A2["Something appears<br/>over the tray, item settles"]
    DET -- "presence_impact" --> A3{"Presence seen around<br/>the impact?"}
    A1 --> ANA
    A2 --> ANA
    A3 -- "yes: an item was put there" --> ANA
    A3 -- "NO: it was only a knock" --> DISC["Discard and re-arm quietly<br/>nothing is sent anywhere"]
    DISC --> START

    ANA["ANALYZING (LEDs red)<br/>photo + vibration trace + audio<br/>POST /api/v1/classify<br/>(section 7)"]
    ANA -- "camera or API error,<br/>or 45 s timeout" --> MAN
    ANA --> OUT{"API action"}

    OUT -- "ACTUATE_COMPARTMENT" --> DEC["DECISION (3 s)<br/>LED shows the container<br/>LCD shows item + reason"]
    OUT -- "REMOVE_ITEM" --> REM["REMOVE_WAIT<br/>LEDs flash<br/>take the item off"]
    OUT -- "MANUAL_CLASSIFICATION_REQUIRED" --> MAN

    DEC -- "UP / CLICK<br/>or nobody objects" --> ACT
    DEC -- "DOWN / LEFT / RIGHT<br/>'that is wrong'" --> MAN

    MAN["MANUAL (20 s)<br/>LEFT / RIGHT chooses<br/>among 4 containers<br/>(section 8)"]
    MAN -- "UP / CLICK" --> SAVE["Save labelled sample<br/>POST /api/v1/samples<br/>(training data)"]
    SAVE --> ACT
    MAN -- "DOWN or timeout" --> REM

    ACT["ACTUATING<br/>YAW / TILT / WAIT steps<br/>for that container<br/>(section 9)"]
    ACT -- "container 1..4 receives the item" --> PREP
    REM -- "CLICK or 10 s" --> PREP
    PREP["PREPARING<br/>LEDs green, ARM the Pico<br/>(~0.1 s baseline)"]
    PREP --> START

    ACT -. "step error / timeout" .-> ERR(["ERROR (section 10)"])
```

---

## 3. Software inside the CM4

The application is **one state machine on one thread**. Everything that could interrupt it (the Pico, the gesture
sensor, slow jobs) runs on its own thread and reports back by posting an event on a queue. Because the controller
is the only consumer, the state machine needs **no locks**.

```mermaid
flowchart LR
    subgraph PRODUCERS["Producer threads"]
        direction TB
        PL["pico-link thread<br/>reads UART lines,<br/>reconnects by itself"]
        GS["gesture thread<br/>CN0569 frames,<br/>merges the 2 sensors"]
        AW["analysis worker<br/>(one per drop)"]
        ACW["actuation worker<br/>(one per move)"]
        KB["keyboard thread<br/>(simulate only)"]
    end

    BUS[["EventBus<br/>thread-safe FIFO queue<br/>every Event has ts =<br/>time.monotonic() at post"]]

    subgraph MAIN["Main thread"]
        direction TB
        CTRL["Controller.run()<br/>get(timeout 0.1 s) -> _handle(event)<br/>then _tick() for timeouts"]
    end

    subgraph OUTPUTS["What the controller drives"]
        direction TB
        DISP["TiltieDisplay -> LCD (I2C1)"]
        LINK["PicoLink.command()<br/>serialised: one command<br/>in flight at a time"]
        DLOG["DropLog<br/>data/drops/"]
        SS["save-sample thread<br/>-> POST /samples"]
    end

    PL -- "pico.* events" --> BUS
    GS -- "gesture, presence, absence" --> BUS
    AW -- "analysis.done / analysis.failed" --> BUS
    ACW -- "actuation.done / actuation.failed" --> BUS
    KB -- "any event" --> BUS
    BUS --> CTRL
    CTRL --> DISP
    CTRL --> LINK
    CTRL -- "spawns" --> AW
    CTRL -- "spawns" --> ACW
    CTRL -- "spawns" --> SS
    AW --> DLOG
    SS --> DLOG
    AW -- "capture, TRACE, classify" --> LINK
    ACW -- "YAW / TILT" --> LINK
```

Events on the bus (`events.py`, dispatched in `Controller._handle`):

| Event | Posted by | Meaning | Handled |
|---|---|---|---|
| `pico.connected` / `pico.disconnected` | PicoLink | serial link up / down | handshake (`VERSION`, protocol check, `HOME`) / go to ERROR |
| `pico.boot` | Pico | firmware restarted | resynchronise (only when not in BOOT) |
| `pico.homed` | Pico | `! HOMED` | HOMING -> PREPARING |
| `pico.armed` | Pico | `! ARMED`, baseline ready | PREPARING -> IDLE |
| `pico.impact` | Pico | `! IMPACT id= peak= ...` | the drop gate, [section 6](#6-detecting-a-drop) |
| `pico.done` | Pico | `! DONE`, a move finished | wakes the actuation worker |
| `pico.err` | Pico | `! ERR <code>`, motion error | fails the step (ACTUATING) or goes to ERROR |
| `presence` / `absence` | GestureService | something appeared / left over the tray | presence tracker, backlight, presence-mode trigger |
| `gesture` | GestureService | `UP DOWN LEFT RIGHT CLICK` | depends on the state |
| `analysis.done` / `analysis.failed` | analysis worker | classification result / failure | ANALYZING -> DECISION, REMOVE_WAIT or MANUAL |
| `actuation.done` / `actuation.failed` | actuation worker | all steps finished / a step failed | -> PREPARING / ERROR |

Two details that matter for correctness:

- **Event time.** `Event.ts` is stamped when the event is *posted* by its producer thread, not when the controller
  gets to it. The presence logic of [section 6](#6-detecting-a-drop) relies on this, so a busy controller cannot
  distort the timing.
- **Stale results.** Each analysis has an `_analysis_id`. If the analysis timed out and the bin already moved on, a
  late `analysis.done` carries an old id and is ignored.

### 3.1 The mirror LED panel

An optional second LED panel, wired like the Pico's, is driven by the CM4 and repeats **everything sent to the
Pico's panel**. It hooks into the one place all Pico commands pass through, so no caller needs to know it exists
and the state machine is untouched.

```mermaid
flowchart LR
    CALL["Controller._led(), leds-demo,<br/>any caller"] --> CMD["PicoLink.command('ANIM C2')"]
    CMD -- "1. observer, before sending<br/>(even if the Pico is down)" --> SUB["LedMirror.submit()<br/>parse with the firmware's rules,<br/>stamp the time it was sent"]
    CMD -- "2. UART" --> PICO["Pico: LedPanel<br/>-> its 6 LEDs"]
    SUB --> Q["queue"]
    Q --> TH["thread 'led-panel'<br/>LedEngine = port of TiltieLeds.cpp<br/>owns the animation timer"]
    TH -- "only when the mask changes" --> BANK["OutputBank<br/>6 lines, one libgpiod request"]
    BANK --> PANEL["CM4 panel<br/>(ULN2003 + 6 LEDs)"]
```

| LED | Position | Pico pin | CM4 pin (BCM / header) | What it means |
|---|---|---|---|---|
| 0 | left, red | GP9 | 13 / 33 | container 1 corner, "analyzing" (with 3) |
| 1 | left, amber | GP10 | 19 / 35 | "homing" and "manual" (with 4) |
| 2 | left, green | GP11 | 16 / 36 | container 4 corner, "ready" (with 5) |
| 3 | right, red | GP12 | 26 / 37 | container 2 corner, "analyzing" (with 0) |
| 4 | right, amber | GP13 | 20 / 38 | "homing" and "manual" (with 1) |
| 5 | right, green | GP14 | 21 / 40 | container 3 corner, "ready" (with 2) |

Design decisions:

- **It acts when the command is sent, not when the Pico replies.** With the Pico unplugged, the error state is still
  flashed on the CM4's panel; the Pico's panel keeps its last state.
- **Same rules as the firmware.** A line is applied only if the Pico would accept it (`led_command.py`); the
  animations are a port of `TiltieLeds.cpp`, checked against masks generated from the real C++ (`tests/data/led_vectors.json`).
- **Same phase.** Each command keeps the time it was sent, so a `FLASH` starts in step with the Pico's.
- **Never blocks.** The controller and the serial link only enqueue; GPIO writes happen on the `led-panel` thread,
  and an output error is logged once and ignored.
- **Same start and end.** With the mirror enabled, `ANIM STOP` is sent on connecting to the Pico and on exit.

---

## 4. The Pico side

The firmware is a thin executor. Core 0 runs the command processor and polls the accelerometer, servo and LEDs;
core 1 runs the stepper and the limit switches, so a long move never stalls the serial link.

### 4.1 Accelerometer (impact recorder)

The state is visible with `ASTATUS` (`acc=`). It is the reason the CM4 arms the Pico *after* setting the LED colour
and why a motor move re-starts the quiet period.

```mermaid
stateDiagram-v2
    [*] --> Off
    Off --> Settling : ARM
    Hold --> Settling : ARM (clears the old capture)
    Settling --> Baseline : 500 ms without motor motion
    Baseline --> Armed : 512 samples averaged (about 80 ms), event ARMED
    Armed --> Capturing : 2 consecutive samples above the threshold (1.5 g)
    Capturing --> Hold : 64 pre + 2000 post samples (about 312 ms), event IMPACT

    Baseline --> Settling : a motor starts to move
    Armed --> Settling : a motor starts to move
    note right of Capturing : a motor moving here sets dist=1\nand the trace is not trusted
    note left of Off : DISARM returns to Off from any state
```

- **Sampling:** 6400 Hz, three axes, ±200 g in 12 bits (0.1 g per LSB). While `Armed` the baseline slowly follows
  drift (temperature).
- **Hold:** after `! IMPACT` the capture stays in the Pico (`locked=1`) until the next `ARM`, so the CM4 can fetch it
  with `TRACE <id>`, retry on a CRC error, or ignore it.
- **Why the CM4 sees the impact late:** the event is sent when the capture *ends*, about 312 ms after the hit
  (2000 samples / 6400 Hz). This latency is compensated in [section 6](#6-detecting-a-drop).

### 4.2 Commands the CM4 uses in the normal cycle

| Phase | CM4 -> Pico | Pico -> CM4 |
|---|---|---|
| Handshake | `VERSION` (must say `proto=2`) | `OK fw=0.5 proto=2 ...` |
| Homing | `HOME` | `OK`, later `! HOMED` |
| Feedback colour | `ANIM GREEN`, `ANIM RED`, `ANIM AMBER`, `ANIM FLASH`, `ANIM C1..C4` | `OK` |
| Waiting for a drop | `ARM` | `OK`, later `! ARMED`, later `! IMPACT id=n ...` |
| Fetching the footprint | `TRACE <id>` | `OK trace ... lines=129`, 129 lines `D k <base64>`, `END` |
| Moving | `YAW 0\|90`, `TILT -45..45`, `HOME` | `OK`, later `! DONE` or `! ERR <code>` |
| Presence-only mode | `DISARM` | `OK` |

The LED animations are *steady* ones that do not switch while running, so they cannot add noise while the
accelerometer is armed. That is why the colour is always set **before** `ARM`.

---

## 5. The CM4 state machine

`Controller` (`controller.py`) has ten states. Transitions come from three sources: events from the Pico, gestures
and results from the workers, and **deadlines** checked every 100 ms by `_tick()`.

```mermaid
stateDiagram-v2
    [*] --> BOOT
    BOOT --> HOMING : pico.connected, VERSION ok, home_on_start
    BOOT --> PREPARING : pico.connected, home_on_start off
    HOMING --> PREPARING : event HOMED
    PREPARING --> IDLE : event ARMED, at once in presence mode
    IDLE --> PREPARING : impact without presence, quiet re-arm
    IDLE --> ANALYZING : drop accepted

    ANALYZING --> DECISION : ACTUATE with a container
    ANALYZING --> REMOVE_WAIT : REMOVE_ITEM
    ANALYZING --> MANUAL : MANUAL result, camera or API error, 45 s timeout

    DECISION --> ACTUATING : UP or CLICK, or 3 s without objection
    DECISION --> MANUAL : DOWN or LEFT or RIGHT

    MANUAL --> ACTUATING : UP or CLICK
    MANUAL --> REMOVE_WAIT : DOWN, or 20 s timeout

    REMOVE_WAIT --> PREPARING : CLICK or 10 s
    ACTUATING --> PREPARING : all steps done
    ACTUATING --> ERROR : step failed or timed out
    ERROR --> HOMING : CLICK or every 10 s, link is up
    ERROR --> ERROR : link still down, wait 10 s more
```

Any state can also go to **ERROR** (serial link lost, a Pico command fails, a `! ERR` outside a move, an exception
in an event handler). A Pico reset (`! BOOT`) or a reconnection re-runs the handshake from any state, which ends in
HOMING (see [section 10](#10-errors-and-recovery)).

### 5.1 What each state does

| State | Entered when | LCD | LEDs | Pico | Leaves when |
|---|---|---|---|---|---|
| **BOOT** | the app starts | splash with the version | off | not yet connected | `pico.connected` |
| **HOMING** | handshake OK and `home_on_start` | "homing" | amber | `HOME` | `! HOMED` |
| **PREPARING** | start of every cycle, or after a discarded impact | "preparing" (not redrawn after a discarded impact) | green (set *before* `ARM`) | `ARM`: settle + baseline | `! ARMED` |
| **IDLE** | armed | "Drop an item on the tray" | green, steady | `ARMED`, waiting | an accepted drop |
| **ANALYZING** | a drop is accepted | animated "analyzing" | red | `TRACE` is fetched | result, failure, or 45 s |
| **DECISION** | the API says `ACTUATE_COMPARTMENT` with a known container | the result (item, compartment, reasoning) | the container's corner (C1..C4) | idle | 3 s, or a gesture |
| **MANUAL** | the user disagrees, or the API could not decide | container selector with a countdown | amber | idle | confirm, cancel, 20 s |
| **REMOVE_WAIT** | unsupported item, or manual selection cancelled | "take the item off the tray" | flashing | idle | CLICK or 10 s |
| **ACTUATING** | a container was chosen (confirmed or manual) | the decision | the container's corner | `YAW` / `TILT` / ... | all steps done, or failure |
| **ERROR** | any failure | error title + detail + "click = retry" | flashing | unknown | recover succeeds |

### 5.2 Gestures per state

| State | UP | CLICK | DOWN | LEFT | RIGHT |
|---|---|---|---|---|---|
| DECISION | confirm now | confirm now | "wrong": choose | "wrong": choose | "wrong": choose |
| MANUAL | confirm | confirm | cancel (take the item off) | previous container | next container |
| REMOVE_WAIT | - | item removed | - | - | - |
| ERROR | - | retry now | - | - | - |
| any other | ignored | ignored | ignored | ignored | ignored |

The two sensors of the CN0569 board usually both see one swipe; `GestureMerger` turns the two sightings (within
`merge_window_s`, 0.35 s) into **one** `gesture` event.

### 5.3 Deadlines

Every timed state has exactly one deadline, set on entry and checked in `_tick()`:

| State | Deadline | Config | When it expires |
|---|---|---|---|
| ANALYZING | 45 s | `behavior.analysis_timeout_s` | go to MANUAL (`manual_unclassified`); the late answer is ignored |
| DECISION | 3 s | `behavior.decision_window_s` | **confirm the API's choice** (silence means yes) |
| MANUAL | 20 s | `behavior.manual_timeout_s` | cancel: go to REMOVE_WAIT |
| REMOVE_WAIT | 10 s | `behavior.remove_wait_s` | finish the cycle (PREPARING) |
| ERROR | 10 s | `Controller.ERROR_RETRY_S` | try to recover |

---

## 6. Detecting a drop

The old rule was "an impact on the accelerometer starts an analysis". Any knock on the bin, a door slam or a bump
on the table is an impact, so there were many false positives. `[detection] mode` now chooses what a drop *is*.

```mermaid
flowchart TD
    subgraph SRC["Sources"]
        IMP["Pico: ! IMPACT<br/>(accelerometer)"]
        PRE["Gesture sensor:<br/>presence / absence edges"]
    end

    PRE --> TRK["PresenceTracker<br/>keeps recent presence intervals<br/>(always, in every state)"]

    IMP --> M{"detection.mode"}
    M -- "impact" --> GO
    M -- "presence" --> IGN["impact ignored<br/>(the Pico is not even armed)"]
    M -- "presence_impact" --> GATE{"Was there presence in<br/>[t_impact - 500 ms, t_impact + 50 ms]?<br/>t_impact = arrival - 320 ms"}
    TRK -.-> GATE
    GATE -- "yes" --> GO(["start the analysis"])
    GATE -- "no" --> REJ["count it, log it,<br/>ARM again without touching<br/>the LCD or the LEDs"]

    PRE --> PM{"mode = presence<br/>and state = IDLE?"}
    PM -- "yes: presence edge" --> WAIT["wait presence_settle_ms (600 ms)<br/>so the item settles"]
    WAIT --> GO
    PM -- "no" --> NOP["nothing"]
```

| `mode` | Starts when | Pico armed | Vibration trace | Typical use |
|---|---|---|---|---|
| `impact` | the Pico reports an impact | yes | yes | no gesture sensor fitted |
| `presence` | something appears over the tray (+ settle time) | **no** (`DISARM`) | no | accelerometer unusable |
| `presence_impact` (default) | impact **and** presence around it | yes | yes | the normal, robust setup |

### 6.1 Why the impact time has to be corrected

The Pico sends `! IMPACT` when the capture *ends*, so the message arrives about 312 ms after the hit. If the
arrival time were compared with the presence, a hand that was there at the moment of impact would look as if it
had come and gone long ago. The controller therefore estimates `t_impact = ev.ts - impact_latency_ms (320)`.

```mermaid
sequenceDiagram
    autonumber
    participant H as Hand and item
    participant G as Gesture sensor
    participant P as Pico
    participant C as Controller

    H->>G: t = 0 ms, the hand enters the field
    G->>C: presence (ts = 0)
    Note over C: PresenceTracker opens an interval starting at 0
    H->>P: t = 100 ms, the item hits the tray (real impact)
    Note over P: records 64 pre and 2000 post samples, about 312 ms
    P->>C: t = 412 ms, event IMPACT (ts = 412)
    Note over C: t_impact = 412 - 320 = 92 ms
    Note over C: window = 92 - 500 .. 92 + 50, overlaps the open interval
    Note over C: accepted, presence_lead_ms = 92
    G->>C: t = 700 ms, absence (hand leaves, interval closes)
```

What the gate accepts and rejects (all covered by tests in `tests/test_controller.py`):

| Situation | Result |
|---|---|
| Knock on the bin, nothing over the tray | rejected, re-armed quietly |
| Hand enters, item lands 0.1 s later | accepted |
| Hand is still over the tray when the item lands, even if it arrived > 500 ms earlier | accepted (presence is a *state*) |
| Presence ended 0.8 s before the impact | rejected (outside the 500 ms window) |
| Presence began 0.2 s *after* the impact | rejected (not the cause) |

Consequences to be aware of:

- A rejected impact costs a short blind period (the Pico re-measures its baseline, about 0.1 s) and a re-arm; the
  Pico is already in `Hold`, so the re-arm is needed.
- In `presence_impact` the bin depends on the gesture sensor. If the sensor stops working at run time, `presence`
  never arrives and **every impact is discarded** (logged at INFO as "ignored: no presence"). `gesture.error` is
  only logged at debug level. Watch the log, or use `impact` mode when the sensor is out of service.
- In `presence` mode a new drop needs a fresh *appearance*. If something stays over the tray, nothing new starts
  until it leaves and something arrives again. Presence seen while the bin is busy is not remembered as a trigger.
- The range of "presence" is calibrated with `gesture.presence_on` / `presence_off`. The empty-tray baseline is
  measured at start-up, so start the bin with the tray empty.

---

## 7. Analysis: photo, vibration, audio, classification

When a drop is accepted, `_start_analysis()` moves to ANALYZING, turns the LEDs red and starts **one worker
thread**. The state machine stays responsive (it animates the LCD and watches the 45 s deadline) while the worker
does the slow part.

```mermaid
sequenceDiagram
    autonumber
    participant C as Controller thread
    participant W as Analysis worker
    participant CAM as USB camera
    participant P as Pico
    participant MIC as Audio ring buffer
    participant API as Classification API
    participant LOG as DropLog

    C->>C: state = ANALYZING, LEDs red, new request_id
    C->>W: start thread
    W->>CAM: capture_jpeg(), 5 warm-up frames, max side 512 px, JPEG q72
    CAM-->>W: image.jpg

    opt an impact id exists and use_vibration
        W->>P: TRACE id
        P-->>W: header + 129 lines + END
        Note over W: CRC32 checked, up to 2 retries.<br/>A failure only logs a warning: the photo is enough.
    end

    opt audio enabled
        W->>MIC: snapshot_wav(1.0 s)
        MIC-->>W: the last second of sound, which contains the impact
    end

    Note over W: Quality gate: the trace is sent only if no sample<br/>was lost and no motor moved during the capture
    W->>API: POST /api/v1/classify (image, options, optional vibration_trace, optional impact_audio)
    API-->>W: compartment, action, confidence, lcd_display, ...
    W->>LOG: record(): folder with photo, raw trace, response + one drops.jsonl line
    W-->>C: analysis.done (analysis_id, ctx)
    Note over C: ignored if the analysis_id is old or the state is not ANALYZING
```

What goes into the request (`ClassifierClient.build_request`):

| Field | Source | Always? |
|---|---|---|
| `image` | the camera, JPEG, longest side <= 512 px | yes |
| `request_id`, `bin_id` | CM4 (`req_YYYYMMDD_xxxxxx`, `bin.bin_id`) | yes |
| `options` | model, `confidence_threshold` (0.72), `include_mfcc_features`, `enable_grounding` (false) | yes |
| `vibration_trace` | dominant axis, baseline-subtracted, in g, at `odr` (6400 Hz) | only when the capture is clean, and never in `presence` mode |
| `impact_audio` | WAV, 16 kHz, 1 s | only when `audio.enabled` |

If any modality is missing the API degrades gracefully (image only, image + audio, image + vibration, or all
three), so a dirty trace or a missing microphone never stops the bin.

### 7.1 From the answer to the next state

The CM4 does **not** re-evaluate the confidence: it sends `confidence_threshold` to the API, which answers
`MANUAL_CLASSIFICATION_REQUIRED` when it is not sure. The controller only reads `action`, `compartment` and
`requires_manual_classification`.

```mermaid
flowchart TD
    R["Classification<br/>(analysis.done)"] --> Q1{"action = ACTUATE_COMPARTMENT<br/>and the compartment maps to a container<br/>and not requires_manual?"}
    Q1 -- "yes" --> D["DECISION<br/>LED = container corner"]
    Q1 -- "no" --> Q2{"action = REMOVE_ITEM?"}
    Q2 -- "yes<br/>(Unsupported Waste:<br/>batteries, glass, sharps)" --> RW["REMOVE_WAIT<br/>LEDs flash"]
    Q2 -- "no<br/>(Unclassifiable, or<br/>requires_manual)" --> M["MANUAL<br/>starts on suggested_compartment<br/>source = manual_unclassified"]

    F["analysis.failed<br/>(camera, API, network)"] --> M2["MANUAL<br/>no suggestion<br/>source = manual_unclassified"]
    T["45 s deadline"] --> M2
```

| API `compartment` | `action` | Container | LED corner |
|---|---|---|---|
| Paper | `ACTUATE_COMPARTMENT` | 1 | C1 top-left |
| Packaging | `ACTUATE_COMPARTMENT` | 2 | C2 top-right |
| Organic Waste | `ACTUATE_COMPARTMENT` | 3 | C3 bottom-right |
| General Waste | `ACTUATE_COMPARTMENT` | 4 | C4 bottom-left |
| Unsupported Waste | `REMOVE_ITEM` | - | flashing |
| Unclassifiable | `MANUAL_CLASSIFICATION_REQUIRED` | - | amber |

---

## 8. Decision, manual selection and training data

The bin acts on the API's answer by default, but a person can veto it with a hand gesture, and every correction
becomes a labelled training sample.

```mermaid
sequenceDiagram
    autonumber
    actor U as Person
    participant C as Controller
    participant D as LCD and LEDs
    participant API as Classification API
    participant LOG as DropLog

    Note over C: state DECISION, 3 s window
    C->>D: item, compartment, reasoning. LED = container corner

    alt nobody objects, or UP / CLICK
        C->>C: confirm the API's container
        C->>LOG: update(decision = actuate, container)
        Note over C: no sample is saved, there is nothing to learn
        C->>C: ACTUATING (section 9)
    else DOWN / LEFT / RIGHT ("that is wrong")
        C->>C: MANUAL, starts on the API's compartment, source = user_correction
        C->>D: selector + 20 s countdown, LEDs amber
        loop until confirmed or cancelled
            U->>C: LEFT / RIGHT: previous / next of Paper, Packaging, Organic Waste, General Waste
            C->>D: redraw the selector
        end
        alt UP / CLICK
            C->>D: "Saved: label"
            opt photo exists, and the label differs from what the API actuated
                C--)API: POST /api/v1/samples (background thread)
                API--)C: stored (or an error)
                C->>LOG: update(decision = manual, label, source, saved = true or false)
            end
            C->>C: ACTUATING with the chosen container
        else DOWN, or 20 s without an answer
            C->>D: "Cancelled. Please take the item off the tray"
            C->>C: REMOVE_WAIT, nothing is moved, nothing is saved
        end
    end
```

### 8.1 When a sample is saved

| Situation | Sample saved? | `source` |
|---|---|---|
| The API's choice is confirmed (gesture or silence) | no | - |
| User rejects, then picks a **different** container | yes | `user_correction` |
| User rejects, then picks the **same** container the API proposed | no | - |
| The API asked for help (`MANUAL...`), user picks any container, including the suggestion | yes | `manual_unclassified` |
| The API or camera failed, or 45 s passed, and the user picks a container | yes, if a photo exists | `manual_unclassified` |
| Manual selection cancelled (DOWN or 20 s) | no | - |
| `REMOVE_ITEM` | no | - |

Steering the bin by hand therefore costs nothing extra: the person picks the container once, the item goes there,
and the same action teaches the service.

### 8.2 The training-data loop

```mermaid
flowchart LR
    subgraph CM4["On the bin (always, every drop)"]
        L["data/drops/req_.../<br/>image.jpg, trace.json (raw 3 axes),<br/>impact.json, impact.wav, response.json<br/>+ line in drops.jsonl"]
    end

    MAN["Manual label<br/>(user_correction or manual_unclassified)"]

    subgraph CLOUD["Classification service"]
        S[("SQLite samples<br/>photo + label + source<br/>original outcome and confidence<br/>MFCC summary")]
        EXP["GET /api/v1/samples/export<br/>JSONL for periodic retraining"]
        GR["Optional grounding:<br/>up to 5 recent human labels<br/>added to the prompt"]
    end

    MAN -- "POST /api/v1/samples" --> S
    MAN -. "API unreachable:<br/>saved=false stays in drops.jsonl" .-> L
    S --> EXP
    S -. "only if options.enable_grounding = true<br/>(false by default)" .-> GR
```

- The upload carries the **photo, the label and the MFCC summary**. The raw vibration and audio stay in the local
  drop folder, which is the dataset to use for re-analysing footprints later.
- If the upload fails the label is kept in `drops.jsonl` with `"saved": false`. The current code does not retry
  the upload by itself.
- Labels do not change the running model. They are exported for retraining, and (opt-in) they can appear as examples
  in the prompt through `enable_grounding`.

---

## 9. Actuation: sending the item to its container

Moving the mechanics is a list of **steps per container** in the configuration. The controller runs them on a worker
thread, waiting for the Pico to report each move as finished.

```mermaid
sequenceDiagram
    autonumber
    participant C as Controller thread
    participant W as Actuation worker
    participant L as PicoLink
    participant P as Pico (core 0 / core 1)

    C->>C: _confirm(container): state ACTUATING, LEDs show the container
    C->>W: start thread(container)

    alt actuation disabled, or no steps for this container
        Note over W: log "would move to container n", sleep dry_run_s (1 s)
    else steps configured
        loop for each step, in order
            alt YAW or TILT
                W->>L: command("YAW 90" / "TILT -30")
                L->>P: YAW 90
                P-->>L: OK
                P-->>C: event DONE (when the move ends)
                C-->>W: wake up (pico.done)
                Note over W: waits up to step_timeout_s (20 s)
            else WAIT ms
                Note over W: sleeps
            else HOME
                W->>L: command("HOME"), does not wait for HOMED
            end
        end
    end

    W-->>C: actuation.done
    C->>C: _finish_cycle(): PREPARING, LEDs green, ARM
    Note over C,P: back to IDLE on the next event ARMED
```

### 9.1 The mechanism

The tray is a plate that can **yaw** (stepper, two positions: 0 or 90) and **tilt** (servo, -45..+45). Yaw picks a
pair of containers and the sign of the tilt picks one of the two. These are the *example* steps from
`config/tiltie.toml`; the angles are placeholders to be replaced with measured values.

```mermaid
flowchart LR
    TRAY["Tray with the item"] --> YAW{"YAW"}
    YAW -- "0" --> T0{"TILT"}
    YAW -- "90" --> T90{"TILT"}
    T0 -- "-30" --> C1["Container 1<br/>Paper<br/>LED C1 top-left"]
    T0 -- "+30" --> C2["Container 2<br/>Packaging<br/>LED C2 top-right"]
    T90 -- "+30" --> C3["Container 3<br/>Organic Waste<br/>LED C3 bottom-right"]
    T90 -- "-30" --> C4["Container 4<br/>General Waste<br/>LED C4 bottom-left"]
```

| Container | Steps (example only, not measured) |
|---|---|
| 1 Paper | `YAW 0`, `TILT -30`, `WAIT 600`, `TILT 0` |
| 2 Packaging | `YAW 0`, `TILT 30`, `WAIT 600`, `TILT 0` |
| 3 Organic Waste | `YAW 90`, `TILT 30`, `WAIT 600`, `TILT 0`, `YAW 0` |
| 4 General Waste | `YAW 90`, `TILT -30`, `WAIT 600`, `TILT 0`, `YAW 0` |

Available verbs: `YAW 0|90`, `TILT -45..45`, `WAIT <ms>`, `HOME`. Any other text is sent to the Pico as a raw command.

> **Default is a dry run.** `[actuation] enabled = false` and no steps are defined, so a freshly installed bin shows
> its decision on the LCD and LEDs and moves nothing. Fill in `[actuation.steps]` and set `enabled = true` once the
> angles are measured.

### 9.2 When a move fails

```mermaid
flowchart TD
    S["step sent to the Pico"] --> R{"result"}
    R -- "event DONE" --> N["next step"]
    R -- "event ERR LIMIT_UNEXPECTED,<br/>LIMIT_BOTH, HOME_TIMEOUT ..." --> E1["pico.err while ACTUATING<br/>-> _motion_error is set, worker wakes up"]
    R -- "no DONE in 20 s" --> E2["TimeoutError"]
    E1 --> F["actuation.failed"]
    E2 --> F
    F --> ERR(["ERROR<br/>LCD 'Mechanics failed'<br/>LEDs flash<br/>the item is still on the tray"])
```

The next cycle starts only after ERROR is recovered, which re-homes the tray (see below).

---

## 10. Errors and recovery

```mermaid
flowchart TD
    subgraph CAUSES["Causes"]
        A["Serial port lost<br/>(pico.disconnected)"]
        B["VERSION fails, or proto is not 2"]
        C["A Pico command fails<br/>(ERR code, or no reply in 3 s)"]
        D["actuation.failed<br/>(step error or timeout)"]
        E["pico.err outside a move"]
        F["Exception in an event handler<br/>('Internal error')"]
    end
    CAUSES --> ERR["ERROR<br/>LCD: title, detail, 'click = retry'<br/>LEDs flash. Deadline 10 s"]

    ERR -- "CLICK" --> REC["_recover()"]
    ERR -- "10 s" --> REC
    REC --> Q{"link connected?"}
    Q -- "no" --> W["wait another 10 s"]
    W --> ERR
    Q -- "yes" --> HS["_on_connected():<br/>VERSION, protocol check"]
    HS -- "ok, home_on_start" --> HOM["HOMING -> HOME"]
    HS -- "ok, no homing" --> PREP["PREPARING"]
    HS -- "fails" --> ERR
    HOM --> PREP
    PREP --> IDLE(["IDLE"])

    RC["pico.connected (the port is back)"] --> HS
    BT["pico.boot (the Pico reset)<br/>in any state but BOOT"] --> HS
```

How the bin degrades instead of stopping:

| What fails | What happens |
|---|---|
| LED command | ignored (best effort) |
| `TRACE` download | warning, classify on the photo alone |
| Dirty capture (lost samples, motor moved) | trace not sent, photo alone |
| Camera error, API error, network error | MANUAL selection, no suggestion |
| API slower than 45 s | MANUAL selection; the late answer is discarded |
| Sample upload fails | label kept locally (`saved: false`), the item still goes to its container |
| Disk write fails | logged, never blocks a drop |
| Gesture sensor fails | the service retries every 3 s. Without gestures DECISION still auto-confirms; in `presence_impact` impacts are discarded (see [6.1](#61-why-the-impact-time-has-to-be-corrected)) |
| Pico reset or cable pulled | automatic resynchronisation and re-homing |

---

## 11. What is stored for every drop

`DropLog` writes one folder per `request_id` plus one summary line in `drops.jsonl`. The raw three-axis capture is
kept (not only the single channel sent to the API) so footprints can be re-analysed later.

```
data/drops/
├── drops.jsonl                       one JSON line per event, append-only
└── req_20261216_a1b2c3/
    ├── image.jpg                     the photo that was classified (if data.save_images)
    ├── trace.json                    raw X/Y/Z, baseline, odr, axis, miss, disturbed
    ├── impact.json                   the fields of "! IMPACT" (absent in presence mode)
    ├── impact.wav                    1 s of audio (only if audio.enabled)
    └── response.json                 the complete API answer
```

`drops.jsonl` receives the summary when the analysis ends, then follow-up lines for what was decided:

```json
{"request_id": "req_20261216_a1b2c3", "ts": "2026-12-16T10:31:07", "compartment": "Packaging", "action": "ACTUATE_COMPARTMENT", "confidence": 0.93, "item": "plastic cap", "peak_g": "4.2", "trigger": "presence_impact", "presence_lead_ms": 92}
{"request_id": "req_20261216_a1b2c3", "ts": "2026-12-16T10:31:11", "decision": "actuate", "container": 2}
```

A manual choice writes **both** follow-up lines: the `actuate` one (the container that was moved to) and a `manual`
one with the label, its `source` and whether the upload worked. Their order can vary, because the upload runs on a
background thread:

```json
{"request_id": "req_20261216_a1b2c3", "ts": "2026-12-16T10:31:15", "decision": "actuate", "container": 1}
{"request_id": "req_20261216_a1b2c3", "ts": "2026-12-16T10:31:15", "decision": "manual", "label": "Paper", "source": "user_correction", "saved": true}
```

`trigger` and `presence_lead_ms` are there to tune `presence_window_ms` with real data: if most accepted drops show
a lead of 100-300 ms, a 500 ms window has plenty of margin.

---

## 12. Reference: timings and code map

### 12.1 Timings

| What | Value | Where |
|---|---|---|
| Pico quiet period after a motor move, before the baseline | 500 ms | firmware `settleMs` |
| Pico baseline measurement | 512 samples, about 80 ms | firmware |
| Impact capture | 64 pre + 2000 post samples at 6400 Hz, about 312 ms | firmware |
| Estimated delay of `! IMPACT` vs the real hit | 320 ms | `detection.impact_latency_ms` |
| Presence accepted before the impact | 500 ms | `detection.presence_window_ms` |
| Presence accepted after the estimated impact | 50 ms | `detection.presence_tolerance_ms` |
| Presence mode: wait before analysing | 600 ms | `detection.presence_settle_ms` |
| Serial command timeout | 3 s | `pico.command_timeout_s` |
| Trace transfer (about 17.6 KB) | about 0.2 s at 921600 baud | protocol |
| API request timeout | 30 s | `api.timeout_s` |
| Whole analysis (photo + trace + API) | 45 s | `behavior.analysis_timeout_s` |
| Override window | 3 s | `behavior.decision_window_s` |
| Manual selection | 20 s | `behavior.manual_timeout_s` |
| Wait for the item to be removed | 10 s | `behavior.remove_wait_s` |
| One mechanical step | 20 s | `actuation.step_timeout_s` |
| Dry-run movement | 1 s | `actuation.dry_run_s` |
| ERROR retry | 10 s | `Controller.ERROR_RETRY_S` |

### 12.2 Where each diagram lives in the code

| Topic | Code |
|---|---|
| State machine, deadlines | `controller.py`: `State`, `_handle`, `_tick`, `_set_state` |
| Handshake, homing, arming | `_on_connected`, `_prepare`, `_finish_cycle` |
| Drop gate and presence mode | `_on_impact`, `_rearm_quietly`, `_on_presence`, `services/presence.py` |
| Analysis | `_start_analysis`, `_analysis_worker`, `_on_analysis`, `_on_analysis_failed` |
| Gestures, manual selection | `_on_gesture`, `_enter_manual`, `_manual_commit`, `_cancel_manual`, `_save_sample` |
| Actuation | `_confirm`, `_actuation_worker`, `_run_step`, `_on_pico_error` |
| Errors | `_error`, `_recover` |
| Event bus | `events.py` |
| Pico protocol and trace decoding | `drivers/pico_link.py` |
| API client | `services/classifier.py` |
| Gesture merge | `services/gesture_service.py`: `GestureMerger` |
| Per-drop data | `services/datalog.py` |
| Mirror LED panel | `drivers/led_mirror.py` (`LedMirror`), `led_engine.py`, `led_command.py`, `gpio.py` (`OutputBank`), `PicoLink.add_command_observer` |
| Pico impact recorder | `rpipico/.../libraries/TiltieAccel/src/ImpactRecorder.cpp` |
