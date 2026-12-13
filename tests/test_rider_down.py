"""Rider-down / pedestrian-down rules (synthetic tracks, pixel boxes, 10 fps)."""
from conftest import OP

FPS = 10


def det(oid, cls, box):
    return {"object_id": oid, "class_name": cls, "confidence": 0.9, "bbox": box,
            "center": [(box[0] + box[2]) / 2, (box[1] + box[3]) / 2]}


def run(frames):
    """frames: list of (t, [det, ...]) -> findings."""
    from rider_down import RiderDownWatcher
    w, out = RiderDownWatcher(), []
    for t, dets in frames:
        out += w.update(dets, {d["object_id"]: d["bbox"] for d in dets}, t)
    return out


UPRIGHT = [900, 400, 960, 570]          # 60 x 170
LYING = [860, 520, 1030, 580]           # 170 x 60, near the same spot


def hit_then_lie(lie_s=11.0, still=True):
    frames = []
    for i in range(20):                  # car approaches, apart from the person
        t = i / FPS
        x = 500 + 20 * i
        frames.append((t, [det(1, "person", UPRIGHT), det(2, "car", [x - 110, 450, x + 110, 570])]))
    for i in range(int(lie_s * FPS)):    # contact, then the person lies on the road
        t = 2.0 + i / FPS
        box = LYING if still else [LYING[0] + 30 * i, LYING[1], LYING[2] + 30 * i, LYING[3]]
        frames.append((t, [det(1, "person", box), det(2, "car", [800, 450, 1020, 570])]))
    return frames


def test_contact_then_lying_still_fires_once():
    out = run(hit_then_lie())
    assert len(out) == 1
    f = out[0]
    assert f["object_id"] == 1 and f["trigger"] == "vehicle_contact" and f["trigger_class"] == "car"
    assert f["still_for_s"] >= 10 and 0 < f["confidence"] <= 1


def test_not_yet_ten_seconds_does_not_fire():
    assert run(hit_then_lie(lie_s=8.0)) == []


def test_lying_but_moving_does_not_fire():
    assert run(hit_then_lie(still=False)) == []


def test_lying_without_trigger_does_not_fire():
    frames = [(i / FPS, [det(1, "person", LYING)]) for i in range(150)]
    assert run(frames) == []


def test_rider_on_own_motorcycle_is_not_a_contact():
    """Rider and motorcycle overlap from the first frame; the rider later lies still
    (e.g. resting) with no new contact and no track end -> no incident."""
    frames = []
    for i in range(150):
        t = i / FPS
        rider = UPRIGHT if i < 20 else LYING
        frames.append((t, [det(1, "person", rider), det(2, "motorcycle", [880, 480, 1000, 590])]))
    assert run(frames) == []


def test_abrupt_track_end_then_new_lying_track_fires():
    frames = []
    for i in range(20):                  # rider on a motorcycle in mid-frame
        t = i / FPS
        frames.append((t, [det(5, "motorcycle", [880, 470, 1000, 590]), det(1, "person", UPRIGHT)]))
    for i in range(115):                 # both tracks end; a new lying person appears nearby
        t = 2.0 + i / FPS
        frames.append((t, [det(9, "person", LYING)]))
    out = run(frames)
    assert len(out) == 1 and out[0]["object_id"] == 9 and out[0]["trigger"] == "abrupt_track_end"


def test_demo_person_down_joins_the_demo_crash(tmp_path, monkeypatch):
    """In --demo the pedestrian stays down; that is added to the confirmed crash, not a 2nd incident."""
    monkeypatch.chdir(tmp_path)
    import core_intelligence as ci
    from collision_confidence import CollisionConfidenceEstimator
    from motion_forecast import TrackManager
    from risk_engine import StateManager
    incidents = []
    monkeypatch.setattr(ci, "handle_confirmed_collision",
                        lambda *a, **k: incidents.append(k) or {"incident_id": "demo-1", "photo_path_saved": None})
    tm, sm, cce = TrackManager(), StateManager(ledger_path=str(tmp_path / "l.csv")), CollisionConfidenceEstimator()
    latch, streak = {}, {}
    for d, b, t in ci.demo_frames():
        ci.process_frame(tm, sm, cce, b, d, t, latch, streak, planner=object())
    assert len(incidents) == 1
    lines = (tmp_path / "scene_updates.jsonl").read_text().splitlines()
    assert any('"rider_down"' in ln and '"demo-1"' in ln for ln in lines)


def test_desk_imports_rider_down_with_its_own_confidence(desk):
    m = desk.mod
    iid = m._import_camera_incident({"incident_id": "rd-1", "incident_type": "rider_down",
                                     "collision_confidence_votes": None, "detection_confidence": 0.7,
                                     "triage": {"tier": "UNKNOWN", "confidence": 0.0},
                                     "location": {"lat": 10.76, "lon": 78.81}})
    row = desk.get(f"/api/incidents/{iid}", headers=OP).json()
    assert row["max_conf"] == 0.7 and "Person down" in row["notes"]
    assert row["triage"]["tier"] == "UNKNOWN"


def test_server_merges_late_rider_down_raise_only(tmp_path, monkeypatch):
    import json
    monkeypatch.chdir(tmp_path)
    import server
    (tmp_path / "scene_updates.jsonl").write_text(json.dumps({"incident_id": "a", "rider_down": {"object_id": 1}}) + "\n")
    incs = server._apply_scene_updates([{"incident_id": "a", "severity": "moderate"},
                                        {"incident_id": "b", "severity": "critical"}])
    assert incs[0]["scene"]["people"]["down"] == 1 and incs[0]["severity"] == "severe"
    assert incs[0]["rider_down"] == {"object_id": 1} and incs[1]["severity"] == "critical"
