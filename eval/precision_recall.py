"""Precision / recall / false alarms per hour of the collision gate, per clip.
Input: data/clip_labels.csv with columns clip,detections_jsonl,crash (1 = the clip
contains a crash, 0 = it does not). A clip counts as predicted positive when the gate
confirms at least one crash on it."""
from eval.common import DATA, ok, read_csv, resolve, skipped
from eval.gate_replay import replay

NAME = "Collision gate precision / recall"


def run(labels=None):
    labels = labels or DATA / "clip_labels.csv"
    if not labels.exists():
        return skipped(NAME, f"{labels.name} not found in data/")
    tp = fp = fn = tn = 0
    neg_hours, false_alarms, rows, problems = 0.0, 0, [], []
    for r in read_csv(labels):
        path = resolve(r["detections_jsonl"], labels.parent)
        if not path.exists():
            problems.append(f"- {r['clip']}: detections file {r['detections_jsonl']} missing, clip left out")
            continue
        out = replay(path)
        truth = str(r["crash"]).strip() == "1"
        pred = out["confirmations"] > 0
        if truth and pred: tp += 1; verdict = "TP"
        elif truth: fn += 1; verdict = "FN (missed crash)"
        elif pred: fp += 1; verdict = "FP (false alarm)"
        else: tn += 1; verdict = "TN"
        if not truth:
            neg_hours += out["duration_s"] / 3600
            false_alarms += out["confirmations"]
        rows.append(f"| {r['clip']} | {int(truth)} | {out['confirmations']} | {out['votes']} | {out['duration_s']:.1f} | {verdict} |")
    n = tp + fp + fn + tn
    if not n:
        return skipped(NAME, "no clip in clip_labels.csv has a detections file")
    prec = f"{tp / (tp + fp):.2f}" if tp + fp else "n/a (no positive predictions)"
    rec = f"{tp / (tp + fn):.2f}" if tp + fn else "n/a (no crash clips)"
    fah = f"{false_alarms / neg_hours:.2f}" if neg_hours > 0 else "n/a (no crash-free footage)"
    lines = [f"Clips: {n} (TP {tp}, FP {fp}, FN {fn}, TN {tn})",
             f"Precision: {prec}", f"Recall: {rec}",
             f"False alarms per hour of crash-free footage: {fah} ({false_alarms} in {neg_hours * 60:.1f} min)",
             "", "| Clip | Crash (label) | Gate confirmations | Votes | Duration s | Result |",
             "|---|---|---|---|---|---|", *rows]
    return ok(NAME, lines + ([""] + problems if problems else []))


if __name__ == "__main__":
    print("\n".join(run()["lines"]))
