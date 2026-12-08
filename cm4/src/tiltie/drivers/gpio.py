"""Minimal GPIO output line (libgpiod v2, with a v1 fallback) for the LCD backlight / chip select.

Optional: only used when ``lcd.backlight_gpio`` / ``lcd.cs_gpio`` are set in the configuration.
The module is exercised only with a fake ``gpiod`` in the unit tests; check it on the real
hardware (``gpiodetect``, ``gpioinfo``) before relying on it.
"""
from __future__ import annotations

from typing import Any, Optional


class OutputPin:
    def __init__(self, pin: int, chip: str = "/dev/gpiochip0", initial: bool = False,
                 consumer: str = "tiltie", _gpiod: Optional[Any] = None):
        if _gpiod is None:
            import gpiod as _gpiod   # type: ignore
        self.pin = pin
        self._gpiod = _gpiod
        if hasattr(_gpiod, "request_lines"):             # libgpiod v2
            from_line = getattr(_gpiod, "line", None)
            if from_line is None:
                from gpiod import line as from_line      # type: ignore
            self._v2 = True
            self._value = from_line.Value
            self._req = _gpiod.request_lines(
                chip, consumer=consumer,
                config={pin: _gpiod.LineSettings(direction=from_line.Direction.OUTPUT,
                                                 output_value=self._pick(initial))})
        else:                                            # libgpiod v1
            self._v2 = False
            self._chip = _gpiod.Chip(chip)
            self._line = self._chip.get_line(pin)
            self._line.request(consumer=consumer, type=_gpiod.LINE_REQ_DIR_OUT,
                               default_vals=[1 if initial else 0])

    def _pick(self, on: bool):
        return self._value.ACTIVE if on else self._value.INACTIVE

    def set(self, on: bool) -> None:
        if self._v2:
            self._req.set_value(self.pin, self._pick(bool(on)))
        else:
            self._line.set_value(1 if on else 0)

    __call__ = set

    def close(self) -> None:
        if self._v2:
            self._req.release()
        else:
            try:
                self._line.release()
            finally:
                self._chip.close()
