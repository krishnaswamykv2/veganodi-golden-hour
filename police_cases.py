"""
Police case workflow for each released incident.

    open -> patrol_assigned -> on_scene -> evidence_collected -> report_filed -> closed

* A case (case number VN-<CITY>-<YEAR>-<NNNN>) opens automatically when the Control Station
  releases an incident to the portals.
* "Assign patrol" picks the nearest free patrol unit (fictional demo fleet), tracked on the map.
* A scene checklist and officer notes are kept on the case.
* The AI preliminary report is a DRAFT built only from recorded facts. It never assigns fault
  or blame and never identifies anyone. The officer edits and approves it; only an approved
  report can be filed.
"""
import json
import math
import os
import threading
import time

STATE_FILE = "police_cases.json"
_lock = threading.RLock()

STATUSES = ["open", "patrol_assigned", "on_scene", "evidence_collected", "report_filed", "closed"]
STATUS_LABELS = {
    "open": "Case opened",
    "patrol_assigned": "Patrol assigned",
    "on_scene": "Patrol on scene",
    "evidence_collected": "Evidence collected",
    "report_filed": "Report filed",
    "closed": "Case closed",
}
CHECKLIST = [
    ("scene_secured", "Scene secured / traffic diverted"),
    ("injured_attended", "Injured handed to ambulance"),
    ("witnesses_noted", "Witness details noted"),
    ("photos_reviewed", "Evidence photos reviewed"),
    ("belongings_secured", "Belongings secured"),
    ("vehicles_towed", "Vehicles moved / towed"),
]
CITY_CODE = {"chennai": "CHN", "coimbatore": "CBE", "trichy": "TRY"}

# Fictional demo patrol fleet (Police Control Room vehicles)
PATROL_UNITS = [
    {"id": "PCR-CHN-11", "name": "Chromepet PCR", "lat": 12.9530, "lon": 80.1420, "crew": 2},
    {"id": "PCR-CHN-14", "name": "Pallavaram PCR", "lat": 12.9690, "lon": 80.1510, "crew": 2},
    {"id": "PCR-CHN-21", "name": "Airport PCR", "lat": 12.9800, "lon": 80.1620, "crew": 2},
    {"id": "PCR-CBE-03", "name": "Avinashi Rd PCR", "lat": 11.0200, "lon": 76.9650, "crew": 2},
    {"id": "PCR-TRY-05", "name": "Trichy Junction PCR", "lat": 10.7700, "lon": 78.8000, "crew": 2},
]
PATROL_TRAVEL_S = 40


def _km(a_lat, a_lon, b_lat, b_lon):
    r = 6371.0
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    dp, dl = p2 - p1, math.radians(b_lon - a_lon)
    x = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(x))


def _load():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"cases": {}, "seq": {}}


def _save(st):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=2)
    os.replace(tmp, STATE_FILE)


def sync(incidents):
    """Open a case for every released incident that has none. Returns all cases by incident."""
    with _lock:
        st = _load()
        by_inc = {c["incident_id"]: c for c in st["cases"].values()}
        changed = False
        for inc in incidents:
            iid = inc.get("incident_id")
            if not iid or iid in by_inc:
                continue
            city = (inc.get("city") or "").lower()
            code = CITY_CODE.get(city, "GEN")
            year = time.strftime("%Y")
            key = f"{code}-{year}"
            st["seq"][key] = st["seq"].get(key, 0) + 1
            case_no = f"VN-{code}-{year}-{st['seq'][key]:04d}"
            now = time.time()
            st["cases"][case_no] = {
                "case_no": case_no, "incident_id": iid, "city": city or None,
                "status": "open", "opened_at": now,
                "history": [{"status": "open", "at": now, "by": "system"}],
                "unit": None, "checklist": {k: None for k, _ in CHECKLIST},
                "notes": [], "draft": None, "report": None,
            }
            by_inc[iid] = st["cases"][case_no]
            changed = True
        if changed:
            _save(st)
        return by_inc


def get(case_no):
    with _lock:
        return _load()["cases"].get(case_no)


def _mutate(case_no, fn):
    with _lock:
        st = _load()
        c = st["cases"].get(case_no)
        if c is None:
            raise KeyError(case_no)
        result = fn(c, st)
        _save(st)
        return c, result


def _advance(c, status, by):
    if STATUSES.index(status) <= STATUSES.index(c["status"]):
        return False
    c["status"] = status
    c["history"].append({"status": status, "at": time.time(), "by": by})
    return True


def assign_patrol(case_no, lat, lon, by):
    def fn(c, st):
        if c.get("unit"):
            return c["unit"]
        busy = {x["unit"]["id"] for x in st["cases"].values()
                if x.get("unit") and x["status"] not in ("report_filed", "closed")}
        free = [u for u in PATROL_UNITS if u["id"] not in busy] or PATROL_UNITS
        unit = min(free, key=lambda u: _km(lat, lon, u["lat"], u["lon"]))
        dist = _km(lat, lon, unit["lat"], unit["lon"])
        c["unit"] = {**unit, "assigned_at": time.time(), "distance_km": round(dist, 2),
                     "eta_min": round(dist / 30 * 60, 1), "target": {"lat": lat, "lon": lon}}
        _advance(c, "patrol_assigned", by)
        return c["unit"]
    return _mutate(case_no, fn)


def unit_position(c):
    u = c.get("unit")
    if not u:
        return None
    t = u.get("target") or {}
    if c["status"] != "patrol_assigned":
        return {"lat": t.get("lat"), "lon": t.get("lon")}
    k = max(0.0, min(1.0, (time.time() - u["assigned_at"]) / PATROL_TRAVEL_S))
    return {"lat": u["lat"] + (t["lat"] - u["lat"]) * k, "lon": u["lon"] + (t["lon"] - u["lon"]) * k}


def set_status(case_no, status, by):
    if status not in STATUSES:
        raise ValueError("unknown status")

    def fn(c, st):
        if status == "report_filed" and not (c.get("report") or {}).get("approved_by"):
            raise PermissionError("approve the report before filing it")
        if status == "patrol_assigned" and not c.get("unit"):
            raise PermissionError("assign a patrol unit first")
        return _advance(c, status, by)
    return _mutate(case_no, fn)


def set_check(case_no, item, done, by):
    if item not in dict(CHECKLIST):
        raise ValueError("unknown checklist item")

    def fn(c, st):
        c["checklist"][item] = {"at": time.time(), "by": by} if done else None
    return _mutate(case_no, fn)


def add_note(case_no, text, by):
    text = (text or "").strip()[:1000]
    if not text:
        raise ValueError("empty note")

    def fn(c, st):
        c["notes"].append({"text": text, "by": by, "at": time.time()})
    return _mutate(case_no, fn)


def save_draft(case_no, text, source, by):
    def fn(c, st):
        if (c.get("report") or {}).get("approved_by"):
            raise PermissionError("report already approved")
        c["draft"] = {"text": text, "source": source, "generated_at": time.time(), "edited_by": by}
    return _mutate(case_no, fn)


def approve(case_no, text, by):
    def fn(c, st):
        if not (text or "").strip():
            raise ValueError("report text required")
        c["report"] = {"text": text.strip(), "approved_by": by, "approved_at": time.time()}
        c["draft"] = {**(c.get("draft") or {}), "text": text.strip()}
    return _mutate(case_no, fn)


# ------------------------------------------------------------------ AI preliminary report
REPORT_PROMPT = """You are drafting a PRELIMINARY road-accident report for a police officer to review.
Use ONLY the facts in the JSON below. Write plain text with these headings, each followed by 1-4
short lines: CASE SUMMARY, TIME AND PLACE, DETECTION AND CONFIRMATION, EVIDENCE,
SCENE OBSERVATIONS (AI-OBSERVED, TO BE VERIFIED), VEHICLE DAMAGE (ESTIMATED), RESPONSE TIMELINE,
OFFICER ACTIONS, OFFICER NOTES, POINTS TO VERIFY.
Strict rules: never assign fault, blame or cause; never speculate about intent, speed of a
specific driver or who was responsible; never identify or describe any person (no names, ages,
gender, appearance); never include number plates; say "not recorded" when a fact is missing.
End with the line: DRAFT - generated from recorded data; to be verified and approved by the investigating officer.
FACTS:
"""


def _facts(case, inc, activity):
    sc = inc.get("scene") or {}
    import scene_analysis
    timeline = []
    for a in sorted(activity, key=lambda x: x.get("timestamp", "")):
        if a.get("event_type") in ("collision_confirmed", "control_released", "responder_update", "evidence",
                                   "hit_and_run", "control_closed", "response_planner"):
            timeline.append(f"{a.get('timestamp')}: {a.get('message')}")
    for h in case["history"]:
        timeline.append(f"{time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(h['at']))}: Police - "
                        f"{STATUS_LABELS[h['status']]} ({h['by']})")
    return {
        "case_no": case["case_no"], "incident_ref": inc.get("incident_id"), "desk_ref": inc.get("desk_ref"),
        "recorded_at": inc.get("timestamp"), "location": inc.get("location"),
        "area": f"{inc.get('city') or ''} {inc.get('zone') or ''}".strip() or None,
        "event_type": inc.get("event_type") or "road crash",
        "severity_assessed": inc.get("severity"),
        "detected_by": inc.get("device_ids") or (["camera node"] if inc.get("source") != "control_station" else []),
        "fused_confidence": inc.get("pole_conf"),
        "confirmed_by": inc.get("confirmed_by"), "operator_note": inc.get("operator_notes"),
        "evidence_photos": len(inc.get("evidence") or []) or (1 if inc.get("photo_path") else 0),
        "scene_observations": scene_analysis.summary_lines(sc),
        "vehicle_damage": (inc.get("damage_assessment") or {}).get("indicators_observed") or [],
        "damage_level": (inc.get("damage_assessment") or {}).get("damage_level"),
        "hospital": (inc.get("recommended_hospital") or {}).get("name"),
        "patrol_unit": (case.get("unit") or {}).get("id"),
        "checklist_done": [label for k, label in CHECKLIST if case["checklist"].get(k)],
        "checklist_pending": [label for k, label in CHECKLIST if not case["checklist"].get(k)],
        "officer_notes": [n["text"] for n in case["notes"]],
        "timeline": timeline[-25:],
    }


def _template(f):
    def line(v):
        return v if v not in (None, "", []) else "not recorded"
    loc = f.get("location") or {}
    out = [f"PRELIMINARY ACCIDENT REPORT - {f['case_no']}", ""]
    out += ["CASE SUMMARY",
            f"{str(f['event_type']).replace('_', ' ').capitalize()} recorded by the VegaNodi system"
            f"{' (desk #' + str(f['desk_ref']) + ')' if f.get('desk_ref') else ''}. Assessed severity: {line(f['severity_assessed'])}.", ""]
    out += ["TIME AND PLACE", f"Recorded at: {line(f['recorded_at'])}",
            f"Location: {loc.get('lat')}, {loc.get('lon')} {('(' + f['area'] + ')') if f.get('area') else ''}", ""]
    conf = f"{round(f['fused_confidence'] * 100)}%" if isinstance(f.get("fused_confidence"), (int, float)) else "not recorded"
    out += ["DETECTION AND CONFIRMATION", f"Detected by: {', '.join(f['detected_by']) or 'not recorded'} (fused confidence {conf})",
            f"Confirmed by Control Station operator: {line(f['confirmed_by'])}",
            f"Operator note: {line(f['operator_note'])}", ""]
    out += ["EVIDENCE", f"{f['evidence_photos']} evidence photo(s) attached to the case file.", ""]
    out += ["SCENE OBSERVATIONS (AI-OBSERVED, TO BE VERIFIED)"] + (f["scene_observations"] or ["not recorded"]) + [""]
    out += ["VEHICLE DAMAGE (ESTIMATED)",
            (f"{f['damage_level']}: {', '.join(f['vehicle_damage'])}" if f["vehicle_damage"] else "not recorded"), ""]
    out += ["RESPONSE TIMELINE"] + (f["timeline"] or ["not recorded"]) + [""]
    out += ["OFFICER ACTIONS", f"Patrol unit: {line(f['patrol_unit'])}",
            "Completed: " + (", ".join(f["checklist_done"]) or "none yet"), ""]
    out += ["OFFICER NOTES"] + ([f"- {n}" for n in f["officer_notes"]] or ["none"]) + [""]
    pts = [f"Pending: {p}" for p in f["checklist_pending"]] + [
        "Confirm all AI-observed scene details on site.",
        "Establish the sequence of events through witness statements and evidence.",
    ]
    out += ["POINTS TO VERIFY"] + [f"- {p}" for p in pts] + [""]
    out += ["DRAFT - generated from recorded data; to be verified and approved by the investigating officer."]
    return "\n".join(out)


def generate_draft(case, inc, activity):
    """Returns (text, source). Gemini when configured, otherwise a factual template."""
    facts = _facts(case, inc, activity)
    key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if key:
        try:
            from google import genai
            client = genai.Client(api_key=key)
            for model in ["gemini-2.0-flash", "gemini-1.5-flash", "gemini-flash-latest"]:
                try:
                    r = client.models.generate_content(model=model, contents=REPORT_PROMPT + json.dumps(facts, indent=1))
                    text = (r.text or "").strip()
                    if text:
                        if "DRAFT" not in text.upper().splitlines()[-1]:
                            text += "\n\nDRAFT - generated from recorded data; to be verified and approved by the investigating officer."
                        return f"PRELIMINARY ACCIDENT REPORT - {case['case_no']}\n\n" + text, f"llm ({model})"
                except Exception:
                    continue
        except Exception:
            pass
    return _template(facts), "template"


# ------------------------------------------------------------------ PDF
def _latin(s):
    rep = {"—": "-", "–": "-", "→": "->", "↔": "<->", "’": "'", "‘": "'",
           "“": '"', "”": '"', "•": "-", "·": "-", "…": "...", "✓": "v"}
    s = "".join(rep.get(ch, ch) for ch in str(s))
    return s.encode("latin-1", "replace").decode("latin-1")


def build_pdf(case, inc, evidence_paths):
    from fpdf import FPDF
    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(True, margin=15)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 15)
    pdf.cell(0, 9, _latin(f"VegaNodi - Police case file {case['case_no']}"), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 9)
    pdf.set_text_color(90, 90, 90)
    pdf.cell(0, 5, _latin(f"Incident {inc.get('incident_id')} - status: {STATUS_LABELS[case['status']]} - "
                         f"printed {time.strftime('%Y-%m-%d %H:%M')}"), new_x="LMARGIN", new_y="NEXT")
    pdf.set_text_color(0, 0, 0)
    pdf.ln(3)
    rep = case.get("report") or {}
    text = rep.get("text") or (case.get("draft") or {}).get("text") or "No report drafted yet."
    if rep.get("approved_by"):
        pdf.set_font("Helvetica", "B", 10)
        pdf.cell(0, 6, _latin(f"Approved by {rep['approved_by']} on {time.strftime('%Y-%m-%d %H:%M', time.localtime(rep['approved_at']))}"),
                 new_x="LMARGIN", new_y="NEXT")
    else:
        pdf.set_font("Helvetica", "B", 10)
        pdf.set_text_color(180, 60, 0)
        pdf.cell(0, 6, "UNAPPROVED DRAFT", new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(0, 0, 0)
    pdf.ln(1)
    for raw in text.splitlines():
        line = _latin(raw)
        is_head = line.isupper() and len(line) < 70 and line.strip()
        pdf.set_font("Helvetica", "B" if is_head else "", 10.5 if is_head else 10)
        if is_head:
            pdf.ln(1.5)
        pdf.multi_cell(0, 5.2, line or " ", new_x="LMARGIN", new_y="NEXT")
    if evidence_paths:
        pdf.add_page()
        pdf.set_font("Helvetica", "B", 12)
        pdf.cell(0, 8, "Evidence photos", new_x="LMARGIN", new_y="NEXT")
        y = pdf.get_y()
        for i, (path, cap) in enumerate(evidence_paths[:4]):
            x = 12 + (i % 2) * 96
            if i and i % 2 == 0:
                y += 78
            try:
                pdf.image(path, x=x, y=y, w=90)
                pdf.set_xy(x, y + 68)
                pdf.set_font("Helvetica", "", 8)
                pdf.cell(90, 4, _latin(cap))
            except Exception:
                continue
    return bytes(pdf.output())
