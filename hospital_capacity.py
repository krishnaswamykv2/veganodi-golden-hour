"""
Live hospital availability, set by hospital staff in the Hospital portal.

    trauma_bay      "free" | "full"        (only meaningful for trauma centres)
    icu_beds_free   int                    (only meaningful for ICU hospitals)
    er_status       "open" | "diverting"   (diverting = not taking emergency arrivals)

The response planner uses this: a hospital that cannot take the patient right now is
skipped, even if it is the closest capable one. Defaults: everything available, so the
system behaves exactly as before until a hospital reports otherwise.
"""
import json
import os
import threading
import time

STATE_FILE = "hospital_capacity.json"
_lock = threading.RLock()


def _default(h):
    return {"trauma_bay": "free" if h.get("trauma_center") else "n/a",
            "icu_beds_free": 4 if h.get("icu") else 0,
            "er_status": "open", "updated_at": None, "updated_by": None}


def load_all(hospitals):
    with _lock:
        try:
            with open(STATE_FILE) as f:
                saved = json.load(f)
        except (OSError, ValueError):
            saved = {}
    return {h["name"]: {**_default(h), **saved.get(h["name"], {})} for h in hospitals}


def update(hospitals, name, changes, by="hospital"):
    names = {h["name"]: h for h in hospitals}
    if name not in names:
        raise KeyError(name)
    with _lock:
        try:
            with open(STATE_FILE) as f:
                saved = json.load(f)
        except (OSError, ValueError):
            saved = {}
        cur = {**_default(names[name]), **saved.get(name, {})}
        if "trauma_bay" in changes and names[name].get("trauma_center"):
            cur["trauma_bay"] = "full" if changes["trauma_bay"] == "full" else "free"
        if "icu_beds_free" in changes and names[name].get("icu"):
            cur["icu_beds_free"] = max(0, min(99, int(changes["icu_beds_free"])))
        if "er_status" in changes:
            cur["er_status"] = "diverting" if changes["er_status"] == "diverting" else "open"
        cur["updated_at"] = time.time()
        cur["updated_by"] = by
        saved[name] = cur
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(saved, f, indent=2)
        os.replace(tmp, STATE_FILE)
        return cur


def reset():
    with _lock:
        try:
            os.remove(STATE_FILE)
        except OSError:
            pass


def why_unavailable(h, cap, requirement):
    """None if the hospital can take this patient now, otherwise a short reason."""
    if cap.get("er_status") == "diverting":
        return "ER diverting"
    if requirement.get("trauma_center") and cap.get("trauma_bay") == "full":
        return "trauma bay full"
    if requirement.get("icu") and int(cap.get("icu_beds_free") or 0) <= 0:
        return "no ICU bed"
    return None
