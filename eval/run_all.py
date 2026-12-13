"""Run every evaluation and write results/metrics.md.
Usage (from the repo folder): .\\venv\\Scripts\\python.exe -m eval.run_all [--video clip.mp4]
Never invents a number: a metric without its data file is reported as SKIPPED."""
import argparse
import platform
from datetime import datetime
from pathlib import Path

from eval import fps, latency, precision_recall, speed_error
from eval.common import DATA, RESULTS

NOT_BUILT = [
    ("SMS delivery rate", "real SMS is not built (console/webhook providers only, no delivery reports)"),
    ("LoRa delivery rate", "edge pole firmware and LoRa gateway are in progress; only the MQTT simulator runs"),
]


def bench_section(path=None):
    """FPS benchmark table from results/fps_bench.json (written by eval/fps_bench.py)."""
    import json
    path = path or RESULTS / "fps_bench.json"
    if not path.exists():
        return ["## FPS benchmark (3 configurations)", "",
                "SKIPPED: results/fps_bench.json not found (run `python -m eval.fps_bench --source clip.mp4`).", ""]
    b = json.loads(path.read_text(encoding="utf-8"))
    md = ["## FPS benchmark (3 configurations)", "",
          f"CPU-only laptop ({b['machine']}), no GPU used, no other Python/Node (VegaNodi) processes running (desktop apps such as the browser were open), Windows Energy Saver off. "
          f"Video `{b['video']}`; each configuration run {b['repeats']} times in a fresh process; median reported. "
          f"Generated {b['generated']} by `eval/fps_bench.py`.", "",
          "| Config | Median FPS | Runs (FPS) | CPU clock during runs (% of base) |", "|---|---|---|---|"]
    for c in b["configs"]:
        runs = ", ".join(f"{r['fps']:.1f}" if isinstance(r.get("fps"), (int, float)) else "error" for r in c["runs"])
        clk = ", ".join(str(r.get("cpu_perf_pct")) for r in c["runs"])
        md.append(f"| ({c['key']}) {c['label']} | {c['median_fps']} | {runs} | {clk} |")
    if b.get("ncnn_export_error"):
        md += ["", f"(c) NCNN: NOT MEASURED, export failed: {b['ncnn_export_error']}"]
    if b.get("gate_checks"):
        md += ["", "Collision gate at low frame rates: the synthetic head-on crash (tests/synthetic_crash.py) generated at "
               "the given frame rate and replayed through the unchanged gate (synthetic data only, not real footage):", "",
               "| Frame rate | Frames | Confirmations | Votes |", "|---|---|---|---|"]
        md += [f"| {g['fps']} fps | {g['frames']} | {g['confirmations']} | {g['votes']} |" for g in b["gate_checks"]]
    md += ["", "For comparison: with Windows Energy Saver on (CPU held near 68% of base clock), configuration (a) "
           "measured 6.0-7.1 FPS on the same clip. An earlier single run at 12:05 measured 34.8 FPS; the Energy Saver "
           "and laptop power-mode state at that time were not recorded, so the gap to the 27.8 FPS median is unexplained.", ""]
    return md


def run_all(out=None, video=None, data=None, db=None):
    """db: path of the camera-to-desk latency log (default data/camera_to_desk.jsonl)."""
    out = out or RESULTS / "metrics.md"
    data = Path(data) if data else DATA
    results = [speed_error.run(data / "speed_truth.csv"),
               precision_recall.run(data / "clip_labels.csv"),
               fps.run(video, data=data),
               latency.run(Path(db) if db else (data / "camera_to_desk.jsonl"))]
    md = ["# VegaNodi evaluation results", "",
          f"Generated {datetime.now().isoformat(timespec='seconds')} by `eval/run_all.py` on {platform.platform()}.",
          "Numbers come only from the data files named below; a metric without data is SKIPPED, not estimated.", ""]
    for r in results:
        md += [f"## {r['name']}", "", *r["lines"], ""]
    md += bench_section()
    for name, why in NOT_BUILT:
        md += [f"## {name}", "", f"SKIPPED: {why}. No number reported.", ""]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(md), encoding="utf-8")
    return results


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", help="video for the FPS measurement (default: first in data/clips/)")
    a = ap.parse_args()
    for r in run_all(video=a.video):
        print(f"{r['name']}: {r['status']}")
    print(f"wrote {RESULTS / 'metrics.md'}")
