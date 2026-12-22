"""Configuration: dataclasses with defaults, overridden by a TOML file.

Unknown keys raise ValueError, so a typo in the file is reported instead of silently ignored.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

try:                      # Python 3.11+
    import tomllib
except ModuleNotFoundError:   # pragma: no cover - Python 3.9 / 3.10
    import tomli as tomllib   # type: ignore


@dataclass
class PicoConfig:
    port: str = "/dev/ttyAMA0"         # UART0 on the CM4 (PL011). Use /dev/ttyACM0 for USB.
    baudrate: int = 921600             # ignored on USB CDC
    command_timeout_s: float = 3.0
    reconnect_s: float = 2.0
    home_on_start: bool = True


@dataclass
class LcdConfig:
    enabled: bool = True
    bus: int = 1
    address: int = 0x3C
    cols: int = 20
    rows: int = 4
    backlight_gpio: Optional[int] = None     # BCM number; None = not wired
    cs_gpio: Optional[int] = None            # BCM number; None = not wired
    gpio_chip: str = "/dev/gpiochip0"


@dataclass
class GestureConfig:
    enabled: bool = True
    bus: int = 1
    address: int = 0x64
    fs_hz: int = 512
    l_thresh: int = 1000
    d_thresh: float = 0.07
    int_gpio: Optional[int] = None           # BCM number of the Pmod INT line; None = polling
    int_active_low: bool = False
    gpio_chip: str = "/dev/gpiochip0"
    merge_window_s: float = 0.35             # both sensors seeing the same swipe become one gesture
    # Presence detection (drives [detection]). Levels are the sum of the 4 channels of a sensor
    # above the empty-tray baseline: raise presence_on to shorten the range, lower it to extend it.
    presence_on: int = 600                   # level above which something is "over the tray"
    presence_off: int = 300                  # level below which it has left (hysteresis)
    presence_on_frames: int = 2              # consecutive frames above presence_on
    presence_off_frames: int = 10            # consecutive frames below presence_off


@dataclass
class CameraConfig:
    device: str = "/dev/video0"
    width: int = 1280
    height: int = 720
    warmup_frames: int = 5                   # frames discarded so the picture is fresh
    max_side: int = 512                      # the API recommends <= 512 px JPEG
    jpeg_quality: int = 72


@dataclass
class AudioConfig:
    enabled: bool = False
    device: Optional[str] = None             # sounddevice name or index; None = default input
    sample_rate_hz: int = 16000
    seconds: float = 1.0                     # length of the clip sent as impact_audio


@dataclass
class ApiConfig:
    base_url: str = "https://tiltie-smart-bin-waste-classification-service.ai.studio"
    model: str = "gemini-3.1-flash-lite"
    confidence_threshold: float = 0.72
    enable_grounding: bool = False
    include_mfcc_features: bool = True
    timeout_s: float = 30.0


@dataclass
class BinConfig:
    bin_id: str = "tiltie-office-3f-01"


# What starts the analysis of a new drop.
DETECTION_IMPACT = "impact"                  # the accelerometer (Pico) saw an impact
DETECTION_PRESENCE = "presence"              # the gesture sensor saw something over the tray
DETECTION_PRESENCE_IMPACT = "presence_impact"    # impact AND presence shortly before it
DETECTION_MODES = (DETECTION_IMPACT, DETECTION_PRESENCE, DETECTION_PRESENCE_IMPACT)


@dataclass
class DetectionConfig:
    """How a new drop is detected.

    impact           only the accelerometer. Fast, but any knock on the bin is a false positive.
    presence         only the gesture sensor: the analysis starts when something appears over the
                     tray (after presence_settle_ms). No vibration trace is sent.
    presence_impact  an impact counts only if the gesture sensor saw presence over the tray at the
                     moment of the impact or up to presence_window_ms before it.
    """
    mode: str = DETECTION_PRESENCE_IMPACT
    # presence_impact: the presence must overlap [impact - presence_window_ms, impact + presence_tolerance_ms].
    presence_window_ms: float = 500.0
    presence_tolerance_ms: float = 50.0      # slack for the clock error of the estimated impact time
    # The Pico sends "! IMPACT" when its capture ends (2000 samples at 6400 Hz = 312 ms), so the
    # real impact happened this long before the message arrived.
    impact_latency_ms: float = 320.0
    # presence only: wait this long after the presence appears so the item has settled on the tray.
    presence_settle_ms: float = 600.0

    @property
    def uses_impact(self) -> bool:
        return self.mode in (DETECTION_IMPACT, DETECTION_PRESENCE_IMPACT)

    @property
    def uses_presence(self) -> bool:
        return self.mode in (DETECTION_PRESENCE, DETECTION_PRESENCE_IMPACT)


# GPIO that the project already uses (BCM numbers) and what for: the mirror panel must not take them.
RESERVED_GPIO = {
    0: "HAT ID EEPROM", 1: "HAT ID EEPROM",
    2: "I2C1 SDA (LCD)", 3: "I2C1 SCL (LCD)",
    14: "UART0 TX (Pico)", 15: "UART0 RX (Pico)",
    17: "I2C3 SDA (gesture sensor)", 27: "I2C3 SCL (gesture sensor)",
}
LED_COUNT = 6


@dataclass
class LedsConfig:
    """A second LED panel, driven by the CM4, that repeats everything the Pico's panel shows.

    ``pins`` are BCM numbers, one per LED, in the order of the Pico's ``LED_PINS`` (GP9..GP14):
    left column red / amber / green, then right column red / amber / green.
    """
    enabled: bool = False
    pins: List[int] = field(default_factory=lambda: [13, 19, 16, 26, 20, 21])   # header pins 33 35 36 37 38 40
    active_high: bool = True                 # a HIGH level lights the LED (ULN2003 driver)
    gpio_chip: str = "/dev/gpiochip0"
    chase_ms: int = 120                      # same defaults as the Pico's LedPanel
    flash_ms: int = 250
    play_ms: int = 100


@dataclass
class BehaviorConfig:
    use_vibration: bool = True               # send the vibration trace when the capture is clean
    decision_window_s: float = 3.0           # time to override before the bin acts
    manual_timeout_s: float = 20.0           # time to choose a container with gestures
    remove_wait_s: float = 10.0              # time to take an unsupported item off the tray
    analysis_timeout_s: float = 45.0


@dataclass
class ActuationConfig:
    """Mechanics per container. While enabled = false the bin only shows its decision."""
    enabled: bool = False
    # container number -> list of Pico steps, e.g. {1: ["YAW 0", "TILT -30", "TILT 0"]}
    steps: Dict[int, List[str]] = field(default_factory=dict)
    step_timeout_s: float = 20.0
    dry_run_s: float = 1.0                  # pause that stands in for the moves while disabled


@dataclass
class DataConfig:
    dir: str = "data/drops"
    save_images: bool = True


@dataclass
class Config:
    pico: PicoConfig = field(default_factory=PicoConfig)
    lcd: LcdConfig = field(default_factory=LcdConfig)
    gesture: GestureConfig = field(default_factory=GestureConfig)
    camera: CameraConfig = field(default_factory=CameraConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    api: ApiConfig = field(default_factory=ApiConfig)
    bin: BinConfig = field(default_factory=BinConfig)
    detection: DetectionConfig = field(default_factory=DetectionConfig)
    leds: LedsConfig = field(default_factory=LedsConfig)
    behavior: BehaviorConfig = field(default_factory=BehaviorConfig)
    actuation: ActuationConfig = field(default_factory=ActuationConfig)
    data: DataConfig = field(default_factory=DataConfig)

    def validate(self) -> None:
        """Rejects combinations that could never work, with a message that says how to fix them."""
        d = self.detection
        if d.mode not in DETECTION_MODES:
            raise ValueError("detection.mode must be one of %s, got %r" % (", ".join(DETECTION_MODES), d.mode))
        if d.uses_presence and not self.gesture.enabled:
            raise ValueError("detection.mode = %r needs the gesture sensor: set gesture.enabled = true "
                             "or use detection.mode = %r" % (d.mode, DETECTION_IMPACT))
        for name in ("presence_window_ms", "presence_tolerance_ms", "impact_latency_ms", "presence_settle_ms"):
            if getattr(d, name) < 0:
                raise ValueError("detection.%s must not be negative" % name)
        self._validate_leds()

    def _validate_leds(self) -> None:
        l = self.leds
        if not l.enabled:
            return
        pins = l.pins
        if len(pins) != LED_COUNT or not all(isinstance(p, int) and not isinstance(p, bool) for p in pins):
            raise ValueError("leds.pins needs exactly %d GPIO numbers (BCM), got %r" % (LED_COUNT, pins))
        if len(set(pins)) != len(pins):
            raise ValueError("leds.pins must all be different, got %r" % (pins,))
        taken = {self.lcd.backlight_gpio: "lcd.backlight_gpio", self.lcd.cs_gpio: "lcd.cs_gpio",
                 self.gesture.int_gpio: "gesture.int_gpio"}
        for p in pins:
            if not 0 <= p <= 27:
                raise ValueError("leds.pins: GPIO%d is not on the 40-pin header (use 0..27)" % p)
            if p in RESERVED_GPIO:
                raise ValueError("leds.pins: GPIO%d is already used for %s" % (p, RESERVED_GPIO[p]))
            if p in taken:
                raise ValueError("leds.pins: GPIO%d is already set in %s" % (p, taken[p]))
        for name in ("chase_ms", "flash_ms", "play_ms"):
            if getattr(l, name) <= 0:
                raise ValueError("leds.%s must be positive" % name)


# Compartment name used by the API -> physical container number (and LED corner C1..C4).
CONTAINER_BY_COMPARTMENT = {"Paper": 1, "Packaging": 2, "Organic Waste": 3, "General Waste": 4}
COMPARTMENT_BY_CONTAINER = {v: k for k, v in CONTAINER_BY_COMPARTMENT.items()}


def _fill(obj: Any, values: Dict[str, Any], path: str) -> None:
    known = {f.name: f for f in dataclasses.fields(obj)}
    for key, value in values.items():
        if key not in known:
            raise ValueError("unknown configuration key: %s.%s" % (path, key) if path else key)
        current = getattr(obj, key)
        if dataclasses.is_dataclass(current):
            if not isinstance(value, dict):
                raise ValueError("%s%s must be a table" % (path + "." if path else "", key))
            _fill(current, value, (path + "." if path else "") + key)
        elif key == "steps" and isinstance(current, dict):
            setattr(obj, key, {int(k): [str(s) for s in v] for k, v in value.items()})
        else:
            setattr(obj, key, value)


def from_dict(values: Dict[str, Any]) -> Config:
    cfg = Config()
    _fill(cfg, values, "")
    cfg.validate()
    return cfg


def load(path: Optional[str]) -> Config:
    """Loads a TOML file; with path=None returns the defaults."""
    if not path:
        return Config()
    with open(path, "rb") as fh:
        return from_dict(tomllib.load(fh))
