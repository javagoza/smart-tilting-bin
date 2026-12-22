"""The mirror accepts a LED command only if the Pico would (rules of TiltieCommand.cpp / the sketch)."""
import pytest

from tiltie.drivers.led_command import LedCommand, parse_led_command as parse


@pytest.mark.parametrize("line, expected", [
    ("ANIM FLASH", LedCommand("anim", name="FLASH")),
    ("anim flash", LedCommand("anim", name="FLASH")),                    # case-insensitive everywhere
    ("ANIM C2 1500", LedCommand("anim", name="C2", duration_ms=1500)),
    ("ANIM CW 0", LedCommand("anim", name="CW")),
    ("  ANIM \t RED   ", LedCommand("anim", name="RED")),                 # blanks and tabs
    ("ANIM GREEN +250", LedCommand("anim", name="GREEN", duration_ms=250)),
    ("ANIM PLAY 100 extra ignored", LedCommand("anim", name="PLAY", duration_ms=100)),
    ("ANIM STOP", LedCommand("stop")),
    ("anim stop now", LedCommand("stop")),
    ("LED 0 1", LedCommand("led", index=0, on=True)),
    ("LED 5 0", LedCommand("led", index=5, on=False)),
    ("led 3 +1", LedCommand("led", index=3, on=True)),
    ("ANIM FLASH\r", LedCommand("anim", name="FLASH")),                  # a CR is dropped by the Pico
])
def test_accepted(line, expected):
    assert parse(line) == expected


@pytest.mark.parametrize("line", [
    "", "   ", "ANIM", "ANIM RAINBOW", "ANIM NONE", "ANIM FLASH -1", "ANIM FLASH abc", "ANIM FLASH 1.5",
    "ANIM FLASH 0x10", "ANIM FLASH 1_0",                                # only strtol base 10
    "LED", "LED 1", "LED 6 1", "LED -1 1", "LED 0 2", "LED 0 -1", "LED a 1", "LED 0 on",
    "HOME", "YAW 90", "ARM", "TRACE 3", "ANIMATE FLASH", "ANIMFLASH",
    "ANIM " + "X" * 60,                                                  # longer than the Pico's 63-char line
])
def test_rejected(line):
    assert parse(line) is None


def test_the_longest_line_the_pico_accepts_is_accepted():
    line = "ANIM FLASH " + "0" * (63 - len("ANIM FLASH "))               # 63 characters, value 0
    assert len(line) == 63 and parse(line) == LedCommand("anim", name="FLASH")
    assert parse(line + "0") is None                                     # 64: ERR LINE_TOO_LONG


def test_huge_numbers_clamp_like_a_32_bit_long():
    assert parse("ANIM RED 99999999999999").duration_ms == 2 ** 31 - 1
    assert parse("LED 99999999999999 1") is None


def test_count_limits_the_led_index():
    assert parse("LED 3 1", count=4) is not None and parse("LED 4 1", count=4) is None


def test_str_round_trips_through_the_parser():
    for line in ("ANIM FLASH", "ANIM C3 800", "ANIM STOP", "LED 2 1", "LED 4 0"):
        assert str(parse(line)) == line
