"""USB camera (V4L2 via OpenCV) and an optional microphone ring buffer (sounddevice).

Both are optional dependencies (``pip install tiltie[camera,audio]``) and are imported lazily.
"""
from __future__ import annotations

import io
import logging
import threading
import wave
from collections import deque
from typing import Any, Deque, Optional

log = logging.getLogger(__name__)


class CameraError(RuntimeError):
    pass


def _device_arg(device: str):
    """'0' -> 0 (index); '/dev/video0' stays a path."""
    return int(device) if str(device).isdigit() else device


class UsbCamera:
    """Keeps the camera open and returns fresh, downscaled JPEGs on demand.

    A UVC camera buffers frames, so a plain ``read()`` after a pause returns an old picture:
    ``warmup_frames`` frames are discarded before each capture.
    """

    def __init__(self, device: str = "/dev/video0", width: int = 1280, height: int = 720,
                 warmup_frames: int = 5, max_side: int = 512, jpeg_quality: int = 72,
                 cv2_module: Any = None):
        self.device = device
        self.width = width
        self.height = height
        self.warmup_frames = warmup_frames
        self.max_side = max_side
        self.jpeg_quality = jpeg_quality
        self._cv2 = cv2_module
        self._cap: Any = None
        self._lock = threading.Lock()

    def open(self) -> None:
        if self._cv2 is None:
            import cv2
            self._cv2 = cv2
        cv2 = self._cv2
        cap = cv2.VideoCapture(_device_arg(self.device), getattr(cv2, "CAP_V4L2", 0))
        if not cap.isOpened():
            raise CameraError("cannot open camera %s" % self.device)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        self._cap = cap

    def close(self) -> None:
        with self._lock:
            if self._cap is not None:
                self._cap.release()
                self._cap = None

    def capture_jpeg(self) -> bytes:
        """Returns a JPEG of the current scene (longest side <= max_side)."""
        with self._lock:
            if self._cap is None:
                self.open()
            cv2 = self._cv2
            frame = None
            for _ in range(max(1, self.warmup_frames)):
                ok, frame = self._cap.read()
                if not ok:
                    frame = None
            if frame is None:
                raise CameraError("camera returned no frame")
            h, w = frame.shape[:2]
            scale = self.max_side / float(max(h, w))
            if scale < 1.0:
                frame = cv2.resize(frame, (int(round(w * scale)), int(round(h * scale))),
                                   interpolation=cv2.INTER_AREA)
            ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, int(self.jpeg_quality)])
            if not ok:
                raise CameraError("JPEG encoding failed")
            return bytes(buf.tobytes())


class AudioRing:
    """Records the microphone continuously into a ring buffer so that the sound of an impact
    can be cut out *after* the Pico reports it (the event arrives ~0.3 s after the drop).

    Output is a mono 16-bit WAV, the format the API expects for ``impact_audio``.
    """

    def __init__(self, device: Optional[str] = None, sample_rate_hz: int = 16000,
                 keep_seconds: float = 3.0, sd_module: Any = None):
        self.device = device
        self.sample_rate_hz = sample_rate_hz
        self.keep_bytes = int(keep_seconds * sample_rate_hz) * 2
        self._sd = sd_module
        self._stream: Any = None
        self._chunks: Deque[bytes] = deque()
        self._size = 0
        self._lock = threading.Lock()

    def start(self) -> None:
        if self._sd is None:
            import sounddevice as sd
            self._sd = sd
        dev = int(self.device) if (self.device is not None and str(self.device).isdigit()) else self.device
        self._stream = self._sd.InputStream(samplerate=self.sample_rate_hz, channels=1, dtype="int16",
                                            device=dev, callback=self._callback)
        self._stream.start()

    def stop(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None

    def _callback(self, indata, frames, time_info, status) -> None:   # sounddevice thread
        self.feed(indata.tobytes())

    def feed(self, pcm16: bytes) -> None:
        with self._lock:
            self._chunks.append(pcm16)
            self._size += len(pcm16)
            while self._size > self.keep_bytes and len(self._chunks) > 1:
                self._size -= len(self._chunks.popleft())

    def snapshot_wav(self, seconds: float = 1.0) -> Optional[bytes]:
        """The last ``seconds`` of audio as a WAV file, or None when nothing was recorded."""
        with self._lock:
            data = b"".join(self._chunks)
        want = int(seconds * self.sample_rate_hz) * 2
        data = data[-want:] if want else data
        if not data:
            return None
        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.sample_rate_hz)
            w.writeframes(data)
        return out.getvalue()
