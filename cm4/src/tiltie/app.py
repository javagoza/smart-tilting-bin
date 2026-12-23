"""Wiring and command line of the Tiltie CM4 application.

    python -m tiltie run      --config config/tiltie.toml      the bin
    python -m tiltie simulate                                  everything simulated, keyboard driven
    python -m tiltie selftest --config config/tiltie.toml      check each device, one by one
    python -m tiltie lcd-demo --config config/tiltie.toml      draw some screens on the LCD
    python -m tiltie leds-demo --config config/tiltie.toml     same animations on the Pico's panel and the CM4's
"""
from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, List, Optional

from . import __version__
from .config import Config, load
from .controller import Controller
from .drivers.pico_link import PicoError, PicoLink
from .events import EventBus
from .services.display import TiltieDisplay

log = logging.getLogger("tiltie")


@dataclass
class App:
    cfg: Config
    bus: EventBus
    link: PicoLink
    controller: Controller
    display: TiltieDisplay
    lcd: Any
    camera: Any
    classifier: Any
    audio: Any = None
    gestures: Any = None
    datalog: Any = None
    extra_threads: List[threading.Thread] = field(default_factory=list)
    closers: List[Callable[[], None]] = field(default_factory=list)
    leds: Any = None                                    # the CM4's mirror LED panel, when enabled

    def run(self) -> None:
        """Starts the services and blocks in the controller loop until it is stopped."""
        signal.signal(signal.SIGTERM, lambda *_: self.controller.stop())
        if self.audio is not None:
            self.audio.start()
        self.link.start()
        if self.gestures is not None:
            self.gestures.start()
        for t in self.extra_threads:
            t.start()
        try:
            self.controller.run()
        except KeyboardInterrupt:
            pass
        finally:
            self.close()

    def _lights_off(self) -> None:
        """Both panels end dark: the Pico keeps its last animation until told otherwise."""
        try:
            self.link.command("ANIM STOP", timeout=0.5)     # the mirror repeats it even if the Pico is silent
        except Exception:                               # noqa: BLE001
            log.debug("ANIM STOP at exit failed", exc_info=True)

    def close(self) -> None:
        if self.leds is not None:
            self._lights_off()
        for fn in (self.link.stop, getattr(self.gestures, "stop", None), getattr(self.audio, "stop", None),
                   getattr(self.camera, "close", None), getattr(self.lcd, "close", None), *self.closers):
            if fn is None:
                continue
            try:
                fn()
            except Exception:                   # noqa: BLE001
                log.debug("error while closing", exc_info=True)


# ======================================================================== construction
def _bridge(bus: EventBus):
    """Pico events -> bus events: '! IMPACT id=1 ...' becomes 'pico.impact' with the fields as data."""
    def on_event(name: str, args: List[str], fields: dict) -> None:
        data = dict(fields)
        data["args"] = args
        if name == "ERR":
            data["code"] = args[0] if args else "?"
        bus.post("pico." + name.lower(), **data)
    return on_event


def build(cfg: Config, simulate: bool = False) -> App:
    bus = EventBus()
    closers: List[Callable[[], None]] = []
    extra: List[threading.Thread] = []
    gestures = None
    audio = None
    datalog = None

    if simulate:
        from .testing.fakes import ConsoleLcd, FakeCamera, FakeClassifier, FakePico, make_result
        fake = FakePico(delay_s=0.4, arm_delay_s=1.0, impact_delay_s=0.3)
        lcd: Any = ConsoleLcd(cfg.lcd.cols, cfg.lcd.rows, echo=True)
        camera: Any = FakeCamera()
        classifier: Any = FakeClassifier([
            make_result("Paper", item="paper ball", confidence=0.93),
            make_result("Packaging", item="plastic cap", confidence=0.95),
            make_result("Unsupported Waste", action="REMOVE_ITEM", item="metal screws", confidence=0.95),
            make_result("Unclassifiable", action="MANUAL_CLASSIFICATION_REQUIRED", item="unknown thing",
                        confidence=0.4, requires_manual=True, suggested="General Waste"),
            make_result("Organic Waste", item="apple core", confidence=0.88),
        ], delay_s=1.0)
        link = PicoLink("simulated", on_event=_bridge(bus),
                        on_connection=lambda up: bus.post("pico.connected" if up else "pico.disconnected"),
                        serial_factory=lambda: fake, command_timeout=cfg.pico.command_timeout_s)
        extra.append(threading.Thread(target=_keyboard, args=(bus, fake), name="keyboard", daemon=True))
    else:
        link = PicoLink(cfg.pico.port, cfg.pico.baudrate, on_event=_bridge(bus),
                        on_connection=lambda up: bus.post("pico.connected" if up else "pico.disconnected"),
                        command_timeout=cfg.pico.command_timeout_s, reconnect_s=cfg.pico.reconnect_s)
        lcd = _build_lcd(cfg, closers)
        from .drivers.camera import UsbCamera, AudioRing
        from .services.classifier import ClassifierClient
        camera = UsbCamera(cfg.camera.device, cfg.camera.width, cfg.camera.height, cfg.camera.warmup_frames,
                           cfg.camera.max_side, cfg.camera.jpeg_quality)
        classifier = ClassifierClient(cfg.api, cfg.bin.bin_id)
        if cfg.audio.enabled:
            audio = AudioRing(cfg.audio.device, cfg.audio.sample_rate_hz)
        if cfg.gesture.enabled:
            from .services.gesture_service import GestureService
            gestures = GestureService(cfg.gesture, bus)

    leds = _build_leds(cfg, link, closers, simulate=simulate)

    from .services.datalog import DropLog
    datalog = DropLog(cfg.data.dir, cfg.data.save_images)
    display = TiltieDisplay(lcd, cfg.lcd.cols, cfg.lcd.rows)
    controller = Controller(cfg, bus, link, display, classifier, camera, audio=audio, datalog=datalog,
                            gestures=gestures)
    return App(cfg, bus, link, controller, display, lcd, camera, classifier, audio, gestures, datalog, extra, closers,
               leds)


def _build_leds(cfg: Config, link: PicoLink, closers: List[Callable[[], None]], simulate: bool = False,
                strict: bool = False):
    """The CM4's mirror LED panel: it receives every ANIM / LED command sent to the Pico.

    Returns None when ``[leds] enabled`` is false. A panel that cannot be opened (no libgpiod, no
    permission) is logged and skipped so that the bin still works; ``strict`` re-raises instead.
    """
    if not cfg.leds.enabled:
        return None
    from .drivers.led_mirror import ConsoleLeds, GpioLeds, LedMirror
    try:
        out: Any = ConsoleLeds(echo=True) if simulate else GpioLeds(cfg.leds.pins, cfg.leds.gpio_chip,
                                                                    cfg.leds.active_high)
    except Exception as exc:                            # noqa: BLE001
        if strict:
            raise
        log.error("mirror LED panel disabled: cannot open GPIO %s (%s)", cfg.leds.pins, exc)
        return None
    mirror = LedMirror(out, count=len(cfg.leds.pins), chase_ms=cfg.leds.chase_ms, flash_ms=cfg.leds.flash_ms,
                       play_ms=cfg.leds.play_ms, on_close=out.close)
    link.add_command_observer(mirror.submit)
    mirror.start()
    closers.append(mirror.close)
    return mirror


def _build_lcd(cfg: Config, closers: List[Callable[[], None]]):
    if not cfg.lcd.enabled:
        from .testing.fakes import ConsoleLcd
        return ConsoleLcd(cfg.lcd.cols, cfg.lcd.rows, echo=True)
    from .drivers.lcdrw1063 import Lcd
    backlight = cs = None
    if cfg.lcd.backlight_gpio is not None or cfg.lcd.cs_gpio is not None:
        from .drivers.gpio import OutputPin
        if cfg.lcd.backlight_gpio is not None:
            pin = OutputPin(cfg.lcd.backlight_gpio, cfg.lcd.gpio_chip, initial=True)
            backlight = pin.set
            closers.append(pin.close)
        if cfg.lcd.cs_gpio is not None:
            pin = OutputPin(cfg.lcd.cs_gpio, cfg.lcd.gpio_chip, initial=True)
            cs = pin.set
            closers.append(pin.close)
    return Lcd(cfg.lcd.address, cfg.lcd.bus, cfg.lcd.cols, cfg.lcd.rows, backlight=backlight, chip_select=cs)


# ======================================================================== simulation keyboard
HELP = """keys (then Enter):  i = impact only   i 9 = hard impact (9 g)   d = dirty capture on next impact
                    h = hand drops an item (presence, then impact, then the hand leaves)
                    p / a = presence / absence over the tray (a hand arrives / leaves)
                    u / n / l / r / c = gesture UP / DOWN / LEFT / RIGHT / CLICK    q = quit"""


def _hand_drop(bus: EventBus, fake) -> None:
    """A hand arrives over the tray, lets go of the item 0.2 s later, then withdraws."""
    bus.post("presence")
    time.sleep(0.2)
    fake.trigger_impact(peak_g=4.0)
    time.sleep(0.6)
    bus.post("absence")


def _keyboard(bus: EventBus, fake) -> None:
    print(HELP)
    names = {"u": "UP", "n": "DOWN", "l": "LEFT", "r": "RIGHT", "c": "CLICK"}
    for raw in sys.stdin:
        parts = raw.strip().lower().split()
        if not parts:
            continue
        k = parts[0]
        if k == "q":
            bus.post("quit")
            return
        if k == "i":
            fake.trigger_impact(peak_g=float(parts[1]) if len(parts) > 1 else 4.0)
        elif k == "p":
            bus.post("presence")
        elif k == "a":
            bus.post("absence")
        elif k == "h":
            threading.Thread(target=_hand_drop, args=(bus, fake), name="hand-drop", daemon=True).start()
        elif k == "d":
            fake.dirty_next = True
            print("next capture will be reported as dirty (miss=3 dist=1)")
        elif k in names:
            bus.post("gesture", name=names[k], sensors=[0, 1])
        else:
            print(HELP)


# ======================================================================== self test / demo
def selftest(cfg: Config) -> int:
    """Checks every device on its own and prints PASS / FAIL / SKIP for each."""
    failures = 0

    def check(name: str, fn: Callable[[], str]) -> None:
        nonlocal failures
        try:
            print("PASS  %-10s %s" % (name, fn()))
        except Exception as exc:                # noqa: BLE001
            failures += 1
            print("FAIL  %-10s %s" % (name, exc))

    def pico() -> str:
        link = PicoLink(cfg.pico.port, cfg.pico.baudrate, command_timeout=cfg.pico.command_timeout_s)
        link.start()
        try:
            if not link.wait_connected(3.0):
                raise RuntimeError("cannot open %s" % cfg.pico.port)
            info = link.version()
            if info.get("proto") != "2":
                raise RuntimeError("unexpected protocol %s" % info.get("proto"))
            return "fw=%s proto=%s on %s" % (info.get("fw"), info.get("proto"), cfg.pico.port)
        finally:
            link.stop()

    def lcd() -> str:
        closers: List[Callable[[], None]] = []
        dev = _build_lcd(cfg, closers)
        TiltieDisplay(dev, cfg.lcd.cols, cfg.lcd.rows).splash(__version__)
        return "splash written to 0x%02X on bus %d" % (cfg.lcd.address, cfg.lcd.bus)

    def gesture() -> str:
        from .drivers.cn0569 import ADPD1080, SMBus2Bus
        dev = ADPD1080(SMBus2Bus(cfg.gesture.bus, cfg.gesture.address), fs_hz=cfg.gesture.fs_hz)
        dev.init()
        dev.start()
        try:
            frame = dev.next_frame()
        finally:
            dev.stop()
        return "frame = %s" % frame

    def camera() -> str:
        from .drivers.camera import UsbCamera
        cam = UsbCamera(cfg.camera.device, cfg.camera.width, cfg.camera.height, cfg.camera.warmup_frames,
                        cfg.camera.max_side, cfg.camera.jpeg_quality)
        try:
            return "%d bytes JPEG from %s" % (len(cam.capture_jpeg()), cfg.camera.device)
        finally:
            cam.close()

    def leds() -> str:
        from .drivers.led_mirror import GpioLeds
        panel = GpioLeds(cfg.leds.pins, cfg.leds.gpio_chip, cfg.leds.active_high)
        try:
            panel(0x3F)
            time.sleep(0.4)
            panel(0)
        finally:
            panel.close()
        return "%d LEDs flashed on GPIO %s" % (len(cfg.leds.pins), cfg.leds.pins)

    def api() -> str:
        from .services.classifier import ClassifierClient
        h = ClassifierClient(cfg.api, cfg.bin.bin_id).health()
        return "ready=%s" % h.get("ready", h)

    check("pico", pico)
    check("lcd", lcd) if cfg.lcd.enabled else print("SKIP  lcd        disabled")
    check("gesture", gesture) if cfg.gesture.enabled else print("SKIP  gesture    disabled")
    check("leds", leds) if cfg.leds.enabled else print("SKIP  leds       disabled")
    check("camera", camera)
    check("api", api)
    print("\n%s" % ("all checks passed" if not failures else "%d check(s) failed" % failures))
    return 1 if failures else 0


def lcd_demo(cfg: Config) -> int:
    from .drivers.lcdrw1063 import CustomCharacters
    closers: List[Callable[[], None]] = []
    lcd = _build_lcd(cfg, closers)
    disp = TiltieDisplay(lcd, cfg.lcd.cols, cfg.lcd.rows)
    lcd.lcd_clear()
    disp.invalidate()
    disp.splash(__version__)
    time.sleep(1.5)
    lcd.lcd_clear()
    disp.invalidate()
    disp.idle()
    time.sleep(1.5)
    disp.show(["C02:Packaging    95%", "Rigid plastic lid", "detected on tray", "surface."])
    time.sleep(2)
    if hasattr(lcd, "lcd_display_buffer"):          # progress bar needs the real driver
        chars = CustomCharacters(lcd)
        chars.load_progress_bar_characters()
        for pct in range(0, 101, 5):
            lcd.write_line(0, "Progress %3d%%" % pct)
            lcd.lcd_display_buffer(CustomCharacters.progress_codes(pct / 100.0, cfg.lcd.cols), 2)
            time.sleep(0.05)
        time.sleep(1)
    disp.manual_select("Paper", 15, True)
    time.sleep(2)
    return 0


def leds_demo(cfg: Config) -> int:
    """Shows the same things on both panels at once, to compare them and to check the wiring order."""
    if not cfg.leds.enabled:
        print("The mirror panel is disabled: set [leds] enabled = true in the configuration.")
        return 1
    closers: List[Callable[[], None]] = []
    link = PicoLink(cfg.pico.port, cfg.pico.baudrate, command_timeout=1.0)
    link.start()
    connected = link.wait_connected(3.0)
    print("Pico: %s. The mirror panel acts either way." % ("connected" if connected else "NOT connected"))
    try:
        _build_leds(cfg, link, closers, strict=True)

        def send(line: str) -> str:
            try:
                link.command(line)
                return "ok"
            except PicoError as exc:
                return "Pico: %s" % exc.code
            except Exception as exc:                    # noqa: BLE001
                return "Pico: %s" % exc

        names = ["left red", "left amber", "left green", "right red", "right amber", "right green"]
        print("\nWiring order: one LED at a time, it must be the one named (top to bottom, left then right).")
        send("ANIM STOP")
        for i, name in enumerate(names):
            print("  LED %d  %-12s %s" % (i, name, send("LED %d 1" % i)))
            time.sleep(0.8)
            send("LED %d 0" % i)
        print("\nAnimations, 2.5 s each, on both panels:")
        for name in ("GREEN", "AMBER", "RED", "C1", "C2", "C3", "C4", "CW", "CCW", "FLASH", "PLAY"):
            print("  %-6s %s" % (name, send("ANIM " + name)))
            time.sleep(2.5)
        send("ANIM STOP")
        time.sleep(0.3)
    finally:
        for fn in closers:
            fn()
        link.stop()
    return 0


# ======================================================================== CLI
COMMANDS = {
    "run": "run the bin (what the systemd service runs)",
    "simulate": "run everything simulated on a PC, driven from the keyboard",
    "selftest": "check each device on its own: Pico, LCD, gesture sensor, mirror LEDs, camera, API",
    "lcd-demo": "draw some screens on the LCD",
    "leds-demo": "show the same animations on the Pico's LED panel and on the CM4's (needs [leds] enabled)",
}


def build_parser() -> argparse.ArgumentParser:
    epilog = "commands:\n" + "\n".join("  %-10s %s" % (name, text) for name, text in COMMANDS.items()) + (
        "\n\nexit status: 0 = ok, 1 = configuration error or a failed check, 2 = wrong arguments."
        "\nWithout --config the built-in defaults are used (see README, \"Configuration reference\").")
    ap = argparse.ArgumentParser(prog="tiltie", description="Tiltie smart bin: Raspberry Pi CM4 application",
                                 epilog=epilog, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=list(COMMANDS), metavar="command", help="what to do (see below)")
    ap.add_argument("--config", metavar="FILE", help="TOML configuration file (defaults are used when omitted)")
    ap.add_argument("-v", "--verbose", action="store_true", help="log at DEBUG level instead of INFO")
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    cfg = load(args.config)

    if args.command == "selftest":
        return selftest(cfg)
    if args.command == "lcd-demo":
        return lcd_demo(cfg)
    if args.command == "leds-demo":
        return leds_demo(cfg)
    if args.command == "simulate":
        cfg.data.dir = cfg.data.dir if args.config else "/tmp/tiltie-sim-drops"
    build(cfg, simulate=args.command == "simulate").run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
