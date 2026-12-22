"""End-to-end tests of the bin's state machine with every device simulated.

The real PicoLink, DropLog, display and Controller run unchanged; only the serial port, camera,
classifier and LCD are fakes.
"""
import json
import os
import threading
import time

import pytest

from conftest import wait_for
from tiltie.app import _bridge
from tiltie.config import Config
from tiltie.controller import Controller, State
from tiltie.drivers.pico_link import PicoLink
from tiltie.events import EventBus
from tiltie.services.datalog import DropLog
from tiltie.drivers.led_mirror import ConsoleLeds, LedMirror
from tiltie.services.display import TiltieDisplay
from tiltie.testing.fakes import ConsoleLcd, FakeAudio, FakeCamera, FakeClassifier, FakePico, make_result


class Rig:
    def __init__(self, tmp_path, script=None, mutate=None, classifier_delay=0.0, audio=False, camera_fail=False,
                 impact_delay_s=0.0, leds=False):
        cfg = Config()
        cfg.detection.mode = "impact"           # the tests of the original flow; see "detection modes" below
        cfg.behavior.decision_window_s = 0.3
        cfg.behavior.manual_timeout_s = 3.0
        cfg.behavior.remove_wait_s = 0.3
        cfg.behavior.analysis_timeout_s = 5.0
        cfg.actuation.dry_run_s = 0.05
        cfg.data.dir = str(tmp_path / "drops")
        if mutate:
            mutate(cfg)
        cfg.leds.enabled = leds                 # the CM4's mirror LED panel (off unless the test asks for it)
        self.cfg = cfg
        self.fake = FakePico(delay_s=0.01, impact_delay_s=impact_delay_s)
        self.bus = EventBus()
        self.lcd = ConsoleLcd()
        self.camera = FakeCamera(fail=camera_fail)
        self.classifier = FakeClassifier(script, delay_s=classifier_delay)
        self.datalog = DropLog(cfg.data.dir)
        self.link = PicoLink("fake", on_event=_bridge(self.bus),
                             on_connection=lambda up: self.bus.post("pico.connected" if up else "pico.disconnected"),
                             serial_factory=lambda: self.fake, command_timeout=1.0, reconnect_s=0.05)
        self.leds_out = self.mirror = None
        if leds:
            self.leds_out = ConsoleLeds()
            self.mirror = LedMirror(self.leds_out).start()
            self.link.add_command_observer(self.mirror.submit)
        self.ctrl = Controller(cfg, self.bus, self.link, TiltieDisplay(self.lcd), self.classifier, self.camera,
                               audio=FakeAudio() if audio else None, datalog=self.datalog)
        self.thread = threading.Thread(target=self.ctrl.run, daemon=True)

    def start(self):
        self.link.start()
        self.thread.start()
        return self

    def stop(self):
        self.ctrl.stop()
        self.thread.join(timeout=3)
        self.link.stop()
        if self.mirror:
            self.mirror.close()

    def wait_state(self, state, timeout=5.0):
        wait_for(lambda: self.ctrl.state == state, timeout, msg="state %s (now %s)" % (state.value, self.ctrl.state.value))

    def gesture(self, name):
        self.bus.post("gesture", name=name, sensors=[0, 1])

    def presence(self):
        self.bus.post("presence")

    def absence(self):
        self.bus.post("absence")

    def drop(self, peak=4.0):
        self.wait_state(State.IDLE)
        self.fake.trigger_impact(peak_g=peak)

    def screen_has(self, text):
        return any(text in "\n".join(s) for s in self.lcd.screens)

    def folder(self):
        return os.path.join(self.cfg.data.dir, self.classifier.calls[0]["request_id"])


@pytest.fixture
def make_rig(tmp_path):
    rigs = []

    def factory(**kw):
        r = Rig(tmp_path, **kw).start()
        rigs.append(r)
        return r

    yield factory
    for r in rigs:
        r.stop()


# ------------------------------------------------------------------------------------ boot
def test_boot_homes_then_arms_with_the_led_set_first(make_rig):
    r = make_rig()
    r.wait_state(State.IDLE)
    cmds = r.fake.commands
    assert cmds.index("VERSION") < cmds.index("HOME") < cmds.index("ARM")
    assert cmds.index("ANIM GREEN") < cmds.index("ARM")          # colour first: no LED switching once armed
    assert r.screen_has("Homing") and r.screen_has("Calibrating") and r.screen_has("ready")


def test_boot_without_homing(make_rig):
    r = make_rig(mutate=lambda c: setattr(c.pico, "home_on_start", False))
    r.wait_state(State.IDLE)
    assert "HOME" not in r.fake.commands


def test_wrong_protocol_version_is_an_error(tmp_path):
    r = Rig(tmp_path)
    r.fake._command = lambda line: r.fake._emit("OK fw=old proto=1") if line == "VERSION" else None
    r.start()
    try:
        r.wait_state(State.ERROR)
        assert r.screen_has("Pico protocol")
    finally:
        r.stop()


# ------------------------------------------------------------------------------------ happy path
def test_drop_is_classified_confirmed_and_rearmed(make_rig):
    r = make_rig(script=[make_result("Packaging", item="plastic cap", confidence=0.95)])
    r.drop(peak=5.0)
    wait_for(lambda: r.fake.commands.count("ARM") == 2, msg="second ARM")
    r.wait_state(State.IDLE)
    assert {"RED", "C2", "GREEN"} <= set(r.fake.anim_log)               # analysing, container 2, ready again
    assert r.screen_has("C02:Packaging")
    call = r.classifier.calls[0]
    assert call["jpeg"] and call["trace"] is not None and call["trace"].clean
    states = r.ctrl.history
    assert states.index("ANALYZING") < states.index("DECISION") < states.index("ACTUATING")
    # everything is stored for the dataset
    folder = r.folder()
    assert sorted(os.listdir(folder)) == ["image.jpg", "impact.json", "response.json", "trace.json"]
    trace = json.load(open(os.path.join(folder, "trace.json")))
    assert len(trace["raw"]["Z"]) == 2064 and trace["axis"] == "Z"
    lines = [json.loads(l) for l in open(os.path.join(r.cfg.data.dir, "drops.jsonl"))]
    assert lines[0]["compartment"] == "Packaging" and lines[0]["peak_g"] == "5.0"
    assert any(l.get("decision") == "actuate" and l.get("container") == 2 for l in lines)


def test_click_confirms_without_waiting_for_the_window(make_rig):
    r = make_rig(script=[make_result("Paper")], mutate=lambda c: setattr(c.behavior, "decision_window_s", 30.0))
    r.drop()
    r.wait_state(State.DECISION)
    t0 = time.monotonic()
    r.gesture("CLICK")
    wait_for(lambda: r.fake.commands.count("ARM") == 2, timeout=4)
    assert time.monotonic() - t0 < 3.0
    assert "C1" in r.fake.anim_log


def test_audio_is_sent_when_available(make_rig):
    r = make_rig(audio=True)
    r.drop()
    wait_for(lambda: r.classifier.calls, msg="classification call")
    assert r.classifier.calls[0]["audio"] == b"RIFFfakewav"


# ------------------------------------------------------------------------------------ user overrides
def test_reject_then_choose_another_container_saves_a_sample(make_rig):
    r = make_rig(script=[make_result("Packaging", item="plastic cap")],
                 mutate=lambda c: setattr(c.behavior, "decision_window_s", 30.0))
    r.drop()
    r.wait_state(State.DECISION)
    r.gesture("DOWN")                                     # "that is wrong"
    r.wait_state(State.MANUAL)
    wait_for(lambda: r.screen_has("< Packaging >*"), msg="suggested label first")
    r.gesture("RIGHT")                                    # -> Organic Waste
    wait_for(lambda: r.screen_has("< Organic Waste > "), msg="next label")
    r.gesture("CLICK")
    wait_for(lambda: r.fake.commands.count("ARM") == 2, timeout=4)
    assert r.classifier.samples == [{"label": "Organic Waste", "source": "user_correction",
                                     "request_id": r.classifier.calls[0]["request_id"]}]
    assert "C3" in r.fake.anim_log
    lines = [json.loads(l) for l in open(os.path.join(r.cfg.data.dir, "drops.jsonl"))]
    assert any(l.get("decision") == "manual" and l.get("label") == "Organic Waste" and l.get("saved") for l in lines)


def test_choosing_the_same_label_saves_nothing(make_rig):
    r = make_rig(script=[make_result("Paper")], mutate=lambda c: setattr(c.behavior, "decision_window_s", 30.0))
    r.drop()
    r.wait_state(State.DECISION)
    r.gesture("LEFT")
    r.wait_state(State.MANUAL)
    r.gesture("CLICK")                                    # confirms the suggested (same) label
    wait_for(lambda: r.fake.commands.count("ARM") == 2, timeout=4)
    assert r.classifier.samples == []


def test_manual_selection_wraps_around(make_rig):
    r = make_rig(script=[make_result("Unclassifiable", action="MANUAL_CLASSIFICATION_REQUIRED",
                                     requires_manual=True, suggested="Paper")])
    r.drop()
    r.wait_state(State.MANUAL)
    r.gesture("LEFT")                                     # Paper -> General Waste (wraps)
    wait_for(lambda: r.screen_has("< General Waste >"), msg="wrapped label")
    r.gesture("CLICK")
    wait_for(lambda: r.fake.commands.count("ARM") == 2, timeout=4)
    assert r.classifier.samples[0]["label"] == "General Waste" and r.classifier.samples[0]["source"] == "manual_unclassified"
    assert "C4" in r.fake.anim_log


def test_manual_cancel_asks_to_remove_the_item(make_rig):
    r = make_rig(script=[make_result("Unclassifiable", action="MANUAL_CLASSIFICATION_REQUIRED", requires_manual=True)])
    r.drop()
    r.wait_state(State.MANUAL)
    r.gesture("DOWN")
    r.wait_state(State.REMOVE_WAIT)
    assert r.screen_has("item off the tray") and "FLASH" in r.fake.anim_log
    wait_for(lambda: r.fake.commands.count("ARM") == 2, timeout=4)     # remove_wait_s elapses
    assert r.classifier.samples == []


def test_manual_timeout_cancels(make_rig):
    r = make_rig(script=[make_result("Unclassifiable", action="MANUAL_CLASSIFICATION_REQUIRED", requires_manual=True)],
                 mutate=lambda c: setattr(c.behavior, "manual_timeout_s", 0.4))
    r.drop()
    r.wait_state(State.MANUAL)
    r.wait_state(State.REMOVE_WAIT, timeout=3)


def test_unsupported_item_waits_for_removal(make_rig):
    r = make_rig(script=[make_result("Unsupported Waste", action="REMOVE_ITEM", item="metal screws")],
                 mutate=lambda c: setattr(c.behavior, "remove_wait_s", 30.0))
    r.drop()
    r.wait_state(State.REMOVE_WAIT)
    assert "FLASH" in r.fake.anim_log and r.screen_has("REMOVE:Unsup")
    assert not any(c.startswith(("YAW", "TILT")) for c in r.fake.commands)      # nothing moves
    r.gesture("CLICK")                                    # the user took the screws away
    wait_for(lambda: r.fake.commands.count("ARM") == 2, timeout=4)


# ------------------------------------------------------------------------------------ failures
def test_api_failure_falls_back_to_manual_selection(make_rig):
    r = make_rig(script=[RuntimeError("HTTP 503")])
    r.drop()
    r.wait_state(State.MANUAL)
    r.gesture("CLICK")                                    # Paper is the first label
    wait_for(lambda: r.fake.commands.count("ARM") == 2, timeout=4)
    assert r.classifier.samples[0]["source"] == "manual_unclassified"
    lines = [json.loads(l) for l in open(os.path.join(r.cfg.data.dir, "drops.jsonl"))]
    assert "classification" in lines[0]["error"]


def test_camera_failure_falls_back_to_manual_selection(make_rig):
    r = make_rig(camera_fail=True)
    r.drop()
    r.wait_state(State.MANUAL)
    assert r.classifier.calls == []


def test_dirty_capture_is_not_sent_to_the_api_but_is_kept(make_rig):
    r = make_rig()
    r.wait_state(State.IDLE)
    r.fake.dirty_next = True                              # miss=3 dist=1: lost samples and a motor moved
    r.fake.trigger_impact()
    wait_for(lambda: r.classifier.calls, msg="classification call")
    assert r.classifier.calls[0]["trace"] is None         # the classifier gets the photo alone...
    trace_file = os.path.join(r.cfg.data.dir, r.classifier.calls[0]["request_id"], "trace.json")
    wait_for(lambda: os.path.exists(trace_file), msg="trace stored")
    saved = json.load(open(trace_file))                   # ...but the capture is still kept for analysis
    assert saved["miss"] == 3 and saved["disturbed"] is True


def test_late_result_after_timeout_is_ignored(make_rig):
    r = make_rig(script=[make_result("Paper")], classifier_delay=1.0,
                 mutate=lambda c: setattr(c.behavior, "analysis_timeout_s", 0.3))
    r.drop()
    r.wait_state(State.MANUAL, timeout=3)
    time.sleep(1.3)                                       # the slow answer arrives now
    assert r.ctrl.state == State.MANUAL                   # ...and does not hijack the selection


def test_impact_outside_idle_is_ignored(make_rig):
    r = make_rig(script=[make_result("Paper")], mutate=lambda c: setattr(c.behavior, "decision_window_s", 30.0))
    r.drop()
    r.wait_state(State.DECISION)
    r.fake.trigger_impact()
    time.sleep(0.3)
    assert len(r.classifier.calls) == 1 and r.ctrl.state == State.DECISION


def test_presence_wakes_the_backlight(make_rig):
    r = make_rig()
    r.wait_state(State.IDLE)
    r.lcd.backlight = False
    r.bus.post("presence")
    wait_for(lambda: r.lcd.backlight is True)


# ------------------------------------------------------------------------------------ mechanics
def test_configured_steps_run_in_order_and_wait_for_done(make_rig):
    def enable(c):
        c.actuation.enabled = True
        c.actuation.steps = {2: ["YAW 90", "TILT 20", "WAIT 10", "TILT 0", "YAW 0"]}
    r = make_rig(script=[make_result("Packaging")], mutate=enable)
    r.drop()
    wait_for(lambda: r.fake.commands.count("ARM") == 2, timeout=6)
    moves = [c for c in r.fake.commands if c.startswith(("YAW", "TILT"))]
    assert moves == ["YAW 90", "TILT 20", "TILT 0", "YAW 0"]
    assert r.fake.yaw == 0 and r.fake.tilt == 0


def test_mechanical_error_during_actuation_then_recovery(make_rig):
    def enable(c):
        c.actuation.enabled = True
        c.actuation.steps = {1: ["YAW 90"]}
    r = make_rig(script=[make_result("Paper")], mutate=enable)
    r.fake.motion_error = "LIMIT_UNEXPECTED"
    r.drop()
    r.wait_state(State.ERROR, timeout=6)
    assert r.screen_has("ERROR") and "FLASH" in r.fake.anim_log
    r.fake.motion_error = None
    r.gesture("CLICK")                                    # retry: re-home and re-arm
    r.wait_state(State.IDLE, timeout=6)
    assert r.fake.commands.count("HOME") == 2


def test_pico_disconnect_and_reconnect(make_rig):
    r = make_rig()
    r.wait_state(State.IDLE)
    old = r.fake
    r.fake = FakePico(delay_s=0.01)                       # a replacement the link will open
    old.close()                                           # cable pulled
    r.wait_state(State.ERROR, timeout=4)
    assert r.screen_has("Pico link lost")
    r.wait_state(State.IDLE, timeout=8)                   # reconnect -> HOME -> ARM -> ready
    assert r.fake.commands.count("HOME") == 1 and r.fake.commands.count("ARM") == 1


def test_pico_reboot_resynchronises(make_rig):
    r = make_rig()
    r.wait_state(State.IDLE)
    r.fake.emit_event("! BOOT fw=sim proto=2 acc=OK ids=AD,1D,FA")
    wait_for(lambda: r.fake.commands.count("HOME") == 2, timeout=4)
    r.wait_state(State.IDLE)


# ------------------------------------------------------------------------------------ detection modes
def presence_impact(c, **kw):
    """presence_impact with the 0.3 s IMPACT delay of the real Pico (the fake reproduces it)."""
    c.detection.mode = "presence_impact"
    c.detection.impact_latency_ms = 300.0
    c.detection.presence_window_ms = 400.0
    for k, v in kw.items():
        setattr(c.detection, k, v)


def test_presence_impact_accepts_an_impact_preceded_by_presence(make_rig):
    r = make_rig(script=[make_result("Paper")], mutate=presence_impact, impact_delay_s=0.3)
    r.wait_state(State.IDLE)
    r.presence()
    time.sleep(0.1)                                       # the hand lets go 0.1 s after it arrives
    r.fake.trigger_impact()                               # ... and the IMPACT message arrives 0.3 s later
    r.wait_state(State.DECISION)                          # the drop log is written before this state
    assert r.ctrl.rejected_impacts == 0
    lines = [json.loads(l) for l in open(os.path.join(r.cfg.data.dir, "drops.jsonl"))]
    assert lines[0]["trigger"] == "presence_impact"
    assert 50 <= lines[0]["presence_lead_ms"] <= 250      # presence began ~0.1 s before the real impact


def test_presence_impact_discards_an_impact_without_presence(make_rig):
    r = make_rig(script=[make_result("Paper")], mutate=presence_impact, impact_delay_s=0.3)
    r.wait_state(State.IDLE)
    r.fake.trigger_impact()                               # a knock on the bin: nobody was over the tray
    wait_for(lambda: r.ctrl.rejected_impacts == 1, msg="impact rejected")
    wait_for(lambda: r.fake.commands.count("ARM") == 2, msg="re-armed")
    r.wait_state(State.IDLE)
    assert not r.classifier.calls and "ANALYZING" not in r.ctrl.history
    assert r.fake.commands.count("ANIM RED") == 0         # no "analysing" feedback for a false alarm
    r.presence()                                          # and the bin still works afterwards
    time.sleep(0.1)
    r.fake.trigger_impact()
    wait_for(lambda: r.classifier.calls, msg="classification after a rejected impact")


def test_presence_impact_discards_presence_that_started_after_the_impact(make_rig):
    r = make_rig(script=[make_result("Paper")], mutate=presence_impact, impact_delay_s=0.3)
    r.wait_state(State.IDLE)
    r.fake.trigger_impact()                               # impact now ...
    time.sleep(0.2)
    r.presence()                                          # ... hand arrives 0.2 s later: not the cause
    wait_for(lambda: r.ctrl.rejected_impacts == 1, msg="impact rejected")
    assert not r.classifier.calls


def test_presence_impact_discards_presence_that_ended_long_before(make_rig):
    r = make_rig(script=[make_result("Paper")], mutate=presence_impact, impact_delay_s=0.3)
    r.wait_state(State.IDLE)
    r.presence()
    time.sleep(0.05)
    r.absence()
    time.sleep(0.8)                                       # far more than presence_window_ms (400)
    r.fake.trigger_impact()
    wait_for(lambda: r.ctrl.rejected_impacts == 1, msg="impact rejected")
    assert not r.classifier.calls


def test_presence_impact_accepts_presence_that_is_still_active(make_rig):
    r = make_rig(script=[make_result("Paper")], mutate=presence_impact, impact_delay_s=0.3)
    r.wait_state(State.IDLE)
    r.presence()
    time.sleep(1.0)                                       # the hand rests there longer than the window
    r.fake.trigger_impact()
    wait_for(lambda: r.classifier.calls, msg="classification")
    assert r.ctrl.rejected_impacts == 0


def test_impact_only_mode_ignores_presence(make_rig):
    r = make_rig(script=[make_result("Paper")])           # Rig default: impact
    r.wait_state(State.IDLE)
    r.presence()
    time.sleep(0.2)
    assert r.ctrl.state == State.IDLE and not r.classifier.calls      # presence alone starts nothing
    r.absence()
    r.fake.trigger_impact()                               # an impact with no presence is accepted
    wait_for(lambda: r.classifier.calls, msg="classification")
    assert r.classifier.calls[0]["trace"] is not None


def test_presence_mode_analyses_without_the_accelerometer(make_rig):
    def mode(c):
        c.detection.mode = "presence"
        c.detection.presence_settle_ms = 150.0
    r = make_rig(script=[make_result("Paper")], mutate=mode)
    r.wait_state(State.IDLE)
    assert "ARM" not in r.fake.commands and "DISARM" in r.fake.commands
    r.presence()
    wait_for(lambda: r.classifier.calls, msg="classification")
    call = r.classifier.calls[0]
    assert call["jpeg"] and call["trace"] is None         # photo only: there is no impact to fetch
    assert not any(c.startswith("TRACE") for c in r.fake.commands)
    r.wait_state(State.DECISION)
    r.gesture("CLICK")
    r.wait_state(State.IDLE)                              # back to idle without ever arming
    assert "ARM" not in r.fake.commands
    lines = [json.loads(l) for l in open(os.path.join(r.cfg.data.dir, "drops.jsonl"))]
    assert lines[0]["trigger"] == "presence" and "presence_lead_ms" not in lines[0]
    assert "impact.json" not in os.listdir(r.folder())


def test_presence_mode_waits_for_the_settle_time(make_rig):
    def mode(c):
        c.detection.mode = "presence"
        c.detection.presence_settle_ms = 600.0
    r = make_rig(script=[make_result("Paper")], mutate=mode)
    r.wait_state(State.IDLE)
    r.presence()
    time.sleep(0.3)
    assert not r.classifier.calls and r.ctrl.state == State.IDLE      # the item is still settling
    wait_for(lambda: r.classifier.calls, msg="classification after the settle time")


def test_presence_mode_does_not_restart_while_the_bin_is_busy(make_rig):
    def mode(c):
        c.detection.mode = "presence"
        c.detection.presence_settle_ms = 50.0
        c.behavior.decision_window_s = 30.0
    r = make_rig(script=[make_result("Paper"), make_result("Packaging")], mutate=mode)
    r.wait_state(State.IDLE)
    r.presence()
    r.wait_state(State.DECISION)
    r.absence()
    r.presence()                                          # the user's hand over the sensor to confirm
    time.sleep(0.3)
    assert len(r.classifier.calls) == 1 and r.ctrl.state == State.DECISION


def test_pending_presence_is_cancelled_if_the_bin_leaves_idle(make_rig):
    """The settle timer must not stay armed: once the bin recovers to IDLE it would start a ghost analysis."""
    def mode(c):
        c.detection.mode = "presence"
        c.detection.presence_settle_ms = 400.0
    r = make_rig(script=[make_result("Paper")], mutate=mode)
    r.wait_state(State.IDLE)
    r.presence()
    r.bus.post("pico.disconnected")                       # the bin goes to ERROR before the settle ends
    r.wait_state(State.ERROR)
    time.sleep(0.6)                                       # the settle time has long passed
    r.gesture("CLICK")                                    # recover
    r.wait_state(State.IDLE, timeout=6)
    time.sleep(0.5)
    assert r.ctrl.state == State.IDLE and not r.classifier.calls     # nothing was left pending


# ------------------------------------------------------------------------------------ mirror LED panel (CM4)
# Masks of the Pico's panel (bit i = LED i; 0-2 left column red/amber/green, 3-5 right column).
GREEN, RED, AMBER, ALL = 0b100100, 0b001001, 0b010010, 0b111111
CORNER = {1: 0b000001, 2: 0b001000, 3: 0b100000, 4: 0b000100}


def test_mirror_panel_shows_what_the_pico_shows_in_every_state(make_rig):
    r = make_rig(script=[make_result("Packaging")], leds=True, classifier_delay=0.4,
                 mutate=lambda c: setattr(c.behavior, "decision_window_s", 0.6))
    wait_for(lambda: "ANIM AMBER" in r.mirror.recent, msg="homing colour")             # HOMING: amber
    r.wait_state(State.IDLE)
    wait_for(lambda: r.mirror.mask == GREEN, msg="idle: green")
    r.fake.trigger_impact()
    r.wait_state(State.ANALYZING)
    wait_for(lambda: r.mirror.mask == RED, msg="analyzing: red")
    r.wait_state(State.DECISION)
    wait_for(lambda: r.mirror.mask == CORNER[2], msg="decision: corner of container 2")
    r.wait_state(State.ACTUATING)
    wait_for(lambda: r.mirror.mask == CORNER[2], msg="actuating: corner of container 2")
    wait_for(lambda: r.ctrl.state == State.IDLE and r.fake.commands.count("ARM") == 2, timeout=4)
    wait_for(lambda: r.mirror.mask == GREEN, msg="idle again: green")


def test_mirror_panel_receives_exactly_what_the_pico_receives(make_rig):
    """The replication invariant, over a session with a confirmation, a removal and a manual choice."""
    r = make_rig(script=[make_result("Packaging"),
                         make_result("Unsupported Waste", action="REMOVE_ITEM", item="metal screws"),
                         make_result("Unclassifiable", action="MANUAL_CLASSIFICATION_REQUIRED",
                                     requires_manual=True, suggested="Paper")],
                 leds=True)
    r.drop()
    wait_for(lambda: r.fake.commands.count("ARM") == 2, timeout=4)         # 1st drop confirmed and done
    r.drop()
    r.wait_state(State.REMOVE_WAIT)
    wait_for(lambda: r.fake.commands.count("ARM") == 3, timeout=4)         # 2nd: item removed
    r.drop()
    r.wait_state(State.MANUAL)
    r.gesture("CLICK")
    wait_for(lambda: r.fake.commands.count("ARM") == 4, timeout=4)         # 3rd: Paper chosen by hand

    def on_pico():
        return [c for c in r.fake.commands if c.split()[0] in ("ANIM", "LED")]
    wait_for(lambda: on_pico() == list(r.mirror.recent), msg="same commands on both panels")
    assert {"ANIM AMBER", "ANIM GREEN", "ANIM RED", "ANIM FLASH", "ANIM C1", "ANIM C2"} <= set(on_pico())
    wait_for(lambda: r.mirror.mask == GREEN, msg="both panels end on the idle colour")


def test_both_panels_start_dark_when_the_mirror_is_enabled(make_rig):
    r = make_rig(script=[], leds=True)
    r.wait_state(State.IDLE)
    assert r.fake.anim_log[0] == "STOP" and r.mirror.recent[0] == "ANIM STOP"


def test_pico_traffic_is_unchanged_when_the_mirror_is_disabled(make_rig):
    r = make_rig(script=[])
    r.wait_state(State.IDLE)
    assert "STOP" not in r.fake.anim_log                  # no extra command for people without the mirror


def test_mirror_panel_flashes_the_error_even_when_the_pico_is_gone(make_rig):
    r = make_rig(script=[], leds=True)
    r.wait_state(State.IDLE)
    r.link.stop()                                         # the serial link goes away
    r.bus.post("pico.disconnected")
    r.wait_state(State.ERROR)
    wait_for(lambda: r.leds_out.masks[-3:] == [ALL, 0, ALL], timeout=3, msg="the mirror panel flashes")
    assert "FLASH" not in r.fake.anim_log                 # the Pico never heard about it
