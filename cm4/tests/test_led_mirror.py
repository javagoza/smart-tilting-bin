import enum
import threading
import time
import types

import pytest

from conftest import wait_for
from tiltie.drivers.gpio import OutputBank
from tiltie.drivers.led_mirror import ConsoleLeds, GpioLeds, LedMirror
from tiltie.drivers.pico_link import PicoLink
from tiltie.testing.fakes import FakePico


# ---------------------------------------------------------------------------- fake libgpiod
class FakeGpiodV2:
    """Just enough of the libgpiod 2.x API: request_lines / LineSettings / line.Value / line.Direction."""

    class _Value(enum.Enum):
        INACTIVE = 0
        ACTIVE = 1

    class _Direction(enum.Enum):
        INPUT = 0
        OUTPUT = 1

    def __init__(self):
        self.line = types.SimpleNamespace(Value=self._Value, Direction=self._Direction)
        self.requests = []
        gp = self

        class Request:
            def __init__(self, chip, consumer, config):
                self.chip, self.consumer, self.config = chip, consumer, config
                self.levels = {p: s.output_value for p, s in config.items()}
                self.released = False
                self.writes = []

            def set_values(self, values):
                self.levels.update(values)
                self.writes.append(dict(values))

            def release(self):
                self.released = True

        self._Request = Request

    def LineSettings(self, direction, output_value):
        return types.SimpleNamespace(direction=direction, output_value=output_value)

    def request_lines(self, chip, consumer, config):
        req = self._Request(chip, consumer, config)
        self.requests.append(req)
        return req


class FakeGpiodV1:
    LINE_REQ_DIR_OUT = 3

    def __init__(self):
        self.chips = []
        gp = self

        class Bulk:
            def __init__(self, offsets):
                self.offsets, self.values, self.released = offsets, None, False
                self.writes, self.request_args = [], None

            def request(self, consumer, type, default_vals):
                self.request_args = (consumer, type, list(default_vals))
                self.values = list(default_vals)

            def set_values(self, values):
                self.values = list(values)
                self.writes.append(list(values))

            def release(self):
                self.released = True

        class Chip:
            def __init__(self, path):
                self.path, self.closed, self.bulks = path, False, []
                gp.chips.append(self)

            def get_lines(self, offsets):
                b = Bulk(list(offsets))
                self.bulks.append(b)
                return b

            def close(self):
                self.closed = True

        self.Chip = Chip


PINS = [13, 19, 16, 26, 20, 21]


# ---------------------------------------------------------------------------- OutputBank
def test_bank_v2_requests_all_lines_at_once_low_and_writes_in_one_call():
    g = FakeGpiodV2()
    bank = OutputBank(PINS, "/dev/gpiochip0", _gpiod=g)
    (req,) = g.requests
    assert req.chip == "/dev/gpiochip0" and set(req.config) == set(PINS)
    assert all(v == g._Value.INACTIVE for v in req.levels.values())          # starts dark
    bank.set_all([True, False, False, True, False, True])
    assert len(req.writes) == 1                                                # one write for six lines
    assert [req.levels[p] == g._Value.ACTIVE for p in PINS] == [True, False, False, True, False, True]
    bank.close()
    assert req.released and all(v == g._Value.INACTIVE for v in req.levels.values())


def test_bank_v1_requests_outputs_low_and_releases():
    g = FakeGpiodV1()
    bank = OutputBank(PINS, "/dev/gpiochip0", _gpiod=g)
    bulk = g.chips[0].bulks[0]
    assert bulk.offsets == PINS and bulk.request_args == ("tiltie-leds", 3, [0] * 6)
    bank.set_all([False, True, False, False, False, True])
    assert bulk.values == [0, 1, 0, 0, 0, 1] and len(bulk.writes) == 1
    bank.close()
    assert bulk.values == [0] * 6 and bulk.released and g.chips[0].closed


@pytest.mark.parametrize("make", [FakeGpiodV1, FakeGpiodV2])
def test_bank_rejects_a_wrong_number_of_values(make):
    bank = OutputBank(PINS, _gpiod=make())
    with pytest.raises(ValueError):
        bank.set_all([True, False])


def test_bank_close_releases_even_if_the_last_write_fails():
    g = FakeGpiodV2()
    bank = OutputBank(PINS, _gpiod=g)
    g.requests[0].set_values = lambda values: (_ for _ in ()).throw(OSError("bus error"))
    with pytest.raises(OSError):
        bank.close()
    assert g.requests[0].released


# ---------------------------------------------------------------------------- GpioLeds
def levels(g):
    return [g.requests[0].levels[p] == g._Value.ACTIVE for p in PINS]


def test_gpio_leds_map_bit_i_to_pin_i():
    g = FakeGpiodV2()
    leds = GpioLeds(PINS, "/dev/gpiochip0", True, _gpiod=g)
    leds(0b100101)                                                             # LEDs 0, 2, 5
    assert levels(g) == [True, False, True, False, False, True]
    leds(0)
    assert levels(g) == [False] * 6


def test_gpio_leds_active_low_rests_high_and_inverts():
    g = FakeGpiodV2()
    leds = GpioLeds(PINS, active_high=False, _gpiod=g)
    assert levels(g) == [True] * 6                                             # all lines high = all LEDs off
    leds(0b000001)
    assert levels(g) == [False, True, True, True, True, True]
    leds.close()
    assert levels(g) == [True] * 6 and g.requests[0].released


# ---------------------------------------------------------------------------- LedMirror (fake clock, no thread)
class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def make_mirror(**kw):
    clock, out = Clock(), ConsoleLeds()
    return LedMirror(out, clock=clock, **kw), out, clock


def test_submit_ignores_what_the_pico_would_reject_and_what_is_not_a_led_command():
    m, out, _ = make_mirror()
    assert m.submit("ANIM FLASH") and m.submit("led 0 1") and m.submit("ANIM STOP")
    assert not any(m.submit(x) for x in ("ANIM RAINBOW", "LED 9 1", "YAW 90", "HOME", ""))
    assert list(m.recent) == ["ANIM FLASH", "LED 0 1", "ANIM STOP"]


def test_an_animation_starts_when_the_command_was_sent_not_when_it_is_processed():
    m, out, clock = make_mirror()
    m.submit("ANIM FLASH")                       # sent at t = 100.000
    clock.t = 100.100                            # the panel thread only gets round to it 100 ms later
    m.pump()
    assert out.masks == [0x3F]
    clock.t = 100.2499
    m.pump()
    assert out.masks == [0x3F]                   # next frame is at 100.250 (sent time + 250), not 100.350
    clock.t = 100.2501
    m.pump()
    assert out.masks == [0x3F, 0x00]


def test_pump_reports_when_it_wants_to_be_called_again():
    m, out, clock = make_mirror()
    assert m.pump() is None                      # nothing animated: sleep until a command arrives
    m.submit("ANIM RED")
    assert m.pump() is None                      # a steady colour needs no timer
    m.submit("ANIM FLASH")
    assert m.pump() == pytest.approx(0.25)


def test_commands_are_applied_in_order():
    m, out, clock = make_mirror()
    for line in ("ANIM GREEN", "ANIM C3", "LED 0 1", "ANIM STOP", "ANIM RED"):
        m.submit(line)
    m.pump()
    assert out.masks == [0b100100, 0b100000, 0b100001, 0, 0b001001]


def test_timed_animation_ends_dark():
    m, out, clock = make_mirror()
    m.submit("ANIM RED 300")
    m.pump()
    clock.t += 0.31
    m.pump()
    assert out.masks == [0b001001, 0]


def test_a_failing_output_never_raises_and_is_logged_once(caplog):
    def broken(mask):
        raise OSError("gpio gone")
    m = LedMirror(broken, clock=Clock())
    m.submit("ANIM RED")
    m.submit("ANIM GREEN")
    m.pump()                                     # must not raise
    assert sum("LED panel output failed" in r.message for r in caplog.records) == 1


def test_close_turns_the_leds_off_and_releases_the_output():
    released = []
    out = ConsoleLeds()
    m = LedMirror(out, clock=Clock(), on_close=lambda: released.append(True))
    m.submit("ANIM RED")
    m.pump()
    m.close()
    assert out.masks[-1] == 0 and released == [True]
    assert not m.submit("ANIM GREEN")            # closed: ignores further commands


def test_console_render():
    assert ConsoleLeds.render(0) == "cm4 leds  L[...]  R[...]"
    assert ConsoleLeds.render(0b010010) == "cm4 leds  L[.A.]  R[.A.]"
    assert ConsoleLeds.render(0b111111) == "cm4 leds  L[RAG]  R[RAG]"
    assert ConsoleLeds.render(0b000001) == "cm4 leds  L[R..]  R[...]"
    assert ConsoleLeds.render(0b100100) == "cm4 leds  L[..G]  R[..G]"


# ---------------------------------------------------------------------------- real thread
def test_threaded_mirror_runs_a_flash_in_real_time():
    out = ConsoleLeds()
    m = LedMirror(out, flash_ms=40).start()
    try:
        m.submit("ANIM FLASH")
        wait_for(lambda: len(out.masks) >= 5, timeout=2, msg="flash frames")
        assert out.masks[:5] == [0x3F, 0, 0x3F, 0, 0x3F]
        m.submit("ANIM C2")
        wait_for(lambda: out.masks[-1] == 0b001000, timeout=2, msg="corner 2")
        time.sleep(0.15)
        assert out.masks[-1] == 0b001000         # steady: no more frames after the colour
    finally:
        m.close()
    assert out.masks[-1] == 0
    assert not any(t.name == "led-panel" for t in threading.enumerate())


# ---------------------------------------------------------------------------- PicoLink observer
def test_link_observer_sees_every_command_even_without_a_pico():
    link = PicoLink("fake", 921600, command_timeout=0.2, serial_factory=lambda: (_ for _ in ()).throw(OSError("no port")))
    seen = []
    link.add_command_observer(seen.append)
    with pytest.raises(Exception):
        link.command("ANIM FLASH")               # not connected: raises, but the mirror already got it
    assert seen == ["ANIM FLASH"]


def test_link_observer_errors_do_not_break_the_command():
    fake = FakePico(delay_s=0.001)
    link = PicoLink("fake", 921600, command_timeout=1.0, serial_factory=lambda: fake)
    link.add_command_observer(lambda line: 1 / 0)
    link.start()
    try:
        assert link.wait_connected(3.0)
        reply = link.command("ANIM RED")                 # the Pico still gets it and answers
        assert reply.text.startswith("OK")
    finally:
        link.stop()
    assert "ANIM RED" in fake.commands


def test_link_feeds_the_mirror_in_the_order_the_pico_receives():
    fake = FakePico(delay_s=0.001)
    link = PicoLink("fake", 921600, command_timeout=1.0, serial_factory=lambda: fake)
    out = ConsoleLeds()
    mirror = LedMirror(out)
    link.add_command_observer(mirror.submit)
    link.start()
    try:
        assert link.wait_connected(3.0)
        for line in ("ANIM AMBER", "LED 3 1", "ANIM C4", "ANIM STOP"):
            link.command(line)
        mirror.pump()
    finally:
        link.stop()
    pico = [c for c in fake.commands if c.split()[0] in ("ANIM", "LED")]
    assert pico == list(mirror.recent) == ["ANIM AMBER", "LED 3 1", "ANIM C4", "ANIM STOP"]
    assert out.masks == [0b010010, 0b011010, 0b000100, 0]
