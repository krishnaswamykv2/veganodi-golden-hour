from conftest import OP, pole_event


def test_stage_to_sign_mapping():
    from pole_signs import scene_sign, upstream_sign, upstream_id
    assert scene_sign("ack", "dispatched") == "ACCIDENT AHEAD - SLOW DOWN"
    assert scene_sign("ack", "onscene") == "RESPONDERS ON SCENE - KEEP LEFT"
    assert scene_sign("ack", "transporting") == "AMBULANCE LEAVING - GIVE WAY"
    assert scene_sign("clear", "resolved") == "" and scene_sign("clear", None) == ""
    assert upstream_sign("ack", "onscene") == "ACCIDENT AHEAD - SLOW DOWN"
    assert upstream_sign("clear", None) == ""
    assert upstream_id(["CHN-T-P01"]) == "CHN-T-P01-UP"


def test_confirm_lights_scene_and_upstream_resolve_clears(desk):
    iid = desk.mod.ingest_event("chennai", "gst-road", "CHN-T-P01", pole_event("CHN-T-P01", 1))["incident_id"]
    desk.post(f"/api/incidents/{iid}/decision", json={"action": "confirm"}, headers=OP)
    inc = desk.get(f"/api/incidents/{iid}", headers=OP).json()
    assert inc["sign_text"] == "ACCIDENT AHEAD - SLOW DOWN"
    assert inc["upstream_sign"] == "ACCIDENT AHEAD - SLOW DOWN" and inc["upstream_pole"] == "CHN-T-P01-UP"
    desk.post(f"/api/incidents/{iid}/decision", json={"action": "resolve"}, headers=OP)
    inc = desk.get(f"/api/incidents/{iid}", headers=OP).json()
    assert inc["sign_text"] == "" and inc["upstream_sign"] == ""
