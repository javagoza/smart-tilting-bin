"""The CM4's own LED panel, a mirror of the Pico's.

Everything sent to the Pico's panel (``ANIM ...`` / ``LED ...``) goes through
``PicoLink.command``. :meth:`LedMirror.submit` is registered there as a command observer, so any
caller (the controller, a demo, a script) is replicated without knowing the mirror exists.

* **The mirror acts when the command is sent, not when the Pico answers**, so the panel still
  works while the Pico is silent or disconnected, which is exactly when an error is flashed.
* Commands are parsed with the firmware's own rules (``led_command``): what the Pico would reject
  is not applied here either.
* Animations are timed by a thread of their own, so neither the controller nor the serial link
  ever waits for a GPIO write. Each command keeps the time it was *sent*, so an animation starts
  in the same phase as the Pico's, not when this thread gets round to it.
"""
from __future__ import annotations

import collections
import logging
import threading
import time
from typing import Any, Callable, Deque, List, Optional, Sequence, Tuple

from .led_command import LedCommand, parse_led_command
from .led_engine import LedEngine

log = logging.getLogger(__name__)


class LedMirror:
    def __init__(self, output: Callable[[int], None], count: int = 6, chase_ms: int = 120, flash_ms: int = 250,
                 play_ms: int = 100, clock: Callable[[], float] = time.monotonic, rng: Any = None,
                 on_close: Optional[Callable[[], None]] = None):
        self.count = count
        self._clock = clock
        self._on_close = on_close
        self._output = output
        self._output_failed = False
        self.engine = LedEngine(self._write, count=count, chase_ms=chase_ms, flash_ms=flash_ms,
                                play_ms=play_ms, rng=rng)
        self._cond = threading.Condition()
        self._inbox: Deque[Tuple[LedCommand, int]] = collections.deque()
        self._closing = False
        self._thread: Optional[threading.Thread] = None
        self.recent: Deque[str] = collections.deque(maxlen=256)    # accepted commands, for diagnostics

    # ------------------------------------------------------------------ public
    @property
    def mask(self) -> int:
        return self.engine.mask

    def start(self) -> "LedMirror":
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="led-panel", daemon=True)
            self._thread.start()
        return self

    def submit(self, line: str) -> bool:
        """Command observer for ``PicoLink``. Returns True when the line is a valid LED command."""
        cmd = parse_led_command(line, self.count)
        if cmd is None:
            return False
        with self._cond:
            if self._closing:
                return False
            self._inbox.append((cmd, self._now_ms()))
            self.recent.append(str(cmd))
            self._cond.notify()
        return True

    def pump(self, now_ms: Optional[int] = None) -> Optional[float]:
        """Applies the pending commands and the animation frames that are due.

        Called by the thread; tests with a fake clock call it directly. Returns the seconds until
        the next frame is due (None when nothing is animated).
        """
        with self._cond:
            items: List[Tuple[LedCommand, int]] = list(self._inbox)
            self._inbox.clear()
        for cmd, t in items:
            self._apply(cmd, t)
        now = self._now_ms() if now_ms is None else now_ms
        self.engine.update(now)
        deadline = self.engine.next_deadline()
        return None if deadline is None else max(0.0, (deadline - now) / 1000.0)

    def close(self) -> None:
        """Stops the thread, turns every LED off and releases the output."""
        with self._cond:
            self._closing = True
            self._cond.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self.engine.stop()
        if self._on_close:
            try:
                self._on_close()
            except Exception:                              # noqa: BLE001
                log.debug("error while releasing the LED output", exc_info=True)

    # ------------------------------------------------------------------ internals
    def _now_ms(self) -> int:
        return int(self._clock() * 1000)

    def _write(self, mask: int) -> None:
        try:
            self._output(mask)
        except Exception as exc:                           # noqa: BLE001  a lamp must never stop the bin
            if not self._output_failed:
                self._output_failed = True
                log.warning("LED panel output failed (%s); further errors are not logged", exc)

    def _apply(self, cmd: LedCommand, t_ms: int) -> None:
        if cmd.kind == "anim":
            self.engine.start(cmd.name or "", cmd.duration_ms, t_ms)
        elif cmd.kind == "stop":
            self.engine.stop()
        else:
            self.engine.set_led(cmd.index, cmd.on)

    def _run(self) -> None:
        while True:
            wait = self.pump()
            with self._cond:
                if self._closing:
                    return
                if not self._inbox:
                    self._cond.wait(wait)


class GpioLeds:
    """Output of a mirror: six GPIO lines (``mask`` bit i -> ``pins[i]``) through libgpiod."""

    def __init__(self, pins: Sequence[int], chip: str = "/dev/gpiochip0", active_high: bool = True,
                 _gpiod: Optional[Any] = None):
        from .gpio import OutputBank
        self._active_high = active_high
        self._count = len(pins)
        self._bank = OutputBank(pins, chip, rest=not active_high, _gpiod=_gpiod)   # rest = LED off

    def __call__(self, mask: int) -> None:
        self._bank.set_all([bool((mask >> i) & 1) == self._active_high for i in range(self._count)])

    def close(self) -> None:
        self._bank.close()


class ConsoleLeds:
    """Output of a mirror for the simulator and the tests: records every mask, optionally prints it."""

    def __init__(self, echo: bool = False):
        self.echo = echo
        self.masks: List[int] = []

    @staticmethod
    def render(mask: int) -> str:
        col = lambda base: "".join(c if (mask >> (base + i)) & 1 else "." for i, c in enumerate("RAG"))  # noqa: E731
        return "cm4 leds  L[%s]  R[%s]" % (col(0), col(3))

    def __call__(self, mask: int) -> None:
        self.masks.append(mask)
        if self.echo:
            print(self.render(mask), flush=True)

    def close(self) -> None:
        pass
