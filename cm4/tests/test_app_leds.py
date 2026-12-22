"""Wiring of the mirror panel in app.py: construction, a GPIO that cannot be opened, and the shut-down."""
import logging

import pytest

from conftest import wait_for
from tiltie import app as app_mod
from tiltie.config import Config
from tiltie.drivers import led_mirror
from tiltie.drivers.pico_link import PicoLink
from tiltie.testing.fakes import FakePico


def cfg_with_leds(**kw):
    cfg = Config()
    cfg.leds.enabled = True
    for k, v in kw.items():
        setattr(cfg.leds, k, v)
    return cfg


def a_link():
    return PicoLink("fake", 921600, command_timeout=0.5, serial_factory=lambda: FakePico(delay_s=0.001))


def test_disabled_builds_nothing_and_registers_nothing():
    link, closers = a_link(), []
    assert app_mod._build_leds(Config(), link, closers) is None
    assert closers == [] and link._command_observers == []


def test_simulate_uses_the_console_panel_and_registers_the_mirror():
    link, closers = a_link(), []
    mirror = app_mod._build_leds(cfg_with_leds(), link, closers, simulate=True)
    try:
        assert mirror is not None and link._command_observers == [mirror.submit] and closers == [mirror.close]
    finally:
        mirror.close()


def test_a_gpio_that_cannot_be_opened_is_logged_and_the_bin_keeps_working(monkeypatch, caplog):
    def boom(*a, **k):
        raise PermissionError("/dev/gpiochip0: permission denied")
    monkeypatch.setattr(led_mirror, "GpioLeds", boom)
    link, closers = a_link(), []
    with caplog.at_level(logging.ERROR):
        assert app_mod._build_leds(cfg_with_leds(), link, closers) is None
    assert "permission denied" in caplog.text and link._command_observers == []


def test_strict_mode_raises_instead(monkeypatch):
    monkeypatch.setattr(led_mirror, "GpioLeds", lambda *a, **k: (_ for _ in ()).throw(OSError("no gpiod")))
    with pytest.raises(OSError):
        app_mod._build_leds(cfg_with_leds(), a_link(), [], strict=True)


def test_the_real_output_gets_the_configured_pins(monkeypatch):
    seen = {}

    class Spy:
        def __init__(self, pins, chip, active_high):
            seen.update(pins=pins, chip=chip, active_high=active_high)

        def __call__(self, mask):
            pass

        def close(self):
            pass
    monkeypatch.setattr(led_mirror, "GpioLeds", Spy)
    mirror = app_mod._build_leds(cfg_with_leds(gpio_chip="/dev/gpiochip4", active_high=False), a_link(), [])
    try:
        assert seen == {"pins": [13, 19, 16, 26, 20, 21], "chip": "/dev/gpiochip4", "active_high": False}
    finally:
        mirror.close()


def test_closing_the_app_leaves_both_panels_dark():
    cfg = cfg_with_leds()
    app = app_mod.build(cfg, simulate=True)
    app.link.start()
    try:
        assert app.link.wait_connected(5.0)
        app.link.command("ANIM RED")
        wait_for(lambda: app.leds.mask == 0b001001, msg="red on the mirror")
    finally:
        app.close()
    assert app.leds.mask == 0                                   # mirror dark
    assert list(app.leds.recent)[-1] == "ANIM STOP"             # and the Pico was told too
