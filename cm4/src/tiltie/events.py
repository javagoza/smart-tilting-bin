"""A tiny thread-safe event bus.

Every producer (Pico link, gesture sensor, analysis worker, keyboard in simulation) posts
events; the controller is the only consumer. Event kinds used by the application:

  pico.connected / pico.disconnected   link state
  pico.boot / pico.armed / pico.impact / pico.done / pico.homed / pico.err / pico.anim_done
  gesture            data: name ("UP", "CLICK", ...), sensors
  presence / absence
  analysis.done / analysis.failed
  quit
"""
from __future__ import annotations

import queue
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class Event:
    kind: str
    data: Dict[str, Any] = field(default_factory=dict)
    ts: float = field(default_factory=time.monotonic)

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)


class EventBus:
    def __init__(self) -> None:
        self._q: "queue.Queue[Event]" = queue.Queue()

    def post(self, kind: str, **data: Any) -> None:
        self._q.put(Event(kind, data))

    def get(self, timeout: Optional[float] = None) -> Optional[Event]:
        """Next event, or None when the timeout expires."""
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            return None

    def drain(self) -> List[Event]:
        out: List[Event] = []
        while True:
            try:
                out.append(self._q.get_nowait())
            except queue.Empty:
                return out
