"""Client for the Tiltie waste classification REST API (OpenAPI 1.1.0, docs/tiltie-openapi.yaml)."""
from __future__ import annotations

import base64
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from ..config import ApiConfig, CONTAINER_BY_COMPARTMENT
from ..drivers.pico_link import Trace

ACTUATE = "ACTUATE_COMPARTMENT"
REMOVE = "REMOVE_ITEM"
MANUAL = "MANUAL_CLASSIFICATION_REQUIRED"


class ApiError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__("HTTP %d: %s" % (status, body[:300]))
        self.status = status


@dataclass
class Classification:
    """The parts of a /classify response that the bin acts on."""

    request_id: str
    item: str
    compartment: str                       # Paper, Packaging, Organic Waste, General Waste, ...
    action: str                            # ACTUATE_COMPARTMENT / REMOVE_ITEM / MANUAL_CLASSIFICATION_REQUIRED
    confidence: float
    lcd_display: List[str] = field(default_factory=list)
    requires_manual: bool = False
    suggested_compartment: Optional[str] = None
    modalities: List[str] = field(default_factory=list)
    mfcc_summary: Optional[dict] = None
    reasoning: str = ""
    disposal_instruction: Optional[str] = None
    conflict_detected: bool = False
    latency_ms: Optional[int] = None
    raw: Dict[str, Any] = field(default_factory=dict)

    @property
    def container(self) -> Optional[int]:
        """Physical container 1..4 (also the LED corner), or None when nothing is actuated."""
        return CONTAINER_BY_COMPARTMENT.get(self.compartment) if self.action == ACTUATE else None

    @staticmethod
    def from_response(data: Dict[str, Any], request_id: str = "") -> "Classification":
        return Classification(
            request_id=data.get("request_id") or request_id,
            item=data.get("identified_item") or data.get("item") or "unknown item",
            compartment=data.get("compartment") or data.get("outcome") or "Unclassifiable",
            action=data.get("action") or MANUAL,
            confidence=float(data.get("confidence") or 0.0),
            lcd_display=[str(x) for x in (data.get("lcd_display") or [])],
            requires_manual=bool(data.get("requires_manual_classification")),
            suggested_compartment=data.get("suggested_compartment"),
            modalities=list(data.get("modalities_used") or []),
            mfcc_summary=data.get("mfcc_summary"),
            reasoning=data.get("reasoning") or "",
            disposal_instruction=data.get("disposal_instruction"),
            conflict_detected=bool(data.get("conflict_detected")),
            latency_ms=data.get("latency_ms"),
            raw=data)


class ClassifierClient:
    def __init__(self, cfg: ApiConfig, bin_id: str, session: Any = None):
        self.cfg = cfg
        self.bin_id = bin_id
        if session is None:
            import requests
            session = requests.Session()
        self._s = session

    # -------------------------------------------------------------- calls
    def health(self, timeout: float = 5.0) -> Dict[str, Any]:
        r = self._s.get(self.cfg.base_url + "/api/v1/health", timeout=timeout)
        if r.status_code != 200:
            raise ApiError(r.status_code, r.text)
        return r.json()

    def new_request_id(self) -> str:
        return "req_%s_%s" % (time.strftime("%Y%m%d"), uuid.uuid4().hex[:6])

    def build_request(self, jpeg: bytes, trace: Optional[Trace] = None, audio_wav: Optional[bytes] = None,
                      request_id: Optional[str] = None, audio_rate_hz: int = 16000) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            "request_id": request_id or self.new_request_id(),
            "bin_id": self.bin_id,
            "image": {"mime_type": "image/jpeg", "data_base64": base64.b64encode(jpeg).decode("ascii")},
            "options": {"model": self.cfg.model, "include_mfcc_features": self.cfg.include_mfcc_features,
                        "confidence_threshold": self.cfg.confidence_threshold,
                        "enable_grounding": self.cfg.enable_grounding},
        }
        if trace is not None and trace.n > 0:        # an empty array would be rejected (HTTP 422)
            body["vibration_trace"] = trace.to_api()
        if audio_wav:
            body["impact_audio"] = {"mime_type": "audio/wav", "sample_rate_hz": audio_rate_hz,
                                    "data_base64": base64.b64encode(audio_wav).decode("ascii")}
        return body

    def classify(self, jpeg: bytes, trace: Optional[Trace] = None, audio_wav: Optional[bytes] = None,
                 request_id: Optional[str] = None, audio_rate_hz: int = 16000) -> Classification:
        body = self.build_request(jpeg, trace, audio_wav, request_id, audio_rate_hz)
        r = self._s.post(self.cfg.base_url + "/api/v1/classify", json=body, timeout=self.cfg.timeout_s)
        if r.status_code != 200:
            raise ApiError(r.status_code, r.text)
        return Classification.from_response(r.json(), body["request_id"])

    def save_sample(self, jpeg: bytes, assigned_label: str, source: str, request_id: str,
                    original: Optional[Classification] = None, item_name: Optional[str] = None,
                    user_note: Optional[str] = None) -> Dict[str, Any]:
        """Stores a corrected / manual label for the training dataset (POST /api/v1/samples).

        ``source`` is ``user_correction`` (the user disagreed with the bin) or
        ``manual_unclassified`` (the service asked for manual classification). The schema takes
        the photo, the label and the MFCC summary; the raw vibration/audio stay in the local drop log.
        """
        body: Dict[str, Any] = {
            "request_id": request_id,
            "bin_id": self.bin_id,
            "source": source,
            "assigned_label": assigned_label,
            "image": {"mime_type": "image/jpeg", "data_base64": base64.b64encode(jpeg).decode("ascii")},
        }
        if item_name:
            body["item_name"] = item_name
        if user_note:
            body["user_note"] = user_note
        if original is not None:
            body["original_outcome"] = original.compartment
            body["original_confidence"] = original.confidence
            body["modalities_used"] = original.modalities
            if original.mfcc_summary:
                body["mfcc_summary"] = original.mfcc_summary
        r = self._s.post(self.cfg.base_url + "/api/v1/samples", json=body, timeout=self.cfg.timeout_s)
        if r.status_code not in (200, 201):
            raise ApiError(r.status_code, r.text)
        return r.json()
