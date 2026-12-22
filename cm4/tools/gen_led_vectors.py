#!/usr/bin/env python3
"""Regenerates tests/data/led_vectors.json from the Pico's real LED code.

It compiles ``rpipico/tiltie_bin_firmware/libraries/TiltieLeds/src/TiltieLeds.cpp`` on the PC
(with a ten-line stub of Arduino.h: a clock that only moves when told to, and no-op pins), runs
the scenarios below, and records every change of the LED mask (and every "animation finished"
callback) with its time. ``tests/test_led_engine.py`` replays the same operations on the Python
port and demands the same events, so the CM4's panel cannot drift from the Pico's.

    python tools/gen_led_vectors.py            # rewrite the JSON
    python tools/gen_led_vectors.py --check    # exit 1 if the JSON is out of date

Needs g++. PLAY (random) is not part of the vectors: it is checked by properties in the tests.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
FIRMWARE_SRC = os.path.normpath(os.path.join(HERE, "..", "..", "rpipico", "tiltie_bin_firmware",
                                             "libraries", "TiltieLeds", "src"))
OUT = os.path.join(HERE, "..", "tests", "data", "led_vectors.json")
START = 1000          # the firmware keeps 0 for "no end time": start away from it, like a running board

ARDUINO_H = """#pragma once
#include <stdint.h>
#include <stdlib.h>
static uint32_t g_now = 0;
static uint32_t millis() { return g_now; }
#define OUTPUT 1
#define HIGH 1
#define LOW 0
static void pinMode(uint8_t, uint8_t) {}
static void digitalWrite(uint8_t, uint8_t) {}
static long random(long a, long b) { return a + rand() % (b - a); }
"""

PROBE_CPP = r"""
#include "Arduino.h"
#include "TiltieLeds.cpp"
#include <stdio.h>
#include <string.h>

static tiltie::LedPanel p;
static uint8_t last = 0;
static void report() { if (p.mask() != last) { last = p.mask(); printf("m %u %u\n", g_now, last); } }
// The firmware turns the LEDs off first and calls back afterwards: keep that order in the log.
static void onDone(tiltie::LedAnimation a, void*) { report(); printf("d %u %s\n", g_now, tiltie::LedPanel::name(a)); }

int main() {
  const uint8_t pins[6] = {9, 10, 11, 12, 13, 14};
  p.begin(pins, 6);
  p.setFinishedCallback(onDone);
  g_now = @START@;
  last = p.mask();
  char op[16], name[16];
  long a, b, c;
  while (scanf("%15s", op) == 1) {
    if (!strcmp(op, "anim")) { scanf("%15s %ld", name, &a); tiltie::LedAnimation an;
                               if (tiltie::LedPanel::parse(name, an)) p.start(an, (uint32_t)a); report(); }
    else if (!strcmp(op, "stop")) { p.stop(); report(); }
    else if (!strcmp(op, "led")) { scanf("%ld %ld", &a, &b); p.setLed((uint8_t)a, b != 0); report(); }
    else if (!strcmp(op, "mask")) { scanf("%ld", &a); p.setMask((uint8_t)a); report(); }
    else if (!strcmp(op, "intervals")) { scanf("%ld %ld %ld", &a, &b, &c); p.setIntervals(a, b, c); }
    else if (!strcmp(op, "run")) { scanf("%ld", &a); for (long i = 0; i < a; i++) { g_now++; p.update(); report(); } }
  }
  return 0;
}
""".replace("@START@", str(START))

ANIMS = ["CW", "CCW", "C1", "C2", "C3", "C4", "RED", "AMBER", "GREEN", "FLASH"]

SCENARIOS = [{"name": "steady_or_looping_" + a.lower(), "ops": [["anim", a, 0], ["run", 1500]]} for a in ANIMS] + [
    {"name": "timed_flash_ends_dark", "ops": [["anim", "FLASH", 1000], ["run", 1500]]},
    {"name": "timed_chase_ends_dark", "ops": [["anim", "CW", 500], ["run", 800]]},
    {"name": "timed_shorter_than_a_frame", "ops": [["anim", "FLASH", 100], ["run", 400]]},
    {"name": "timed_steady", "ops": [["anim", "RED", 300], ["run", 600]]},
    {"name": "one_animation_replaces_another",
     "ops": [["anim", "GREEN", 0], ["run", 100], ["anim", "FLASH", 0], ["run", 600], ["anim", "C3", 0],
             ["run", 100], ["stop"], ["run", 100]]},
    {"name": "direct_led_and_mask",
     "ops": [["led", 2, 1], ["led", 4, 1], ["led", 2, 0], ["mask", 42], ["mask", 255], ["led", 9, 1], ["mask", 0]]},
    {"name": "direct_led_cancels_animation",
     "ops": [["anim", "FLASH", 0], ["run", 300], ["led", 0, 1], ["run", 600]]},
    {"name": "stop_cancels_a_timed_animation",
     "ops": [["anim", "CCW", 2000], ["run", 300], ["stop"], ["run", 2000]]},
    {"name": "custom_intervals",
     "ops": [["intervals", 50, 40, 30], ["anim", "CW", 0], ["run", 400], ["anim", "FLASH", 0], ["run", 200]]},
    {"name": "chase_wraps_the_ring_twice", "ops": [["anim", "CCW", 0], ["run", 2100]]},
]


def run_probe(scenarios):
    with tempfile.TemporaryDirectory() as tmp:
        for name, text in (("Arduino.h", ARDUINO_H), ("probe.cpp", PROBE_CPP)):
            open(os.path.join(tmp, name), "w").write(text)
        exe = os.path.join(tmp, "probe")
        subprocess.run(["g++", "-std=c++17", "-I", tmp, "-I", FIRMWARE_SRC, os.path.join(tmp, "probe.cpp"),
                        "-o", exe], check=True)
        result = []
        for sc in scenarios:
            script = "\n".join(" ".join(str(x) for x in op) for op in sc["ops"]) + "\n"
            out = subprocess.run([exe], input=script, capture_output=True, text=True, check=True).stdout
            events = []
            for line in out.splitlines():
                kind, t, v = line.split()
                events.append([int(t), "mask", int(v)] if kind == "m" else [int(t), "done", v])
            result.append({"name": sc["name"], "ops": sc["ops"], "events": events})
        return result


def build():
    return {"_comment": "generated by tools/gen_led_vectors.py from the firmware's TiltieLeds.cpp; do not edit",
            "count": 6, "start_ms": START, "scenarios": run_probe(SCENARIOS)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    data = build()
    text = json.dumps(data, indent=1) + "\n"
    if args.check:
        same = os.path.exists(OUT) and open(OUT).read() == text
        print("up to date" if same else "OUT OF DATE: run tools/gen_led_vectors.py")
        sys.exit(0 if same else 1)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    open(OUT, "w").write(text)
    print("wrote %s (%d scenarios)" % (os.path.normpath(OUT), len(data["scenarios"])))
