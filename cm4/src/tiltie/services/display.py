"""The screens of the bin on the 20 x 4 LCD.

``TiltieDisplay`` works with any object that has ``write_line(row, text)`` (the real
``drivers.lcdrw1063.Lcd`` or the console simulator). It remembers what is on screen and only
rewrites the rows that changed, which keeps the shared I2C bus quiet for the gesture sensor.
"""
from __future__ import annotations

import threading
from typing import Any, List, Optional, Sequence

from .classifier import Classification, ACTUATE, REMOVE, MANUAL


def fit(text: str, cols: int) -> str:
    return str(text)[:cols].ljust(cols)


def center(text: str, cols: int) -> str:
    return str(text)[:cols].center(cols).rstrip().ljust(cols)


class TiltieDisplay:
    def __init__(self, lcd: Any, cols: int = 20, rows: int = 4):
        self.lcd = lcd
        self.cols = cols
        self.rows = rows
        self._shadow: List[Optional[str]] = [None] * rows
        self._lock = threading.Lock()

    # ----------------------------------------------------------------- core
    def show(self, lines: Sequence[str]) -> None:
        """Shows up to ``rows`` lines; rows that did not change are not rewritten."""
        with self._lock:
            for row in range(self.rows):
                text = fit(lines[row] if row < len(lines) else "", self.cols)
                if self._shadow[row] != text:
                    self.lcd.write_line(row, text)
                    self._shadow[row] = text
            flush = getattr(self.lcd, "flush", None)
            if flush:
                flush()

    def invalidate(self) -> None:
        """Forget the shadow copy (after the display was reset or cleared)."""
        with self._lock:
            self._shadow = [None] * self.rows

    def set_backlight(self, on: bool) -> bool:
        setter = getattr(self.lcd, "set_backlight", None)
        return bool(setter and setter(on))

    # ----------------------------------------------------------------- screens
    def splash(self, version: str) -> None:
        self.show([center("TILTIE", self.cols), center("smart bin  v" + version, self.cols),
                   "Starting...", ""])

    def message(self, *lines: str) -> None:
        self.show(list(lines))

    def homing(self) -> None:
        self.show([center("TILTIE", self.cols), "Homing the tray...", "", ""])

    def preparing(self) -> None:
        self.show([center("TILTIE", self.cols), "Calibrating sensor", "Please wait...", ""])

    def idle(self) -> None:
        self.show([center("TILTIE  ready", self.cols), "Drop an item on", "the tray", ""])

    def analyzing(self, tick: int = 0) -> None:
        dots = "." * (1 + tick % 3)
        self.show([center("TILTIE", self.cols), "Analyzing" + dots, "", ""])

    def classification(self, c: Classification) -> None:
        """The 4 x 20 text prepared by the API (row 1 = status, rows 2-4 = reasoning)."""
        if len(c.lcd_display) >= 1:
            self.show(c.lcd_display[:self.rows])
            return
        n = c.container
        head = ("C%02d:%s" % (n, c.compartment.split()[0]) if n else
                ("REMOVE ITEM" if c.action == REMOVE else "MANUAL"))
        self.show(["%s %3d%%" % (head[:14].ljust(14), round(c.confidence * 100)),
                   c.item, c.reasoning[:self.cols], c.reasoning[self.cols:2 * self.cols]])

    def manual_select(self, label: str, remaining_s: float, suggested: bool = False) -> None:
        star = "*" if suggested else " "
        self.show(["Choose container:", center("< %s >%s" % (label, star), self.cols),
                   "L/R pick  click OK", "down = cancel %3ds" % int(remaining_s)])

    def saved(self, label: str) -> None:
        self.show(["Thank you!", "Saved as:", label, ""])

    def error(self, title: str, *details: str) -> None:
        self.show([center("ERROR", self.cols), title] + list(details))
