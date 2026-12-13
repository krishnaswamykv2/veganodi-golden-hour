"""Golden Hour timeline from existing timestamps (synthetic times)."""
from conftest import OP, pole_event


def test_partial_history_leaves_missing_stages_null():
    from golden_hour import timeline
    gh = timeline(1000.0, 1030.0, [{"status": "pending_ambulance_accept", "at": 1040.0},
                                   {"status": "ambulance_accepted", "at": 1050.0}], now=1300.0)
    st = {s["key"]: s for s in gh["stages"]}
    assert st["crash"]["t_plus_s"] == 0 and st["confirmed"]["t_plus_s"] == 30
    assert st["dispatched"]["t_plus_s"] == 40
    assert st["at_scene"]["at"] is None and st["at_hospital"]["at"] is None
    assert gh["running"] and gh["elapsed_s"] == 300 and gh["left_s"] == 3300


def test_clock_stops_at_hospital_and_accepts_iso_crash_time():
    from datetime import datetime
    from golden_hour import timeline
    t0 = datetime(2026, 12, 13, 10, 0, 0)
    start = t0.timestamp()
    gh = timeline(t0.isoformat(), start + 20, [{"status": "pending_ambulance_accept", "at": start + 25},
                                               {"status": "arrived_at_scene", "at": start + 600},
                                               {"status": "arrived_at_hospital", "at": start + 1900}],
                  now=start + 9999)
    assert not gh["running"] and gh["elapsed_s"] == 1900
    assert [s["t_plus_s"] for s in gh["stages"]] == [0, 20, 25, 600, 1900]


def test_no_crash_time_means_no_clock():
    from golden_hour import timeline
    gh = timeline(None)
    assert gh["start"] is None and gh["elapsed_s"] is None and not gh["running"]


def test_desk_incident_carries_golden_hour_after_confirm(desk):
    iid = desk.mod.ingest_event("chennai", "gst-road", "CHN-T-P01", pole_event("CHN-T-P01", 1))["incident_id"]
    before = desk.get(f"/api/incidents/{iid}", headers=OP).json()["golden_hour"]
    assert before["running"] and before["stages"][1]["at"] is None
    desk.post(f"/api/incidents/{iid}/decision", json={"action": "confirm"}, headers=OP)
    after = desk.get(f"/api/incidents/{iid}", headers=OP).json()["golden_hour"]
    assert after["stages"][1]["at"] is not None and after["stages"][1]["t_plus_s"] >= 0
