"""FPS benchmark: three configurations, each measured REPEATS times in a fresh process.
  (a) current settings: yolov8n.pt, Ultralytics default imgsz 640 (as perception.py)
  (b) yolov8n.pt at imgsz 320
  (c) yolov8n exported to NCNN at imgsz 320 (skipped if the export fails)
While each run is going, the CPU clock is sampled ("% Processor Performance", 100 = base
clock), so a throttled CPU (e.g. Windows Energy Saver) shows up in the results.
Then the collision gate is replayed on the synthetic crash generated at the lowest
median FPS measured. Writes results/fps_bench.json (read by eval/run_all.py).
Usage: python -m eval.fps_bench --source clip.mp4 [--repeats 3]"""
import argparse
import json
import platform
import re
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from statistics import median

from eval.common import RESULTS, ROOT

OUT = RESULTS / "fps_bench.json"
COUNTER = r"\Processor Information(_Total)\% Processor Performance"


def _sample_clock(samples, stop):
    """Poll the CPU performance counter every 2 s until stop is set (Windows only)."""
    while not stop.is_set():
        try:
            out = subprocess.run(["typeperf", COUNTER, "-sc", "1"], capture_output=True, text=True, timeout=10).stdout
            vals = re.findall(r'"[^"]*","([\d.]+)"', out)
            if vals:
                samples.append(float(vals[-1]))
        except (OSError, subprocess.SubprocessError):
            return
        stop.wait(2)


def one_run(source, imgsz=None, model=None):
    cmd = [sys.executable, "-m", "eval.fps", "--source", str(source), "--json"]
    if imgsz:
        cmd += ["--imgsz", str(imgsz)]
    if model:
        cmd += ["--model", str(model)]
    samples, stop = [], threading.Event()
    t = threading.Thread(target=_sample_clock, args=(samples, stop), daemon=True)
    t.start()
    try:
        p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=900)
    finally:
        stop.set()
        t.join(timeout=15)
    line = next((ln for ln in reversed(p.stdout.splitlines()) if ln.startswith("{")), None)
    res = json.loads(line) if line else {"status": "error", "line": (p.stderr or p.stdout)[-300:]}
    res["cpu_perf_pct"] = round(median(samples)) if samples else None
    return res


def export_ncnn(imgsz=320):
    """-> (folder, error). Uses Ultralytics' own NCNN export."""
    try:
        from ultralytics import YOLO
        path = YOLO(str(ROOT / "yolov8n.pt")).export(format="ncnn", imgsz=imgsz)
        return Path(path), None
    except Exception as e:  # noqa: BLE001 - report any export failure as a skip
        return None, f"{type(e).__name__}: {e}"


def gate_check(fps):
    """Synthetic head-on crash (tests/synthetic_crash.py) generated at this frame rate,
    replayed through the real gate. Thresholds unchanged."""
    sys.path.insert(0, str(ROOT / "tests"))
    from synthetic_crash import crash_records
    import tempfile
    from eval.gate_replay import replay
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / "synthetic.jsonl"
        f.write_text("\n".join(json.dumps(r) for r in crash_records(fps=fps)), encoding="utf-8")
        out = replay(f)
    return {"fps": fps, "confirmations": out["confirmations"], "votes": out["votes"], "frames": out["frames"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--gate-only", type=float, nargs="+", metavar="FPS",
                    help="only add gate checks at these frame rates to the existing results/fps_bench.json")
    a = ap.parse_args()
    if a.gate_only:
        results = json.loads(OUT.read_text(encoding="utf-8"))
        done = {g["fps"] for g in results["gate_checks"]}
        results["gate_checks"] += [gate_check(f) for f in a.gate_only if f not in done]
        OUT.write_text(json.dumps(results, indent=2), encoding="utf-8")
        print(results["gate_checks"])
        return
    if not a.source:
        sys.exit("--source is required")
    if not Path(a.source).exists():
        sys.exit(f"video not found: {a.source}")

    configs = [("a", "current settings: yolov8n.pt, imgsz 640 (Ultralytics default)", {}),
               ("b", "yolov8n.pt, imgsz 320", {"imgsz": 320})]
    ncnn_dir, ncnn_err = export_ncnn(320)
    if ncnn_dir:
        configs.append(("c", "yolov8n NCNN export, imgsz 320", {"imgsz": 320, "model": ncnn_dir}))

    results = {"generated": datetime.now().isoformat(timespec="seconds"), "video": Path(a.source).name,
               "machine": f"{platform.platform()} · {platform.processor()}", "repeats": a.repeats,
               "configs": [], "ncnn_export_error": ncnn_err}
    for key, label, kw in configs:
        runs = [one_run(a.source, **kw) for _ in range(a.repeats)]
        for r in runs:
            print(f"({key}) {r.get('line')} · CPU perf {r.get('cpu_perf_pct')}% of base", flush=True)
        fps = [r["fps"] for r in runs if isinstance(r.get("fps"), (int, float))]
        results["configs"].append({"key": key, "label": label, "runs": runs,
                                   "median_fps": round(median(fps), 1) if fps else None})
    medians = [c["median_fps"] for c in results["configs"] if c["median_fps"]]
    if medians:
        low = min(medians)
        results["gate_checks"] = [gate_check(low)]
        print("gate at", low, "fps:", results["gate_checks"][0], flush=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
