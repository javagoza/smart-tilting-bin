import pytest

from conftest import wait_for
from tiltie.drivers.pico_link import PicoError, PicoLink, PicoTimeout, Trace
from tiltie.testing.fakes import FakePico


@pytest.fixture
def rig():
    fake = FakePico(delay_s=0.01)
    events, conns = [], []
    link = PicoLink("fake", on_event=lambda n, a, f: events.append((n, a, f)),
                    on_connection=conns.append, serial_factory=lambda: fake,
                    command_timeout=1.0, reconnect_s=0.05)
    link.start()
    assert link.wait_connected(2.0)
    yield fake, link, events, conns
    link.stop()


def test_simple_commands(rig):
    fake, link, events, conns = rig
    assert conns == [True]
    assert link.ping()
    v = link.version()
    assert v["proto"] == "2" and v["odr"] == "6400"
    assert link.status()["homed"] == "0"


def test_err_reply_raises_with_code(rig):
    fake, link, *_ = rig
    fake.fail_next = "BUSY"
    with pytest.raises(PicoError) as exc:
        link.command("HOME")
    assert exc.value.code == "BUSY"
    with pytest.raises(PicoError) as exc:
        link.command("NOPE")
    assert exc.value.code == "BAD_CMD"
    assert link.ping()                       # the link keeps working after an error


def test_events_are_routed_between_replies(rig):
    fake, link, events, _ = rig
    link.home()
    wait_for(lambda: any(e[0] == "HOMED" for e in events), msg="! HOMED")
    link.arm()
    wait_for(lambda: any(e[0] == "ARMED" for e in events), msg="! ARMED")
    fake.trigger_impact(peak_g=6.0)
    wait_for(lambda: any(e[0] == "IMPACT" for e in events), msg="! IMPACT")
    name, args, fields = [e for e in events if e[0] == "IMPACT"][0]
    assert fields["id"] == "1" and fields["axis"] == "Z" and float(fields["peak"]) == 6.0
    fake.emit_event("! ERR LIMIT_UNEXPECTED")
    wait_for(lambda: any(e[0] == "ERR" for e in events))
    assert [e for e in events if e[0] == "ERR"][0][1] == ["LIMIT_UNEXPECTED"]


def test_trace_roundtrip_crc_and_conversion(rig):
    fake, link, events, _ = rig
    fake.trigger_impact(peak_g=5.0, hz=800.0)
    wait_for(lambda: any(e[0] == "IMPACT" for e in events))
    t = link.get_trace(1)
    assert isinstance(t, Trace) and t.n == 2064 and t.axis == "Z" and t.clean
    assert t.odr_hz == 6400 and t.baseline == (1.0, -2.0, 10.0)
    sig = t.to_api()
    assert sig["sample_rate_hz"] == 6400 and len(sig["samples"]) == 2064
    assert max(abs(v) for v in sig["samples"]) == pytest.approx(5.0, abs=0.35)      # ~5 g peak
    assert abs(sig["samples"][0]) < 0.3                                             # pre-trigger is quiet
    assert t.to_api(decimate=4)["sample_rate_hz"] == 1600
    assert set(t.to_json()["raw"]) == {"X", "Y", "Z"}


def test_corrupted_trace_is_requested_again(rig):
    fake, link, events, _ = rig
    fake.trigger_impact()
    fake.corrupt_next_trace = True
    t = link.get_trace(1)
    assert t.n == 2064
    assert fake.commands.count("TRACE 1") == 2


def test_trace_errors(rig):
    fake, link, *_ = rig
    with pytest.raises(PicoError) as e1:
        link.get_trace()
    assert e1.value.code == "NO_DATA"
    fake.trigger_impact()
    with pytest.raises(PicoError) as e2:
        link.get_trace(99)
    assert e2.value.code == "STALE_ID"


def test_dirty_capture_is_flagged(rig):
    fake, link, *_ = rig
    fake.dirty_next = True
    fake.trigger_impact()
    t = link.get_trace()
    assert t.miss == 3 and t.disturbed and not t.clean


def test_command_timeout(rig):
    fake, link, *_ = rig
    fake.mute = True
    with pytest.raises(PicoTimeout):
        link.command("PING", timeout=0.2)
    fake.mute = False
    assert link.ping()                       # a late/missing reply does not poison the next command


def test_commands_from_many_threads_are_serialised(rig):
    import threading
    fake, link, *_ = rig
    results = []

    def worker():
        for _ in range(10):
            results.append(link.ping())

    ts = [threading.Thread(target=worker) for _ in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert results == [True] * 50


def test_helpers_send_the_expected_lines(rig):
    fake, link, *_ = rig
    link.home()
    wait_for(lambda: fake.homed)
    link.yaw(90)
    link.tilt(-20)
    link.anim("C2", 3000)
    link.anim("GREEN")
    link.anim_stop()
    link.set_threshold(2.5)
    link.arm()
    link.disarm()
    for line in ["YAW 90", "TILT -20", "ANIM C2 3000", "ANIM GREEN", "ANIM STOP", "THR 2.50", "ARM", "DISARM"]:
        assert line in fake.commands


def test_reconnects_after_the_port_disappears():
    ports = [FakePico(delay_s=0.01), FakePico(delay_s=0.01)]
    state = {"i": 0, "fail": 0}

    def factory():
        if state["fail"] > 0:
            state["fail"] -= 1
            raise OSError("no such port")
        p = ports[state["i"]]
        state["i"] += 1
        return p

    conns = []
    link = PicoLink("fake", on_connection=conns.append, serial_factory=factory, command_timeout=0.5, reconnect_s=0.05)
    link.start()
    assert link.wait_connected(2.0) and link.ping()
    state["fail"] = 2                                   # next two reopen attempts fail
    ports[0].close()                                    # the cable is pulled
    wait_for(lambda: conns[-1:] == [False], msg="disconnect notification")
    with pytest.raises(PicoError) as exc:
        link.command("PING")
    assert exc.value.code == "DISCONNECTED"
    wait_for(lambda: conns[-1:] == [True], timeout=3, msg="reconnect")
    assert link.ping()
    link.stop()
    assert conns == [True, False, True]
