"""Smoke tests for the camera path fix, desk ingest/dedupe/merge, confirm flow and masking.
All data here is synthetic (simulated)."""
import json

from conftest import INGEST, OP, pole_event


# ---------------------------------------------------------------- camera pipeline

def test_frame_grouper_groups_lines_by_frame_id():
    from frame_grouping import FrameGrouper, frame_inputs
    g = FrameGrouper()
    lines = [{"frame_id": 1, "object_id": 1, "bbox": [0, 0, 1, 1], "timestamp": 0.0},
             {"frame_id": 1, "object_id": 2, "bbox": [2, 2, 3, 3], "timestamp": 0.0},
             {"frame_id": 2, "object_id": 1, "bbox": [0, 0, 1, 1], "timestamp": 0.033}]
    assert g.add(lines[0]) is None
    assert g.add(lines[1]) is None
    frame1 = g.add(lines[2])
    assert [r["object_id"] for r in frame1] == [1, 2]
    dets, bbox_lookup, ts = frame_inputs(frame1)
    assert set(bbox_lookup) == {1, 2} and ts == 0.0
    assert [r["frame_id"] for r in g.flush()] == [2]
    assert g.flush() is None


def test_video_timestamps_follow_the_video_clock():
    from perception import video_timestamp
    assert video_timestamp(1, 30.0) == 0.0
    assert video_timestamp(31, 30.0) == 1.0
    assert video_timestamp(226, 25.0) == 9.0


def test_grouped_synthetic_crash_reaches_consensus(tmp_path, monkeypatch):
    """Whole frames + measured speeds: the gate must confirm a clear synthetic crash (>= 4/5)."""
    monkeypatch.chdir(tmp_path)                       # process_frame writes status.json here
    import core_intelligence as ci
    from collision_confidence import CollisionConfidenceEstimator
    from frame_grouping import FrameGrouper, frame_inputs
    from motion_forecast import TrackManager
    from risk_engine import StateManager
    from synthetic_crash import crash_records

    tm, sm, cce = TrackManager(), StateManager(ledger_path=str(tmp_path / "ledger.csv")), CollisionConfidenceEstimator()
    votes_seen = []
    real_eval = cce.evaluate

    def spy(*a, **k):
        out = real_eval(*a, **k)
        votes_seen.append(out[1])
        return out
    cce.evaluate = spy
    g, latch, streak = FrameGrouper(), {}, {}
    frames = [f for f in (g.add(r) for r in crash_records()) if f] + [g.flush()]
    for fr in frames:
        dets, bl, ts = frame_inputs(fr)
        ci.process_frame(tm, sm, cce, bl, dets, ts, latch, streak, planner=None)
    assert votes_seen, "gate was never evaluated (frame grouping broken)"
    assert max(votes_seen) >= 4


# ---------------------------------------------------------------- desk ingest

def test_desk_ingest_creates_incident(desk):
    r = desk.post("/api/ingest/chennai/gst-road/CHN-T-P01/evt", json=pole_event("CHN-T-P01", 1), headers=INGEST)
    assert r.status_code == 200
    incs = desk.get("/api/incidents", headers=OP).json()
    assert len(incs) == 1 and incs[0]["type"] == "crash" and incs[0]["status"] == "pending"
    assert desk.post("/api/ingest/chennai/gst-road/CHN-T-P01/evt", json=pole_event("CHN-T-P01", 2),
                     headers={"X-Ingest-Key": "wrong"}).status_code == 401


def test_desk_drops_duplicate_lora_packets_and_merges_poles(desk):
    m = desk.mod
    assert m.ingest_event("chennai", "gst-road", "CHN-T-P01", pole_event("CHN-T-P01", 7))["result"] == "new_incident"
    assert m.ingest_event("chennai", "gst-road", "CHN-T-P01", pole_event("CHN-T-P01", 7))["result"] == "duplicate"
    # a second pole 100 m away reports the same crash -> merged into one incident
    out = m.ingest_event("chennai", "gst-road", "CHN-T-P02", pole_event("CHN-T-P02", 1, lat=12.9509))
    assert out["result"] == "merged"
    incs = desk.get("/api/incidents", headers=OP).json()
    assert len(incs) == 1 and incs[0]["event_count"] == 2
    assert json.loads(incs[0]["device_ids"]) == ["CHN-T-P01", "CHN-T-P02"]


def test_confirm_flow_sends_alerts_and_masks_numbers(desk):
    iid = desk.mod.ingest_event("chennai", "gst-road", "CHN-T-P01", pole_event("CHN-T-P01", 1))["incident_id"]
    r = desk.post(f"/api/incidents/{iid}/decision", json={"action": "confirm", "operator": "test"}, headers=OP)
    assert r.status_code == 200 and r.json()["status"] == "confirmed"
    # responder server is offline: the confirm still stands, the portal error is reported
    assert r.json()["portal"]["ok"] is False
    detail = desk.get(f"/api/incidents/{iid}", headers=OP).json()
    assert detail["status"] == "confirmed"
    assert {n["role"] for n in detail["notifications"]} >= {"ambulance", "police"}
    for n in detail["notifications"]:
        assert n["phone"].startswith("********") and len(n["phone"]) == 12
    # cannot confirm twice
    assert desk.post(f"/api/incidents/{iid}/decision", json={"action": "confirm"}, headers=OP).status_code == 409


def test_camera_import_uses_real_consensus_confidence(desk):
    m = desk.mod
    iid = m._import_camera_incident({"incident_id": "cam-1", "collision_confidence_votes": 5,
                                     "location": {"lat": 10.76, "lon": 78.81}})
    old = m._import_camera_incident({"incident_id": "cam-2", "location": {"lat": 10.76, "lon": 78.81}})
    rows = {i["id"]: i for i in desk.get("/api/incidents", headers=OP).json()}
    assert rows[iid]["max_conf"] == 1.0 and rows[iid]["source"] == "camera"
    assert rows[old]["max_conf"] == 0.8          # old log entries without the field
    assert m._import_camera_incident({"incident_id": "cam-1"}) is None   # imported once only


# ---------------------------------------------------------------- masking

def test_mask_phone():
    from masking import mask_phone
    assert mask_phone("+91-90000-00009") == "********0009"
    assert mask_phone("90000 00009") == "********0009"
    assert mask_phone("") == "" and mask_phone(None) is None
    assert mask_phone("123") == "***"


def test_sos_callback_masked_on_screen_but_dialable(desk):
    view = desk.mod._desk_view({"scene": None, "sos_info": json.dumps({"kind": "accident", "callback": "+91-90000-00009"})})
    assert view["sos"]["callback"] == "********0009"
    assert view["sos"]["callback_dial"] == "+91-90000-00009"


def test_one_crash_gives_one_incident(tmp_path, monkeypatch):
    """The confirmed pair must not be re-confirmed on every following frame."""
    monkeypatch.chdir(tmp_path)
    import core_intelligence as ci
    from collision_confidence import CollisionConfidenceEstimator
    from frame_grouping import FrameGrouper, frame_inputs
    from motion_forecast import TrackManager
    from risk_engine import StateManager
    from synthetic_crash import crash_records

    confirmed = []
    monkeypatch.setattr(ci, "handle_confirmed_collision",
                        lambda *a, **k: confirmed.append(a[4]) or {"incident_id": "t", "photo_path_saved": None})
    tm, sm, cce = TrackManager(), StateManager(ledger_path=str(tmp_path / "ledger.csv")), CollisionConfidenceEstimator()
    g, latch, streak = FrameGrouper(), {}, {}
    frames = [f for f in (g.add(r) for r in crash_records()) if f] + [g.flush()]
    for fr in frames:
        dets, bl, ts = frame_inputs(fr)
        ci.process_frame(tm, sm, cce, bl, dets, ts, latch, streak, planner=object())
    assert len(confirmed) == 1 and confirmed[0] >= 4


def test_demo_scenario_confirms_through_gate(tmp_path, monkeypatch):
    """--demo must produce a real confirmed crash via the consensus gate (no Force collision)."""
    monkeypatch.chdir(tmp_path)
    import core_intelligence as ci
    from collision_confidence import CollisionConfidenceEstimator
    from motion_forecast import TrackManager
    from risk_engine import StateManager

    confirmed, votes_seen = [], []
    monkeypatch.setattr(ci, "handle_confirmed_collision",
                        lambda *a, **k: confirmed.append(a[4]) or {"incident_id": "d", "photo_path_saved": None})
    tm, sm, cce = TrackManager(), StateManager(ledger_path=str(tmp_path / "l.csv")), CollisionConfidenceEstimator()
    real_eval = cce.evaluate
    cce.evaluate = lambda *a, **k: (lambda o: votes_seen.append(o[1]) or o)(real_eval(*a, **k))
    latch, streak = {}, {}
    for dets, bl, ts in ci.demo_frames():
        ci.process_frame(tm, sm, cce, bl, dets, ts, latch, streak, planner=object())
    assert max(votes_seen) >= 4
    assert len(confirmed) == 1 and confirmed[0] >= 4
