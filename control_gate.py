"""
Veganodi Control Station gate.

The Control Station is the single authority between the AI pipeline and the
5 portals (Command Center, Police, Ambulance, Hospital, Citizen).

Rules:
  1. FIRST COMMAND needs permission: a newly confirmed incident is HELD
     (stage "pending_release"). No portal sees it, and no ambulance is assigned,
     until the Control Station releases it (or rejects it as a false alarm).
  2. After release, responders act on their own: every workflow step (driver
     accepts, en route, hospital accepts, ...) happens immediately and is
     SHARED with the Control Station as an update. No approval per step.
  3. (Legacy) step requests / auto_approve are kept so old data still loads.

State is kept in control_gate.json (atomic writes, thread-locked) so it
survives a server restart within a session and can be inspected by hand.
"""

import json
import os
import threading
import time
import uuid

GATE_FILE = "control_gate.json"

STAGE_PENDING = "pending_release"
STAGE_RELEASED = "released"
STAGE_REJECTED = "rejected"

_lock = threading.RLock()


MAX_UPDATES = 300

# Steps the Control Station should be alerted about (sound + toast on the desk).
IMPORTANT_STEPS = {"ambulance_accepted", "arrived_at_scene", "en_route_to_hospital",
                   "hospital_accepted", "arrived_at_hospital"}


def _empty():
    return {"incidents": {}, "step_requests": {}, "auto_approve": False, "updates": []}


def load_gate():
    with _lock:
        if not os.path.exists(GATE_FILE):
            return _empty()
        try:
            with open(GATE_FILE, "r") as f:
                data = json.load(f)
            base = _empty()
            base.update(data)
            return base
        except (json.JSONDecodeError, OSError):
            return _empty()


def save_gate(gate):
    with _lock:
        tmp = GATE_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(gate, f, indent=2)
        os.replace(tmp, GATE_FILE)


def reset_gate():
    with _lock:
        save_gate(_empty())


def register_incidents(incidents):
    """Puts any incident not yet known to the gate into the hold queue.
    With auto_approve on, it is released immediately (demo fallback)."""
    with _lock:
        gate = load_gate()
        changed = False
        for inc in incidents:
            iid = inc.get("incident_id")
            if not iid or iid in gate["incidents"]:
                continue
            auto = gate.get("auto_approve", False)
            gate["incidents"][iid] = {
                "incident_id": iid,
                "stage": STAGE_RELEASED if auto else STAGE_PENDING,
                "received_at": time.time(),
                "decided_at": time.time() if auto else None,
                "decided_by": "auto_approve" if auto else None,
                "note": None,
            }
            changed = True
        if changed:
            save_gate(gate)
        return gate


def released_ids(gate=None):
    gate = gate or load_gate()
    return {iid for iid, r in gate["incidents"].items() if r["stage"] == STAGE_RELEASED}


def filter_released(incidents):
    gate = register_incidents(incidents)
    ok = released_ids(gate)
    return [i for i in incidents if i.get("incident_id") in ok]


def decide_incident(incident_id, approve, operator="control_station", note=None):
    with _lock:
        gate = load_gate()
        rec = gate["incidents"].get(incident_id)
        if rec is None:
            return None, "not_found"
        if rec["stage"] != STAGE_PENDING:
            return rec, "already_decided"
        rec["stage"] = STAGE_RELEASED if approve else STAGE_REJECTED
        rec["decided_at"] = time.time()
        rec["decided_by"] = operator
        rec["note"] = note
        save_gate(gate)
        return rec, "ok"


def request_step(incident_id, new_status, requested_by):
    """A portal asks to move an incident. Returns the request record.
    With auto_approve on, the request is born approved."""
    with _lock:
        gate = load_gate()
        for r in gate["step_requests"].values():
            if (r["incident_id"] == incident_id and r["new_status"] == new_status
                    and r["state"] == "pending"):
                return r, "duplicate"
        auto = gate.get("auto_approve", False)
        rid = uuid.uuid4().hex[:10]
        req = {
            "request_id": rid,
            "incident_id": incident_id,
            "new_status": new_status,
            "requested_by": requested_by,
            "requested_at": time.time(),
            "state": "approved" if auto else "pending",
            "decided_at": time.time() if auto else None,
            "decided_by": "auto_approve" if auto else None,
            "note": None,
        }
        gate["step_requests"][rid] = req
        save_gate(gate)
        return req, "ok"


def decide_step(request_id, approve, operator="control_station", note=None):
    with _lock:
        gate = load_gate()
        req = gate["step_requests"].get(request_id)
        if req is None:
            return None, "not_found"
        if req["state"] != "pending":
            return req, "already_decided"
        req["state"] = "approved" if approve else "denied"
        req["decided_at"] = time.time()
        req["decided_by"] = operator
        req["note"] = note
        save_gate(gate)
        return req, "ok"


def pending_steps_for(incident_id, gate=None):
    gate = gate or load_gate()
    return [r for r in gate["step_requests"].values()
            if r["incident_id"] == incident_id and r["state"] == "pending"]


def record_update(incident_id, from_status, new_status, by, label=None, important=None):
    """A responder moved an incident. Shared with the Control Station, not approved by it."""
    with _lock:
        gate = load_gate()
        gate.setdefault("updates", [])
        upd = {
            "update_id": uuid.uuid4().hex[:10],
            "incident_id": incident_id,
            "from_status": from_status,
            "new_status": new_status,
            "by": by,
            "at": time.time(),
            "important": (new_status in IMPORTANT_STEPS) if important is None else important,
            "label": label,
        }
        gate["updates"].append(upd)
        gate["updates"] = gate["updates"][-MAX_UPDATES:]
        save_gate(gate)
        return upd


def recent_updates(limit=30, gate=None):
    gate = gate or load_gate()
    return list(reversed(gate.get("updates", [])[-limit:]))


def set_auto_approve(enabled):
    with _lock:
        gate = load_gate()
        gate["auto_approve"] = bool(enabled)
        save_gate(gate)
        return gate["auto_approve"]
