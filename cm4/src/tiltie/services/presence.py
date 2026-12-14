"""Remembers when the gesture sensor saw something over the tray.

The sensor reports *edges* (``presence`` when something appears, ``absence`` when it leaves). To
decide whether an impact was caused by an item that was just put over the tray, the controller
needs to ask a question about the past: "was there presence around time T?". This class keeps
the recent presence intervals so that question can be answered.

All times are seconds on the same monotonic clock as ``Event.ts``.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Deque, Optional


@dataclass
class Interval:
    start: float
    end: Optional[float] = None             # None while the presence lasts

    def overlaps(self, t0: float, t1: float) -> bool:
        return self.start <= t1 and (self.end is None or self.end >= t0)


class PresenceTracker:
    def __init__(self, max_intervals: int = 64):
        self._intervals: Deque[Interval] = deque(maxlen=max_intervals)

    @property
    def present(self) -> bool:
        return bool(self._intervals) and self._intervals[-1].end is None

    def on_presence(self, t: float) -> None:
        if not self.present:                # a repeated edge does not open a second interval
            self._intervals.append(Interval(t))

    def on_absence(self, t: float) -> None:
        if self.present:
            self._intervals[-1].end = t

    def find(self, t0: float, t1: float) -> Optional[Interval]:
        """The most recent presence interval that overlaps [t0, t1], or None."""
        for iv in reversed(self._intervals):
            if iv.overlaps(t0, t1):
                return iv
        return None

    def clear(self) -> None:
        self._intervals.clear()
