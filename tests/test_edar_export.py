import json

from conftest import OP, pole_event


def _keys(o):
    if isinstance(o, dict):
        for k, v in o.items():
            yield k
            yield from _keys(v)
    elif isinstance(o, list):
        for v in o:
            yield from _keys(v)


def test_edar_draft_is_labelled_and_has_no_personal_data(desk):
    iid = desk.mod.ingest_event("chennai", "gst-road", "CHN-T-P01", pole_event("CHN-T-P01", 1))["incident_id"]
    desk.post(f"/api/incidents/{iid}/decision", json={"action": "confirm"}, headers=OP)
    r = desk.get(f"/api/incidents/{iid}/edar-draft", headers=OP)
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    d = r.json()
    assert d["_status"] == "format-ready draft, not submitted to any government system"
    assert d["triage"]["tier"] in ("RED", "AMBER", "GREEN", "UNKNOWN")
    assert d["desk_incident_id"] == iid and d["times_utc"]["confirmed"]
    keys = set(_keys(d))
    assert not any("phone" in k or "plate" in k for k in keys)
    assert "+91" not in json.dumps(d)


def test_edar_draft_needs_operator_key(desk):
    iid = desk.mod.ingest_event("chennai", "gst-road", "CHN-T-P01", pole_event("CHN-T-P01", 1))["incident_id"]
    assert desk.get(f"/api/incidents/{iid}/edar-draft").status_code in (401, 403)
