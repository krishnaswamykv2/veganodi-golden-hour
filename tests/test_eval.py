"""eval/ never invents numbers: missing data -> SKIPPED; real data -> real counts."""
import json


def test_missing_data_is_skipped(tmp_path):
    from eval.run_all import run_all
    out = tmp_path / "metrics.md"
    res = run_all(out=out, data=tmp_path / "nodata", db=tmp_path / "none.db")
    assert all(r["status"] == "skipped" for r in res)
    text = out.read_text(encoding="utf-8")
    assert text.count("SKIPPED") >= 6


def test_precision_recall_on_synthetic_crash(tmp_path):
    from eval import precision_recall
    from synthetic_crash import crash_records
    det = tmp_path / "crash.jsonl"
    det.write_text("\n".join(json.dumps(r) for r in crash_records()), encoding="utf-8")
    labels = tmp_path / "clip_labels.csv"
    labels.write_text("clip,detections_jsonl,crash\nsynthetic,crash.jsonl,1\n", encoding="utf-8")
    r = precision_recall.run(labels)
    assert r["status"] == "ok" and "TP 1" in r["lines"][0]


def test_desk_logs_latency_with_run_mode(desk):
    import time
    from eval import latency
    from pathlib import Path
    now = time.time()
    desk.mod._import_camera_incident({"incident_id": "lat-1", "crash_at": now - 2.0, "run_mode": "demo",
                                      "location": {"lat": 10.7, "lon": 78.8}})
    log = Path(desk.mod.CFG["LATENCY_LOG"])
    r = latency.run(log)
    assert r["status"] == "ok" and "| demo | n 1" in "\n".join(r["lines"])
    inc = desk.get("/api/incidents", headers={"X-Operator-Key": "circuit-solvers"}).json()[0]
    assert inc["run_mode"] == "demo"


def test_fps_bench_section_skips_or_reports(tmp_path):
    from eval.run_all import bench_section
    assert "SKIPPED" in "\n".join(bench_section(tmp_path / "missing.json"))
    f = tmp_path / "b.json"
    f.write_text(json.dumps({"generated": "t", "video": "v.mp4", "machine": "m", "repeats": 3, "ncnn_export_error": None,
                             "configs": [{"key": "a", "label": "x", "median_fps": 20.0,
                                          "runs": [{"fps": 19.0, "cpu_perf_pct": 170}, {"fps": 20.0, "cpu_perf_pct": 170},
                                                   {"fps": 21.0, "cpu_perf_pct": 170}]}],
                             "gate_checks": [{"fps": 20.0, "frames": 80, "confirmations": 1, "votes": [4]}]}), encoding="utf-8")
    text = "\n".join(bench_section(f))
    assert "| (a) x | 20.0 |" in text and "| 20.0 fps | 80 | 1 | [4] |" in text


def test_gate_confirms_synthetic_crash_at_low_frame_rate():
    from eval.fps_bench import gate_check
    assert gate_check(6.0)["confirmations"] == 1
