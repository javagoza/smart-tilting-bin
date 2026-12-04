#!/usr/bin/env python3
"""
Reference client for the Tiltie Pico serial protocol (proto 2) and the
Tiltie Smart Bin Classification API (OpenAPI 1.1.0).

Works the same over:
  * a PC on the Pico's USB port         e.g. --port COM5 or /dev/ttyACM0   (baud ignored)
  * a Raspberry Pi CM4 on a hardware UART  e.g. --port /dev/ttyAMA0 --baud 921600

Dependencies:  pip install pyserial requests

Typical bring-up (no photo, no cloud call): capture one impact and save the trace
    python tiltie_client.py --port /dev/ttyACM0 --no-api --save-trace trace.json

Validate trace units/shape against the service without invoking Gemini:
    python tiltie_client.py --port /dev/ttyACM0 --extract-mfcc

Full cycle with a photo file:
    python tiltie_client.py --port /dev/ttyACM0 --image tray.jpg
"""
from __future__ import annotations

import argparse
import base64
import collections
import json
import struct
import sys
import time
import uuid
import zlib
from dataclasses import dataclass
from typing import Callable, Deque, Dict, List, Optional, Tuple

API_BASE_URL = "https://tiltie-smart-bin-waste-classification-service.ai.studio"
DEFAULT_UART_BAUD = 921600
DEFAULT_BIN_ID = "tiltie-office-3f-01"

# Compartment -> physical container number (also the LED corner: ANIM C1..C4).
# INFERRED from the API description order (Paper, Packaging, Organic Waste, General Waste)
# and the "C02:Packaging" LCD example. The OpenAPI file does not define it: verify.
CONTAINER_BY_COMPARTMENT = {"Paper": 1, "Packaging": 2, "Organic Waste": 3, "General Waste": 4}


class ProtocolError(Exception):
    """The Pico answered 'ERR <code>' or the framing/CRC was invalid."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code} {detail}".strip())
        self.code = code


class ApiError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:300]}")
        self.status = status


# --------------------------------------------------------------------------
# Line parsing
# --------------------------------------------------------------------------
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
class Event:
    name: str                  # e.g. IMPACT, DONE, ARMED, ERR
    args: List[str]            # bare words after the name (e.g. the error code of '! ERR X')
    fields: Dict[str, str]     # key=value pairs

    @staticmethod
    def parse(line: str) -> "Event":
        words, kv = parse_fields(line)           # words[0] == '!'
        return Event(words[1] if len(words) > 1 else "", words[2:], kv)


# --------------------------------------------------------------------------
# Vibration trace
# --------------------------------------------------------------------------
@dataclass
class Trace:
    capture_id: int
    odr_hz: float
    trigger_index: int
    baseline: Tuple[float, float, float]    # LSB, per axis
    scale_g: float                          # g per LSB (0.1 on the ADXL372)
    axis: str                               # dominant axis chosen by the Pico: X, Y or Z
    miss: int                               # samples lost while capturing
    disturbed: bool                         # a motor moved during the capture
    raw: Dict[str, List[int]]               # 'X' / 'Y' / 'Z' -> raw LSB samples

    @property
    def n(self) -> int:
        return len(self.raw["X"])

    @property
    def clean(self) -> bool:
        return self.miss == 0 and not self.disturbed

    def signal_g(self, axis: Optional[str] = None) -> List[float]:
        """Baseline-subtracted acceleration of one axis, in g."""
        a = axis or self.axis
        i = "XYZ".index(a)
        return [(v - self.baseline[i]) * self.scale_g for v in self.raw[a]]

    def to_api(self, axis: Optional[str] = None, decimate: int = 1, ndigits: int = 3) -> dict:
        """Build the 'vibration_trace' object of POST /api/v1/classify."""
        sig = self.signal_g(axis)
        if decimate > 1:   # boxcar average = cheap low-pass + decimation
            sig = [sum(sig[i:i + decimate]) / decimate
                   for i in range(0, len(sig) - decimate + 1, decimate)]
        return {"sample_rate_hz": self.odr_hz / decimate,
                "samples": [round(v, ndigits) for v in sig]}

    @staticmethod
    def from_reply(kv: Dict[str, str], body: List[str]) -> "Trace":
        chunks = []
        for line in body:
            parts = line.split(" ", 2)
            if len(parts) != 3 or parts[0] != "D":
                raise ValueError(f"bad data line: {line[:40]!r}")
            chunks.append(base64.b64decode(parts[2]))
        data = b"".join(chunks)
        if len(data) != int(kv["bytes"]):
            raise ValueError(f"length mismatch: got {len(data)}, expected {kv['bytes']}")
        if zlib.crc32(data) != int(kv["crc32"], 16):
            raise ValueError("CRC32 mismatch")
        n = int(kv["n"])
        vals = struct.unpack(f"<{3 * n}h", data)
        return Trace(
            capture_id=int(kv["id"]),
            odr_hz=float(kv["odr"]),
            trigger_index=int(kv["trig"]),
            baseline=tuple(float(v) for v in kv["base"].split(",")),  # type: ignore[arg-type]
            scale_g=float(kv["scale_g"]),
            axis=kv["axis"],
            miss=int(kv["miss"]),
            disturbed=kv["dist"] == "1",
            raw={"X": list(vals[0::3]), "Y": list(vals[1::3]), "Z": list(vals[2::3])},
        )


# --------------------------------------------------------------------------
# Serial link to the Pico
# --------------------------------------------------------------------------
class PicoLink:
    """Line-oriented client. Replies and asynchronous '!' events share one stream:
    events seen while waiting for a reply are queued in self.events."""

    def __init__(self, ser):
        self.ser = ser                      # any object with read/write/in_waiting/close
        self._buf = b""
        self.events: Deque[Event] = collections.deque()

    @classmethod
    def open(cls, port: str, baudrate: int = DEFAULT_UART_BAUD) -> "PicoLink":
        import serial
        return cls(serial.Serial(port, baudrate=baudrate, timeout=0.05))

    def close(self) -> None:
        self.ser.close()

    def _readline(self, deadline: float) -> Optional[str]:
        while True:
            i = self._buf.find(b"\n")
            if i >= 0:
                line, self._buf = self._buf[:i], self._buf[i + 1:]
                return line.decode("ascii", "replace").strip()
            if time.monotonic() >= deadline:
                return None
            self._buf += self.ser.read(getattr(self.ser, "in_waiting", 0) or 1)

    def command(self, line: str, timeout: float = 3.0,
                body_timeout: float = 10.0) -> Tuple[str, Dict[str, str], List[str]]:
        """Send one command. Returns (reply line, key=value fields, body lines)."""
        self.ser.write((line + "\n").encode("ascii"))
        deadline = time.monotonic() + timeout
        while True:
            text = self._readline(deadline)
            if text is None:
                raise TimeoutError(f"no reply to {line!r}")
            if not text:
                continue
            if text.startswith("!"):
                self.events.append(Event.parse(text))
                continue
            if text.startswith("ERR"):
                raise ProtocolError(*(text.split(" ", 2)[1:2] + [text]))
            if text.startswith("OK"):
                _, kv = parse_fields(text)
                body: List[str] = []
                n = int(kv.get("lines", 0))
                if n:
                    bdl = time.monotonic() + body_timeout
                    for _ in range(n):
                        l = self._readline(bdl)
                        if l is None:
                            raise TimeoutError("reply body truncated")
                        body.append(l)
                    end = self._readline(bdl)
                    if end != "END":
                        raise ProtocolError("FRAMING", f"expected END, got {end!r}")
                return text, kv, body
            # anything else is noise: ignore

    def wait_event(self, name: str, timeout: float = 60.0) -> Event:
        deadline = time.monotonic() + timeout
        while True:
            for i, ev in enumerate(self.events):
                if ev.name == name:
                    del self.events[i]
                    return ev
            text = self._readline(deadline)
            if text is None:
                raise TimeoutError(f"event {name} not received")
            if text.startswith("!"):
                self.events.append(Event.parse(text))

    def get_trace(self, capture_id: Optional[int] = None, retries: int = 2) -> Trace:
        cmd = "TRACE" if capture_id is None else f"TRACE {capture_id}"
        last = ""
        for _ in range(retries + 1):
            _, kv, body = self.command(cmd)
            try:
                return Trace.from_reply(kv, body)
            except ValueError as exc:      # CRC/length problem: simply ask again
                last = str(exc)
        raise ProtocolError("TRACE_CORRUPT", last)


# --------------------------------------------------------------------------
# Classification API
# --------------------------------------------------------------------------
def make_classify_request(jpeg: bytes, trace: Optional[Trace], *, request_id: Optional[str] = None,
                          bin_id: str = DEFAULT_BIN_ID, model: str = "gemini-3.1-flash-lite",
                          confidence_threshold: float = 0.72, decimate: int = 1) -> dict:
    body = {
        "request_id": request_id or f"req_{time.strftime('%Y%m%d')}_{uuid.uuid4().hex[:6]}",
        "bin_id": bin_id,
        "image": {"mime_type": "image/jpeg", "data_base64": base64.b64encode(jpeg).decode("ascii")},
        "options": {"model": model, "include_mfcc_features": True,
                    "confidence_threshold": confidence_threshold, "enable_grounding": False},
    }
    if trace is not None and trace.n > 0:      # the API rejects empty sensor arrays (422)
        body["vibration_trace"] = trace.to_api(decimate=decimate)
    return body


def _post(url: str, payload: dict, timeout: float) -> dict:
    import requests
    r = requests.post(url, json=payload, timeout=timeout)
    if r.status_code != 200:
        raise ApiError(r.status_code, r.text)
    return r.json()


def health(base_url: str = API_BASE_URL, timeout: float = 5.0) -> dict:
    import requests
    r = requests.get(f"{base_url}/api/v1/health", timeout=timeout)
    r.raise_for_status()
    return r.json()


def classify(body: dict, base_url: str = API_BASE_URL, timeout: float = 30.0) -> dict:
    return _post(f"{base_url}/api/v1/classify", body, timeout)


def extract_mfcc(trace: Trace, base_url: str = API_BASE_URL, decimate: int = 1) -> dict:
    """Standalone feature extraction (no Gemini): handy to sanity-check units and shape."""
    return _post(f"{base_url}/api/v1/extract-mfcc",
                 {"vibration_trace": trace.to_api(decimate=decimate)}, 30.0)


# --------------------------------------------------------------------------
# Bin feedback and the full cycle
# --------------------------------------------------------------------------
def show_result(link: PicoLink, result: dict) -> Optional[int]:
    """LED feedback for a classification result. Returns the container number to
    actuate, or None when nothing should be actuated."""
    action = result["action"]
    if action == "ACTUATE_COMPARTMENT":
        n = CONTAINER_BY_COMPARTMENT[result["compartment"]]
        link.command(f"ANIM C{n} 3000")
        return n
    if action == "REMOVE_ITEM":
        link.command("ANIM FLASH 5000")
    else:  # MANUAL_CLASSIFICATION_REQUIRED
        link.command("ANIM AMBER 5000")
    return None


def run_cycle(link: PicoLink, get_photo: Callable[[], bytes], *, wait_s: float = 120.0,
              decimate: int = 1, base_url: str = API_BASE_URL) -> Tuple[dict, Optional[int]]:
    link.command("ARM")                                   # waits for settling + baseline
    ev = link.wait_event("IMPACT", timeout=wait_s)        # item hit the tray
    trace = link.get_trace(int(ev.fields["id"]))
    jpeg = get_photo()
    # Traces with lost samples or motor motion are not trustworthy: classify on the photo alone.
    body = make_classify_request(jpeg, trace if trace.clean else None, decimate=decimate)
    result = classify(body, base_url)
    container = show_result(link, result)
    # TODO (project specific): drive YAW/TILT towards `container` here, then call ARM again.
    return result, container


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", required=True)
    ap.add_argument("--baud", type=int, default=DEFAULT_UART_BAUD, help="ignored on USB CDC")
    ap.add_argument("--image", help="JPEG used as tray photo (otherwise plug in your camera in get_photo)")
    ap.add_argument("--no-api", action="store_true", help="only capture an impact and print/save the trace")
    ap.add_argument("--extract-mfcc", action="store_true", help="call /api/v1/extract-mfcc on the trace")
    ap.add_argument("--save-trace", metavar="FILE", help="write the API-ready vibration_trace as JSON")
    ap.add_argument("--wait", type=float, default=120.0, help="seconds to wait for an impact")
    ap.add_argument("--decimate", type=int, default=1)
    ap.add_argument("--base-url", default=API_BASE_URL)
    args = ap.parse_args()

    link = PicoLink.open(args.port, args.baud)
    try:
        print(link.command("VERSION")[0])
        if args.no_api or args.extract_mfcc:
            link.command("ARM")
            ev = link.wait_event("IMPACT", timeout=args.wait)
            print("event:", ev.fields)
            trace = link.get_trace(int(ev.fields["id"]))
            api_trace = trace.to_api(decimate=args.decimate)
            print(f"trace: id={trace.capture_id} n={trace.n} axis={trace.axis} "
                  f"clean={trace.clean} rate={api_trace['sample_rate_hz']} Hz")
            if args.save_trace:
                with open(args.save_trace, "w") as f:
                    json.dump(api_trace, f)
            if args.extract_mfcc:
                print(json.dumps(extract_mfcc(trace, args.base_url, args.decimate), indent=2))
            return 0

        if not args.image:
            print("--image is required for the full cycle", file=sys.stderr)
            return 2
        def get_photo() -> bytes:
            with open(args.image, "rb") as f:
                return f.read()
        result, container = run_cycle(link, get_photo, wait_s=args.wait,
                                      decimate=args.decimate, base_url=args.base_url)
        print(json.dumps(result, indent=2))
        print("container to actuate:", container)
        return 0
    finally:
        link.close()


if __name__ == "__main__":
    sys.exit(main())
