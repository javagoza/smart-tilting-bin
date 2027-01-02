"""The bin's brain: one state machine that ties the Pico, the camera, the gesture sensor, the
classification API and the LCD together.

All events (Pico, gestures, analysis results) arrive through one :class:`EventBus` and are
handled on a single thread, so the state machine needs no locks. The slow work (photo, TRACE
download, API call, moving the mechanics) runs on short-lived worker threads and reports back
through the bus.

    BOOT -> HOMING -> PREPARING -> IDLE -> ANALYZING -> DECISION -> ACTUATING -> PREPARING ...
                                              |            \\-> MANUAL ->/
                                              \\-> REMOVE_WAIT -> PREPARING ...
    any state -> ERROR (link lost, mechanical error) -> recovery

What starts an analysis is configurable (``[detection] mode``):
    impact           the Pico reports an impact while armed
    presence         the gesture sensor sees something over the tray (no accelerometer, no trace)
    presence_impact  an impact, but only if presence was seen over the tray shortly before it (or
                     still is): knocks on the bin that nobody put an item through are discarded

Gestures (touch-free):
    DECISION   UP / CLICK = confirm now, DOWN / LEFT / RIGHT = "that is wrong" -> choose a container
    MANUAL     LEFT / RIGHT = previous / next container, UP / CLICK = confirm, DOWN = cancel
    REMOVE     CLICK = the item has been taken off the tray
    ERROR      CLICK = try to recover now

LED feedback uses the Pico's steady animations while the accelerometer is armed (they do not
switch while they run, so they cannot disturb the sensor); the colour is set *before* ARM.
"""
from __future__ import annotations

import enum
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from . import __version__
from .config import (Config, CONTAINER_BY_COMPARTMENT, COMPARTMENT_BY_CONTAINER, DETECTION_PRESENCE,
                     DETECTION_PRESENCE_IMPACT)
from .drivers.pico_link import PROTOCOL_VERSION, PicoError, PicoLink, Trace
from .events import Event, EventBus
from .services.classifier import ACTUATE, MANUAL, REMOVE, Classification
from .services.display import TiltieDisplay
from .services.presence import PresenceTracker

log = logging.getLogger(__name__)

CONFIRM_GESTURES = {"UP", "CLICK"}
REJECT_GESTURES = {"DOWN", "LEFT", "RIGHT"}
MANUAL_LABELS = [COMPARTMENT_BY_CONTAINER[i] for i in (1, 2, 3, 4)]   # Paper, Packaging, Organic, General


class State(enum.Enum):
    BOOT = "BOOT"
    HOMING = "HOMING"
    PREPARING = "PREPARING"
    IDLE = "IDLE"
    ANALYZING = "ANALYZING"
    DECISION = "DECISION"
    MANUAL = "MANUAL"
    REMOVE_WAIT = "REMOVE_WAIT"
    ACTUATING = "ACTUATING"
    ERROR = "ERROR"


@dataclass
class DropContext:
    """Everything known about one drop."""

    request_id: str
    impact: Dict[str, str]
    jpeg: Optional[bytes] = None
    trace: Optional[Trace] = None
    audio: Optional[bytes] = None
    result: Optional[Classification] = None
    error: Optional[str] = None
    source: Optional[str] = None            # how a manual label came about
    trigger: str = "impact"                 # what started the analysis (a detection mode)
    started: float = 0.0                    # clock() when the analysis began
    presence_lead_ms: Optional[int] = None  # presence_impact: how long before the impact presence began


class Controller:
    ERROR_RETRY_S = 10.0

    def __init__(self, cfg: Config, bus: EventBus, link: PicoLink, display: TiltieDisplay, classifier: Any,
                 camera: Any, *, audio: Any = None, datalog: Any = None, gestures: Any = None,
                 clock: Callable[[], float] = time.monotonic):
        self.cfg = cfg
        self.bus = bus
        self.link = link
        self.display = display
        self.classifier = classifier
        self.camera = camera
        self.audio = audio
        self.datalog = datalog
        self.gestures = gestures
        self.clock = clock

        self.state = State.BOOT
        self.ctx: Optional[DropContext] = None
        self._deadline: Optional[float] = None
        self._manual_index = 0
        self._manual_suggested = False
        self._last_countdown = -1
        self._analysis_id = 0
        self._tick_n = 0
        self._running = False
        self.presence = PresenceTracker()
        self._presence_deadline: Optional[float] = None     # presence mode: when the settle time ends
        self.rejected_impacts = 0                           # presence_impact: impacts without presence
        self._motion_done = threading.Event()
        self._motion_error: Optional[str] = None
        self.history: List[str] = []         # state names visited (diagnostics / tests)

    # ================================================================== loop
    def run(self) -> None:
        self._running = True
        self.display.splash(__version__)
        while self._running:
            ev = self.bus.get(timeout=0.1)
            if ev is not None:
                try:
                    self._handle(ev)
                except Exception:               # noqa: BLE001 - keep the bin alive
                    log.exception("error handling %s", ev.kind)
                    self._error("Internal error", "see the log")
            self._tick()

    def stop(self) -> None:
        self.bus.post("quit")

    def _set_state(self, state: State) -> None:
        if state != self.state:
            log.info("state %s -> %s", self.state.value, state.value)
        self.state = state
        if state != State.IDLE:
            self._presence_deadline = None
        self.history.append(state.value)

    # ================================================================== dispatch
    def _handle(self, ev: Event) -> None:
        kind = ev.kind
        if kind == "quit":
            self._running = False
        elif kind == "pico.connected":
            self._on_connected()
        elif kind == "pico.disconnected":
            self._error("Pico link lost", "reconnecting...")
        elif kind == "pico.boot":
            if self.state not in (State.BOOT,):
                log.warning("Pico restarted: resynchronising")
                self._on_connected()
        elif kind == "pico.homed":
            if self.state == State.HOMING:
                self._prepare()
        elif kind == "pico.armed":
            if self.state == State.PREPARING:
                self._set_state(State.IDLE)
                self.display.idle()
        elif kind == "pico.impact":
            self._on_impact(ev)
        elif kind == "pico.done":
            self._motion_done.set()
        elif kind == "pico.err":
            self._on_pico_error(ev.get("code") or (ev.get("args") or ["?"])[0])
        elif kind == "analysis.done":
            self._on_analysis(ev)
        elif kind == "analysis.failed":
            self._on_analysis_failed(ev)
        elif kind == "actuation.done":
            self._finish_cycle()
        elif kind == "actuation.failed":
            self._note(mechanics_error=str(ev.get("error", ""))[:100])
            self._error("Mechanics failed", str(ev.get("error", ""))[:20])
        elif kind == "gesture":
            self._on_gesture(str(ev.get("name")))
        elif kind == "presence":
            self.presence.on_presence(ev.ts)
            self.display.set_backlight(True)
            self._on_presence()
        elif kind == "absence":
            self.presence.on_absence(ev.ts)
            log.debug("event absence")
        elif kind in ("gesture.error", "gesture.ready", "pico.anim_done"):
            log.debug("event %s %s", kind, ev.data)
        else:
            log.debug("ignored event %s", kind)

    def _tick(self) -> None:
        now = self.clock()
        self._tick_n += 1
        if self.state == State.ANALYZING:
            if self._tick_n % 5 == 0:
                self.display.analyzing(self._tick_n // 5)
            if self._deadline is not None and now > self._deadline:
                log.warning("analysis timed out")
                self._analysis_id += 1          # the late result will be ignored
                self._enter_manual(None, source="manual_unclassified")
            return
        if self.state == State.IDLE and self._presence_deadline is not None and now >= self._presence_deadline:
            self._presence_deadline = None
            log.info("presence: starting the analysis")
            self._start_analysis({}, trigger=DETECTION_PRESENCE)
            return
        if self._deadline is None:
            return
        if self.state == State.MANUAL:
            remaining = self._deadline - now
            if int(remaining) != self._last_countdown and remaining > 0:
                self._last_countdown = int(remaining)
                self._show_manual(remaining)
        if now < self._deadline:
            return
        self._deadline = None
        if self.state == State.DECISION:
            c = self.ctx.result if self.ctx else None
            self._confirm(c.container if c else None)
        elif self.state == State.MANUAL:
            self._cancel_manual()
        elif self.state == State.REMOVE_WAIT:
            self._finish_cycle()
        elif self.state == State.ERROR:
            self._recover()

    # ================================================================== Pico sequence
    def _pico(self, fn: Callable, *args: Any) -> bool:
        """Runs a Pico command; any failure puts the bin in the ERROR state."""
        try:
            fn(*args)
            return True
        except PicoError as exc:
            log.error("Pico command failed: %s", exc)
            self._error("Pico error", exc.code)
            return False

    def _led(self, name: str) -> None:
        """LED feedback is best effort: a failure never stops the bin."""
        try:
            self.link.anim(name)
        except PicoError as exc:
            log.debug("LED command failed: %s", exc)

    def _on_connected(self) -> None:
        try:
            info = self.link.version()
        except PicoError as exc:
            self._error("No answer from Pico", exc.code)
            return
        if str(info.get("proto")) != str(PROTOCOL_VERSION):
            self._error("Pico protocol", "got %s need %d" % (info.get("proto"), PROTOCOL_VERSION))
            return
        log.info("Pico firmware %s (proto %s)", info.get("fw"), info.get("proto"))
        if self.cfg.leds.enabled:
            # Both panels start from the same state: the Pico may still show an animation from before
            # this program (re)started, while the mirror panel starts dark.
            try:
                self.link.anim_stop()
            except PicoError as exc:
                log.debug("ANIM STOP failed: %s", exc)
        self._deadline = None
        if self.cfg.pico.home_on_start:
            self._set_state(State.HOMING)
            self.display.homing()
            self._led("AMBER")
            self._pico(self.link.home)
        else:
            self._prepare()

    def _prepare(self) -> None:
        """Colour first, then ARM: the Pico needs ~0.6 s of quiet to measure its baseline."""
        self._set_state(State.PREPARING)
        self._deadline = None
        self.ctx = None
        self._led("GREEN")
        if self.cfg.detection.uses_impact:
            self.display.preparing()
            self._pico(self.link.arm)
        else:                                   # presence only: the accelerometer is not used
            try:
                self.link.disarm()              # it may still be armed from an earlier run
            except PicoError as exc:
                log.debug("DISARM failed: %s", exc)
            self._set_state(State.IDLE)
            self.display.idle()

    def _finish_cycle(self) -> None:
        self._deadline = None
        if self.ctx is not None:
            self._note(cycle_ms=int(round((self.clock() - self.ctx.started) * 1000)))
        self._prepare()

    def _note(self, **extra: Any) -> None:
        """Adds a measurement to the current drop's log; never stops the bin."""
        if self.datalog and self.ctx:
            try:
                self.datalog.update(self.ctx.request_id, **extra)
            except Exception:               # noqa: BLE001
                log.exception("could not write the drop log")

    # ================================================================== impact -> analysis
    def _on_impact(self, ev: Event) -> None:
        det = self.cfg.detection
        if not det.uses_impact:
            log.debug("impact ignored: detection.mode = %s", det.mode)
            return
        if self.state != State.IDLE:
            log.warning("impact ignored in state %s", self.state.value)
            return
        impact = {k: v for k, v in ev.data.items() if k != "args"}
        lead_ms: Optional[int] = None
        if det.mode == DETECTION_PRESENCE_IMPACT:
            # The Pico reports the impact when its capture ends, so the real impact is earlier.
            t_impact = ev.ts - det.impact_latency_ms / 1000.0
            seen = self.presence.find(t_impact - det.presence_window_ms / 1000.0,
                                      t_impact + det.presence_tolerance_ms / 1000.0)
            if seen is None:
                self.rejected_impacts += 1
                log.info("impact %s ignored: no presence over the tray in the %d ms before it", impact,
                         det.presence_window_ms)
                self._rearm_quietly()
                return
            lead_ms = int(round((t_impact - seen.start) * 1000.0))
        log.info("impact %s", impact)
        self._start_analysis(impact, trigger=det.mode, presence_lead_ms=lead_ms)

    def _rearm_quietly(self) -> None:
        """After a discarded impact the Pico holds the capture until the next ARM: arm it again
        without touching the LCD or the LEDs (they already show the idle screen)."""
        self._set_state(State.PREPARING)
        self._pico(self.link.arm)

    def _on_presence(self) -> None:
        """Presence mode: something appeared over the tray while the bin was waiting."""
        if self.cfg.detection.mode != DETECTION_PRESENCE or self.state != State.IDLE:
            return
        if self._presence_deadline is None:
            self._presence_deadline = self.clock() + self.cfg.detection.presence_settle_ms / 1000.0

    def _start_analysis(self, impact: Dict[str, str], trigger: str, presence_lead_ms: Optional[int] = None) -> None:
        self._set_state(State.ANALYZING)
        self._analysis_id += 1
        self._deadline = self.clock() + self.cfg.behavior.analysis_timeout_s
        self._tick_n = 0
        self.ctx = DropContext(request_id=self.classifier.new_request_id(), impact=impact, trigger=trigger,
                               presence_lead_ms=presence_lead_ms, started=self.clock())
        self.display.analyzing(0)
        self._led("RED")
        threading.Thread(target=self._analysis_worker, args=(self._analysis_id, self.ctx),
                         name="analysis", daemon=True).start()

    def _analysis_worker(self, analysis_id: int, ctx: DropContext) -> None:
        stage = "camera"
        try:
            ctx.jpeg = self.camera.capture_jpeg()
            stage = "vibration"
            if self.cfg.behavior.use_vibration and "id" in ctx.impact:     # no impact id in presence mode
                try:
                    ctx.trace = self.link.get_trace(int(ctx.impact["id"]))
                except (PicoError, KeyError, ValueError) as exc:
                    log.warning("no vibration trace: %s", exc)
            if self.audio is not None:
                ctx.audio = self.audio.snapshot_wav(self.cfg.audio.seconds)
            stage = "classification"
            # A capture with lost samples or motor motion is not trustworthy: use the photo alone.
            trace = ctx.trace if (ctx.trace is not None and ctx.trace.clean) else None
            ctx.result = self.classifier.classify(ctx.jpeg, trace, ctx.audio, request_id=ctx.request_id,
                                                  audio_rate_hz=self.cfg.audio.sample_rate_hz)
            self._log_drop(ctx)
            self.bus.post("analysis.done", analysis_id=analysis_id, ctx=ctx)
        except Exception as exc:                # noqa: BLE001
            log.error("analysis failed at %s: %s", stage, exc)
            ctx.error = "%s: %s" % (stage, exc)
            self._log_drop(ctx)
            self.bus.post("analysis.failed", analysis_id=analysis_id, ctx=ctx, error=ctx.error)

    def _log_drop(self, ctx: DropContext) -> None:
        if self.datalog is None:
            return
        try:
            extra: Dict[str, Any] = {"trigger": ctx.trigger}
            if ctx.presence_lead_ms is not None:
                extra["presence_lead_ms"] = ctx.presence_lead_ms
            if ctx.error:
                extra["error"] = ctx.error
            self.datalog.record(ctx.request_id, jpeg=ctx.jpeg, trace=ctx.trace, impact=ctx.impact or None,
                                response=ctx.result.raw if ctx.result else None, audio_wav=ctx.audio,
                                extra=extra)
        except Exception:                       # noqa: BLE001 - never lose a drop because of the disk
            log.exception("could not write the drop log")

    def _on_analysis(self, ev: Event) -> None:
        if ev.get("analysis_id") != self._analysis_id or self.state != State.ANALYZING:
            return
        self.ctx = ctx = ev["ctx"]
        c = ctx.result
        self.display.classification(c)
        container = c.container
        if c.action == ACTUATE and container and not c.requires_manual:
            self._led("C%d" % container)
            self._set_state(State.DECISION)
            self._deadline = self.clock() + self.cfg.behavior.decision_window_s
        elif c.action == REMOVE:
            self._led("FLASH")
            self._set_state(State.REMOVE_WAIT)
            self._deadline = self.clock() + self.cfg.behavior.remove_wait_s
        else:
            self._enter_manual(c.suggested_compartment, source="manual_unclassified")

    def _on_analysis_failed(self, ev: Event) -> None:
        if ev.get("analysis_id") != self._analysis_id or self.state != State.ANALYZING:
            return
        self.ctx = ev["ctx"]
        self._enter_manual(None, source="manual_unclassified")

    # ================================================================== gestures
    def _on_gesture(self, name: str) -> None:
        log.info("gesture %s in %s", name, self.state.value)
        if self.state == State.DECISION:
            c = self.ctx.result if self.ctx else None
            if name in CONFIRM_GESTURES:
                self._confirm(c.container if c else None)
            elif name in REJECT_GESTURES:
                self._enter_manual(c.compartment if c else None, source="user_correction")
        elif self.state == State.MANUAL:
            if name == "LEFT":
                self._manual_index = (self._manual_index - 1) % len(MANUAL_LABELS)
                self._manual_suggested = False
                self._show_manual()
            elif name == "RIGHT":
                self._manual_index = (self._manual_index + 1) % len(MANUAL_LABELS)
                self._manual_suggested = False
                self._show_manual()
            elif name in CONFIRM_GESTURES:
                self._manual_commit(MANUAL_LABELS[self._manual_index])
            elif name == "DOWN":
                self._cancel_manual()
        elif self.state == State.REMOVE_WAIT and name == "CLICK":
            self._finish_cycle()
        elif self.state == State.ERROR and name == "CLICK":
            self._recover()

    # ================================================================== manual selection
    def _enter_manual(self, start_label: Optional[str], source: str) -> None:
        self._set_state(State.MANUAL)
        if self.ctx is not None:
            self.ctx.source = source
        if start_label in MANUAL_LABELS:
            self._manual_index = MANUAL_LABELS.index(start_label)
            self._manual_suggested = True
        else:
            self._manual_index = 0
            self._manual_suggested = False
        self._deadline = self.clock() + self.cfg.behavior.manual_timeout_s
        self._last_countdown = -1
        self._led("AMBER")
        self._show_manual()

    def _show_manual(self, remaining: Optional[float] = None) -> None:
        if remaining is None:
            remaining = max(0.0, (self._deadline or self.clock()) - self.clock())
        self.display.manual_select(MANUAL_LABELS[self._manual_index], remaining, self._manual_suggested)

    def _cancel_manual(self) -> None:
        log.info("manual selection cancelled: take the item off the tray")
        self._set_state(State.REMOVE_WAIT)
        self.display.message("Cancelled", "Please take the", "item off the tray", "(click when done)")
        self._led("FLASH")
        self._deadline = self.clock() + self.cfg.behavior.remove_wait_s

    def _manual_commit(self, label: str) -> None:
        ctx = self.ctx
        original = ctx.result.compartment if (ctx and ctx.result) else None
        if ctx is not None and ctx.jpeg and not (ctx.result and ctx.result.action == ACTUATE and original == label):
            threading.Thread(target=self._save_sample, args=(ctx, label), name="save-sample", daemon=True).start()
        self.display.saved(label)
        self._confirm(CONTAINER_BY_COMPARTMENT[label])

    def _save_sample(self, ctx: DropContext, label: str) -> None:
        source = ctx.source or "user_correction"
        try:
            self.classifier.save_sample(ctx.jpeg, label, source, ctx.request_id, original=ctx.result,
                                        item_name=ctx.result.item if ctx.result else None)
            if self.datalog:
                self.datalog.update(ctx.request_id, decision="manual", label=label, source=source, saved=True)
        except Exception as exc:                # noqa: BLE001 - offline: the local drop log keeps the label
            log.warning("could not save the sample online: %s", exc)
            if self.datalog:
                self.datalog.update(ctx.request_id, decision="manual", label=label, source=source, saved=False)

    # ================================================================== actuation
    def _confirm(self, container: Optional[int]) -> None:
        self._deadline = None
        if container is None:
            self._finish_cycle()
            return
        self._set_state(State.ACTUATING)
        self._led("C%d" % container)
        if self.datalog and self.ctx:
            self.datalog.update(self.ctx.request_id, decision="actuate", container=container)
        self._motion_done.clear()
        self._motion_error = None
        threading.Thread(target=self._actuation_worker, args=(container,), name="actuation", daemon=True).start()

    def _actuation_worker(self, container: int) -> None:
        act = self.cfg.actuation
        steps = act.steps.get(container) if act.enabled else None
        try:
            if not steps:
                log.info("actuation disabled or not configured: would move to container %d", container)
                time.sleep(act.dry_run_s)
            else:
                for step in steps:
                    self._run_step(step, act.step_timeout_s)
            self.bus.post("actuation.done", container=container)
        except Exception as exc:                # noqa: BLE001
            log.error("actuation failed: %s", exc)
            self.bus.post("actuation.failed", error=str(exc))

    def _run_step(self, step: str, timeout_s: float) -> None:
        parts = step.split()
        verb = parts[0].upper()
        if verb == "WAIT":
            time.sleep(float(parts[1]) / 1000.0)
            return
        if verb in ("YAW", "TILT", "HOME"):
            self._motion_done.clear()
            self._motion_error = None
            self.link.command(step)
            if verb == "HOME":
                return
            if not self._motion_done.wait(timeout_s):
                raise TimeoutError("step %r did not finish" % step)
            if self._motion_error:
                raise PicoError(self._motion_error)
            return
        self.link.command(step)

    # ================================================================== errors
    def _on_pico_error(self, code: str) -> None:
        log.error("Pico reported error %s", code)
        if self.state == State.ACTUATING:
            self._motion_error = code
            self._motion_done.set()
        else:
            self._error("Mechanics", str(code))

    def _error(self, title: str, detail: str = "") -> None:
        self._set_state(State.ERROR)
        self._deadline = self.clock() + self.ERROR_RETRY_S
        self.display.error(title, detail, "click = retry")
        self._led("FLASH")

    def _recover(self) -> None:
        log.info("recovering")
        self._deadline = None
        if self.link.connected:
            self._on_connected()
        else:
            self._deadline = self.clock() + self.ERROR_RETRY_S
