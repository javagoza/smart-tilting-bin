"""Simulated hardware: a Pico that speaks the real wire protocol, an LCD that prints to the
console, a camera, a classifier and an I2C bus.

``FakePico`` is a fake *serial port* (read / write / in_waiting / close), so the real
``PicoLink`` runs unchanged on top of it.
"""
from __future__ import annotations

import base64
import itertools
import math
import struct
import threading
import time
import zlib
from typing import Any, Callable, Dict, List, Optional

from ..services.classifier import ACTUATE, MANUAL, REMOVE, Classification

FAKE_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAA0JCgsKCA0LCgsODg0PEyAVExISEyccHhcgLikxMC4pLSwzOko+MzZGNywtQFdBRkxOUlNSMj5aYVpQYEpRUk//2wBDAQ4ODhMREyYVFSZPNS01T09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT0//wAARCAAwAEADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDCoooqzzgoq5p+l3upeZ9ih8zy8bvmVcZzjqfY1c/4RjWv+fL/AMip/jQUot7Ix6K2P+EY1r/ny/8AIqf41T1DS73TfL+2w+X5mdvzK2cYz0PuKAcWt0U6KKKCQooooA6/wD/y/wD/AGz/APZq7CuP8A/8v/8A2z/9mrsKlnbS+BBXH+Pv+XD/ALaf+y12Fcf4+/5cP+2n/stCCr8DOQoooqjiCiiigC5p+qXum+Z9im8vzMbvlVs4zjqPc1c/4SfWv+f3/wAhJ/hWPRQUpNbM2P8AhJ9a/wCf3/yEn+FU9Q1S91Ly/ts3meXnb8qrjOM9B7CqdFAOTe7Ciiigk//Z")


# =========================================================================== Pico
class FakePico:
    """Emulates the Tiltie Pico firmware (proto 2) on a fake serial port."""

    def __init__(self, delay_s: float = 0.02, arm_delay_s: Optional[float] = None, fw: str = "sim",
                 impact_delay_s: float = 0.0):
        self.delay_s = delay_s
        self.impact_delay_s = impact_delay_s    # the real Pico reports "! IMPACT" ~0.31 s after the hit
        self.arm_delay_s = delay_s if arm_delay_s is None else arm_delay_s
        self.fw = fw
        self.homed = False
        self.armed = False
        self.yaw = 0
        self.tilt = 0
        self.commands: List[str] = []           # every command line received
        self.anim_log: List[str] = []           # ANIM arguments received
        self.corrupt_next_trace = False
        self.fail_next: Optional[str] = None    # "BUSY" -> the next command answers ERR BUSY
        self.motion_error: Optional[str] = None  # "LIMIT_UNEXPECTED" -> YAW / TILT end with "! ERR <code>"
        self.mute = False                       # True: never answer (timeout tests)
        self._rx = bytearray()
        self._lock = threading.Lock()
        self._closed = False
        self._capture_id = 0
        self._capture: Optional[Dict[str, Any]] = None
        self.dirty_next = False                 # next impact reports miss=3 dist=1

    # ------------------------------------------------------------ serial-port API
    @property
    def in_waiting(self) -> int:
        with self._lock:
            return len(self._rx)

    def read(self, n: int = 1) -> bytes:
        deadline = time.monotonic() + 0.05
        while time.monotonic() < deadline:
            with self._lock:
                if self._rx:
                    out = bytes(self._rx[:n])
                    del self._rx[:n]
                    return out
            if self._closed:
                raise OSError("port closed")
            time.sleep(0.002)
        return b""

    def write(self, data: bytes) -> int:
        if self._closed:
            raise OSError("port closed")
        for line in data.decode("ascii").splitlines():
            if line.strip():
                self._command(line.strip())
        return len(data)

    def close(self) -> None:
        self._closed = True

    # ------------------------------------------------------------ helpers
    def _emit(self, text: str) -> None:
        with self._lock:
            self._rx.extend((text + "\r\n").encode("ascii"))

    def _later(self, text: str, delay: Optional[float] = None) -> None:
        t = threading.Timer(self.delay_s if delay is None else delay, self._emit, args=(text,))
        t.daemon = True
        t.start()

    def _motion_end(self) -> None:
        """A move finishes with ``! DONE``, or with ``! ERR <code>`` while ``motion_error`` is set."""
        self._later("! ERR " + self.motion_error if self.motion_error else "! DONE")

    def _command(self, line: str) -> None:
        self.commands.append(line)
        if self.mute:
            return
        parts = line.split()
        cmd = parts[0].upper()
        args = parts[1:]
        if self.fail_next:
            code, self.fail_next = self.fail_next, None
            self._emit("ERR " + code)
            return
        if cmd == "PING":
            self._emit("OK PONG")
        elif cmd == "VERSION":
            self._emit("OK fw=%s proto=2 odr=6400 cap=2064 pre=64 uart_baud=921600" % self.fw)
        elif cmd == "STATUS":
            self._emit("OK state=%s yaw=%d tilt=%d homed=%d swA=0 swB=0 peak=0.0 locked=0" % (
                "IDLE" if self.homed else "UNHOMED", self.yaw, self.tilt, int(self.homed)))
        elif cmd == "HOME":
            self._emit("OK")
            self.homed, self.yaw = True, 0
            self._later("! HOMED")
        elif cmd == "YAW":
            if not self.homed:
                self._emit("ERR NOT_HOMED")
            else:
                self._emit("OK")
                self.yaw = int(args[0])
                self._motion_end()
        elif cmd == "TILT":
            self._emit("OK")
            self.tilt = int(args[0])
            self._motion_end()
        elif cmd in ("STOP", "RELEASE", "DISARM", "THR", "LED"):
            self._emit("OK")
            if cmd == "DISARM":
                self.armed = False
        elif cmd == "ANIM":
            self.anim_log.append(" ".join(args))
            self._emit("OK")
        elif cmd == "ARM":
            self._emit("OK")
            self._capture = None
            self.armed = True
            self._later("! ARMED", self.arm_delay_s)
        elif cmd == "TRACE":
            self._trace(args)
        else:
            self._emit("ERR BAD_CMD")

    # ------------------------------------------------------------ impact simulation
    def trigger_impact(self, peak_g: float = 4.0, hz: float = 800.0, decay_ms: float = 40.0) -> int:
        """Behaves as if an item hit the tray: builds a capture and emits ! IMPACT."""
        n, pre, fs = 2064, 64, 6400.0
        self._capture_id += 1
        dirty = self.dirty_next
        self.dirty_next = False
        base = (1.0, -2.0, 10.0)
        raw_z = []
        for i in range(n):
            k = i - (pre - 1)
            a = peak_g / 0.1 * math.exp(-k / (decay_ms * fs / 1000.0)) * math.sin(2 * math.pi * hz * k / fs) if k >= 0 else 0.0
            raw_z.append(int(round(base[2] + a)) + (i % 3) - 1)
        raw = {"X": [int(base[0])] * n, "Y": [int(base[1])] * n, "Z": raw_z}
        self._capture = {"id": self._capture_id, "raw": raw, "base": base, "dirty": dirty}
        self.armed = False
        line = "! IMPACT id=%d peak=%.1f tpk=0.0 decay=%.1f energy=0.010 axis=Z fzc=%.0f miss=%d dist=%d trunc=0" % (
            self._capture_id, peak_g, decay_ms, hz, 3 if dirty else 0, 1 if dirty else 0)
        if self.impact_delay_s > 0:
            self._later(line, self.impact_delay_s)
        else:
            self._emit(line)
        return self._capture_id

    def _trace(self, args: List[str]) -> None:
        cap = self._capture
        if cap is None:
            self._emit("ERR NO_DATA")
            return
        if args and int(args[0]) != cap["id"]:
            self._emit("ERR STALE_ID")
            return
        raw = cap["raw"]
        n = len(raw["X"])
        payload = b"".join(struct.pack("<hhh", raw["X"][i], raw["Y"][i], raw["Z"][i]) for i in range(n))
        crc = zlib.crc32(payload)
        lines = []
        for k, off in enumerate(range(0, len(payload), 96)):
            lines.append("D %d %s" % (k, base64.b64encode(payload[off:off + 96]).decode("ascii")))
        if self.corrupt_next_trace:
            self.corrupt_next_trace = False
            lines[3] = lines[3][:-8] + "AAAAAAAA"
        miss, dist = (3, 1) if cap["dirty"] else (0, 0)
        self._emit("OK trace id=%d n=%d ch=XYZ fmt=i16le odr=6400 scale_g=0.1 trig=63 base=%.2f,%.2f,%.2f axis=Z "
                   "miss=%d dist=%d bytes=%d crc32=%08X lines=%d" % (
                       cap["id"], n, *cap["base"], miss, dist, len(payload), crc, len(lines)))
        for ln in lines:
            self._emit(ln)
        self._emit("END")

    def emit_event(self, text: str) -> None:
        """Injects any asynchronous event line, e.g. '! ERR LIMIT_UNEXPECTED'."""
        self._emit(text)


# =========================================================================== LCD
class ConsoleLcd:
    """Looks like drivers.lcdrw1063.Lcd (write_line / write_lines / set_backlight) but prints a
    framed screen to the console and remembers every screen it showed."""

    def __init__(self, cols: int = 20, rows: int = 4, echo: bool = False, out: Callable[[str], None] = print):
        self.cols, self.rows = cols, rows
        self.echo = echo
        self._out = out
        self._buf = [" " * cols for _ in range(rows)]
        self._dirty = False
        self.screens: List[List[str]] = []
        self.backlight = True

    def write_line(self, row: int, text: str, pad: bool = True) -> None:
        self._buf[row] = str(text)[:self.cols].ljust(self.cols)
        self._dirty = True

    def write_lines(self, lines) -> None:
        for r in range(self.rows):
            self.write_line(r, lines[r] if r < len(lines) else "")

    def flush(self) -> None:
        if not self._dirty:
            return
        self._dirty = False
        self.screens.append(list(self._buf))
        if self.echo:
            bar = "+" + "-" * self.cols + "+"
            self._out("\n".join([bar] + ["|%s|" % l for l in self._buf] + [bar]))

    def set_backlight(self, on: bool) -> bool:
        self.backlight = bool(on)
        return True

    @property
    def text(self) -> str:
        return "\n".join(self._buf)

    def close(self) -> None:
        pass


# =========================================================================== camera / audio
class FakeCamera:
    def __init__(self, jpeg: bytes = FAKE_JPEG, fail: bool = False):
        self.jpeg = jpeg
        self.fail = fail
        self.captures = 0

    def capture_jpeg(self) -> bytes:
        self.captures += 1
        if self.fail:
            raise RuntimeError("camera unplugged")
        return self.jpeg

    def close(self) -> None:
        pass


class FakeAudio:
    def snapshot_wav(self, seconds: float = 1.0) -> Optional[bytes]:
        return b"RIFFfakewav"


# =========================================================================== classifier
def make_result(compartment: str = "Paper", action: str = ACTUATE, confidence: float = 0.9, item: str = "paper ball",
                requires_manual: bool = False, suggested: Optional[str] = None, request_id: str = "req_test") -> Classification:
    from ..config import CONTAINER_BY_COMPARTMENT
    n = CONTAINER_BY_COMPARTMENT.get(compartment)
    head = ("C%02d:%s" % (n, compartment.split()[0])) if (n and action == ACTUATE) else ("REMOVE:Unsup" if action == REMOVE else "MANUAL")
    lcd = ["%s %d%%" % (head.ljust(14), round(confidence * 100)), "Looks like %s" % item[:8], "Simulated", "answer."]
    raw = {"request_id": request_id, "identified_item": item, "compartment": compartment, "action": action,
           "confidence": confidence, "lcd_display": lcd, "requires_manual_classification": requires_manual,
           "modalities_used": ["image", "vibration_mfcc"]}
    if suggested:
        raw["suggested_compartment"] = suggested
    return Classification.from_response(raw, request_id)


class FakeClassifier:
    """Returns scripted classifications in turn; records what it was asked."""

    def __init__(self, script: Optional[List[Any]] = None, delay_s: float = 0.0):
        self.script = list(script) if script else [make_result()]
        self.delay_s = delay_s
        self._ids = itertools.count(1)
        self._i = 0
        self.calls: List[Dict[str, Any]] = []
        self.samples: List[Dict[str, Any]] = []
        self.fail_save = False

    def new_request_id(self) -> str:
        return "req_sim_%04d" % next(self._ids)

    def classify(self, jpeg, trace=None, audio_wav=None, request_id=None, audio_rate_hz=16000):
        self.calls.append({"jpeg": jpeg, "trace": trace, "audio": audio_wav, "request_id": request_id})
        if self.delay_s:
            time.sleep(self.delay_s)
        item = self.script[min(self._i, len(self.script) - 1)]
        self._i += 1
        if isinstance(item, Exception):
            raise item
        item.request_id = request_id or item.request_id
        item.raw["request_id"] = item.request_id
        return item

    def save_sample(self, jpeg, assigned_label, source, request_id, original=None, item_name=None, user_note=None):
        if self.fail_save:
            raise RuntimeError("offline")
        self.samples.append({"label": assigned_label, "source": source, "request_id": request_id})
        return {"ok": True}

    def health(self, timeout: float = 5.0) -> Dict[str, Any]:
        return {"ready": True, "status": "ok"}


# =========================================================================== I2C
class FakeI2CBus:
    """Records SMBus block writes; can fail a number of times to exercise the retries."""

    def __init__(self, fail_times: int = 0):
        self.writes: List[tuple] = []
        self.fail_times = fail_times
        self.closed = False

    def write_i2c_block_data(self, addr: int, cmd: int, data) -> None:
        if self.fail_times > 0:
            self.fail_times -= 1
            raise OSError(121, "Remote I/O error")
        self.writes.append((addr, cmd, list(data)))

    def close(self) -> None:
        self.closed = True
