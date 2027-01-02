#!/usr/bin/env python3
"""Classify every labelled drop twice (image only; image + audio + vibration) and store the answers."""
import argparse, base64, json, time, urllib.request
from pathlib import Path

from evaluation import MODES, read_labels, read_runs


def request_body(folder, drop_id, mode, model, threshold):
    b64 = lambda data: base64.b64encode(data).decode("ascii")
    body = {"request_id": f"{drop_id}_{mode}", "bin_id": "tiltie-benchmark",
            "image": {"mime_type": "image/jpeg", "data_base64": b64((folder / "image.jpg").read_bytes())},
            "options": {"model": model, "confidence_threshold": threshold,
                        "enable_grounding": False, "include_mfcc_features": False}}
    signals = []
    if mode == "all":
        wav = folder / "impact.wav"
        if wav.is_file():
            body["impact_audio"] = {"mime_type": "audio/wav", "data_base64": b64(wav.read_bytes()),
                                    "sample_rate_hz": 16000}
            import wave
            with wave.open(str(wav)) as w:
                body["impact_audio"]["sample_rate_hz"] = w.getframerate()
            signals.append("audio")
        try:
            t = json.loads((folder / "trace.json").read_text())
            if not t["miss"] and not t["disturbed"]:  # same quality rule as the bin
                axis = t["axis"]
                base = t["baseline"]["XYZ".index(axis)]
                body["vibration_trace"] = {"sample_rate_hz": t["odr_hz"], "samples":
                                           [round((v - base) * t["scale_g"], 3) for v in t["raw"][axis]]}
                signals.append("vibration")
        except (OSError, ValueError, KeyError):
            pass
    return body, signals


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", default="/opt/tiltie/data/drops")
    p.add_argument("--eval-dir", default="eval-data")
    p.add_argument("--api", default="https://tiltie-smart-bin-waste-classification-service.ai.studio")
    p.add_argument("--model", default="gemini-3.1-flash-lite")
    p.add_argument("--threshold", type=float, default=0.72)
    p.add_argument("--pause", type=float, default=2.0, help="seconds between calls")
    p.add_argument("--redo", action="store_true", help="classify again drops already done")
    args = p.parse_args()
    out = Path(args.eval_dir)
    out.mkdir(parents=True, exist_ok=True)
    labels = read_labels(out / "labels.json")
    done = {k for k, r in read_runs(out / "bench.jsonl").items()
            if not r.get("error") and r.get("model") == args.model}
    todo = [i for i, lab in sorted(labels.items()) if lab.get("truth")]
    if not todo:
        raise SystemExit("No labelled drops. Label them first on the /eval page.")
    for n, drop_id in enumerate(todo):
        folder = Path(args.data) / drop_id
        for mode in (MODES if n % 2 == 0 else MODES[::-1]):  # alternate the order
            if (drop_id, mode) in done and not args.redo:
                continue
            row = {"drop_id": drop_id, "mode": mode, "model": args.model}
            try:
                body, row["signals"] = request_body(folder, drop_id, mode, args.model, args.threshold)
                req = urllib.request.Request(args.api.rstrip("/") + "/api/v1/classify",
                                             json.dumps(body).encode(), {"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=60) as resp:
                    data = json.load(resp)
                row.update({k: data.get(k) for k in
                            ("compartment", "action", "confidence", "latency_ms", "usage")})
            except Exception as exc:  # keep going; the next run retries this one
                row["error"] = str(exc)[:200]
            with open(out / "bench.jsonl", "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
            print(drop_id, mode, row.get("error") or row.get("compartment"), row.get("signals", ""))
            time.sleep(args.pause)


if __name__ == "__main__":
    main()
