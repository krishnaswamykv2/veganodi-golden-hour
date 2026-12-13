"""Homography km/h and the labelled uncalibrated fallback. Synthetic data."""
import json


def _drive(se, oid, cls, px_per_s, box_h, seconds=1.0, fps=30):
    for i in range(int(seconds * fps) + 1):
        t = i / fps
        x = 100 + px_per_s * t
        se.update(oid, t, [x - 50, 500 - box_h, x + 50, 500], cls)


def test_homography_gives_kmh(tmp_path):
    from speed_estimator import SpeedEstimator
    f = tmp_path / "cal.json"
    # pure scale: 50 px = 1 m on the ground
    f.write_text(json.dumps({"homography_matrix": [[0.02, 0, 0], [0, 0.02, 0], [0, 0, 1]]}))
    se = SpeedEstimator(str(f))
    assert se.calibrated and se.label == "km/h"
    _drive(se, 1, "car", px_per_s=500, box_h=80)          # 10 m/s
    assert abs(se.speed_kmh(1) - 36.0) < 1.0
    w = se.window(1, 1.0, 1.5)
    assert len(w) == 31 and w[-1][0] == 1.0


def test_missing_calibration_falls_back_and_is_labelled(tmp_path):
    from speed_estimator import SpeedEstimator
    se = SpeedEstimator(str(tmp_path / "none.json"))
    assert not se.calibrated and "uncalibrated" in se.label
    _drive(se, 1, "car", px_per_s=500, box_h=75)          # car 1.5 m tall -> 50 px/m -> 10 m/s
    assert abs(se.speed_kmh(1) - 36.0) < 1.0


def test_status_pairs_carry_kmh_and_label(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)                          # no camera_calibration.json here
    import core_intelligence as ci
    from collision_confidence import CollisionConfidenceEstimator
    from motion_forecast import TrackManager
    from risk_engine import StateManager
    tm, sm, cce = TrackManager(), StateManager(ledger_path=str(tmp_path / "l.csv")), CollisionConfidenceEstimator()
    monkeypatch.setattr(ci, "handle_confirmed_collision",
                        lambda *a, **k: {"incident_id": "x", "photo_path_saved": None})
    for n, (d, b, t) in enumerate(ci.demo_frames()):
        ci.process_frame(tm, sm, cce, b, d, t, {}, {}, planner=None)
        if n == 20:
            break
    pair = json.loads((tmp_path / "status.json").read_text())["pairs"][0]
    assert pair["speed_calibrated"] is False and "uncalibrated" in pair["speed_unit"]
    assert pair["speed_kmh_b"] > 20                      # the demo car, ~12 m/s
