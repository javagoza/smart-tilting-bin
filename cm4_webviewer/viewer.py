#!/usr/bin/env python3
"""Tiltie Drop Viewer: web server for the drops stored by the smart bin (drop files are never changed)."""
import argparse, array, cmath, json, math, re, sys, threading, wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import evaluation

SAFE_ID = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]*$")
MEDIA = {"image.jpg": "image/jpeg", "impact.wav": "audio/wav"}


def read_json(path):
    """Return the parsed JSON file, or None if it is missing or damaged."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def load_index(root):
    """Merge drops.jsonl by request_id: follow-up lines update the first record."""
    drops = {}
    try:
        with open(root / "drops.jsonl", encoding="utf-8") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                    key = row["request_id"]
                except (ValueError, KeyError, TypeError):
                    continue  # for example, a line that is still being written
                first_ts = drops.get(key, {}).get("ts")
                drops.setdefault(key, {}).update(row)
                if first_ts:
                    drops[key]["ts"] = first_ts
    except OSError:
        pass
    return sorted(drops.values(), key=lambda d: d.get("ts", ""), reverse=True)


def fft(x):
    """Radix-2 FFT. The input length must be a power of two."""
    n = len(x)
    if n == 1:
        return x
    even, odd = fft(x[0::2]), fft(x[1::2])
    t = [cmath.exp(-2j * math.pi * k / n) * odd[k] for k in range(n // 2)]
    return [e + o for e, o in zip(even, t)] + [e - o for e, o in zip(even, t)]


def mfcc(samples, rate, bands=20, count=13):
    """Return the mean and standard deviation of MFCC C0 to C12 over all frames."""
    size = 512 if rate >= 8000 else 128
    mel_max = 2595 * math.log10(1 + rate / 2 / 700)
    edges = [700 * (10 ** (mel_max * i / (bands + 1) / 2595) - 1) for i in range(bands + 2)]
    filters = []
    for low, mid, high in zip(edges, edges[1:], edges[2:]):
        weights = ((k, min((k * rate / size - low) / (mid - low),
                           (high - k * rate / size) / (high - mid))) for k in range(size // 2 + 1))
        filters.append([(k, w) for k, w in weights if w > 0])
    window = [0.54 - 0.46 * math.cos(2 * math.pi * i / (size - 1)) for i in range(size)]
    frames = []
    for start in range(0, max(1, len(samples) - size + 1), size // 2):
        frame = samples[start:start + size]
        frame = frame + [0.0] * (size - len(frame))
        power = [abs(c) ** 2 / size for c in fft([v * w for v, w in zip(frame, window)])]
        logs = [math.log(sum(power[k] * w for k, w in f) + 1e-10) for f in filters]
        frames.append([
            math.sqrt((1 if n == 0 else 2) / bands)
            * sum(v * math.cos(math.pi * n * (m + 0.5) / bands) for m, v in enumerate(logs))
            for n in range(count)])
    means = [sum(col) / len(frames) for col in zip(*frames)]
    stds = [math.sqrt(sum((v - m) ** 2 for v in col) / len(frames))
            for col, m in zip(zip(*frames), means)]
    return {"mean": means, "std": stds, "frames": len(frames)}


def analyse(samples, rate):
    """Compute display features and a min/max envelope of a signal."""
    n = len(samples)
    if not n or not rate:
        return None
    mags = [abs(v) for v in samples]
    peak = max(mags)
    top = mags.index(peak)
    # Spectral centroid of a window that starts just before the peak.
    start = max(0, top - 64)
    window = samples[start:start + 4096]
    size = 1 << max(1, math.ceil(math.log2(len(window))))
    spectrum = [abs(c) for c in fft(window + [0.0] * (size - len(window)))[:size // 2]]
    total = sum(spectrum)
    centroid = sum(i * m for i, m in enumerate(spectrum)) * rate / size / total if total else 0
    # Decay: time from the peak to the last sample above 10 % of the peak.
    last = max((i for i, m in enumerate(mags) if m >= 0.1 * peak), default=top)
    step = max(1, math.ceil(n / 500))
    return {
        "rate": rate, "duration_ms": 1000 * n / rate, "peak": peak,
        "rms": math.sqrt(sum(v * v for v in samples) / n),
        "zcr": sum((a < 0) != (b < 0) for a, b in zip(samples, samples[1:])) / n,
        "mfcc": mfcc(samples, rate), "centroid_hz": centroid, "decay_ms": 1000 * (last - top) / rate,
        "envelope": [[min(samples[i:i + step]), max(samples[i:i + step])] for i in range(0, n, step)],
    }


def audio_features(path):
    """Analyse the first channel of a 16-bit WAV file (at most 10 seconds)."""
    try:
        with wave.open(str(path), "rb") as wav:
            if wav.getsampwidth() != 2:
                return None
            rate, channels = wav.getframerate(), wav.getnchannels()
            pcm = array.array("h", wav.readframes(min(wav.getnframes(), rate * 10)))
    except (OSError, EOFError, wave.Error, ValueError):
        return None
    if sys.byteorder == "big":
        pcm.byteswap()
    return analyse([v / 32768 for v in pcm[::channels]], rate)


def vibration_features(trace):
    """Convert the dominant axis of a raw capture to g and analyse it."""
    try:
        axis = trace["axis"]
        base = trace["baseline"]["XYZ".index(axis)]
        samples = [(v - base) * trace["scale_g"] for v in trace["raw"][axis]]
        result = analyse(samples, trace["odr_hz"])
        if result:
            result.update(axis=axis, clean=not trace.get("miss") and not trace.get("disturbed"))
        return result
    except (KeyError, TypeError, ValueError):
        return None


def load_drop(root, drop_id):
    """Return everything known about one drop, or None if it does not exist."""
    summary = next((d for d in load_index(root) if d["request_id"] == drop_id), None)
    if summary is None or not SAFE_ID.match(drop_id):
        return None
    folder = root / drop_id
    return {
        "summary": summary,
        "response": read_json(folder / "response.json"),
        "impact": read_json(folder / "impact.json"),
        "media": [name for name in MEDIA if (folder / name).is_file()],
        "audio": audio_features(folder / "impact.wav"),
        "vibration": vibration_features(read_json(folder / "trace.json")),
    }


class Handler(BaseHTTPRequestHandler):
    root = Path("data/drops")
    eval_dir = Path("eval-data")
    prices = (0.25, 1.50)
    lock = threading.Lock()

    def evaluation(self):
        return evaluation.report(load_index(self.root), evaluation.read_labels(self.eval_dir / "labels.json"),
                                 evaluation.read_runs(self.eval_dir / "bench.jsonl"), *self.prices)

    def do_POST(self):
        # Requiring JSON blocks cross-site form posts.
        if self.path != "/api/eval/label" or self.headers.get("Content-Type") != "application/json":
            return self.send(b"Not found", "text/plain", 404)
        try:
            body = json.loads(self.rfile.read(min(int(self.headers["Content-Length"]), 4096)))
            drop, field, value = body["id"], body["field"], body["value"]
            allowed = {"truth": evaluation.CATEGORIES, "mechanics": evaluation.MECHANICS}[field]
            if value not in allowed + [""] or drop not in {d["request_id"] for d in load_index(self.root)}:
                raise ValueError
            with self.lock:
                self.eval_dir.mkdir(parents=True, exist_ok=True)
                labels = evaluation.read_labels(self.eval_dir / "labels.json")
                labels.setdefault(drop, {})[field] = value
                tmp = self.eval_dir / "labels.tmp"
                tmp.write_text(json.dumps(labels, indent=1), encoding="utf-8")
                tmp.replace(self.eval_dir / "labels.json")
        except (ValueError, KeyError, TypeError):
            return self.send(b"Bad request", "text/plain", 400)
        except OSError:
            return self.send(b"Cannot write", "text/plain", 500)
        self.send_data({"ok": True})

    def send(self, body, content_type, status=200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def send_data(self, data):
        if data is None:
            self.send(b"Not found", "text/plain", 404)
        else:
            self.send(json.dumps(data).encode(), "application/json")

    def do_GET(self):
        parts = urlparse(self.path).path.strip("/").split("/")
        if parts == [""]:
            page = Path(__file__).with_name("index.html").read_bytes()
            self.send(page, "text/html; charset=utf-8")
        elif parts == ["eval"]:
            self.send(Path(__file__).with_name("eval.html").read_bytes(), "text/html; charset=utf-8")
        elif parts == ["api", "eval"]:
            self.send_data(self.evaluation())
        elif parts == ["api", "eval.csv"]:
            self.send(evaluation.to_csv(self.evaluation()).encode(), "text/csv; charset=utf-8")
        elif parts == ["api", "drops"]:
            self.send_data(load_index(self.root))
        elif len(parts) == 3 and parts[:2] == ["api", "drops"]:
            self.send_data(load_drop(self.root, parts[2]))
        elif (len(parts) == 3 and parts[0] == "media" and SAFE_ID.match(parts[1])
              and parts[2] in MEDIA and (self.root / parts[1] / parts[2]).is_file()):
            self.send((self.root / parts[1] / parts[2]).read_bytes(), MEDIA[parts[2]])
        else:
            self.send_data(None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", default="/opt/tiltie/data/drops", help="drop folder")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--eval-dir", default="eval-data", help="labels and benchmark results")
    parser.add_argument("--price-in", type=float, default=0.25, help="USD per million input tokens")
    parser.add_argument("--price-out", type=float, default=1.50, help="USD per million output tokens")
    args = parser.parse_args()
    Handler.eval_dir = Path(args.eval_dir)
    Handler.prices = (args.price_in, args.price_out)
    Handler.root = Path(args.data)
    print(f"Serving {args.data} on http://{args.host}:{args.port}")
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
