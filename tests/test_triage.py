"""Impact Speed Triage rules (synthetic tracks, metres)."""
import json
import math

import pytest


def track(x0, y0, vx_kmh, vy_kmh, seconds=1.5, fps=30, t0=0.0):
    vx, vy = vx_kmh / 3.6, vy_kmh / 3.6
    return [(round(t0 + i / fps, 3), x0 + vx * i / fps, y0 + vy * i / fps) for i in range(int(seconds * fps) + 1)]


def test_pedestrian_hit_at_40_is_red_and_als():
    from triage import assess
    car = track(0, 0, 40, 0)
    ped = track(17, 0.5, 0, -1)          # standing almost in the car's path
    r = assess(car, ped, "car", "person", calibrated=True, cce_votes=4)
    assert r["tier"] == "RED" and r["ambulance"] == "ALS"
    assert 35 <= r["closing_speed_kmh"] <= 41
    assert "not a medical diagnosis" in r["disclaimer"]


def test_car_car_side_35_is_amber():
    from triage import assess
    a = track(0, 0, 35, 0)
    b = track(15, -14.6, 0, 35)          # crossing at 90 degrees
    r = assess(a, b, "car", "car", calibrated=True, cce_votes=5)
    assert r["impact_type"] == "side" and r["tier"] == "AMBER" and r["ambulance"] == "BLS"


def test_rear_end_15_is_green():
    from triage import assess
    a = track(0, 0, 45, 0)
    b = track(10, 0, 30, 0)              # same direction, closing at 15 km/h
    r = assess(a, b, "car", "car", calibrated=True, cce_votes=4)
    assert r["impact_type"] == "rear-end" and r["tier"] == "GREEN"
    assert abs(r["closing_speed_kmh"] - 15) < 1


def test_too_few_samples_is_unknown():
    from triage import assess
    r = assess(track(0, 0, 50, 0, seconds=0.1), track(5, 0, -50, 0, seconds=0.1), "car", "car", True, 5)
    assert r["tier"] == "UNKNOWN" and r["confidence"] == 0.0


def test_uncalibrated_lowers_confidence_and_is_labelled():
    from triage import assess
    car, ped = track(0, 0, 40, 0), track(17, 0.5, 0, -1)
    cal = assess(car, ped, "car", "person", calibrated=True, cce_votes=4)
    unc = assess(car, ped, "car", "person", calibrated=False, cce_votes=4)
    assert unc["confidence"] < cal["confidence"]
    assert "uncalibrated" in unc["speed_label"] and unc["calibrated"] is False


def test_vulnerable_user_is_never_green():
    from triage import assess
    r = assess(track(0, 0, 8, 0), track(3, 0, 0, 0), "car", "person", calibrated=True, cce_votes=4)
    assert r["tier"] == "AMBER"


def test_triage_only_raises_severity():
    import scene_analysis
    from triage import severity_hint
    assert severity_hint("GREEN") is None and severity_hint("UNKNOWN") is None
    assert scene_analysis.escalate("critical", severity_hint("GREEN")) == "critical"
    assert scene_analysis.escalate("critical", severity_hint("AMBER")) == "critical"
    assert scene_analysis.escalate("moderate", severity_hint("RED")) == "critical"


def test_every_threshold_has_a_source_note():
    from triage import CONFIG_FILE
    raw = json.load(open(CONFIG_FILE, encoding="utf-8"))
    entries = {k: v for k, v in raw.items() if not k.startswith("_")}
    assert entries
    for k, v in entries.items():
        assert v.get("source"), k
        assert "value" in v, k


def test_demo_crash_gets_a_triage_tier(tmp_path, monkeypatch):
    """The --demo pedestrian hit reaches handle_confirmed_collision with a real triage result."""
    monkeypatch.chdir(tmp_path)
    import core_intelligence as ci
    from collision_confidence import CollisionConfidenceEstimator
    from motion_forecast import TrackManager
    from risk_engine import StateManager
    got = []
    monkeypatch.setattr(ci, "handle_confirmed_collision",
                        lambda *a, **k: got.append(k.get("triage")) or {"incident_id": "d", "photo_path_saved": None})
    tm, sm, cce = TrackManager(), StateManager(ledger_path=str(tmp_path / "l.csv")), CollisionConfidenceEstimator()
    latch, streak = {}, {}
    for d, b, t in ci.demo_frames():
        ci.process_frame(tm, sm, cce, b, d, t, latch, streak, planner=object())
    assert len(got) == 1
    tri = got[0]
    assert tri["tier"] == "RED" and tri["ambulance"] == "ALS" and tri["calibrated"] is False
    assert 25 <= tri["closing_speed_kmh"] <= 60


def test_threshold_sources_have_no_open_verify_marks():
    from triage import CONFIG_FILE
    assert "VERIFY" not in open(CONFIG_FILE, encoding="utf-8").read()
