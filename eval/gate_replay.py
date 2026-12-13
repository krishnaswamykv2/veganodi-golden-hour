"""Replay a detections JSONL (perception.py --out format) through the real collision
gate offline (same path as tests/test_smoke.py) and count confirmed crashes.
Nothing is dispatched: handle_confirmed_collision is replaced by a counter."""
import os
import tempfile

from eval.common import read_jsonl


def replay(jsonl_path):
    """-> {"confirmations": int, "votes": [..], "duration_s": float, "frames": int}"""
    import core_intelligence as ci
    from collision_confidence import CollisionConfidenceEstimator
    from frame_grouping import FrameGrouper, frame_inputs
    from motion_forecast import TrackManager
    from risk_engine import StateManager

    records = read_jsonl(jsonl_path)
    confirmed = []
    real = ci.handle_confirmed_collision
    ci.handle_confirmed_collision = lambda *a, **k: confirmed.append(a[4]) or {"incident_id": "eval", "photo_path_saved": None}
    cwd = os.getcwd()
    with tempfile.TemporaryDirectory() as tmp:
        os.chdir(tmp)
        try:
            tm, cce = TrackManager(), CollisionConfidenceEstimator()
            sm = StateManager(ledger_path=os.path.join(tmp, "ledger.csv"))
            g, latch, streak = FrameGrouper(), {}, {}
            frames = [f for f in (g.add(r) for r in records) if f]
            last = g.flush()
            if last:
                frames.append(last)
            for fr in frames:
                dets, bl, ts = frame_inputs(fr)
                ci.process_frame(tm, sm, cce, bl, dets, ts, latch, streak, planner=object())
        finally:
            os.chdir(cwd)
            ci.handle_confirmed_collision = real
    ts = [r["timestamp"] for r in records if isinstance(r.get("timestamp"), (int, float))]
    return {"confirmations": len(confirmed), "votes": confirmed,
            "duration_s": (max(ts) - min(ts)) if ts else 0.0, "frames": len(frames)}
