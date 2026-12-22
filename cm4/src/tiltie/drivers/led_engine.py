"""LED panel animations: a line-by-line port of the Pico's ``TiltieLeds.cpp``.

The CM4 drives a second panel that must show exactly what the Pico's panel shows, so the logic is
a faithful copy of the firmware's (same layout, same frames, same timing, same corner cases),
and ``tests/test_led_engine.py`` checks it against masks produced by the real C++ code.

The engine does no I/O and has no clock of its own: every call that depends on time receives
``now_ms``. It tells the outside world about a change through ``output(mask)``, called only when
the mask really changes (bit *i* = LED *i*), exactly like the firmware's ``apply()``.

Layout of the panel (LED indexes), two columns of three, top to bottom red, amber, green::

        0 (R)   3 (R)          container 1 = LED 0   container 2 = LED 3
        1 (A)   4 (A)          container 4 = LED 2   container 3 = LED 5
        2 (G)   5 (G)
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Callable, Optional, Tuple

ANIMATIONS = ("CW", "CCW", "C1", "C2", "C3", "C4", "RED", "AMBER", "GREEN", "FLASH", "PLAY")


def parse_animation(text: Optional[str]) -> Optional[str]:
    """Canonical upper-case name of an animation, or None when unknown. ``STOP`` is not one."""
    if text is None:
        return None
    up = text.upper()
    return up if up in ANIMATIONS else None


@dataclass(frozen=True)
class LedLayout:
    """How LED indexes map to the physical arrangement. -1 means "no LED at that position"."""
    ring: Tuple[int, ...] = (0, -1, 3, 4, 5, -1, 2, 1)    # clockwise from the top-left corner
    corner: Tuple[int, ...] = (0, 3, 5, 2)                # containers 1..4: TL, TR, BR, BL
    red: Tuple[int, ...] = (0, 3)
    amber: Tuple[int, ...] = (1, 4)
    green: Tuple[int, ...] = (2, 5)


TWO_COLUMNS = LedLayout()


class LedEngine:
    def __init__(self, output: Callable[[int], None], count: int = 6, layout: LedLayout = TWO_COLUMNS,
                 chase_ms: int = 120, flash_ms: int = 250, play_ms: int = 100,
                 on_finished: Optional[Callable[[str], None]] = None,
                 rng: Optional[random.Random] = None):
        if not 1 <= count <= 8:
            raise ValueError("count must be 1..8")
        self.count = count
        self.layout = layout
        self._output = output
        self._on_finished = on_finished
        self._rng = rng or random.Random()
        self.chase_ms = chase_ms or 1           # the firmware turns a 0 interval into 1
        self.flash_ms = flash_ms or 1
        self.play_ms = play_ms or 1
        self.mask = 0
        self.animation: Optional[str] = None
        self._end_at: Optional[int] = None      # None = until stop()
        self._next_at: Optional[int] = None     # None = static pattern, no more frames
        self._step = 0                          # uint16 in the firmware

    def set_intervals(self, chase_ms: int, flash_ms: int, play_ms: int) -> None:
        """Changes the frame intervals (milliseconds), like ``LedPanel::setIntervals``."""
        self.chase_ms = chase_ms or 1
        self.flash_ms = flash_ms or 1
        self.play_ms = play_ms or 1

    # ------------------------------------------------------------------ helpers
    def _mask_of(self, index: int) -> int:
        return 0 if index < 0 or index >= self.count else 1 << index

    def _ring_bit(self, position: int) -> int:
        if position < 0 or position >= len(self.layout.ring):
            return 0
        return self._mask_of(self.layout.ring[position])

    def _apply(self, mask: int) -> None:
        if mask != self.mask:
            self.mask = mask
            self._output(mask)

    # ------------------------------------------------------------------ commands
    def start(self, name: str, duration_ms: int = 0, now_ms: int = 0) -> bool:
        """Starts an animation, replacing the current one. ``duration_ms`` 0 = until :meth:`stop`."""
        name = parse_animation(name)       # type: ignore[assignment]
        if name is None:
            return False
        self.animation = name
        self._step = 0
        self._end_at = (now_ms + duration_ms) if duration_ms else None
        self._frame(now_ms)
        return True

    def stop(self) -> None:
        """Stops any animation and turns every LED off. Does not report the end."""
        self.animation = None
        self._next_at = None
        self._end_at = None
        self._apply(0)

    def set_led(self, index: int, on: bool) -> None:
        """Sets one LED directly. Cancels any running animation."""
        if not 0 <= index < self.count:
            return
        self.animation = None
        self._next_at = None
        self._end_at = None
        self._apply(self.mask | (1 << index) if on else self.mask & ~(1 << index))

    def set_mask(self, mask: int) -> None:
        """Sets every LED at once. Cancels any running animation."""
        self.animation = None
        self._next_at = None
        self._end_at = None
        self._apply(mask & ((1 << self.count) - 1))

    # ------------------------------------------------------------------ time
    def update(self, now_ms: int) -> None:
        """Advances the running animation. Call whenever :meth:`next_deadline` has passed."""
        if self.animation is None:
            return
        if self._end_at is not None and now_ms >= self._end_at:    # the end wins over the next frame
            finished = self.animation
            self.stop()
            if self._on_finished:
                self._on_finished(finished)
            return
        if self._next_at is None:                                  # static pattern
            return
        if now_ms < self._next_at:
            return
        self._frame(now_ms)

    def next_deadline(self) -> Optional[int]:
        """Time (ms) at which :meth:`update` has something to do, or None when idle."""
        times = [t for t in (self._end_at, self._next_at) if t is not None]
        return min(times) if times else None

    def _frame(self, now: int) -> None:
        mask = 0
        interval = 0
        ring = len(self.layout.ring) or 1
        a = self.animation
        if a == "CW":
            head = self._step % ring
            mask = self._ring_bit(head) | self._ring_bit((head + ring - 1) % ring)    # head + one tail LED
            interval = self.chase_ms
        elif a == "CCW":
            head = (ring - (self._step % ring)) % ring
            mask = self._ring_bit(head) | self._ring_bit((head + 1) % ring)
            interval = self.chase_ms
        elif a in ("C1", "C2", "C3", "C4"):
            mask = self._mask_of(self.layout.corner[int(a[1]) - 1])
        elif a == "RED":
            mask = self._lights(self.layout.red)
        elif a == "AMBER":
            mask = self._lights(self.layout.amber)
        elif a == "GREEN":
            mask = self._lights(self.layout.green)
        elif a == "FLASH":
            mask = 0 if self._step & 1 else (1 << self.count) - 1
            interval = self.flash_ms
        elif a == "PLAY":
            mask = self._rng.randint(1, (1 << self.count) - 1)         # never "all off"
            interval = self.play_ms
        self._apply(mask)
        self._step = (self._step + 1) & 0xFFFF
        self._next_at = (now + interval) if interval else None

    def _lights(self, indexes: Tuple[int, ...]) -> int:
        mask = 0
        for i in indexes:
            mask |= self._mask_of(i)
        return mask
