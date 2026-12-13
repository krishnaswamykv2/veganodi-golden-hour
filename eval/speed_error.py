"""Speed error of speed_estimator.py against ground truth.
Input: data/speed_truth.csv with columns clip,detections_jsonl,object_id,t_start_s,t_end_s,true_kmh
(true_kmh measured independently, e.g. radar gun or known distance / stopwatch).
Measured speed = ground displacement of the object between its first and last sample in
[t_start_s, t_end_s] divided by the time, using camera_calibration.json when present."""
import math

from eval.common import DATA, ok, read_csv, read_jsonl, resolve, skipped

NAME = "Speed error (km/h)"


def measured_kmh(records, oid, t0, t1):
    from speed_estimator import SpeedEstimator
    est = SpeedEstimator()
    for r in records:
        if r.get("object_id") == oid and t0 <= r["timestamp"] <= t1:
            est.update(oid, r["timestamp"], r["bbox"], r.get("class_name"))
    pts = est.window(oid, t1, span_s=t1 - t0)
    if len(pts) < 2 or pts[-1][0] <= pts[0][0]:
        return None, est.label
    (ta, xa, ya), (tb, xb, yb) = pts[0], pts[-1]
    return math.hypot(xb - xa, yb - ya) / (tb - ta) * 3.6, est.label


def run(truth=None):
    truth = truth or DATA / "speed_truth.csv"
    if not truth.exists():
        return skipped(NAME, f"{truth.name} not found in data/")
    rows, errs, pct, problems, label = [], [], [], [], None
    cache = {}
    for r in read_csv(truth):
        path = resolve(r["detections_jsonl"], truth.parent)
        if not path.exists():
            problems.append(f"- {r['clip']} object {r['object_id']}: {r['detections_jsonl']} missing, left out")
            continue
        recs = cache.setdefault(path, read_jsonl(path))
        m, label = measured_kmh(recs, int(r["object_id"]), float(r["t_start_s"]), float(r["t_end_s"]))
        true = float(r["true_kmh"])
        if m is None:
            problems.append(f"- {r['clip']} object {r['object_id']}: fewer than 2 samples in the window, left out")
            continue
        errs.append(abs(m - true))
        if true > 0:
            pct.append(abs(m - true) / true * 100)
        rows.append(f"| {r['clip']} | {r['object_id']} | {true:.1f} | {m:.1f} | {m - true:+.1f} |")
    if not errs:
        return skipped(NAME, "no usable row in speed_truth.csv")
    lines = [f"Samples: {len(errs)} · speed unit: {label}",
             f"Mean absolute error: {sum(errs) / len(errs):.1f} km/h · worst: {max(errs):.1f} km/h",
             f"Mean absolute % error: {sum(pct) / len(pct):.0f}%" if pct else "Mean absolute % error: n/a",
             "", "| Clip | Object | True km/h | Measured km/h | Error |", "|---|---|---|---|---|", *rows]
    return ok(NAME, lines + ([""] + problems if problems else []))


if __name__ == "__main__":
    print("\n".join(run()["lines"]))
