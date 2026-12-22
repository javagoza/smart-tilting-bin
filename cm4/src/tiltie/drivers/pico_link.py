"""Thread-safe client for the Tiltie Pico serial protocol (proto 2).

See docs/TILTIE_SERIAL_PROTOCOL.md. One reader thread splits the incoming byte stream into
lines and routes them:

  "! NAME ..."          asynchronous event -> ``on_event(name, args, fields)``
  "OK ..." / "ERR X"    reply to the command in flight (a multi-line reply carries lines=N,
                        then N body lines and "END")

Any thread can call :meth:`PicoLink.command`; calls are serialised, so there is exactly one
outstanding command. The link reconnects by itself when the serial port disappears.

The port can be a PL011 UART on the CM4 (/dev/ttyAMA0, 921600 baud) or the Pico's USB CDC
(/dev/ttyACM0, baud ignored): the protocol is identical.
"""
from __future__ import annotations

import base64
import logging
import queue
import struct
import threading
import time
import zlib
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

PROTOCOL_VERSION = 2


class PicoError(Exception):
    """The Pico answered ``ERR <code>`` (or the link failed)."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(("%s %s" % (code, detail)).strip())
        self.code = code


class PicoTimeout(PicoError):
    def __init__(self, what: str):
        super().__init__("TIMEOUT", what)


# --------------------------------------------------------------------------- parsing helpers
def parse_fields(line: str) -> Tuple[List[str], Dict[str, str]]:
    """'OK trace id=3 n=2064' -> (['OK', 'trace'], {'id': '3', 'n': '2064'})"""
    words: List[str] = []
    kv: Dict[str, str] = {}
    for tok in line.split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            kv[k] = v
        else:
            words.append(tok)
    return words, kv


@dataclass
class Reply:
    text: str
    fields: Dict[str, str]
    body: List[str] = field(default_factory=list)


# --------------------------------------------------------------------------- vibration trace
@dataclass
class Trace:
    """A decoded vibration footprint (raw counts of the three axes)."""

    capture_id: int
    odr_hz: float
    trigger_index: int
    baseline: Tuple[float, float, float]
    scale_g: float
    axis: str
    miss: int
    disturbed: bool
    raw: Dict[str, List[int]]

    @property
    def n(self) -> int:
        return len(self.raw["X"])

    @property
    def clean(self) -> bool:
        """True when no sample was lost and no motor moved during the capture."""
        return self.miss == 0 and not self.disturbed

    def signal_g(self, axis: Optional[str] = None) -> List[float]:
        """Baseline-subtracted acceleration of one axis (default: the dominant one), in g."""
        a = axis or self.axis
        i = "XYZ".index(a)
        return [(v - self.baseline[i]) * self.scale_g for v in self.raw[a]]

    def to_api(self, axis: Optional[str] = None, decimate: int = 1, ndigits: int = 3) -> dict:
        """The ``vibration_trace`` object of POST /api/v1/classify."""
        sig = self.signal_g(axis)
        if decimate > 1:     # boxcar average: cheap low-pass + decimation
            sig = [sum(sig[i:i + decimate]) / decimate for i in range(0, len(sig) - decimate + 1, decimate)]
        return {"sample_rate_hz": self.odr_hz / decimate, "samples": [round(v, ndigits) for v in sig]}

    def to_json(self) -> dict:
        """Everything needed to rebuild the capture later (training data)."""
        return {"capture_id": self.capture_id, "odr_hz": self.odr_hz, "trigger_index": self.trigger_index,
                "baseline": list(self.baseline), "scale_g": self.scale_g, "axis": self.axis,
                "miss": self.miss, "disturbed": self.disturbed, "raw": self.raw}

    @staticmethod
    def from_reply(kv: Dict[str, str], body: List[str]) -> "Trace":
        chunks = []
        for line in body:
            parts = line.split(" ", 2)
            if len(parts) != 3 or parts[0] != "D":
                raise ValueError("bad data line: %r" % line[:40])
            chunks.append(base64.b64decode(parts[2]))
        data = b"".join(chunks)
        if len(data) != int(kv["bytes"]):
            raise ValueError("length mismatch: got %d, expected %s" % (len(data), kv["bytes"]))
        if zlib.crc32(data) != int(kv["crc32"], 16):
            raise ValueError("CRC32 mismatch")
        n = int(kv["n"])
        vals = struct.unpack("<%dh" % (3 * n), data)
        return Trace(
            capture_id=int(kv["id"]), odr_hz=float(kv["odr"]), trigger_index=int(kv["trig"]),
            baseline=tuple(float(v) for v in kv["base"].split(",")),   # type: ignore[arg-type]
            scale_g=float(kv["scale_g"]), axis=kv["axis"], miss=int(kv["miss"]),
            disturbed=kv["dist"] == "1",
            raw={"X": list(vals[0::3]), "Y": list(vals[1::3]), "Z": list(vals[2::3])})


# --------------------------------------------------------------------------- the link
EventCallback = Callable[[str, List[str], Dict[str, str]], None]
ConnectionCallback = Callable[[bool], None]


class PicoLink:
    def __init__(self, port: str, baudrate: int = 921600, *,
                 on_event: Optional[EventCallback] = None,
                 on_connection: Optional[ConnectionCallback] = None,
                 command_timeout: float = 3.0, reconnect_s: float = 2.0,
                 serial_factory: Optional[Callable[[], Any]] = None):
        """``serial_factory`` returns an object with read / write / in_waiting / close
        (a pyserial ``Serial``); tests and simulation inject a fake."""
        self.port = port
        self.baudrate = baudrate
        self.command_timeout = command_timeout
        self.reconnect_s = reconnect_s
        self._on_event = on_event or (lambda name, args, fields: None)
        self._on_connection = on_connection or (lambda up: None)
        self._factory = serial_factory or self._open_pyserial
        self._ser: Any = None
        self._buf = b""
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._connected = threading.Event()
        self._cmd_lock = threading.Lock()
        self._command_observers: List[Callable[[str], Any]] = []
        self._state_lock = threading.Lock()
        self._reply_q: "queue.Queue[Any]" = queue.Queue(maxsize=1)
        self._awaiting = False
        self._pending: Optional[Dict[str, Any]] = None      # reply being assembled (multi-line)

    # ----------------------------------------------------------------- lifecycle
    def _open_pyserial(self):
        import serial
        return serial.Serial(self.port, baudrate=self.baudrate, timeout=0.05)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="pico-link", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
        self._close_serial()

    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    def wait_connected(self, timeout: float = 5.0) -> bool:
        return self._connected.wait(timeout)

    def _close_serial(self) -> None:
        ser, self._ser = self._ser, None
        if ser is not None:
            try:
                ser.close()
            except Exception:       # noqa: BLE001 - closing a dead port may raise anything
                pass

    # ----------------------------------------------------------------- reader thread
    def _run(self) -> None:
        while not self._stop.is_set():
            if self._ser is None:
                try:
                    self._ser = self._factory()
                    self._buf = b""
                    self._pending = None
                except Exception as exc:      # noqa: BLE001
                    log.debug("cannot open %s: %s", self.port, exc)
                    self._stop.wait(self.reconnect_s)
                    continue
                self._connected.set()
                log.info("Pico link up on %s", self.port)
                self._on_connection(True)
            try:
                n = getattr(self._ser, "in_waiting", 0) or 1
                chunk = self._ser.read(n)
            except Exception as exc:          # noqa: BLE001 - the device vanished
                log.warning("Pico link lost: %s", exc)
                self._link_lost()
                continue
            if chunk:
                self._feed(chunk)
            elif not getattr(self._ser, "in_waiting", 0):
                self._stop.wait(0.002)

    def _link_lost(self) -> None:
        self._close_serial()
        self._connected.clear()
        self._fail_pending(PicoError("DISCONNECTED"))
        self._on_connection(False)
        self._stop.wait(self.reconnect_s)

    def _feed(self, chunk: bytes) -> None:
        self._buf += chunk
        while True:
            i = self._buf.find(b"\n")
            if i < 0:
                if len(self._buf) > 4096:         # garbage without newline: resync
                    self._buf = b""
                return
            line, self._buf = self._buf[:i], self._buf[i + 1:]
            text = line.decode("ascii", "replace").strip()
            if text:
                self._handle_line(text)

    def _handle_line(self, text: str) -> None:
        if text.startswith("!"):
            words, kv = parse_fields(text)
            name = words[1] if len(words) > 1 else ""
            try:
                self._on_event(name, words[2:], kv)
            except Exception:                     # noqa: BLE001 - never kill the reader
                log.exception("event callback failed")
            return

        pend = self._pending
        if pend is not None:                      # inside a multi-line reply
            if pend["remaining"] > 0:
                pend["body"].append(text)
                pend["remaining"] -= 1
            elif text == "END":
                self._pending = None
                self._deliver(Reply(pend["text"], pend["fields"], pend["body"]))
            else:
                self._pending = None
                self._deliver(PicoError("FRAMING", "expected END, got %r" % text[:30]))
            return

        if text.startswith("ERR"):
            self._deliver(PicoError(text.split(" ", 2)[1] if " " in text else "ERR", text))
        elif text.startswith("OK"):
            _, kv = parse_fields(text)
            try:
                lines = int(kv.get("lines", 0))
            except ValueError:
                lines = 0
            if lines > 0:
                self._pending = {"text": text, "fields": kv, "body": [], "remaining": lines}
            else:
                self._deliver(Reply(text, kv))
        else:
            log.debug("ignored line from Pico: %r", text[:60])

    def _deliver(self, item: Any) -> None:
        with self._state_lock:
            if not self._awaiting:
                log.debug("stray reply ignored: %s", item)
                return
            self._awaiting = False
        self._reply_q.put(item)

    def _fail_pending(self, error: PicoError) -> None:
        with self._state_lock:
            waiting = self._awaiting
            self._awaiting = False
        self._pending = None
        if waiting:
            self._reply_q.put(error)

    # ----------------------------------------------------------------- commands
    def add_command_observer(self, observer: Callable[[str], Any]) -> None:
        """Registers ``observer(line)``, called with every command line *before* it is sent.

        It runs even when the Pico is disconnected or does not answer, so it can be used to repeat
        a command somewhere else (the CM4's mirror LED panel). It must return quickly and its
        errors are logged and ignored: they never affect the command.
        """
        self._command_observers.append(observer)

    def _notify_observers(self, line: str) -> None:
        for observer in self._command_observers:
            try:
                observer(line)
            except Exception:                      # noqa: BLE001
                log.exception("command observer failed for %r", line)

    def command(self, line: str, timeout: Optional[float] = None) -> Reply:
        """Sends one command and returns its reply. Raises PicoError / PicoTimeout."""
        timeout = self.command_timeout if timeout is None else timeout
        self._notify_observers(line)
        with self._cmd_lock:
            ser = self._ser
            if ser is None or not self.connected:
                raise PicoError("DISCONNECTED")
            while not self._reply_q.empty():       # drop leftovers of a timed-out command
                self._reply_q.get_nowait()
            with self._state_lock:
                self._awaiting = True
            try:
                ser.write((line + "\n").encode("ascii"))
            except Exception as exc:               # noqa: BLE001
                with self._state_lock:
                    self._awaiting = False
                raise PicoError("DISCONNECTED", str(exc))
            try:
                item = self._reply_q.get(timeout=timeout)
            except queue.Empty:
                with self._state_lock:
                    self._awaiting = False
                raise PicoTimeout(line)
        if isinstance(item, PicoError):
            raise item
        return item

    # ---- typed helpers
    def ping(self) -> bool:
        return "PONG" in self.command("PING").text

    def version(self) -> Dict[str, str]:
        return self.command("VERSION").fields

    def status(self) -> Dict[str, str]:
        return self.command("STATUS").fields

    def home(self) -> None:
        self.command("HOME")

    def yaw(self, degrees: int) -> None:
        self.command("YAW %d" % degrees)

    def tilt(self, degrees: int) -> None:
        self.command("TILT %d" % degrees)

    def stop_motion(self) -> None:
        self.command("STOP")

    def arm(self) -> None:
        self.command("ARM")

    def disarm(self) -> None:
        self.command("DISARM")

    def anim(self, name: str, duration_ms: int = 0) -> None:
        self.command("ANIM %s %d" % (name, duration_ms) if duration_ms else "ANIM %s" % name)

    def anim_stop(self) -> None:
        self.command("ANIM STOP")

    def set_threshold(self, g: float) -> None:
        self.command("THR %.2f" % g)

    def get_trace(self, capture_id: Optional[int] = None, retries: int = 2) -> Trace:
        """Fetches the held capture, checking its length and CRC32 (re-requests on corruption)."""
        cmd = "TRACE" if capture_id is None else "TRACE %d" % capture_id
        last = ""
        for _ in range(retries + 1):
            reply = self.command(cmd, timeout=max(self.command_timeout, 10.0))
            try:
                return Trace.from_reply(reply.fields, reply.body)
            except ValueError as exc:
                last = str(exc)
                log.warning("trace corrupted (%s), asking again", exc)
        raise PicoError("TRACE_CORRUPT", last)
