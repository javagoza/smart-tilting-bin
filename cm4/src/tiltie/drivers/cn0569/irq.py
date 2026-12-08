"""Edge waiting for the ADPD1080 INT line (GPIO0 on the Pmod INT pin).

Supports both libgpiod v2 (`pip install gpiod>=2`) and libgpiod v1
(`sudo apt install python3-libgpiod` on Raspberry Pi OS).

Usage with the driver:

    irq = InterruptLine(4)                        # BCM GPIO number wired to Pmod INT
    dev.use_interrupt(irq.wait, packets=2)        # after dev.init(), before dev.start()
"""


class InterruptLine:
    def __init__(self, pin, chip="/dev/gpiochip0", active_low=False, _gpiod=None):
        """pin: BCM GPIO number. active_low must match the polarity configured in the
        chip (configure_interrupt_pin): active high -> rising edge, active low -> falling."""
        if _gpiod is None:  # injectable for the unit tests
            import gpiod as _gpiod

        self.pin = pin
        if hasattr(_gpiod, "request_lines"):
            # libgpiod v2 API (or unit-test mock)
            if hasattr(_gpiod, "line"):
                Edge = _gpiod.line.Edge
            else:
                from gpiod.line import Edge

            edge = Edge.FALLING if active_low else Edge.RISING
            self._v2 = True
            self._req = _gpiod.request_lines(
                chip,
                consumer="adpd1080",
                config={pin: _gpiod.LineSettings(edge_detection=edge)},
            )
        else:
            # libgpiod v1 API (python3-libgpiod 1.6.x)
            ev_type = (
                _gpiod.LINE_REQ_EV_FALLING_EDGE
                if active_low
                else _gpiod.LINE_REQ_EV_RISING_EDGE
            )
            self._v2 = False
            self._chip = _gpiod.Chip(chip)
            self._line = self._chip.get_line(pin)
            self._line.request(consumer="adpd1080", type=ev_type)

    def wait(self, timeout=None):
        """Block until an edge arrives (True) or the timeout in seconds expires (False).
        Queued edges are drained, so one call returns after any number of edges."""
        if self._v2:
            if self._req.wait_edge_events(timeout):
                self._req.read_edge_events()
                return True
            return False

        if timeout is None:
            got = self._line.event_wait()
        else:
            t = max(0.0, float(timeout))
            sec = int(t)
            nsec = int((t - sec) * 1_000_000_000)
            got = self._line.event_wait(sec=sec, nsec=nsec)
        if got:
            self._line.event_read()
            while self._line.event_wait(sec=0, nsec=0):
                self._line.event_read()
            return True
        return False

    def close(self):
        if self._v2:
            self._req.release()
        else:
            try:
                self._line.release()
            finally:
                self._chip.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()