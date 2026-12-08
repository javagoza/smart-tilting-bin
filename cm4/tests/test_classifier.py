import base64

import pytest

from tiltie.config import ApiConfig
from tiltie.drivers.pico_link import PicoLink, Trace
from tiltie.services.classifier import ACTUATE, MANUAL, REMOVE, ApiError, Classification, ClassifierClient


class Resp:
    def __init__(self, status=200, data=None, text=""):
        self.status_code, self._d, self.text = status, data or {}, text

    def json(self):
        return self._d


class Session:
    def __init__(self, resp):
        self.resp, self.calls = resp, []

    def post(self, url, json=None, timeout=None):
        self.calls.append(("POST", url, json, timeout))
        return self.resp

    def get(self, url, timeout=None):
        self.calls.append(("GET", url, None, timeout))
        return self.resp


def trace():
    raw = {"X": [0] * 8, "Y": [0] * 8, "Z": [10, 20, 30, 10, 0, -10, 10, 10]}
    return Trace(1, 6400.0, 2, (0, 0, 10.0), 0.1, "Z", 0, False, raw)


RESPONSE = {"request_id": "r1", "identified_item": "plastic cap", "compartment": "Packaging",
            "action": ACTUATE, "confidence": 0.95, "lcd_display": ["C02:Packaging 95%", "a", "b", "c"],
            "modalities_used": ["image", "vibration_mfcc"], "reasoning": "rigid lid", "latency_ms": 4637}


def test_build_request_matches_the_schema():
    c = ClassifierClient(ApiConfig(), "bin-1", Session(Resp()))
    body = c.build_request(b"\xff\xd8jpg", trace(), b"RIFFwav", request_id="req_x", audio_rate_hz=16000)
    assert body["request_id"] == "req_x" and body["bin_id"] == "bin-1"
    assert base64.b64decode(body["image"]["data_base64"]) == b"\xff\xd8jpg" and body["image"]["mime_type"] == "image/jpeg"
    vt = body["vibration_trace"]
    assert vt["sample_rate_hz"] == 6400 and vt["samples"][:3] == [0.0, 1.0, 2.0]    # (raw - base) * 0.1
    assert body["impact_audio"]["sample_rate_hz"] == 16000 and body["impact_audio"]["mime_type"] == "audio/wav"
    assert body["options"]["model"] == "gemini-3.1-flash-lite" and body["options"]["confidence_threshold"] == 0.72


def test_optional_inputs_are_omitted():
    c = ClassifierClient(ApiConfig(), "b", Session(Resp()))
    body = c.build_request(b"x")
    assert "vibration_trace" not in body and "impact_audio" not in body
    empty = Trace(1, 6400.0, 0, (0, 0, 0), 0.1, "Z", 0, False, {"X": [], "Y": [], "Z": []})
    assert "vibration_trace" not in c.build_request(b"x", empty)       # an empty array would give HTTP 422


def test_classify_parses_the_response():
    s = Session(Resp(200, RESPONSE))
    c = ClassifierClient(ApiConfig(), "b", s)
    r = c.classify(b"x", request_id="r1")
    assert s.calls[0][1].endswith("/api/v1/classify") and s.calls[0][3] == 30.0
    assert (r.item, r.compartment, r.action, r.container) == ("plastic cap", "Packaging", ACTUATE, 2)
    assert r.lcd_display[0] == "C02:Packaging 95%" and r.reasoning == "rigid lid" and r.latency_ms == 4637


def test_container_mapping_and_non_actuating_results():
    mk = lambda comp, act: Classification.from_response({"compartment": comp, "action": act})
    assert [mk(n, ACTUATE).container for n in ("Paper", "Packaging", "Organic Waste", "General Waste")] == [1, 2, 3, 4]
    assert mk("Unsupported Waste", REMOVE).container is None
    assert mk("Unclassifiable", MANUAL).container is None


def test_api_errors():
    c = ClassifierClient(ApiConfig(), "b", Session(Resp(422, text='{"error":"vibration_trace.samples empty"}')))
    with pytest.raises(ApiError) as exc:
        c.classify(b"x")
    assert exc.value.status == 422
    with pytest.raises(ApiError):
        c.health()


def test_save_sample_follows_the_schema():
    s = Session(Resp(200, {"saved": True}))
    c = ClassifierClient(ApiConfig(), "bin-1", s)
    orig = Classification.from_response(RESPONSE)
    c.save_sample(b"jpg", "Paper", "user_correction", "r1", original=orig, item_name="plastic cap")
    body = s.calls[0][2]
    assert s.calls[0][1].endswith("/api/v1/samples")
    assert body["request_id"] == "r1" and body["assigned_label"] == "Paper" and body["source"] == "user_correction"
    assert body["original_outcome"] == "Packaging" and body["modalities_used"] == ["image", "vibration_mfcc"]
    assert "vibration_trace" not in body and "impact_audio" not in body        # not part of SaveSampleRequest
