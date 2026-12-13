

import csv
import json
import os
import time
from typing import Optional, Dict, Any, List

import threading
from fastapi import FastAPI, HTTPException, Body, Depends, Header, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

import ambulance_fleet
import control_gate
import golden_hour
import scene_analysis
import hospital_capacity
import police_cases
import response_planner
from core_intelligence import handle_confirmed_collision, ResponsePlanner, log_activity

app = FastAPI(title="VegaNodi Emergency Intelligence API", version="2.1")


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class AdvanceStatusRequest(BaseModel):
    incident_id: str
    new_status: str
    requested_by: Optional[str] = "portal"


class ControlDecision(BaseModel):
    operator: Optional[str] = "control_station"
    note: Optional[str] = None
    desk_ref: Optional[int] = None


class AutoApproveRequest(BaseModel):
    enabled: bool


class ExternalIncident(BaseModel):
    """An incident already confirmed by the Control Station operator (e.g. from roadside poles)."""
    source: str = "control_station"
    source_ref: str
    type: str = "crash"
    lat: float
    lon: float
    city: Optional[str] = None
    zone: Optional[str] = None
    conf: Optional[float] = None
    device_ids: Optional[List[str]] = None
    operator: Optional[str] = "control_station"
    notes: Optional[str] = None
    alerts_sent: Optional[List[str]] = None
    scene: Optional[Dict[str, Any]] = None
    scene_private: Optional[Dict[str, Any]] = None
    sos: Optional[Dict[str, Any]] = None


class SceneUpdate(BaseModel):
    scene: Optional[Dict[str, Any]] = None
    scene_private: Optional[Dict[str, Any]] = None


# Number plates are police-only: never in /api/incidents, only here with this key.
POLICE_KEY = os.getenv("POLICE_KEY", "police-demo")


class CloseRequest(BaseModel):
    reason: str = "resolved"          # resolved | cancelled
    operator: Optional[str] = "control_station"
    note: Optional[str] = None


# The Control Station desk (for one-button reset and the shared public map)
DESK_URL = os.getenv("DESK_URL", "http://localhost:8100").rstrip("/")


def _desk_call(method, path, body=None, timeout=5):
    import urllib.request
    req = urllib.request.Request(DESK_URL + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", "X-Control-Key": os.getenv("CONTROL_KEY", "circuit-solvers")})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"null")


# Only the Control Station may approve, release or reject. It sends this key in
# the X-Control-Key header. Set CONTROL_KEY to the same value on both servers.
CONTROL_KEY = os.getenv("CONTROL_KEY", "circuit-solvers")


def require_control(x_control_key: Optional[str] = Header(None)):
    if x_control_key != CONTROL_KEY:
        raise HTTPException(status_code=401, detail="Control Station key required")


class ForceCollisionRequest(BaseModel):
    class_a: Optional[str] = "person"
    class_b: Optional[str] = "car"
    speed: Optional[float] = 220.0


def reset_demo_state():
    """Resets all demo state files so each server run starts fresh."""
  
    try:
        with open("incidents_log.jsonl", "w") as f:
            f.write("")
    except Exception:
        pass

  
    try:
        ambulance_fleet.save_state({})
    except Exception:
        pass

    try:
        control_gate.reset_gate()
    except Exception:
        pass
    for f in ("hospital_capacity.json", "scene_updates.jsonl", "police_cases.json", "sos_requests.json"):
        try:
            os.remove(f)
        except OSError:
            pass

   
    try:
        with open("status.json", "w") as f:
            json.dump({"pairs": [], "timestamp": time.time()}, f)
    except Exception:
        pass

    if os.path.exists("incident_evidence"):
        for fname in os.listdir("incident_evidence"):
            try:
                os.remove(os.path.join("incident_evidence", fname))
            except Exception:
                pass
    return {"status": "reset_complete", "timestamp": time.time()}


@app.on_event("startup")
def startup_event():
    reset_demo_state()


@app.get("/api/health")
def health_check():
    return {"status": "online", "timestamp": time.time()}


@app.post("/api/reset-demo")
def api_reset_demo():
    """One reset for the whole demo: clears this server AND the Control Station desk."""
    out = reset_demo_state()
    try:
        out["control_station"] = _desk_call("POST", "/api/admin/reset", {})
    except Exception as e:
        out["control_station"] = {"error": f"desk not reset ({e})"}
    return out


# ------------------------------------------------------------------ citizen SOS
SOS_KINDS = {"accident", "medical", "danger", "fire"}
_sos_rate = {}
_sos_lock = threading.Lock()


class SOSRequest(BaseModel):
    kind: str = "accident"
    lat: float
    lon: float
    accuracy_m: Optional[float] = None
    note: Optional[str] = None
    callback: Optional[str] = None
    photo: Optional[str] = None        # data URL or base64 JPEG/PNG


def _sos_store():
    try:
        with open("sos_requests.json") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


@app.post("/api/sos")
def citizen_sos(req: SOSRequest, request: Request):
    """Citizen SOS from the Citizen portal. Goes into the Control Station queue as an incident;
    the operator still confirms it (filters pranks). Max 1 per minute / 5 per hour per device."""
    import base64, secrets, re as _re
    if req.kind not in SOS_KINDS:
        raise HTTPException(status_code=400, detail="kind must be accident, medical, danger or fire")
    if not (-90 <= req.lat <= 90 and -180 <= req.lon <= 180):
        raise HTTPException(status_code=400, detail="invalid location")
    ip = request.client.host if request.client else "?"
    now = time.time()
    with _sos_lock:
        hist = [t for t in _sos_rate.get(ip, []) if now - t < 3600]
        if hist and now - hist[-1] < 60:
            raise HTTPException(status_code=429, detail="SOS already sent. Wait a minute, or call 112.")
        if len(hist) >= 5:
            raise HTTPException(status_code=429, detail="Too many SOS from this device. Please call 112.")
        hist.append(now)
        _sos_rate[ip] = hist
    photo = None
    if req.photo:
        b64 = req.photo.split(",", 1)[1] if req.photo.startswith("data:") else req.photo
        try:
            photo = base64.b64decode(b64, validate=False)
        except Exception:
            photo = None
        if photo and not (photo.startswith(b"\xff\xd8\xff") or photo.startswith(b"\x89PNG")):
            photo = None
        if photo and len(photo) > 4 * 1024 * 1024:
            photo = None
    callback = _re.sub(r"[^0-9+ ]", "", req.callback or "")[:20] or None
    token = secrets.token_urlsafe(9)
    body = {"token": token, "kind": req.kind, "lat": req.lat, "lon": req.lon, "accuracy_m": req.accuracy_m,
            "note": (req.note or "").strip()[:280] or None, "callback": callback,
            "photo_b64": base64.b64encode(photo).decode() if photo else None}
    try:
        out = _desk_call("POST", "/api/sos/ingest", body, timeout=20)
    except Exception as e:
        raise HTTPException(status_code=503, detail="Control room not reachable. Please call 112 now.")
    store = _sos_store()
    store[token] = {"desk_id": out.get("incident_id"), "kind": req.kind, "at": now}
    with open("sos_requests.json", "w") as f:
        json.dump(store, f)
    log_activity("sos", f"Citizen SOS ({req.kind}) received by Control Station as desk #{out.get('incident_id')}")
    return {"sos_id": token, "status": "received"}


@app.get("/api/sos/{sos_id}")
def citizen_sos_status(sos_id: str):
    rec = _sos_store().get(sos_id)
    if not rec:
        raise HTTPException(status_code=404, detail="Unknown SOS")
    try:
        st = _desk_call("GET", f"/api/sos/{rec['desk_id']}/status")
    except Exception:
        return {"status": "received", "message": "Your SOS is with the control room."}
    return st


@app.get("/api/public-incidents")
def public_incidents_proxy():
    """The one public incident map lives on the Control Station; the Citizen portal reads it from here."""
    try:
        return {"ok": True, "incidents": _desk_call("GET", "/api/public/incidents?hours=24")}
    except Exception:
        return {"ok": False, "incidents": []}


from calibration_utils import load_calibration

@app.get("/api/system-telemetry")
def get_system_telemetry():
    matrix, calib_meta = load_calibration()
    is_calibrated = matrix is not None
    return {
        "camera_node": {
            "id": "CAM-NIT-TRICHY-04",
            "location": "NIT Trichy Main Junction",
            "status": "Online",
            "calibration": "Calibrated (Homography Matrix Active)" if is_calibrated else "Uncalibrated (Pixel Estimates)",
            "unit": "meters" if is_calibrated else "pixels",
            "fps": 30.0,
            "resolution": "1920x1080",
            "latency_ms": 14.2
        },
        "perception_engine": {
            "model": "YOLOv8n + ByteTrack",
            "status": "Active",
            "conf_thresh": 0.35
        },
        "risk_engine": {
            "mode": "Fuzzy Triangular Sugeno",
            "status": "Active (Homography Ground-Plane)" if is_calibrated else "Active (Pixel Projection)",
            "ttc_horizon_s": 4.0
        },
        "traffic_signal_system": {
            "status": "Priority Override Standby",
            "mode": "Smart Corridor Auto-Clear",
            "active_corridor": "NH-67 Eastbound"
        },
        "lora_mesh": {
            "status": "Connected",
            "nodes_active": 12,
            "signal_strength_dbm": -68
        }
    }


@app.get("/api/status")
def get_status():
    if not os.path.exists("status.json"):
        return {"pairs": [], "timestamp": time.time()}
    try:
        with open("status.json", "r") as f:
            return json.load(f)
    except Exception:
        return {"pairs": [], "timestamp": time.time()}


@app.get("/api/ledger")
def get_ledger(limit: int = 50):
    if not os.path.exists("near_miss_ledger.csv"):
        return []
    rows = []
    try:
        with open("near_miss_ledger.csv", "r") as f:
            reader = csv.DictReader(f)
            for row in reader:
                try:
                    row["risk_score"] = float(row.get("risk_score", 0))
                    row["ttc_s"] = float(row.get("ttc_s", 0))
                    row["distance_px"] = float(row.get("distance_px", 0))
                    row["timestamp"] = float(row.get("timestamp", 0))
                    if "midpoint_x" in row and row["midpoint_x"]:
                        row["midpoint_x"] = float(row["midpoint_x"])
                    if "midpoint_y" in row and row["midpoint_y"]:
                        row["midpoint_y"] = float(row["midpoint_y"])
                    if "midpoint_lat" in row and row["midpoint_lat"]:
                        row["midpoint_lat"] = float(row["midpoint_lat"])
                    if "midpoint_lon" in row and row["midpoint_lon"]:
                        row["midpoint_lon"] = float(row["midpoint_lon"])
                except ValueError:
                    pass
                rows.append(row)
        return rows[-limit:][::-1]
    except Exception as e:
        return []


@app.get("/api/risk-heatmap")
def get_risk_heatmap():
    ledger = get_ledger(limit=100)
    points = []
    for r in ledger:
        px = float(r.get("midpoint_x", 320.0) or 320.0)
        py = float(r.get("midpoint_y", 240.0) or 240.0)
        lat = float(r.get("midpoint_lat", 10.7597) or 10.7597)
        lon = float(r.get("midpoint_lon", 78.8147) or 78.8147)
        risk = float(r.get("risk_score", 0.5) or 0.5)
        tier = r.get("tier", "elevated")
        points.append({
            "x": px,
            "y": py,
            "lat": lat,
            "lon": lon,
            "risk": risk,
            "tier": tier
        })
    return {"points": points, "count": len(points)}


def read_all_incidents():
    """Every confirmed incident, including ones the Control Station has not released."""
    if not os.path.exists("incidents_log.jsonl"):
        return []
    incidents = []
    try:
        with open("incidents_log.jsonl", "r") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        incidents.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        return incidents
    except Exception:
        return []


def _apply_scene_updates(incidents):
    """core_intelligence appends late scene facts (hit-and-run) to scene_updates.jsonl."""
    if not os.path.exists("scene_updates.jsonl"):
        return incidents
    by_id = {i.get("incident_id"): i for i in incidents}
    try:
        with open("scene_updates.jsonl") as f:
            for line in f:
                try:
                    u = json.loads(line)
                except json.JSONDecodeError:
                    continue
                inc = by_id.get(u.get("incident_id"))
                if inc is not None and u.get("hit_and_run"):
                    sc = dict(inc.get("scene") or scene_analysis.empty_scene())
                    sc["hit_and_run"] = sc.get("hit_and_run") or u["hit_and_run"]
                    inc["scene"] = sc
                if inc is not None and u.get("rider_down"):
                    # person still down after the crash: people down >= 1, severity raise-only
                    down = scene_analysis.empty_scene()
                    down["people"] = {"count": 1, "down": 1}
                    down["sources"] = ["camera:rider_down"]
                    inc["scene"] = scene_analysis.merge(inc.get("scene"), down)
                    inc["rider_down"] = u["rider_down"]
                    inc["severity"] = scene_analysis.escalate(inc.get("severity"),
                                                              scene_analysis.severity_from_scene(inc["scene"]))
    except OSError:
        pass
    return incidents


def _public(inc):
    """Strip police-only fields before anything leaves through a shared endpoint."""
    return {k: v for k, v in inc.items() if k != "scene_private"}


@app.get("/api/incidents")
def get_incidents():
    """Portal view: only incidents released by the Control Station. Plates are never included."""
    return [_public(i) for i in control_gate.filter_released(_apply_scene_updates(read_all_incidents()))]


# ------------------------------------------------------------------ police case workflow
def require_police(x_police_key: Optional[str] = Header(None)):
    if x_police_key != POLICE_KEY:
        raise HTTPException(status_code=401, detail="Police key required")


def _officer(x_officer):
    return (x_officer or "Officer").strip()[:60]


def _case_view(c):
    c = dict(c)
    c["status_label"] = police_cases.STATUS_LABELS[c["status"]]
    c["unit_position"] = police_cases.unit_position(c)
    c["checklist_items"] = [{"key": k, "label": label, "done": bool(c["checklist"].get(k)),
                             "by": (c["checklist"].get(k) or {}).get("by")} for k, label in police_cases.CHECKLIST]
    c["statuses"] = police_cases.STATUSES
    return c


def _share_police(case, label, important=True):
    control_gate.record_update(case["incident_id"], None, f"police_{case['status']}", "police",
                               label=f"Police {case['case_no']}: {label}", important=important)
    log_activity("police", f"{case['case_no']}: {label}", case["incident_id"])


@app.get("/api/police/cases", dependencies=[Depends(require_police)])
def police_list_cases():
    cases = police_cases.sync(get_incidents())
    return {iid: _case_view(c) for iid, c in cases.items()}


class PoliceAction(BaseModel):
    status: Optional[str] = None
    item: Optional[str] = None
    done: Optional[bool] = None
    text: Optional[str] = None


def _police_call(fn, *args):
    try:
        return fn(*args)
    except KeyError:
        raise HTTPException(status_code=404, detail="Case not found")
    except PermissionError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/police/cases/{case_no}/assign", dependencies=[Depends(require_police)])
def police_assign(case_no: str, x_officer: Optional[str] = Header(None)):
    case = police_cases.get(case_no)
    if not case:
        raise HTTPException(status_code=404, detail="Case not found")
    inc = next((i for i in get_incidents() if i["incident_id"] == case["incident_id"]), {})
    loc = inc.get("location") or {}
    c, unit = _police_call(police_cases.assign_patrol, case_no, loc.get("lat"), loc.get("lon"), _officer(x_officer))
    _share_police(c, f"patrol {unit['id']} assigned (ETA {unit['eta_min']} min)")
    return _case_view(c)


@app.post("/api/police/cases/{case_no}/status", dependencies=[Depends(require_police)])
def police_status(case_no: str, a: PoliceAction, x_officer: Optional[str] = Header(None)):
    c, moved = _police_call(police_cases.set_status, case_no, a.status, _officer(x_officer))
    if moved:
        _share_police(c, police_cases.STATUS_LABELS[c["status"]].lower(), important=c["status"] in ("on_scene", "report_filed", "closed"))
    return _case_view(c)


@app.post("/api/police/cases/{case_no}/checklist", dependencies=[Depends(require_police)])
def police_check(case_no: str, a: PoliceAction, x_officer: Optional[str] = Header(None)):
    c, _ = _police_call(police_cases.set_check, case_no, a.item, bool(a.done), _officer(x_officer))
    return _case_view(c)


@app.post("/api/police/cases/{case_no}/notes", dependencies=[Depends(require_police)])
def police_note(case_no: str, a: PoliceAction, x_officer: Optional[str] = Header(None)):
    c, _ = _police_call(police_cases.add_note, case_no, a.text, _officer(x_officer))
    return _case_view(c)


@app.post("/api/police/cases/{case_no}/draft", dependencies=[Depends(require_police)])
def police_draft(case_no: str, x_officer: Optional[str] = Header(None)):
    case = police_cases.get(case_no)
    if not case:
        raise HTTPException(status_code=404, detail="Case not found")
    inc = next((i for i in get_incidents() if i["incident_id"] == case["incident_id"]), {})
    acts = [x for x in read_activity_log(limit=500) if x.get("incident_id") == case["incident_id"]]
    text, source = police_cases.generate_draft(case, inc, acts)
    c, _ = _police_call(police_cases.save_draft, case_no, text, source, _officer(x_officer))
    log_activity("police", f"{case_no}: AI draft report generated ({source})", case["incident_id"])
    return _case_view(c)


@app.post("/api/police/cases/{case_no}/draft/save", dependencies=[Depends(require_police)])
def police_draft_save(case_no: str, a: PoliceAction, x_officer: Optional[str] = Header(None)):
    c, _ = _police_call(police_cases.save_draft, case_no, a.text or "", "edited", _officer(x_officer))
    return _case_view(c)


@app.post("/api/police/cases/{case_no}/approve", dependencies=[Depends(require_police)])
def police_approve(case_no: str, a: PoliceAction, x_officer: Optional[str] = Header(None)):
    c, _ = _police_call(police_cases.approve, case_no, a.text, _officer(x_officer))
    _share_police(c, f"report approved by {_officer(x_officer)}")
    return _case_view(c)


@app.get("/api/police/cases/{case_no}/pdf")
def police_pdf(case_no: str, key: str = ""):
    """PDF case file. Opened in a new tab, so the police key comes as ?key=."""
    if key != POLICE_KEY:
        raise HTTPException(status_code=401, detail="Police key required")
    case = police_cases.get(case_no)
    if not case:
        raise HTTPException(status_code=404, detail="Case not found")
    inc = next((i for i in get_incidents() if i["incident_id"] == case["incident_id"]), {})
    photos = [(os.path.join("incident_evidence", e["file"]), f"{e.get('device_id')} - {time.strftime('%H:%M:%S', time.localtime(e.get('captured_at', 0)))}")
              for e in inc.get("evidence", [])]
    if not photos and inc.get("photo_path"):
        photos = [(inc["photo_path"], "camera frame")]
    photos = [p for p in photos if os.path.exists(p[0])]
    try:
        data = police_cases.build_pdf(case, inc, photos)
    except ImportError:
        raise HTTPException(status_code=501, detail="PDF export needs: pip install fpdf2")
    return Response(content=data, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{case_no}.pdf"'})


@app.get("/api/patrols")
def patrol_positions():
    """Patrol cars currently working an incident: position only (for the overview map)."""
    out = []
    for iid, c in police_cases.sync(get_incidents()).items():
        if c.get("unit") and c["status"] not in ("report_filed", "closed"):
            out.append({"id": c["unit"]["id"], "incident_id": iid, "status": c["status"],
                        **(police_cases.unit_position(c) or {})})
    return out


@app.get("/api/police/incidents/{incident_id}/plates")
def police_plates(incident_id: str, x_police_key: Optional[str] = Header(None)):
    """Number plates read from evidence photos. Police portal only (X-Police-Key)."""
    if x_police_key != POLICE_KEY:
        raise HTTPException(status_code=401, detail="Police key required")
    if incident_id not in control_gate.released_ids():
        raise HTTPException(status_code=404, detail="Incident not found")
    inc = next((i for i in read_all_incidents() if i.get("incident_id") == incident_id), None)
    if inc is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    priv = inc.get("scene_private") or {}
    if not scene_analysis.plates_enabled() and not priv.get("plates"):
        return {"enabled": False, "plates": [], "status": "Plate reading is off (PLATE_READING=1 to enable)"}
    log_activity("police_plate_access", "Police viewed number-plate readings", incident_id)
    return {"enabled": True, "plates": priv.get("plates", []), "status": priv.get("plates_status", "no plate readable")}


def read_activity_log(limit: int = 100):
    if not os.path.exists("activity_log.jsonl"):
        return []
    entries = []
    try:
        with open("activity_log.jsonl", "r") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        entries.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        return entries[-limit:][::-1]
    except Exception:
        return []


@app.get("/api/activity-log")
def get_activity_log(limit: int = 100):
    """Portal view: hides events of incidents the Control Station has not released."""
    control_gate.register_incidents(read_all_incidents())
    ok = control_gate.released_ids()
    entries = read_activity_log(limit=limit * 3)
    return [e for e in entries if not e.get("incident_id") or e.get("incident_id") in ok][:limit]


def _with_position(record, gate=None):
    rec_copy = dict(record)
    amb_lat, amb_lon = ambulance_fleet.current_ambulance_position(record)
    rec_copy["current_ambulance_pos"] = {"lat": amb_lat, "lon": amb_lon}
    pending = control_gate.pending_steps_for(record["incident_id"], gate)
    rec_copy["pending_control_approval"] = pending
    rec_copy["awaiting_control_station"] = bool(pending)
    return rec_copy


@app.get("/api/incident-state")
def get_incident_state():
    incidents = get_incidents()
    state = ambulance_fleet.sync_new_incidents(incidents)
    gate = control_gate.load_gate()
    ok = control_gate.released_ids(gate)
    by_id = {i.get("incident_id"): i for i in incidents}
    out = {}
    for iid, rec in state.items():
        if iid not in ok:
            continue
        out[iid] = _with_position(rec, gate)
        inc = by_id.get(iid, {})
        out[iid]["golden_hour"] = golden_hour.timeline(
            inc.get("crash_at") or inc.get("timestamp") or rec.get("timestamp"),
            (gate["incidents"].get(iid) or {}).get("decided_at"), rec.get("history"))
    return out


def _apply_step(incident_id, new_status):
    state = ambulance_fleet.advance_status(incident_id, new_status)
    return state.get(incident_id)


@app.post("/api/advance-status")
def advance_incident_status(req: AdvanceStatusRequest):
    """Responders move a released incident themselves; no per-step approval.
    Every move is shared with the Control Station as an update."""
    if req.new_status not in ambulance_fleet.WORKFLOW_STEPS:
        raise HTTPException(status_code=400, detail=f"Invalid status: {req.new_status}")
    state = get_incident_state()
    if req.incident_id not in state:
        raise HTTPException(status_code=404, detail="Incident not found or not yet released by Control Station")
    record = state[req.incident_id]
    if record.get("closed"):
        raise HTTPException(status_code=409, detail=f"Job closed by Control Station ({record.get('closed_reason')})")
    steps = ambulance_fleet.WORKFLOW_STEPS
    if steps.index(req.new_status) <= steps.index(record["workflow_status"]):
        raise HTTPException(status_code=409, detail=f"Incident is already at {record['workflow_status']}")

    who = req.requested_by or "portal"
    _apply_step(req.incident_id, req.new_status)
    upd = control_gate.record_update(req.incident_id, record["workflow_status"], req.new_status, who)
    label = ambulance_fleet.STEP_LABELS.get(req.new_status, req.new_status)
    log_activity("responder_update", f"{who}: {label}", req.incident_id)

    record = get_incident_state().get(req.incident_id, record)
    record["update"] = upd
    return record


@app.get("/api/control/overview", dependencies=[Depends(require_control)])
def control_overview():
    """Everything the Control Station needs on one call: held incidents (full detail),
    pending step requests, live incidents and the auto-approve flag."""
    all_incidents = read_all_incidents()
    gate = control_gate.register_incidents(all_incidents)
    by_id = {i["incident_id"]: i for i in all_incidents}
    live_state = get_incident_state()

    pending_incidents = []
    decided_incidents = []
    for iid, g in gate["incidents"].items():
        entry = dict(by_id.get(iid, {}))
        entry["gate"] = g
        if g["stage"] == control_gate.STAGE_PENDING:
            pending_incidents.append(entry)
        else:
            decided_incidents.append(entry)

    pending_steps = []
    for r in gate["step_requests"].values():
        if r["state"] != "pending":
            continue
        rec = live_state.get(r["incident_id"], {})
        pending_steps.append({
            **r,
            "current_status": rec.get("workflow_status"),
            "label": ambulance_fleet.STEP_LABELS.get(r["new_status"], r["new_status"]),
            "severity": rec.get("severity"),
        })

    updates = []
    for u in control_gate.recent_updates(30, gate):
        rec = live_state.get(u["incident_id"], {})
        updates.append({
            **u,
            "label": u.get("label") or ambulance_fleet.STEP_LABELS.get(u["new_status"], u["new_status"]),
            "severity": rec.get("severity"),
            "ambulance_id": rec.get("ambulance", {}).get("id"),
            "hospital": rec.get("recommended_hospital", {}).get("name"),
        })

    scenes = {}
    for inc in _apply_scene_updates(all_incidents):
        if inc.get("scene"):
            scenes[inc["incident_id"]] = {"scene": inc["scene"], "scene_private": inc.get("scene_private") or {}}

    cases = {iid: {"case_no": c["case_no"], "status": c["status"],
                   "status_label": police_cases.STATUS_LABELS[c["status"]],
                   "unit": (c.get("unit") or {}).get("id"), "unit_position": police_cases.unit_position(c)}
             for iid, c in police_cases.sync(get_incidents()).items()}

    return {
        "auto_approve": gate.get("auto_approve", False),
        "scenes": scenes,
        "cases": cases,
        "recent_updates": updates,
        "pending_incidents": sorted(pending_incidents, key=lambda e: e["gate"]["received_at"]),
        "pending_steps": sorted(pending_steps, key=lambda r: r["requested_at"]),
        "live_incidents": list(live_state.values()),
        "decided_incidents": sorted(decided_incidents, key=lambda e: e["gate"].get("decided_at") or 0, reverse=True)[:20],
        "workflow_steps": ambulance_fleet.WORKFLOW_STEPS,
        "step_labels": ambulance_fleet.STEP_LABELS,
    }


@app.post("/api/control/incidents/{incident_id}/release", dependencies=[Depends(require_control)])
def control_release_incident(incident_id: str, d: ControlDecision = Body(default=ControlDecision())):
    control_gate.register_incidents(read_all_incidents())
    rec, result = control_gate.decide_incident(incident_id, True, d.operator, d.note)
    if result == "not_found":
        raise HTTPException(status_code=404, detail="Incident not found")
    if result == "ok":
        if d.desk_ref is not None:
            update_incident_entry(incident_id, lambda e: e.update(desk_ref=d.desk_ref, confirmed_by=d.operator,
                                                                  operator_notes=d.note))
        log_activity("control_released",
                     f"Control Station ({d.operator}) released" + (f" desk #{d.desk_ref}" if d.desk_ref else "") +
                     " to responders", incident_id)
    return {"result": result, "gate": rec, "state": get_incident_state().get(incident_id)}


@app.post("/api/control/incidents/{incident_id}/reject", dependencies=[Depends(require_control)])
def control_reject_incident(incident_id: str, d: ControlDecision = Body(default=ControlDecision())):
    control_gate.register_incidents(read_all_incidents())
    rec, result = control_gate.decide_incident(incident_id, False, d.operator, d.note)
    if result == "not_found":
        raise HTTPException(status_code=404, detail="Incident not found")
    if result == "ok":
        log_activity("control_rejected", f"Control Station ({d.operator}) rejected incident: {d.note or 'no reason given'}", incident_id)
    return {"result": result, "gate": rec}


@app.post("/api/control/steps/{request_id}/approve", dependencies=[Depends(require_control)])
def control_approve_step(request_id: str, d: ControlDecision = Body(default=ControlDecision())):
    req, result = control_gate.decide_step(request_id, True, d.operator, d.note)
    if result == "not_found":
        raise HTTPException(status_code=404, detail="Request not found")
    record = None
    if result == "ok":
        _apply_step(req["incident_id"], req["new_status"])
        log_activity("control_approved", f"Control Station ({d.operator}) approved '{req['new_status']}'", req["incident_id"])
        record = get_incident_state().get(req["incident_id"])
    return {"result": result, "request": req, "state": record}


@app.post("/api/control/steps/{request_id}/deny", dependencies=[Depends(require_control)])
def control_deny_step(request_id: str, d: ControlDecision = Body(default=ControlDecision())):
    req, result = control_gate.decide_step(request_id, False, d.operator, d.note)
    if result == "not_found":
        raise HTTPException(status_code=404, detail="Request not found")
    if result == "ok":
        log_activity("control_denied", f"Control Station ({d.operator}) denied '{req['new_status']}': {d.note or 'no reason given'}", req["incident_id"])
    return {"result": result, "request": req}


POLE_CLASSES = {
    "crash": ("vehicle", "road user"),
    "distress": ("person", "unknown"),
    "near_miss": ("vehicle", "road user"),
    "test": ("test", "test"),
}


def _pole_severity(kind, conf):
    if kind == "crash":
        return "critical" if (conf or 0) >= 0.85 else "severe"
    return "moderate"


@app.post("/api/control/external-incident", dependencies=[Depends(require_control)])
def control_external_incident(ext: ExternalIncident):
    """Called by the Control Station when its operator confirms a pole incident.
    The operator already approved it, so it is released to the portals immediately.
    Idempotent on source_ref: sending the same incident twice returns the first one."""
    for inc in read_all_incidents():
        if inc.get("source_ref") == ext.source_ref and inc.get("source") == ext.source:
            return {"result": "already_exists", "incident_id": inc["incident_id"]}

    from datetime import datetime
    incident_id = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_P{ext.source_ref}"
    class_a, class_b = POLE_CLASSES.get(ext.type, ("vehicle", "road user"))
    severity = scene_analysis.escalate(_pole_severity(ext.type, ext.conf),
                                       scene_analysis.severity_from_scene(ext.scene))
    planner = ResponsePlanner()
    handle_confirmed_collision(
        planner,
        {"class_name": class_a, "confidence": ext.conf or 0.0},
        {"class_name": class_b, "confidence": ext.conf or 0.0},
        {"relative_speed": 0.0},
        cce_votes=0,
        incident_lat=ext.lat, incident_lon=ext.lon,
        severity_override=severity,
        capture_photo=False,
        incident_id=incident_id,
        extra={
            "source": ext.source, "source_ref": ext.source_ref, "event_type": ext.type,
            "city": ext.city, "zone": ext.zone, "pole_conf": ext.conf,
            "device_ids": ext.device_ids or [], "operator_notes": ext.notes,
            "confirmed_by": ext.operator, "alerts_sent": ext.alerts_sent or [],
            "desk_ref": int(ext.source_ref) if str(ext.source_ref).isdigit() else ext.source_ref,
            "scene": ext.scene, "scene_private": ext.scene_private or {}, "sos": ext.sos,
        },
        report_context={
            "detected_by": ext.device_ids or [], "event_type": ext.type,
            "fused_confidence": ext.conf, "confirmed_by": ext.operator,
            "operator_note": ext.notes, "alerts_sent": ext.alerts_sent or [],
        },
    )
    control_gate.register_incidents(read_all_incidents())
    control_gate.decide_incident(incident_id, True, ext.operator or "control_station",
                                 f"Confirmed on Control Station desk (#{ext.source_ref})")
    log_activity("control_released",
                 f"Control Station ({ext.operator}) confirmed "
                 f"{'citizen SOS' if (ext.sos or {}).get('from') == 'citizen' else 'SOS button' if ext.sos else 'pole incident'} #{ext.source_ref} "
                 f"({ext.type}, {ext.city}/{ext.zone}) and released it to portals", incident_id)
    state = get_incident_state().get(incident_id)
    return {"result": "created", "incident_id": incident_id, "state": state}


_incident_log_lock = threading.Lock()


def update_incident_entry(incident_id, mutate):
    """Rewrite one incident line in incidents_log.jsonl (atomic). mutate(entry) edits it in place."""
    with _incident_log_lock:
        lines, found = [], None
        with open("incidents_log.jsonl", "r") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    lines.append(line.rstrip("\n"))
                    continue
                if entry.get("incident_id") == incident_id:
                    mutate(entry)
                    found = entry
                lines.append(json.dumps(entry))
        tmp = "incidents_log.jsonl.tmp"
        with open(tmp, "w") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(tmp, "incidents_log.jsonl")
        return found


ALLOWED_IMAGE_MAGIC = {b"\xff\xd8\xff": ("image/jpeg", "jpg"), b"\x89PNG": ("image/png", "png")}


@app.post("/api/control/incidents/{incident_id}/evidence", dependencies=[Depends(require_control)])
async def control_add_evidence(incident_id: str, request: Request,
                               x_device_id: Optional[str] = Header(None),
                               x_seq: Optional[str] = Header(None),
                               x_captured_at: Optional[str] = Header(None)):
    """Evidence photo from a roadside pole, sent by the Control Station after (or while) it
    confirms the incident. Shown on the Police portal; the first photo also feeds damage
    assessment, which can only ever RAISE severity (and re-match the hospital)."""
    data = await request.body()
    kind = next((v for m, v in ALLOWED_IMAGE_MAGIC.items() if data.startswith(m)), None)
    if not data or not kind:
        raise HTTPException(status_code=415, detail="JPEG or PNG body required")
    if len(data) > 5 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="image too large")
    existing = next((i for i in read_all_incidents() if i.get("incident_id") == incident_id), None)
    if existing is None:
        raise HTTPException(status_code=404, detail="Incident not found")

    dev = "".join(ch for ch in (x_device_id or "pole") if ch.isalnum() or ch in "-_")
    seq = "".join(ch for ch in (x_seq or "0") if ch.isdigit()) or "0"
    if any(e.get("device_id") == dev and str(e.get("seq")) == seq for e in existing.get("evidence", [])):
        return {"result": "duplicate"}
    os.makedirs("incident_evidence", exist_ok=True)
    fname = f"incident_{incident_id}_{dev}_{seq}.{kind[1]}"
    with open(os.path.join("incident_evidence", fname), "wb") as f:
        f.write(data)
    try:
        captured = float(x_captured_at) if x_captured_at else time.time()
    except ValueError:
        captured = time.time()
    item = {"file": fname, "device_id": dev, "seq": int(seq), "captured_at": captured, "received_at": time.time()}

    first_photo = not existing.get("evidence")

    def add(entry):
        entry.setdefault("evidence", []).append(item)
        if entry.get("source") == "control_station" and dev not in entry.setdefault("device_ids", []):
            entry["device_ids"].append(dev)   # a pole that joined after confirmation
        if not entry.get("photo_path"):
            entry["photo_path"] = os.path.join("incident_evidence", fname)
    update_incident_entry(incident_id, add)
    log_activity("evidence", f"Evidence photo from {dev} (seq {seq}) attached for police", incident_id)

    result = {"result": "attached", "file": fname, "severity_changed": False}
    if first_photo:
        result.update(await _run_damage_check(incident_id, os.path.join("incident_evidence", fname)))
    return result


async def _run_damage_check(incident_id, photo_path):
    """Vision damage estimate on the evidence photo; escalate-only severity + hospital re-match."""
    import asyncio
    from damage_assessment import assess_vehicle_damage, combine_severity
    dmg = await asyncio.to_thread(assess_vehicle_damage, photo_path)
    entry = next((i for i in read_all_incidents() if i.get("incident_id") == incident_id), None)
    if entry is None:
        return {}
    old = entry.get("severity", "moderate")
    new = combine_severity(old, dmg.get("damage_level", "unknown"))
    changes = {"damage_assessment": dmg}
    if new != old:
        loc = entry.get("location", {})
        plan = ResponsePlanner().plan(loc.get("lat"), loc.get("lon"), "vehicle", "road user", 0, 0,
                                      damage_assessment=None, severity_override=new)
        changes.update(severity=new, recommended_hospital=plan["recommended_hospital"],
                       nearest_hospital_by_distance_only=plan["nearest_hospital_by_distance_only"],
                       all_ranked_candidates=plan.get("all_ranked_candidates", []))
    update_incident_entry(incident_id, lambda e: e.update(changes))
    log_activity("damage_assessment",
                 f"Evidence photo damage: {dmg.get('damage_level')} (source: {dmg.get('_source', 'unknown')})",
                 incident_id)
    if new != old:
        state = ambulance_fleet.load_state()
        rec = state.get(incident_id)
        if rec and ambulance_fleet.WORKFLOW_STEPS.index(rec["workflow_status"]) < \
                ambulance_fleet.WORKFLOW_STEPS.index("en_route_to_hospital"):
            rec["severity"] = new
            rec["recommended_hospital"] = changes["recommended_hospital"]
            ambulance_fleet.save_state(state)
        log_activity("response_planner",
                     f"Severity raised {old.upper()} → {new.upper()} from evidence photo — now "
                     f"{changes['recommended_hospital']['name']}", incident_id)
    return {"severity_changed": new != old, "severity": new, "damage_level": dmg.get("damage_level")}


@app.get("/api/camera-status")
def camera_status():
    """Is a local camera actually streaming? (latest_frame.jpg refreshed in the last few seconds)"""
    try:
        age = time.time() - os.path.getmtime("latest_frame.jpg")
    except OSError:
        return {"live": False}
    return {"live": age < 5, "age_s": round(age, 1)}


@app.get("/api/latest-evidence")
def latest_evidence():
    """Newest evidence photo among released incidents (Command Center panel)."""
    for inc in reversed(get_incidents()):
        files = [e["file"] for e in inc.get("evidence", [])]
        if not files and inc.get("photo_path"):
            files = [os.path.basename(inc["photo_path"])]
        files = [f for f in files if os.path.exists(os.path.join("incident_evidence", f))]
        if files:
            ev = inc.get("evidence", [])
            return {"incident_id": inc["incident_id"], "file": files[-1], "count": len(files),
                    "severity": inc.get("severity"), "timestamp": inc.get("timestamp"),
                    "device_id": ev[-1]["device_id"] if ev else None,
                    "city": inc.get("city"), "zone": inc.get("zone")}
    return {"incident_id": None}


@app.post("/api/control/incidents/{incident_id}/scene", dependencies=[Depends(require_control)])
def control_update_scene(incident_id: str, u: SceneUpdate):
    """Late scene facts from the desk (another pole's photo, a hit-and-run seen after impact).
    Merges into the incident and re-writes the reports so police see it."""
    entry = next((i for i in read_all_incidents() if i.get("incident_id") == incident_id), None)
    if entry is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    old_hr = (entry.get("scene") or {}).get("hit_and_run")
    scene = scene_analysis.merge(entry.get("scene"), u.scene)
    priv = scene_analysis.merge_private(entry.get("scene_private"), u.scene_private)
    packet = dict(entry)
    packet["scene_facts"] = scene_analysis.summary_lines(scene)
    packet["source_context"] = {"detected_by": entry.get("device_ids") or [], "event_type": entry.get("event_type"),
                                "fused_confidence": entry.get("pole_conf"), "confirmed_by": entry.get("confirmed_by"),
                                "operator_note": entry.get("operator_notes"), "alerts_sent": entry.get("alerts_sent")} \
        if entry.get("source") == "control_station" else None
    from llm_engine import generate_incident_reports
    reports = generate_incident_reports({k: v for k, v in packet.items() if v is not None})
    source = reports.pop("_source", "unknown")
    update_incident_entry(incident_id, lambda e: e.update(scene=scene, scene_private=priv, reports=reports,
                                                          reports_source=source))
    if scene.get("hit_and_run") and not old_hr:
        log_activity("hit_and_run", scene_analysis.hit_and_run_text(scene["hit_and_run"]), incident_id)
    log_activity("scene", "Scene updated: " + ("; ".join(scene_analysis.summary_lines(scene)) or "no details"), incident_id)
    return {"result": "updated", "scene": scene}


@app.post("/api/control/incidents/{incident_id}/close", dependencies=[Depends(require_control)])
def control_close_incident(incident_id: str, req: CloseRequest):
    """Control Station resolved or cancelled the incident: close the responder job and
    free the ambulance. Portals move it to their completed list."""
    state = ambulance_fleet.load_state()
    rec = state.get(incident_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    if rec.get("closed"):
        return {"result": "already_closed"}
    rec["closed"] = True
    rec["closed_reason"] = req.reason
    rec["closed_at"] = time.time()
    rec["closed_by"] = req.operator
    ambulance_fleet.save_state(state)
    label = "resolved" if req.reason == "resolved" else "cancelled (stand down)"
    log_activity("control_closed", f"Control Station ({req.operator}) {label}" + (f": {req.note}" if req.note else ""), incident_id)
    return {"result": "closed", "reason": req.reason}


@app.post("/api/control/auto-approve", dependencies=[Depends(require_control)])
def control_set_auto_approve(req: AutoApproveRequest):
    enabled = control_gate.set_auto_approve(req.enabled)
    log_activity("control_mode", f"Auto-approve {'ON' if enabled else 'OFF'}")
    return {"auto_approve": enabled}


@app.get("/api/control/activity-log", dependencies=[Depends(require_control)])
def control_activity_log(limit: int = 100):
    """Unfiltered log — Control Station only."""
    return read_activity_log(limit=limit)


@app.get("/api/control/evidence/{filename}", dependencies=[Depends(require_control)])
def control_evidence_photo(filename: str):
    safe_path = os.path.join("incident_evidence", os.path.basename(filename))
    if os.path.exists(safe_path):
        return FileResponse(safe_path, media_type="image/png" if safe_path.endswith(".png") else "image/jpeg")
    raise HTTPException(status_code=404, detail="Evidence photo not found")


@app.post("/api/force-collision")
def force_collision(req: ForceCollisionRequest = Body(default=ForceCollisionRequest())):
    planner = ResponsePlanner()
    meta_a = {"class_name": req.class_a or "person", "confidence": 0.9}
    meta_b = {"class_name": req.class_b or "car", "confidence": 0.9}
    features = {"relative_speed": req.speed or 220.0}
    
    incident = handle_confirmed_collision(planner, meta_a, meta_b, features, cce_votes=4)
    
    
    incidents = read_all_incidents()
    already_logged = any(i.get("incident_id") == incident.get("incident_id") for i in incidents)
    if not already_logged:
        log_entry = {
            "incident_id": incident.get("incident_id", f"DEMO_{int(time.time())}"),
            "severity": incident["severity"],
            "object_classes": incident["object_classes"],
            "location": {"lat": 10.7597, "lon": 78.8147},
            "recommended_hospital": incident["recommended_hospital"],
            "nearest_hospital_by_distance_only": incident["nearest_hospital_by_distance_only"],
            "all_ranked_candidates": incident.get("all_ranked_candidates", []),
            "photo_path": os.path.join("incident_evidence", f"incident_{incident.get('incident_id', '')}.jpg"),
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S")
        }
        with open("incidents_log.jsonl", "a") as f:
            f.write(json.dumps(log_entry) + "\n")
            
    
    gate = control_gate.register_incidents(read_all_incidents())
    iid = incident.get("incident_id")
    stage = gate["incidents"].get(iid, {}).get("stage")
    return {
        "message": "Collision confirmed — held for Control Station approval" if stage == control_gate.STAGE_PENDING
                   else "Collision confirmed and released",
        "incident": incident,
        "control_stage": stage,
    }


from fastapi.responses import FileResponse, Response, StreamingResponse


def _mjpeg_frame_generator():
    """Generates continuous MJPEG multipart stream from latest_frame.jpg for zero-stutter browser video rendering."""
    while True:
        if os.path.exists("latest_frame.jpg"):
            try:
                with open("latest_frame.jpg", "rb") as f:
                    jpeg_bytes = f.read()
                if jpeg_bytes:
                    yield (
                        b'--frame\r\n'
                        b'Content-Type: image/jpeg\r\n\r\n' + jpeg_bytes + b'\r\n'
                    )
            except Exception:
                pass
        time.sleep(0.04) 


@app.get("/api/live-stream")
def live_stream():
    return StreamingResponse(
        _mjpeg_frame_generator(),
        media_type="multipart/x-mixed-replace; boundary=frame"
    )


@app.get("/api/latest-frame")
def get_latest_frame():
    if os.path.exists("latest_frame.jpg"):
        return FileResponse(
            "latest_frame.jpg",
            media_type="image/jpeg",
            headers={"Cache-Control": "no-cache, no-store, must-revalidate", "Pragma": "no-cache"}
        )
    raise HTTPException(status_code=404, detail="No camera frame available yet")


@app.get("/api/evidence/{filename}")
def get_evidence_photo(filename: str):
    released = control_gate.released_ids()
    if not any(iid in filename for iid in released):
        raise HTTPException(status_code=404, detail="Evidence photo not found")
    safe_path = os.path.join("incident_evidence", os.path.basename(filename))
    if os.path.exists(safe_path):
        return FileResponse(safe_path, media_type="image/png" if safe_path.endswith(".png") else "image/jpeg")
    raise HTTPException(status_code=404, detail="Evidence photo not found")


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    role: str
    message: str
    history: Optional[List[ChatMessage]] = []


def _build_grounded_context(role: str) -> tuple[str, str]:
    incidents = get_incidents()
    state = ambulance_fleet.load_state()
    status_data = get_status()
    ledger_data = get_ledger(limit=10)
    telemetry = get_system_telemetry()
    
    context_lines = []
    context_lines.append(f"System Telemetry: Camera={telemetry['camera_node']['status']}, Perception={telemetry['perception_engine']['status']}, Signals={telemetry['traffic_signal_system']['status']}")
    context_lines.append(f"Active Monitored Risk Pairs Count: {len(status_data.get('pairs', []))}")
    if status_data.get('pairs'):
        for p in status_data['pairs'][:3]:
            context_lines.append(f"  - Pair: {p.get('class_a')} #{p.get('object_a')} <-> {p.get('class_b')} #{p.get('object_b')}, Risk={p.get('risk')}, Tier={p.get('tier')}, TTC={p.get('ttc')}s")
            
    context_lines.append(f"Logged Near-Miss Count: {len(ledger_data)}")
    context_lines.append(f"Confirmed Incidents Count: {len(incidents)}")
    
    if incidents:
        latest_inc = incidents[-1]
        context_lines.append(f"Latest Confirmed Incident ID: {latest_inc.get('incident_id')}")
        context_lines.append(f"  - Severity: {latest_inc.get('severity')}")
        context_lines.append(f"  - Objects Involved: {', '.join(latest_inc.get('object_classes', []))}")
        context_lines.append(f"  - Location: Lat {latest_inc.get('location', {}).get('lat')}, Lon {latest_inc.get('location', {}).get('lon')}")
        rec = latest_inc.get("recommended_hospital", {})
        context_lines.append(f"  - Recommended Hospital: {rec.get('name')} (ETA {rec.get('eta_min')} min, Trauma={rec.get('trauma_center')}, ICU={rec.get('icu')})")
        nearest = latest_inc.get("nearest_hospital_by_distance_only", {})
        context_lines.append(f"  - Nearest Bypassed Hospital (by distance): {nearest.get('name')} (ETA {nearest.get('eta_min')} min, Trauma={nearest.get('trauma_center')})")
        dmg = latest_inc.get("damage_assessment", {})
        context_lines.append(f"  - Visual Damage Level: {dmg.get('damage_level', 'unknown')}, Indicators={dmg.get('indicators_observed', [])}")
        context_lines.append(f"  - Collision Confidence Signals: {latest_inc.get('collision_confidence_votes', 4)} of 5 signals confirmed (Relative speed high, BBox overlap, Velocity collapse, Post-impact stillness)")
        facts = scene_analysis.summary_lines(latest_inc.get("scene"))
        if role == "citizen":
            facts = [f for f in facts if f.startswith("Hazards")]
        for f in facts:
            context_lines.append(f"  - Scene (AI-observed, verify on scene): {f}")

    if state:
        for iid, s_rec in state.items():
            amb = s_rec.get("ambulance", {})
            context_lines.append(f"Workflow State for Incident {iid}: Status={s_rec.get('workflow_status')}")
            if role != "citizen":
                context_lines.append(f"  - Assigned Driver: {amb.get('name')}, Vehicle={amb.get('vehicle_no')}, Phone={amb.get('phone')}")

    data_context_str = "\n".join(context_lines)

    if role == "police":
        sys_prompt = f"You are the Police Tactical AI Assistant for VegaNodi Police Command.\nONLY answer using facts in the REAL BACKEND TELEMETRY CONTEXT below. Do NOT invent facts.\nIf asked something not in the context, say 'I don't have that information in the current telemetry logs.'\nKeep responses SHORT (2 to 4 sentences).\n\nREAL BACKEND CONTEXT:\n{data_context_str}"
    elif role == "ambulance":
        sys_prompt = f"You are the EMS Driver Dispatch AI Assistant for VegaNodi Ambulance Fleet.\nONLY answer using facts in the REAL BACKEND TELEMETRY CONTEXT below. Do NOT invent facts.\nIf asked something not in the context, say 'I don't have that information in the current dispatch logs.'\nKeep responses SHORT (2 to 4 sentences).\n\nREAL BACKEND CONTEXT:\n{data_context_str}"
    elif role == "hospital":
        sys_prompt = f"You are the Clinical Emergency Triage AI Assistant for VegaNodi Hospital Network.\nONLY answer using facts in the REAL BACKEND TELEMETRY CONTEXT below. Do NOT invent facts. Clearly explain capability matching (Trauma/ICU requirement vs plain distance).\nIf asked something not in the context, say 'I don't have that information in the current triage logs.'\nKeep responses SHORT (2 to 4 sentences).\n\nREAL BACKEND CONTEXT:\n{data_context_str}"
    elif role == "citizen":
        sys_prompt = f"You are the Public Safety AI Assistant for VegaNodi Citizen Emergency Advisory.\nONLY use plain language. Do NOT use technical jargon or internal algorithms.\nSTRICT PRIVACY: NEVER disclose driver names, phone numbers, or private personnel data.\nONLY answer using facts in the REAL BACKEND CONTEXT below. Do NOT invent facts.\nIf asked something not in the context, say 'I don't have public information regarding that query.'\nKeep responses SHORT (2 to 3 sentences).\n\nREAL BACKEND CONTEXT:\n{data_context_str}"
    else:
        sys_prompt = f"You are the Mission Control AI Assistant for VegaNodi Global Command Center.\nONLY answer using facts in the REAL BACKEND TELEMETRY CONTEXT below. Do NOT invent facts.\nIf asked something not in the context, say 'I don't have that information in the current telemetry logs.'\nKeep responses SHORT (2 to 4 sentences).\n\nREAL BACKEND CONTEXT:\n{data_context_str}"

    return sys_prompt, data_context_str


def _fallback_grounded_response(role: str, user_msg: str) -> str:
    """Smart grounded fallback assistant using real context data directly."""
    incidents = get_incidents()
    state = ambulance_fleet.load_state()
    latest_inc = incidents[-1] if incidents else None
    msg_lower = user_msg.lower()

    if role == "police":
        if "why" in msg_lower or "signal" in msg_lower or "cce" in msg_lower:
            return "Collision was confirmed by 4-of-5 fused signals: High Relative Speed, Bounding Box Overlap, Velocity Collapse, and Post-Impact Stillness."
        if "what happened" in msg_lower or "incident" in msg_lower or "fact" in msg_lower:
            if latest_inc:
                return f"Incident #{latest_inc.get('incident_id')} was confirmed at {latest_inc.get('timestamp')} involving {', '.join(latest_inc.get('object_classes', []))}. Severity is {latest_inc.get('severity').upper()} with {latest_inc.get('collision_confidence_votes', 4)}/5 collision signals verified."
            return "No confirmed collision incidents are currently logged in the police dispatch queue."
        if "evidence" in msg_lower or "photo" in msg_lower:
            if latest_inc and latest_inc.get("photo_path"):
                return f"Evidence snapshot recorded at {latest_inc.get('photo_path')}. Photo file is stored in incident_evidence directory."
            return "No evidence photo is logged for the current active query."

    elif role == "ambulance":
        if "where" in msg_lower or "route" in msg_lower or "go" in msg_lower:
            if latest_inc:
                rec = latest_inc.get("recommended_hospital", {})
                return f"Transport target is {rec.get('name')} (ETA {rec.get('eta_min')} min, {rec.get('distance_km')} km). Scene coordinates: Lat {latest_inc.get('location', {}).get('lat')}, Lon {latest_inc.get('location', {}).get('lon')}."
            return "No active dispatch trip route currently assigned."
        if "hospital" in msg_lower or "severity" in msg_lower:
            if latest_inc:
                rec = latest_inc.get("recommended_hospital", {})
                return f"Patient severity is {latest_inc.get('severity').upper()}. Target hospital: {rec.get('name')} (Trauma Unit: {'YES' if rec.get('trauma_center') else 'NO'})."
            return "No active hospital assignment logged."
        if "status" in msg_lower or "job" in msg_lower:
            if state:
                first_st = list(state.values())[0]
                return f"Current job status: {first_st.get('workflow_status').upper().replace('_', ' ')}. Driver: {first_st.get('ambulance', {}).get('name')} ({first_st.get('ambulance', {}).get('vehicle_no')})."
            return "Ambulance fleet status: On Standby."

    elif role == "hospital":
        if "why" in msg_lower or "recommend" in msg_lower or "closer" in msg_lower or "best" in msg_lower:
            if latest_inc:
                rec = latest_inc.get("recommended_hospital", {})
                nearest = latest_inc.get("nearest_hospital_by_distance_only", {})
                if rec.get("name") != nearest.get("name"):
                    return f"{rec.get('name')} was recommended because severity is {latest_inc.get('severity').upper()}, requiring Trauma Unit & ICU capabilities. Geographical nearest hospital ({nearest.get('name')}) lacks Level-1 Trauma facilities."
                return f"{rec.get('name')} meets all required Trauma Unit and ICU capabilities for this {latest_inc.get('severity').upper()} incident."
            return "No active patient transfer recommendation logged."
        if "severity" in msg_lower or "patient" in msg_lower or "incoming" in msg_lower:
            if latest_inc:
                rec = latest_inc.get("recommended_hospital", {})
                return f"Incoming patient severity is {latest_inc.get('severity').upper()} (ETA {rec.get('eta_min')} mins). Objects involved: {', '.join(latest_inc.get('object_classes', []))}."
            return "No incoming emergency patient currently assigned."

    elif role == "citizen":
        if "driver" in msg_lower or "phone" in msg_lower or "number" in msg_lower or "name" in msg_lower:
            return "I cannot disclose private personnel data or driver contact numbers. Please check public traffic advisories for safety info."
        if "safe" in msg_lower or "happen" in msg_lower or "near me" in msg_lower or "traffic" in msg_lower:
            if latest_inc:
                return f"Public Safety Advisory: An emergency incident is active near NIT Trichy main junction. Emergency vehicles are in transit; please clear the left lane on NH-67."
            return "Intersection Status: Traffic flow is clear and normal under standard monitoring."

    else: # command
        if "summary" in msg_lower or "status" in msg_lower or "system" in msg_lower:
            return f"System Telemetry: Camera Node #04 Online (30 FPS), Perception AI Active. {len(incidents)} confirmed collisions logged."

    return "I don't have that information in the current backend logs."


@app.post("/api/chat")
def chat_with_assistant(req: ChatRequest):
    sys_prompt, data_context_str = _build_grounded_context(req.role)
    
    openai_key = os.getenv("OPENAI_API_KEY")
    gemini_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")

    
    if openai_key:
        try:
            import openai
            client = openai.OpenAI(api_key=openai_key)
            messages = [{"role": "system", "content": sys_prompt}]
            for h in req.history[-4:]:
                messages.append({"role": h.role, "content": h.content})
            messages.append({"role": "user", "content": req.message})
            
            response = client.chat.completions.create(
                model="gpt-3.5-turbo",
                messages=messages,
                temperature=0.2,
                max_tokens=200
            )
            ans = response.choices[0].message.content.strip()
            return {"reply": ans, "role": req.role}
        except Exception as e:
            print(f"[Chatbot Warning] OpenAI API call failed: {e}")

    
    if gemini_key:
        try:
            import google.generativeai as genai
            genai.configure(api_key=gemini_key)
            model = genai.GenerativeModel("gemini-1.5-flash")
            full_prompt = f"{sys_prompt}\n\nUser Question: {req.message}"
            response = model.generate_content(full_prompt)
            ans = response.text.strip()
            return {"reply": ans, "role": req.role}
        except Exception as e:
            print(f"[Chatbot Warning] Gemini API call failed: {e}")

    
    fallback_reply = _fallback_grounded_response(req.role, req.message)
    return {"reply": fallback_reply, "role": req.role}


@app.get("/api/hospitals")
def get_hospitals():
    return response_planner.HOSPITALS


@app.get("/api/hospitals/status")
def hospitals_status():
    caps = hospital_capacity.load_all(response_planner.HOSPITALS)
    return [{**h, "capacity": caps[h["name"]]} for h in response_planner.HOSPITALS]


@app.get("/api/incidents/{incident_id}/hospitals")
def incident_nearby_hospitals(incident_id: str):
    """Every hospital near the incident: chosen one, suitable ones, and why others were skipped."""
    inc = next((i for i in get_incidents() if i.get("incident_id") == incident_id), None)
    if inc is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    loc = inc.get("location") or {}
    state = ambulance_fleet.load_state().get(incident_id, {})
    out = ResponsePlanner().nearby(loc.get("lat"), loc.get("lon"), state.get("severity") or inc.get("severity", "moderate"))
    out["assigned"] = (state.get("recommended_hospital") or inc.get("recommended_hospital") or {}).get("name")
    out["incident"] = {"lat": loc.get("lat"), "lon": loc.get("lon")}
    return out


class CapacityUpdate(BaseModel):
    name: str
    trauma_bay: Optional[str] = None
    icu_beds_free: Optional[int] = None
    er_status: Optional[str] = None
    by: Optional[str] = "hospital"


@app.post("/api/hospitals/capacity")
def hospital_set_capacity(u: CapacityUpdate):
    """Hospital staff report availability. Patients not yet loaded who were heading to a
    hospital that can no longer take them are re-routed now, and the desk is told."""
    changes = {k: v for k, v in u.dict().items() if k in ("trauma_bay", "icu_beds_free", "er_status") and v is not None}
    try:
        cap = hospital_capacity.update(response_planner.HOSPITALS, u.name, changes, u.by or "hospital")
    except KeyError:
        raise HTTPException(status_code=404, detail="Unknown hospital")
    log_activity("hospital_capacity", f"{u.name}: trauma bay {cap['trauma_bay']}, ICU beds {cap['icu_beds_free']}, ER {cap['er_status']}")
    rerouted = []
    steps = ambulance_fleet.WORKFLOW_STEPS
    state = ambulance_fleet.load_state()
    planner = ResponsePlanner()
    for iid, rec in state.items():
        if rec.get("closed") or (rec.get("recommended_hospital") or {}).get("name") != u.name:
            continue
        req = response_planner.SEVERITY_REQUIREMENTS.get(rec.get("severity"), response_planner.SEVERITY_REQUIREMENTS["moderate"])
        hosp = next(h for h in response_planner.HOSPITALS if h["name"] == u.name)
        reason = hospital_capacity.why_unavailable(hosp, cap, req)
        if not reason:
            continue
        if steps.index(rec["workflow_status"]) >= steps.index("en_route_to_hospital"):
            control_gate.record_update(iid, rec["workflow_status"], "destination_warning", "hospital",
                                       label=f"{u.name} reports {reason} — patient already en route", important=True)
            continue
        loc = rec["location"]
        plan = planner.plan(loc["lat"], loc["lon"], "vehicle", "road user", 0, 0, severity_override=rec["severity"])
        new_h = plan["recommended_hospital"]
        if new_h["name"] == u.name:
            continue
        rec["recommended_hospital"] = new_h
        update_incident_entry(iid, lambda e: e.update(recommended_hospital=new_h,
                                                      all_ranked_candidates=plan.get("all_ranked_candidates", [])))
        label = f"Re-routed: {u.name} {reason} → {new_h['name']} (ETA {new_h['eta_min']} min)"
        control_gate.record_update(iid, rec["workflow_status"], "rerouted", "hospital", label=label, important=True)
        log_activity("response_planner", label, iid)
        rerouted.append({"incident_id": iid, "to": new_h["name"]})
    if rerouted:
        ambulance_fleet.save_state(state)
    return {"capacity": cap, "rerouted": rerouted}


@app.get("/api/drivers")
def get_drivers():
    return ambulance_fleet.AMBULANCE_DRIVERS



from fastapi.staticfiles import StaticFiles
frontend_dist = os.path.join(os.path.dirname(__file__), "frontend", "dist")
if os.path.exists(frontend_dist):
    app.mount("/", StaticFiles(directory=frontend_dist, html=True), name="static")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
