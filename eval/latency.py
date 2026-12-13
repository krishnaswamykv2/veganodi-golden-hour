"""Camera-to-desk latency: from the camera pipeline's gate confirming a crash (crash_at) to
the incident appearing in the Control Station desk queue (includes the desk's portal-sync
poll interval). Source: data/camera_to_desk.jsonl, one line per imported camera incident,
written by the desk and kept across demo resets. Each line carries the run mode
(demo / live / replay) that start_all.py was started with.
Usage: python -m eval.latency [--log data/camera_to_desk.jsonl]"""
import argparse
from collections import defaultdict
from statistics import median

from eval.common import DATA, ok, read_jsonl, skipped

NAME = "Camera-to-desk latency"


def _stats(vals):
    vals = sorted(vals)
    p90 = vals[min(len(vals) - 1, int(round(0.9 * (len(vals) - 1))))]
    return f"n {len(vals)} · median {median(vals):.2f} s · p90 {p90:.2f} s · min {vals[0]:.2f} s · max {vals[-1]:.2f} s"


def run(log=None):
    log = log or DATA / "camera_to_desk.jsonl"
    if not log.exists():
        return skipped(NAME, f"{log.name} not found in data/ (written by the desk when it imports camera incidents)")
    rows = [r for r in read_jsonl(log) if isinstance(r.get("latency_s"), (int, float))]
    if not rows:
        return skipped(NAME, f"{log.name} has no timed camera incident")
    by_mode = defaultdict(list)
    for r in rows:
        by_mode[r.get("run_mode") or "unknown"].append(r["latency_s"])
    lines = [f"All runs: {_stats([r['latency_s'] for r in rows])}", "",
             "| Run mode | Latency |", "|---|---|",
             *[f"| {m} | {_stats(v)} |" for m, v in sorted(by_mode.items())], "",
             f"Source: `data/{log.name}`, local runs on this laptop (desk, responder server and pipeline on one machine).",
             "Measured from gate confirmation to desk queue; includes the desk's portal-sync poll interval."]
    return ok(NAME, lines)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--log")
    a = ap.parse_args()
    from pathlib import Path
    print("\n".join(run(Path(a.log) if a.log else None)["lines"]))
