"""Golden Hour clock: one timeline per incident, built only from timestamps that already
exist (camera confirmation / desk creation, operator confirm, ambulance workflow history).
A stage that has not happened is null; times are never invented.

Stages:
  crash       - camera: when the pipeline confirmed the crash (crash_at); pole/SOS: when the desk got it
  confirmed   - operator confirmed (desk) / released (responder gate)
  dispatched  - the job reached an ambulance crew (workflow 'pending_ambulance_accept')
  at_scene    - 'arrived_at_scene'
  at_hospital - 'arrived_at_hospital'
"""
import time
from datetime import datetime

GOLDEN_HOUR_S = 3600
STAGES = [("crash", "Crash"), ("confirmed", "Confirmed"), ("dispatched", "Dispatched"),
          ("at_scene", "At scene"), ("at_hospital", "At hospital")]
WORKFLOW_STAGE = {"pending_ambulance_accept": "dispatched", "arrived_at_scene": "at_scene",
                  "arrived_at_hospital": "at_hospital"}


def epoch(value):
    """Epoch seconds from a number or an ISO timestamp string; None if unusable."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except ValueError:
        return None


def timeline(crash_at, confirmed_at=None, history=None, now=None):
    now = time.time() if now is None else now
    at = {"crash": epoch(crash_at), "confirmed": epoch(confirmed_at)}
    for h in history or []:
        key = WORKFLOW_STAGE.get(h.get("status"))
        if key and at.get(key) is None:
            at[key] = epoch(h.get("at"))
    start = at["crash"]
    stages = []
    for key, label in STAGES:
        t = at.get(key)
        stages.append({"key": key, "label": label, "at": t,
                       "t_plus_s": round(t - start) if (t is not None and start is not None) else None})
    end = at.get("at_hospital")
    running = start is not None and end is None
    elapsed = None if start is None else round((end if end is not None else now) - start)
    return {"start": start, "stages": stages, "running": running, "elapsed_s": elapsed,
            "left_s": None if elapsed is None else GOLDEN_HOUR_S - elapsed,
            "note": "From recorded timestamps; demo fleet and hospitals are simulated."}
