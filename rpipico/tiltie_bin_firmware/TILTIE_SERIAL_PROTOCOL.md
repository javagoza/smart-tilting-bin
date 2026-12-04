# Tiltie Pico Serial Protocol — v2

Contract between the bin controller (Raspberry Pi Pico, firmware `0.4`) and a client
(Raspberry Pi CM4 or a PC) that consumes the
[Tiltie Smart Bin Classification API](https://tiltie-smart-bin-waste-classification-service.ai.studio)
(OpenAPI 1.1.0).

```
 Camera ─┐
         ├─►  CM4 / PC  ──UART or USB──►  Pico  ── SPI ──► ADXL372 (vibration)
 Mic   ──┘      │                          ├── stepper (yaw) / servo (tilt) / limit switches
                │  HTTPS                   └── 6 LEDs
                ▼
   POST /api/v1/classify  { image, impact_audio?, vibration_trace? }
```

The Pico only measures vibration and drives the mechanics. The client owns the photo, the
audio, the HTTP call and the decision logic.

## 1. Physical links

Both links speak the **same protocol at the same time**. Replies go to the port that sent the
command; asynchronous events go to every port that has sent at least one line since boot.

| Link | Pico side | Client side | Settings |
|---|---|---|---|
| USB (PC) | USB CDC | `COMx` / `/dev/ttyACM0` | baud ignored |
| UART (CM4) | UART0: **GP0 = TX**, **GP1 = RX** | UART RX/TX crossed, common GND | **921600 baud, 8N1, no flow control**, 3.3 V logic |

CM4 notes: use a PL011 UART (`/dev/ttyAMA*`). The mini-UART (which `/dev/serial1` may point to
on Raspberry Pi OS) derives its clock from the core frequency and is unreliable at 921600.
Make sure GP0/GP1 are free on your board (they are in the current pin map).

The firmware does **not** wait for a USB host at boot, so it works with only the CM4 attached.

## 2. Framing

- ASCII text, one message per line. Client → Pico: `LF` or `CRLF`. Pico → client: `CRLF`.
- Commands are upper case, arguments separated by single spaces, **max 63 characters**
  (longer lines are answered with `ERR LINE_TOO_LONG`).
- Replies use `key=value` pairs separated by spaces.

Three kinds of lines come from the Pico:

| Prefix | Meaning |
|---|---|
| `OK ...` | Success reply to the last command |
| `ERR <CODE>` | Failure reply to the last command |
| `! <NAME> ...` | **Event**: asynchronous, may appear at any moment *between* replies |

A reply is either a single line, or a **multi-line reply**: an `OK` header containing
`lines=N`, then exactly `N` body lines, then a line `END`. Nothing else (no event) is emitted
between the header and `END`.

A client must therefore read lines as follows: `!` → push to the event queue; `ERR` → raise;
`OK` → if `lines=N` is present, read `N` body lines and `END`.

## 3. Commands

| Command | Reply | Notes |
|---|---|---|
| `PING` | `OK PONG` | |
| `VERSION` | `OK fw=0.4 proto=2 odr=6400 cap=2064 pre=64 uart_baud=921600` | capability discovery |
| `STATUS` | `OK state= yaw= tilt= homed= swA= swB= peak= locked=` | `state`: IDLE, UNHOMED, MOVING, HOMING, ERROR. `peak` = last impact peak in g. `locked=1` while a capture is held |
| `HOME` | `OK`, later `! HOMED` or `! ERR <code>` | |
| `YAW 0\|90` | `OK`, later `! DONE` | needs homing |
| `TILT <-45..45>` | `OK`, later `! DONE` | |
| `STOP` / `RELEASE` | `OK` | stops the stepper and releases the coils |
| `ANIM <NAME> [ms]` | `OK`; `! ANIM_DONE` when a timed animation ends | names: `CW CCW C1 C2 C3 C4 RED AMBER GREEN FLASH PLAY STOP`. No duration (or 0) = until `ANIM STOP`. C1 = top-left, C2 = top-right, C3 = bottom-right, C4 = bottom-left |
| `LED <0-5> <0\|1>` | `OK` | direct control, cancels any animation |
| `ACC` | `OK ids=AD,1D,FA rev=0x..` | re-initialises the ADXL372 (not while armed) |
| `ASTATUS` | `OK acc= ok= wanted= thr= have= id= miss=` | `acc`: OFF, SETTLING, BASELINE, ARMED, CAPTURING, HOLD |
| `ARM` | `OK`, then `! ARMED` | clears the previous capture; waits 500 ms after any motor motion, measures a ~80 ms baseline |
| `DISARM` | `OK` | |
| `THR [g]` | `OK thr=` | trigger threshold above baseline (default 1.5 g) |
| `NOISE` | `OK n= mean_g= rms_g= mag_rms_g= suggest_thr_g=` | 1 s noise measurement, disarmed and idle only |
| `TRACE [id]` | multi-line, see §5 | the machine interface for the vibration trace |
| `DUMP` | multi-line CSV (`cols=i,x,y,z`), debug only | |

### Events

| Event | Meaning |
|---|---|
| `! BOOT fw= proto= acc=OK\|FAIL ids=` | sent once at power-up on both ports |
| `! ARMED` | baseline ready, waiting for an impact |
| `! IMPACT id= peak= tpk= decay= energy= axis= fzc= miss= dist= trunc=` | capture finished; see §4 |
| `! DONE` | `YAW` / `TILT` finished |
| `! HOMED` | homing finished |
| `! ANIM_DONE` | timed animation ended |
| `! ERR <code>` | motion error: `LIMIT_BOTH`, `LIMIT_UNEXPECTED`, `HOME_TIMEOUT`, `HOME_OFFSET_CLEAR_ERR` |

### Error codes (`ERR <code>`)

`BUSY`, `BAD_ARG`, `BAD_CMD`, `LINE_TOO_LONG`, `NOT_HOMED`, `SERVO_RANGE`, `ARMED`,
`ACCEL_NOT_READY`, `ACCEL_INIT`, `NO_DATA` (no capture available), `STALE_ID` (`TRACE <id>` does
not match the held capture).

## 4. Impact lifecycle

```mermaid
sequenceDiagram
    participant C as Client (CM4/PC)
    participant P as Pico
    participant S as Classification API
    C->>P: ARM
    P-->>C: OK
    P-->>C: ! ARMED
    Note over P: item hits the tray
    P-->>C: ! IMPACT id=7 peak=4.2 ... miss=0 dist=0
    C->>P: TRACE 7
    P-->>C: OK trace id=7 ... lines=129
    P-->>C: D 0 ... D 128, END
    Note over C: take photo, build vibration_trace
    C->>S: POST /api/v1/classify
    S-->>C: compartment + action
    C->>P: ANIM C2 3000
    C->>P: YAW / TILT ... (project specific)
    C->>P: ARM
```

After `! IMPACT` the Pico keeps the capture (state `HOLD`, `locked=1`) until the next `ARM`,
so the client can fetch it, retry on error, or `DUMP` it at leisure.

`IMPACT` fields: `id` (increments per capture since boot), `peak` (g, 3D deviation from the
baseline), `tpk` (ms from trigger to peak), `decay` (ms from peak until the signal falls below
20 % of it), `energy` (g²·s), `axis` (dominant axis), `fzc` (rough dominant frequency in Hz from
zero crossings), `miss` (samples lost), `dist` (1 = a motor moved during the capture),
`trunc` (1 = decay did not finish inside the 312 ms window).

**Quality gate (recommended):** if `miss > 0` or `dist = 1`, do not send the vibration trace;
classify on the photo alone.

## 5. Trace transfer (`TRACE`)

```
> TRACE 7
< OK trace id=7 n=2064 ch=XYZ fmt=i16le odr=6400 scale_g=0.1 trig=63 base=1.00,-2.00,10.00 axis=Z miss=0 dist=0 bytes=12384 crc32=1DA313A6 lines=129
< D 0 <128 base64 chars>
< D 1 <128 base64 chars>
< ...
< D 128 <128 base64 chars>
< END
```

| Header key | Meaning |
|---|---|
| `id` | capture id (same as in `! IMPACT`) |
| `n` | samples per axis: 64 pre-trigger + 2000 post-trigger |
| `fmt=i16le` | payload = interleaved little-endian int16: `X0 Y0 Z0 X1 Y1 Z1 ...` (6 bytes per sample) |
| `odr` | sample rate in Hz (`sample_rate_hz` for the API) |
| `scale_g` | g per LSB (0.1 → ±200 g in 12 bits) |
| `trig` | index of the trigger sample (t = 0) |
| `base` | per-axis baseline in LSB measured while idle |
| `axis` | dominant axis of this impact |
| `bytes`, `crc32` | length and **CRC32 (zlib / IEEE)** of the decoded payload, hex |
| `lines` | number of `D` lines that follow |

Each `D <k> <base64>` line carries 96 bytes (16 samples). Concatenate the decoded lines in
order, check `bytes` and `crc32`, and on mismatch simply send `TRACE <id>` again (the capture is
held until `ARM`).

**Conversion to physical units:** `a_g[i] = (raw_axis[i] - base_axis) * scale_g`.

**Transfer time** (≈ 17.6 KB on the wire): ~0.19 s at 921600 baud, ~1.5 s at 115200, immediate
over USB. The Pico does not sample during the transfer (it is in `HOLD`).

## 6. Mapping to the classification API

`POST /api/v1/classify` takes one vibration channel:

```json
"vibration_trace": { "sample_rate_hz": 6400, "samples": [0.002, 0.014, -0.095, ...] }
```

| API field | Source |
|---|---|
| `vibration_trace.sample_rate_hz` | `odr` (divided by the decimation factor, if any) |
| `vibration_trace.samples` | `a_g[i]` of the `axis` given in the header (baseline-subtracted, in g, 3 decimals) |
| `image` | client camera (API recommends ≤ 512 px JPEG, quality 0.72) |
| `impact_audio` | client microphone (optional) |
| `request_id`, `bin_id` | client |

If there is no usable trace, **omit** `vibration_trace` (an empty array returns HTTP 422).

Response → bin feedback (suggested; adjust freely):

| `action` / `compartment` | Pico command |
|---|---|
| `ACTUATE_COMPARTMENT` + Paper | `ANIM C1 3000` |
| `ACTUATE_COMPARTMENT` + Packaging | `ANIM C2 3000` |
| `ACTUATE_COMPARTMENT` + Organic Waste | `ANIM C3 3000` |
| `ACTUATE_COMPARTMENT` + General Waste | `ANIM C4 3000` |
| `REMOVE_ITEM` (Unsupported Waste) | `ANIM FLASH 5000` |
| `MANUAL_CLASSIFICATION_REQUIRED` | `ANIM AMBER 5000` |

then move the mechanics with `YAW` / `TILT` and `ARM` again.

## 7. Points to verify / known caveats

1. **Units of `samples` are not defined in the OpenAPI file.** This protocol sends g,
   baseline-subtracted. Validate with `POST /api/v1/extract-mfcc` (no Gemini call): the returned
   `vibration_features.peak_amplitude` and `decay_time_ms` should agree with `peak` / `decay`
   of the `IMPACT` event.
2. **Container numbering is inferred** (Paper 1, Packaging 2, Organic Waste 3, General Waste 4)
   from the API description order and the `C02:Packaging` example. The `Compartment` enum in the
   OpenAPI file lists them in a different order. Confirm with the service owner.
3. **Single channel.** The API accepts one array, so the dominant axis is sent. The other two
   axes remain available on the client side if you want to experiment.
4. **ADXL372 erratum er003:** a spurious tone at ODR/5 (1280 Hz at 6400 Hz ODR) is present in
   every trace and will show up in the server-side MFCCs. It is constant, so it is tolerable if
   training and inference use the same ODR.
5. **Sensitivity.** ±200 g in 12 bits (0.1 g/LSB, ~0.35 g rms noise) is coarse for very light
   items. Check separation of your lightest classes with real drops before relying on the trace.
6. **One master recommended.** Replies are per port but events are broadcast to every active
   port, so two clients commanding the bin at once will see each other's events.
7. The Pico has **no LCD**: `lcd_display` from the response is for a client-side display.
8. Versioning: additive changes keep `proto=2`; breaking changes bump it. Read `proto` from
   `VERSION` at connect time.

## 8. Reference implementation

`tiltie_client.py` implements §2–§6 (line reader with event queue, `TRACE` with CRC check and
retry, `to_api()` conversion, `classify`, `extract_mfcc`, LED feedback, full cycle).
