"""Measurements for the evaluation page: labels, paired accuracy, cycle time, mechanics and cost."""
import csv, io, json, math, statistics

CATEGORIES = ["Paper", "Packaging", "Organic Waste", "General Waste", "Unsupported Waste"]
MECHANICS = ["ok", "jam", "wrong_bin", "not_moved"]
MODES = ["image", "all"]


def read_labels(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def read_runs(path):
    """Latest successful benchmark run per (drop, mode). Failed calls are kept only if nothing better."""
    runs = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
                key = (r["drop_id"], r["mode"])
            except (ValueError, KeyError):
                continue
            if not r.get("error") or key not in runs or runs[key].get("error"):
                runs[key] = r
    except OSError:
        pass
    return runs


def verdict(run, truth):
    if run.get("error"):
        return "failed"
    if run.get("action") == "MANUAL_CLASSIFICATION_REQUIRED":
        return "help"
    if truth == "Unsupported Waste":
        return "correct" if run.get("action") == "REMOVE_ITEM" else "wrong"
    ok = run.get("action") == "ACTUATE_COMPARTMENT" and run.get("compartment") == truth
    return "correct" if ok else "wrong"


def wilson(k, n, z=1.96):
    """95 % confidence interval of a proportion."""
    if not n:
        return None
    p, d = k / n, 1 + z * z / n
    mid = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [max(0, mid - half), min(1, mid + half)]


def sign_test(a, b):
    """Exact two-sided McNemar test on the discordant pairs."""
    n = a + b
    return 1.0 if not n else min(1.0, 2 * sum(math.comb(n, i) for i in range(min(a, b) + 1)) / 2 ** n)


def cost(run, price_in, price_out):
    u = run.get("usage")
    if not u:
        return None
    return (u.get("input_tokens", 0) * price_in + u.get("output_tokens", 0) * price_out) / 1e6


def median(values):
    return statistics.median(values) if values else None


def report(drops, labels, runs, price_in, price_out):
    rows = []
    for d in drops:
        i = d["request_id"]
        lab = labels.get(i, {})
        row = {"id": i, "ts": d.get("ts"), "item": d.get("item"), "truth": lab.get("truth", ""),
               "mechanics": lab.get("mechanics", ""), "cycle_ms": d.get("cycle_ms"),
               "mechanics_error": d.get("mechanics_error")}
        for m in MODES:
            r = runs.get((i, m))
            row[m] = verdict(r, row["truth"]) if r and row["truth"] else ""
        row["signals"] = (runs.get((i, "all")) or {}).get("signals", [])
        rows.append(row)
    # Paired comparison: same objects, both calls succeeded, audio AND vibration were really sent.
    paired = [r for r in rows if r["image"] not in ("", "failed") and r["all"] not in ("", "failed")
              and {"audio", "vibration"} <= set(r["signals"])]
    modes = {}
    for m in MODES:
        n = len(paired)
        counts = {v: sum(r[m] == v for r in paired) for v in ("correct", "wrong", "help")}
        used = [runs[(r["id"], m)] for r in paired]
        costs = [c for c in (cost(x, price_in, price_out) for x in used) if c is not None]
        modes[m] = dict(counts, n=n, ci=wilson(counts["correct"], n),
                        latency_ms=median([x["latency_ms"] for x in used if x.get("latency_ms")]),
                        cost=sum(costs) / len(costs) if costs else None, costed=len(costs))
    only_image = sum(r["image"] == "correct" and r["all"] != "correct" for r in paired)
    only_all = sum(r["all"] == "correct" and r["image"] != "correct" for r in paired)
    labelled = [r for r in rows if r["truth"]]
    moved = [r for r in labelled if r["mechanics"] in ("ok", "jam", "wrong_bin")]
    failures = sum(r["mechanics"] != "ok" for r in moved)
    times = [r["cycle_ms"] for r in labelled if r["cycle_ms"]]
    return {"rows": rows, "modes": modes, "only_image": only_image, "only_all": only_all,
            "p": sign_test(only_image, only_all),
            "per_category": {c: sum(r["truth"] == c for r in paired) for c in CATEGORIES},
            "excluded": len(labelled) - len(paired),
            "time": {"n": len(times), "median_ms": median(times), "max_ms": max(times, default=None)},
            "mechanics": {"n": len(moved), "failures": failures, "ci": wilson(failures, len(moved))},
            "prices": [price_in, price_out]}


def to_csv(data):
    out = io.StringIO()
    keys = ["id", "ts", "item", "truth", "image", "all", "cycle_ms", "mechanics", "mechanics_error"]
    w = csv.DictWriter(out, keys, extrasaction="ignore")
    w.writeheader()
    for r in data["rows"]:
        # Item names come from the model: stop spreadsheets from reading them as formulas.
        w.writerow({k: ("'" + v if isinstance(v, str) and v[:1] in "=+-@" else v) for k, v in r.items()})
    return out.getvalue()
