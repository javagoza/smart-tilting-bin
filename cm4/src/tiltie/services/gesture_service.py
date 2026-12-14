"""Gesture service: runs the CN0569 sensor in a background thread and publishes bus events.

Events posted on the bus:
  gesture   name = CLICK / UP / DOWN / LEFT / RIGHT, sensors = [0], [1] or [0, 1]
  presence / absence
  gesture.ready   (after calibration)    gesture.error   (message; the service retries)

The EVAL-CN0569-PMDZ carries two ADPD2140 sensors, and one swipe is usually seen by both. The
merger turns the two sightings into a single ``gesture`` event.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, List, Optional

from ..config import GestureConfig
from ..events import EventBus

log = logging.getLogger(__name__)


class GestureMerger:
    """Merges sightings of the same gesture on both sensors within ``window_s``."""

    def __init__(self, window_s: float, emit: Callable[[str, List[int]], None]):
        self.window_s = window_s
        self._emit = emit
        self._pending: Optional[dict] = None

    def add(self, name: str, sensor: int, now: float) -> None:
        p = self._pending
        if p is not None and p["name"] == name and sensor not in p["sensors"] and now - p["t"] <= self.window_s:
            p["sensors"].append(sensor)
            self._pending = None
            self._emit(name, sorted(p["sensors"]))
            return
        self.flush(now, force=True)
        self._pending = {"name": name, "sensors": [sensor], "t": now}

    def flush(self, now: float, force: bool = False) -> None:
        """Emits a gesture seen by only one sensor once the merge window has passed."""
        p = self._pending
        if p is not None and (force or now - p["t"] > self.window_s):
            self._pending = None
            self._emit(p["name"], sorted(p["sensors"]))


class GestureService:
    def __init__(self, cfg: GestureConfig, bus: EventBus, *,
                 device_factory: Optional[Callable[[], Any]] = None,
                 irq_factory: Optional[Callable[[], Any]] = None,
                 retry_s: float = 3.0):
        self.cfg = cfg
        self.bus = bus
        self._device_factory = device_factory or self._default_device
        self._irq_factory = irq_factory or self._default_irq
        self._retry_s = retry_s
        self._stop = threading.Event()
        self._recal = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.merger = GestureMerger(cfg.merge_window_s, self._publish)

    # ------------------------------------------------------------ public
    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="gesture", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3.0)

    def request_recalibration(self) -> None:
        """Re-measures the empty-sensor baseline (keep hands away); done on the service thread."""
        self._recal.set()

    def inject(self, name: str) -> None:
        """Posts a gesture as if the sensor had seen it (keyboard simulation, tests)."""
        self._publish(name.upper(), [0, 1])

    # ------------------------------------------------------------ internals
    def _publish(self, name: str, sensors: List[int]) -> None:
        self.bus.post("gesture", name=name, sensors=sensors)

    def _default_device(self):
        from ..drivers.cn0569 import ADPD1080, SMBus2Bus
        return ADPD1080(SMBus2Bus(self.cfg.bus, self.cfg.address), fs_hz=self.cfg.fs_hz)

    def _default_irq(self):
        from ..drivers.cn0569 import InterruptLine
        return InterruptLine(self.cfg.int_gpio, self.cfg.gpio_chip, active_low=self.cfg.int_active_low)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._session()
            except Exception as exc:          # noqa: BLE001 - sensor unplugged, I2C error, ...
                log.warning("gesture sensor error: %s", exc)
                self.bus.post("gesture.error", message=str(exc))
                self._stop.wait(self._retry_s)

    def _session(self) -> None:
        from ..drivers.cn0569 import GestureEngine
        dev = self._device_factory()
        irq = None
        try:
            dev.init()
            if self.cfg.int_gpio is not None:
                irq = self._irq_factory()
                dev.use_interrupt(irq.wait, active_low=self.cfg.int_active_low)
            dev.start()

            def on_event(e) -> None:
                if e.kind == "gesture":
                    self.merger.add(e.gesture.name, e.sensor, time.monotonic())
                else:                          # presence / absence
                    self.bus.post(e.kind)

            engine = GestureEngine(dev.next_frame, on_event, l_thresh=self.cfg.l_thresh,
                                   d_thresh=self.cfg.d_thresh, presence_on=self.cfg.presence_on,
                                   presence_off=self.cfg.presence_off,
                                   presence_on_frames=self.cfg.presence_on_frames,
                                   presence_off_frames=self.cfg.presence_off_frames)
            engine.calibrate()
            self.bus.post("gesture.ready")
            while not self._stop.is_set():
                if self._recal.is_set():
                    self._recal.clear()
                    engine.calibrate()
                    self.bus.post("gesture.ready")
                engine.process_frame(dev.next_frame())
                self.merger.flush(time.monotonic())
        finally:
            try:
                dev.stop()
            finally:
                if irq is not None:
                    irq.close()
