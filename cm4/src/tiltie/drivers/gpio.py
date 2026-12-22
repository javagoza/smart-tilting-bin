"""Minimal GPIO outputs (libgpiod v2, with a v1 fallback): the LCD backlight / chip select
(``OutputPin``) and the six LEDs of the CM4's mirror panel (``OutputBank``).

Optional: ``OutputPin`` is only used when ``lcd.backlight_gpio`` / ``lcd.cs_gpio`` are set, and
``OutputBank`` only when ``[leds] enabled = true``.
The module is exercised only with a fake ``gpiod`` in the unit tests; check it on the real
hardware (``gpiodetect``, ``gpioinfo``) before relying on it.
"""
from __future__ import annotations

from typing import Any, Optional, Sequence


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


class OutputBank:
    """Several output lines requested together and written with one call.

    ``set_all(values)`` takes one boolean per pin, in the order the pins were given. The lines are
    put at the ``rest`` level (low by default) at start-up and again on :meth:`close`, so a stopped
    program leaves the LEDs off. (Once released, a line goes back to its default pull-down.)
    """

    def __init__(self, pins: Sequence[int], chip: str = "/dev/gpiochip0", consumer: str = "tiltie-leds",
                 rest: bool = False, _gpiod: Optional[Any] = None):
        if _gpiod is None:
            import gpiod as _gpiod   # type: ignore
        self.pins = list(pins)
        self._rest = bool(rest)
        self._gpiod = _gpiod
        if hasattr(_gpiod, "request_lines"):             # libgpiod v2
            from_line = getattr(_gpiod, "line", None)
            if from_line is None:
                from gpiod import line as from_line      # type: ignore
            self._v2 = True
            self._value = from_line.Value
            settings = _gpiod.LineSettings(direction=from_line.Direction.OUTPUT,
                                           output_value=self._value.ACTIVE if self._rest else self._value.INACTIVE)
            self._req = _gpiod.request_lines(chip, consumer=consumer, config={p: settings for p in self.pins})
        else:                                            # libgpiod v1
            self._v2 = False
            self._chip = _gpiod.Chip(chip)
            self._lines = self._chip.get_lines(self.pins)
            self._lines.request(consumer=consumer, type=_gpiod.LINE_REQ_DIR_OUT,
                                default_vals=[1 if self._rest else 0] * len(self.pins))

    def set_all(self, values: Sequence[bool]) -> None:
        if len(values) != len(self.pins):
            raise ValueError("expected %d values, got %d" % (len(self.pins), len(values)))
        if self._v2:
            self._req.set_values({p: (self._value.ACTIVE if v else self._value.INACTIVE)
                                  for p, v in zip(self.pins, values)})
        else:
            self._lines.set_values([1 if v else 0 for v in values])

    def close(self) -> None:
        try:
            self.set_all([self._rest] * len(self.pins))
        finally:
            if self._v2:
                self._req.release()
            else:
                try:
                    self._lines.release()
                finally:
                    self._chip.close()
