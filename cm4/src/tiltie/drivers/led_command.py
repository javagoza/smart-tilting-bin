"""Parser of the Pico's LED commands (``ANIM <NAME> [ms]``, ``ANIM STOP``, ``LED <n> <0|1>``).

The mirror panel must apply a command if, and only if, the Pico would accept it, so the rules are
those of the firmware (``TiltieCommand.cpp`` and ``cmdAnim`` / ``cmdLed`` in the sketch):

* the line is split on blanks and tabs, the command name is case-insensitive, and at most six
  arguments are looked at (the rest is ignored);
* numbers are read with ``strtol(base 10)``: an optional sign and digits, nothing else, clamped to
  a 32-bit ``long``;
* a line longer than 63 characters is rejected (``ERR LINE_TOO_LONG``);
* ``ANIM`` needs a name (or ``STOP``, extra arguments ignored); a duration must be a number >= 0;
* ``LED`` needs an index in ``0..count-1`` and a value of exactly 0 or 1.

Anything the Pico would answer with ``ERR`` is not a command here: :func:`parse_led_command`
returns None. Lines that are not LED commands (``HOME``, ``YAW 90``, ...) also return None.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional

from .led_engine import parse_animation

MAX_LINE = 63
MAX_ARGS = 6
_LONG_MIN, _LONG_MAX = -(2 ** 31), 2 ** 31 - 1      # 32-bit long on the RP2040
_INT = re.compile(r"[+-]?[0-9]+")
_BLANKS = re.compile(r"[ \t]+")


@dataclass(frozen=True)
class LedCommand:
    kind: str                       # "anim", "stop" or "led"
    name: Optional[str] = None      # anim: canonical animation name
    duration_ms: int = 0            # anim: 0 = until stopped
    index: int = 0                  # led
    on: bool = False                # led

    def __str__(self) -> str:
        if self.kind == "stop":
            return "ANIM STOP"
        if self.kind == "led":
            return "LED %d %d" % (self.index, 1 if self.on else 0)
        return "ANIM %s %d" % (self.name, self.duration_ms) if self.duration_ms else "ANIM %s" % self.name


def _strtol(text: str) -> Optional[int]:
    if not _INT.fullmatch(text):
        return None
    return max(_LONG_MIN, min(_LONG_MAX, int(text)))


def parse_led_command(line: str, count: int = 6) -> Optional[LedCommand]:
    line = line.replace("\r", "")
    if len(line) > MAX_LINE:
        return None
    tokens: List[str] = [t for t in _BLANKS.split(line) if t]
    if not tokens:
        return None
    name = tokens[0].upper()
    args = tokens[1:1 + MAX_ARGS]

    if name == "ANIM":
        if not args:
            return None
        if args[0].upper() == "STOP":
            return LedCommand("stop")
        animation = parse_animation(args[0])
        if animation is None:
            return None
        ms = 0
        if len(args) >= 2:
            value = _strtol(args[1])
            if value is None or value < 0:
                return None
            ms = value
        return LedCommand("anim", name=animation, duration_ms=ms)

    if name == "LED":
        if len(args) < 2:
            return None
        n, v = _strtol(args[0]), _strtol(args[1])
        if n is None or v is None or not 0 <= n < count or v not in (0, 1):
            return None
        return LedCommand("led", index=n, on=v == 1)

    return None
