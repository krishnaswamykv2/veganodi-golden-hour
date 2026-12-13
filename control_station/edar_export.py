"""eDAR-style JSON draft of one desk incident.

A format-ready draft only: it is NOT submitted to any government system, and the field
names are the team's own mapping, not the official eDAR schema. No phone numbers and no
number plates are included."""
from datetime import datetime, timezone

STATUS = "format-ready draft, not submitted to any government system"
SCHEMA_NOTE = "eDAR-style field mapping by the VegaNodi team; not the official eDAR schema"


def _iso(t):
    if not isinstance(t, (int, float)):
        return None
    return datetime.fromtimestamp(t, tz=timezone.utc).isoformat(timespec="seconds")


def build_draft(inc: dict, scene_lines: list | None = None) -> dict:
    """inc: the desk view of an incident (app._desk_view + notifications/evidence lists)."""
    t = inc.get("triage") or {}
    gh = inc.get("golden_hour") or {}
    return {
        "_status": STATUS,
        "_schema_note": SCHEMA_NOTE,
        "_generated_at": _iso(datetime.now(timezone.utc).timestamp()),
        "desk_incident_id": inc.get("id"),
        "incident_type": inc.get("type"),
        "desk_status": inc.get("status"),
        "source": inc.get("source"),
        "location": {"city": inc.get("city"), "zone": inc.get("zone"),
                     "lat": inc.get("lat"), "lon": inc.get("lon")},
        "times_utc": {"crash": _iso(inc.get("crash_at")), "desk_received": _iso(inc.get("created_at")),
                      "confirmed": _iso(inc.get("confirmed_at"))},
        "golden_hour_stages": [{"stage": s.get("label"), "at_utc": _iso(s.get("at")), "t_plus_s": s.get("t_plus_s")}
                               for s in gh.get("stages") or []],
        "triage": {"tier": t.get("tier", "UNKNOWN"), "confidence": t.get("confidence"),
                   "impact_speed_kmh": t.get("closing_speed_kmh"), "speed_label": t.get("speed_label"),
                   "impact_type": t.get("impact_type"), "ambulance_recommended": t.get("ambulance"),
                   "note": "dispatch-support estimate, not a medical diagnosis"},
        "detection": {"fused_confidence": inc.get("max_conf"), "devices": inc.get("device_ids"),
                      "event_count": inc.get("event_count")},
        "scene_ai_observed_verify_on_scene": scene_lines or [],
        "evidence_photo_count": len(inc.get("evidence") or []) or inc.get("evidence_count") or 0,
        "responders_alerted_roles": sorted({n.get("role") for n in inc.get("notifications") or [] if n.get("ok")}),
        "operator": inc.get("handled_by"),
        "operator_notes": inc.get("notes") or "",
    }
