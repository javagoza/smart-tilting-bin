import time

from conftest import wait_for
from tiltie.config import GestureConfig
from tiltie.events import EventBus
from tiltie.services.gesture_service import GestureMerger, GestureService


def test_merger_joins_both_sensors():
    out = []
    m = GestureMerger(0.35, lambda n, s: out.append((n, s)))
    m.add("RIGHT", 0, now=1.00)
    m.add("RIGHT", 1, now=1.10)
    assert out == [("RIGHT", [0, 1])]
    m.flush(10.0)
    assert len(out) == 1                                   # nothing left pending


def test_merger_emits_a_single_sighting_after_the_window():
    out = []
    m = GestureMerger(0.35, lambda n, s: out.append((n, s)))
    m.add("UP", 1, now=1.0)
    m.flush(1.2)
    assert out == []                                       # still waiting for the other sensor
    m.flush(1.5)
    assert out == [("UP", [1])]


def test_merger_different_gestures_are_not_merged():
    out = []
    m = GestureMerger(0.35, lambda n, s: out.append((n, s)))
    m.add("UP", 0, now=1.0)
    m.add("DOWN", 1, now=1.1)
    m.flush(5.0)
    assert out == [("UP", [0]), ("DOWN", [1])]


def swipe_frames(direction):
    """Frames of 8 ints (sensor 0 = c[0:4], sensor 1 = c[4:8]); c = [XR, XL, YB, YT]."""
    frames = []
    for i in range(10):
        x = (-0.6 + 0.12 * i) * (1 if direction == "RIGHT" else -1)
        xl, xr = int(800 * (1 + x)), int(800 * (1 - x))
        sensor = [xr, xl, 200, 200]                        # total level 2000 > l_thresh, y = 0
        frames.append(sensor + sensor)
    return frames + [[0] * 8] * 12


class FakeAdpd:
    def __init__(self, script):
        self.script = list(script)
        self.started = self.stopped = False

    def init(self):
        pass

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def next_frame(self):
        if self.script:
            return self.script.pop(0)
        time.sleep(0.002)
        return [0] * 8


def run_service(frames, window=0.2):
    bus = EventBus()
    dev = FakeAdpd([[0] * 8] * 16 + frames)                # 16 frames of calibration, then the movement
    svc = GestureService(GestureConfig(merge_window_s=window), bus, device_factory=lambda: dev, retry_s=0.05)
    svc.start()
    got = []
    wait_for(lambda: got.extend(bus.drain()) or any(e.kind == "gesture" for e in got), timeout=3, msg="gesture event")
    svc.stop()
    return got, dev


def test_service_turns_a_swipe_into_one_gesture():
    for direction in ("RIGHT", "LEFT"):
        events, dev = run_service(swipe_frames(direction))
        gestures = [e for e in events if e.kind == "gesture"]
        assert len(gestures) == 1
        assert gestures[0]["name"] == direction and gestures[0]["sensors"] == [0, 1]
        assert any(e.kind == "gesture.ready" for e in events)
        assert any(e.kind == "presence" for e in events)
        assert dev.started and dev.stopped


def test_service_retries_after_a_sensor_error():
    bus = EventBus()
    attempts = []

    def factory():
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError("i2c: no device")
        return FakeAdpd([[0] * 8] * 16)

    svc = GestureService(GestureConfig(), bus, device_factory=factory, retry_s=0.05)
    svc.start()
    got = []
    wait_for(lambda: got.extend(bus.drain()) or any(e.kind == "gesture.ready" for e in got), timeout=3)
    svc.stop()
    assert any(e.kind == "gesture.error" for e in got) and len(attempts) >= 2


def test_inject_and_recalibration():
    bus = EventBus()
    svc = GestureService(GestureConfig(), bus, device_factory=lambda: FakeAdpd([[0] * 8] * 40), retry_s=0.05)
    svc.inject("click")
    assert bus.get(0.1).data["name"] == "CLICK"
    svc.start()
    wait_for(lambda: any(e.kind == "gesture.ready" for e in bus.drain()), timeout=3)
    svc.request_recalibration()
    wait_for(lambda: any(e.kind == "gesture.ready" for e in bus.drain()), timeout=3, msg="second calibration")
    svc.stop()


def test_service_passes_the_presence_thresholds_to_the_engine():
    """A very high presence_on means the swipe frames never count as presence."""
    cfg = GestureConfig(merge_window_s=0.2, presence_on=10 ** 9)
    bus = EventBus()
    dev = FakeAdpd([[0] * 8] * 16 + swipe_frames("RIGHT"))
    svc = GestureService(cfg, bus, device_factory=lambda: dev, retry_s=0.05)
    svc.start()
    got = []
    wait_for(lambda: got.extend(bus.drain()) or any(e.kind == "gesture" for e in got), timeout=3)
    svc.stop()
    assert not any(e.kind == "presence" for e in got)        # with the default 600 it does appear (test above)
