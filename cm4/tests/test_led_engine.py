"""The Python animation engine against the Pico's real C++ (tests/data/led_vectors.json)."""
import json
import os
import random
import shutil
import subprocess
import sys

import pytest

from tiltie.drivers.led_engine import ANIMATIONS, LedEngine, parse_animation

HERE = os.path.dirname(__file__)
VECTORS = json.load(open(os.path.join(HERE, "data", "led_vectors.json")))
SCENARIOS = {s["name"]: s for s in VECTORS["scenarios"]}


def replay(scenario):
    """Runs the scenario's operations on the Python engine, 1 ms at a time, and logs what it emits."""
    clock = [VECTORS["start_ms"]]
    events = []
    engine = LedEngine(lambda m: events.append([clock[0], "mask", m]), count=VECTORS["count"],
                       on_finished=lambda name: events.append([clock[0], "done", name]))
    for op in scenario["ops"]:
        kind = op[0]
        if kind == "anim":
            assert engine.start(op[1], op[2], clock[0])
        elif kind == "stop":
            engine.stop()
        elif kind == "led":
            engine.set_led(op[1], bool(op[2]))
        elif kind == "mask":
            engine.set_mask(op[1])
        elif kind == "intervals":
            engine.set_intervals(op[1], op[2], op[3])
        elif kind == "run":
            for _ in range(op[1]):
                clock[0] += 1
                engine.update(clock[0])
        else:
            raise AssertionError(op)
    return events


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_matches_the_firmware(name):
    assert replay(SCENARIOS[name]) == SCENARIOS[name]["events"]


def test_vectors_are_not_trivial():
    """Guards against an empty or truncated JSON making the comparison vacuous."""
    assert len(SCENARIOS) >= 20
    assert all(len(s["events"]) >= 1 for s in SCENARIOS.values())
    assert sum(len(s["events"]) for s in SCENARIOS.values()) > 100
    covered = {op[1] for s in SCENARIOS.values() for op in s["ops"] if op[0] == "anim"}
    assert covered == set(ANIMATIONS) - {"PLAY"}


@pytest.mark.skipif(shutil.which("g++") is None
                    or not os.path.isdir(os.path.join(HERE, "..", "..", "rpipico", "tiltie_bin_firmware")),
                    reason="needs g++ and the firmware sources")
def test_vectors_are_in_sync_with_the_firmware_source():
    """If TiltieLeds.cpp changes, the vectors (and the port) must be reviewed."""
    tool = os.path.join(HERE, "..", "tools", "gen_led_vectors.py")
    done = subprocess.run([sys.executable, tool, "--check"], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr


# ---------------------------------------------------------------------------- PLAY (random)
def test_play_is_never_dark_and_runs_at_its_own_interval():
    seen = []
    engine = LedEngine(seen.append, rng=random.Random(1))
    engine.start("PLAY", 0, 0)
    times = []
    for now in range(0, 2001):
        before = engine.next_deadline()
        engine.update(now)
        if engine.next_deadline() != before:
            times.append(now)
    assert all(1 <= m <= 0x3F for m in seen)
    assert times == [100 * i for i in range(1, 21)]            # a new frame every play_ms


def test_play_draws_from_the_injected_generator():
    a, b = [], []
    for out in (a, b):
        engine = LedEngine(out.append, rng=random.Random(7))
        engine.start("PLAY", 0, 0)
        for now in range(0, 1000, 10):
            engine.update(now)
    assert a == b and len(set(a)) > 3


# ---------------------------------------------------------------------------- small API
def test_parse_animation_is_case_insensitive_and_rejects_the_rest():
    assert parse_animation("flash") == "FLASH" and parse_animation("C3") == "C3"
    assert parse_animation("STOP") is None and parse_animation("none") is None and parse_animation(None) is None


def test_unknown_animation_is_refused_and_changes_nothing():
    out = []
    engine = LedEngine(out.append)
    assert not engine.start("RAINBOW", 0, 0)
    assert out == [] and engine.animation is None


def test_output_is_called_only_when_the_mask_changes():
    out = []
    engine = LedEngine(out.append)
    engine.start("GREEN", 0, 0)
    engine.start("GREEN", 0, 5)                 # same pattern again: nothing to write
    engine.set_led(2, True)                     # already on
    assert out == [0b100100]


def test_next_deadline_reflects_the_end_and_the_next_frame():
    engine = LedEngine(lambda m: None)
    assert engine.next_deadline() is None
    engine.start("RED", 0, 10)                  # static, forever
    assert engine.next_deadline() is None
    engine.start("FLASH", 600, 10)
    assert engine.next_deadline() == 260        # next frame before the end at 610
    engine.update(260)
    engine.update(510)
    assert engine.next_deadline() == 610        # the end comes before the following frame at 760
