"""Stores every drop on disk: photo, raw vibration capture, API answer and the user's decision.

One folder per request under ``data.dir`` plus a one-line summary in ``drops.jsonl``. The raw
three-axis capture is kept (not only the single channel sent to the API) so the footprints can be
re-analysed later, which is the point of building a dataset.
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Dict, Optional

from ..drivers.pico_link import Trace


class DropLog:
    def __init__(self, directory: str, save_images: bool = True):
        self.dir = directory
        self.save_images = save_images
        self._lock = threading.Lock()
        os.makedirs(self.dir, exist_ok=True)

    def record(self, request_id: str, *, jpeg: Optional[bytes] = None, trace: Optional[Trace] = None,
               impact: Optional[Dict[str, Any]] = None, response: Optional[Dict[str, Any]] = None,
               audio_wav: Optional[bytes] = None, extra: Optional[Dict[str, Any]] = None) -> str:
        folder = os.path.join(self.dir, request_id)
        with self._lock:
            os.makedirs(folder, exist_ok=True)
            if jpeg and self.save_images:
                with open(os.path.join(folder, "image.jpg"), "wb") as fh:
                    fh.write(jpeg)
            if audio_wav:
                with open(os.path.join(folder, "impact.wav"), "wb") as fh:
                    fh.write(audio_wav)
            if trace is not None:
                self._dump(os.path.join(folder, "trace.json"), trace.to_json())
            if impact is not None:
                self._dump(os.path.join(folder, "impact.json"), impact)
            if response is not None:
                self._dump(os.path.join(folder, "response.json"), response)
            summary = {"request_id": request_id, "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                       "compartment": (response or {}).get("compartment"),
                       "action": (response or {}).get("action"),
                       "confidence": (response or {}).get("confidence"),
                       "item": (response or {}).get("identified_item"),
                       "peak_g": (impact or {}).get("peak"), **(extra or {})}
            with open(os.path.join(self.dir, "drops.jsonl"), "a", encoding="utf-8") as fh:
                fh.write(json.dumps(summary) + "\n")
        return folder

    def update(self, request_id: str, **extra: Any) -> None:
        """Appends a follow-up line (for example the user's override) for an existing request."""
        with self._lock, open(os.path.join(self.dir, "drops.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"request_id": request_id, "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **extra}) + "\n")

    @staticmethod
    def _dump(path: str, obj: Any) -> None:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, indent=1)
