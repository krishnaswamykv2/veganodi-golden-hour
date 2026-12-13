"""
Bridge from the Control Station to the Veganodi responder backend (server.py),
which runs the Police / Ambulance / Hospital / Citizen portals.

  Control Station (this app, :8100)  --forward confirmed incident-->  Veganodi server (:8000)
  operator desk  <--responder updates / camera incidents (proxied)--  portals

The Control Station gives the FIRST COMMAND: nothing reaches the portals until this desk
confirms (pole incident) or releases (camera incident) it. After that, responders act on
their own and every step is shared back here as an update. Every call carries
X-Control-Key, which must match CONTROL_KEY on the Veganodi server.

Env:
  VEGANODI_URL   default http://localhost:8000
  CONTROL_KEY    default circuit-solvers (same default as server.py)
"""
import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("portal_bridge")
VEGANODI_URL = os.getenv("VEGANODI_URL", "http://localhost:8000").rstrip("/")
CONTROL_KEY = os.getenv("CONTROL_KEY", "circuit-solvers")

# Pole event types that need responders. near_miss / test stay on the desk only.
FORWARD_TYPES = {"crash", "distress"}


class PortalError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


def _call(method, path, body=None, timeout=20, raw=False):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        VEGANODI_URL + path, data=data, method=method,
        headers={"Content-Type": "application/json", "X-Control-Key": CONTROL_KEY},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            payload = r.read()
            if raw:
                return payload, r.headers.get("Content-Type", "application/octet-stream")
            return json.loads(payload or b"null")
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read()).get("detail", e.reason)
        except Exception:
            detail = e.reason
        raise PortalError(f"responder backend: {detail}", e.code)
    except (urllib.error.URLError, OSError) as e:
        raise PortalError(f"responder backend unreachable at {VEGANODI_URL} ({e})", 503)


def push_scene(portal_incident_id: str, scene: dict, scene_private: dict | None = None) -> dict:
    iid = urllib.parse.quote(portal_incident_id, safe="")
    return _call("POST", f"/api/control/incidents/{iid}/scene", {"scene": scene, "scene_private": scene_private or {}})


def forward_incident(inc: dict, operator: str, notes: str = "", alerts_sent=None) -> dict | None:
    """Send a confirmed pole incident to the portals. Returns the server reply,
    or None when this incident type does not go to responders."""
    if inc.get("type") not in FORWARD_TYPES:
        return None
    try:
        devices = json.loads(inc.get("device_ids") or "[]")
    except ValueError:
        devices = []
    return _call("POST", "/api/control/external-incident", {
        "source": "control_station",
        "source_ref": str(inc["id"]),
        "type": inc["type"],
        "lat": inc["lat"], "lon": inc["lon"],
        "city": inc.get("city"), "zone": inc.get("zone"),
        "conf": inc.get("max_conf"),
        "device_ids": devices,
        "operator": operator,
        "notes": notes or None,
        "alerts_sent": alerts_sent or [],
        "scene": json.loads(inc["scene"]) if inc.get("scene") else None,
        "sos": {k: v for k, v in (json.loads(inc["sos_info"]) if inc.get("sos_info") else {}).items()
                if k in ("kind", "from", "note", "device")} or None,
        "scene_private": json.loads(inc["scene_private"]) if inc.get("scene_private") else None,
    })


def overview() -> dict:
    return _call("GET", "/api/control/overview", timeout=8)


def decide_step(request_id: str, approve: bool, operator: str, note: str | None = None) -> dict:
    action = "approve" if approve else "deny"
    rid = urllib.parse.quote(request_id, safe="")
    return _call("POST", f"/api/control/steps/{rid}/{action}", {"operator": operator, "note": note})


def decide_camera_incident(incident_id: str, release: bool, operator: str, note: str | None = None,
                           desk_ref: int | None = None) -> dict:
    action = "release" if release else "reject"
    iid = urllib.parse.quote(incident_id, safe="")
    return _call("POST", f"/api/control/incidents/{iid}/{action}",
                 {"operator": operator, "note": note, "desk_ref": desk_ref})


def close_incident(incident_id: str, reason: str, operator: str, note: str | None = None) -> dict:
    """Desk resolved/cancelled: close the responder job and free the ambulance."""
    iid = urllib.parse.quote(incident_id, safe="")
    return _call("POST", f"/api/control/incidents/{iid}/close", {"reason": reason, "operator": operator, "note": note})


def set_auto_approve(enabled: bool) -> dict:
    return _call("POST", "/api/control/auto-approve", {"enabled": enabled})


def evidence(filename: str):
    name = urllib.parse.quote(os.path.basename(filename), safe="")
    return _call("GET", f"/api/control/evidence/{name}", raw=True, timeout=10)


def push_evidence(portal_incident_id: str, data: bytes, content_type: str,
                  device_id: str, seq: int, captured_at: float) -> dict:
    """Upload one evidence photo to the responder server (shown on the Police portal)."""
    iid = urllib.parse.quote(portal_incident_id, safe="")
    req = urllib.request.Request(
        f"{VEGANODI_URL}/api/control/incidents/{iid}/evidence", data=data, method="POST",
        headers={"Content-Type": content_type or "image/jpeg", "X-Control-Key": CONTROL_KEY,
                 "X-Device-Id": str(device_id), "X-Seq": str(seq), "X-Captured-At": str(captured_at)},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        raise PortalError(f"responder backend rejected evidence: {e.code}", e.code)
    except (urllib.error.URLError, OSError) as e:
        raise PortalError(f"responder backend unreachable at {VEGANODI_URL} ({e})", 503)
