# TiltieAccel

ADXL372 (±200 g, 12-bit, 3-axis) support for impact "signature" capture on RP2040 / arduino-pico.
Three layers that can be used separately:

| Layer | Header | Purpose |
|---|---|---|
| Driver | `ADXL372.h` | Register-level SPI driver. Implements `SampleSource`. |
| Recorder | `ImpactRecorder.h` | Non-blocking state machine: baseline, trigger, pre/post capture, features, callbacks. Works with **any** `SampleSource`. |
| Codec | `TraceCodec.h` | Serialises a capture as base64 lines with CRC32 (Tiltie serial protocol v2 `TRACE`). |

`#include <TiltieAccel.h>` pulls in all three.

## Installation

Copy the `TiltieAccel` folder into your Arduino `libraries` folder and restart the IDE.

## Wiring (Tiltie default)

| ADXL372 | Pico |
|---|---|
| SCLK / MOSI / MISO / CS | GP18 / GP19 / GP16 / GP17 (SPI0) |
| INT1 (DATA_RDY) | GP20 |
| VS, VDDIO, GND | 3V3, 3V3, GND |

Select the SPI pins in the sketch **before** `accel.begin()`:
`SPI.setRX(16); SPI.setTX(19); SPI.setSCK(18); SPI.begin();`. Chip select is driven by the driver.

## Quick start

```cpp
#include <SPI.h>
#include <TiltieAccel.h>

tiltie::ADXL372 accel(SPI, /*cs*/17, /*int1*/20);
tiltie::ImpactRecorder recorder(accel, 6400.0f, tiltie::ADXL372::kGPerLsb);

static void onImpact(const tiltie::ImpactResult& r, void*) {
  Serial.printf("peak %.1f g, decay %.0f ms\n", (double)r.peakG, (double)r.decayMs);
}

void setup() {
  Serial.begin(115200);
  SPI.setRX(16); SPI.setTX(19); SPI.setSCK(18); SPI.begin();
  accel.begin();                         // reset, check IDs, configure, start measuring
  recorder.onImpact(onImpact);
  recorder.arm();
}

void loop() {
  recorder.update(true);                 // true = nothing else is shaking the sensor
}
```

## Driver: `ADXL372`

`bool begin(const Adxl372Config& = {})` resets the chip, verifies `DEVID_AD=0xAD`, `DEVID_MST=0x1D`,
`PARTID=0xFA` (three attempts), writes the configuration and leaves the chip measuring.

| `Adxl372Config` field | Default | Notes |
|---|---|---|
| `odr` | `Hz6400` | 400 / 800 / 1600 / 3200 / 6400 Hz |
| `bandwidth` | `Hz1600` | anti-alias filter, must be ≤ ODR / 2 |
| `lowNoise` | `true` | ~1/3 less noise, +11 µA |
| `highPassEnabled` | `false` | internal HPF on the output |
| `lowPassActivityFilterEnabled` | `false` | ~10 Hz averaging; **destroys transients** |
| `fastFilterSettle` | `true` | 16 ms settling (only valid with both filters off) |

Other members: `standby()`, `startMeasurement()`, `readRegister()`, `writeRegister()`,
`sampleReady()` (INT1 level), `readSample(x, y, z)` (one burst, raw 12-bit counts), `ids()`,
`sampleRateHz()`, `static odrToHz()`, `static constexpr kGPerLsb = 0.1f`.

Known silicon issues (datasheet Rev. C): **er003** a spurious tone at ODR/5 in the output
(1280 Hz at 6400 Hz ODR); **er002** FIFO misalignment (this library does not use the FIFO).

## Recorder: `ImpactRecorder`

```
arm() -> SETTLING -> BASELINE -> ARMED -> CAPTURING -> HOLD
```

| State | What happens |
|---|---|
| `Settling` | Waits `settleMs` (default 500 ms) after the last disturbance. |
| `Baseline` | Averages 512 samples: the resting vector (gravity + offsets). |
| `Armed` | Keeps a circular pre-trigger buffer. Triggers when the deviation magnitude stays above the threshold for N consecutive samples (default 1.5 g, N = 2). The baseline follows slow drift. `onArmed` fires on entry. |
| `Capturing` | Stores `kPostSamples` more samples. |
| `Hold` | Capture and features are kept until `arm()` or `disarm()`. `onImpact` fires on entry. |

`update(bool systemIdle)` must be called on every `loop()` pass. Pass `false` while anything that
shakes the sensor is moving (motors, servo): the recorder returns to `Settling` and re-arms by
itself once things are quiet; a capture in progress is flagged `disturbed`.

| Member | Description |
|---|---|
| `setThresholdG(g)` | 0.2 .. 150 g. Returns false if out of range. |
| `setSettleMs(ms)`, `setConsecutiveSamples(n)` | Tuning. |
| `onArmed(cb, user)`, `onImpact(cb, user)` | Callbacks, invoked from `update()`. |
| `arm()`, `disarm()` | Start / stop. `arm()` discards the previous capture; the capture id keeps increasing. |
| `measureNoise(ms, NoiseStats&)` | **Blocking.** Only when `Off`. Returns mean, rms, magnitude rms and `suggestedThresholdG` (= 3 × magnitude rms). |
| `state()`, `stateName()`, `hasCapture()`, `result()`, `captureId()` | State and results. |
| `captureLength()`, `triggerIndex()`, `axisData(0..2)`, `baseline(axis)` | Raw capture access (counts). |

Capture size is compile-time: `TILTIE_IMPACT_PRE_SAMPLES` (64) and `TILTIE_IMPACT_POST_SAMPLES`
(2000) can be overridden with `-D` flags. The buffers cost 6 bytes per sample (≈12 KB by default).

### `ImpactResult`

| Field | Meaning |
|---|---|
| `id` | capture counter since boot |
| `peakG` | peak of the 3-D deviation from the baseline (g) |
| `timeToPeakMs` | trigger → peak (negative when the peak is the first over-threshold sample) |
| `decayMs` | peak → last sample above 20 % of the peak |
| `energyG2s` | Σ deviation² / sample rate (g²·s) |
| `dominantAxis` | `'X'`, `'Y'` or `'Z'` |
| `zeroCrossFreqHz` | rough dominant frequency from zero crossings (Hz) |
| `missedSamples` | samples lost because `update()` was called too slowly |
| `disturbed` | the system was not idle during the capture |
| `truncated` | decay did not finish inside the capture window |

### Timing

At 6400 Hz a sample arrives every 156 µs and one `readSample()` (7 bytes on SPI) should take roughly 15-20 µs at 5 MHz (estimate, not measured).
Keep `loop()` free of long blocking calls while armed (no `delay()`, no long prints). Lost samples
are counted in `missedSamples`; discard captures where it is not zero or `disturbed` is set.

## Codec: `TraceCodec`

| Function | Description |
|---|---|
| `writeTrace(Print&, recorder)` | Writes `OK trace ... lines=N`, `N × "D k <base64>"`, `END`. False if there is no capture. |
| `writeCsv(Print&, recorder)` | Debug CSV (`OK dump ... lines=N`, rows `i,x,y,z`, `END`). |
| `crc32Update`, `base64Encode`, `packSamples`, `payloadCrc32` | Building blocks. |

Wire format (see `TILTIE_SERIAL_PROTOCOL.md` §5): payload is interleaved little-endian int16
`X0 Y0 Z0 X1 ...`; the header carries `odr`, `scale_g`, `trig`, per-axis `base`, `axis`, `miss`,
`dist`, `bytes`, `crc32` (zlib/IEEE) and `lines`. Acceleration in g is `(raw - base) * scale_g`.

## Using another sensor

Implement `tiltie::SampleSource` (`sampleReady()` and `readSample()`), give `ImpactRecorder` the real
sample rate and scale factor, and everything else works unchanged.

## Examples

- `NoiseCheck`: measure rest noise and get a suggested threshold.
- `ImpactCapture`: arm, print impact features and the trace, re-arm.
