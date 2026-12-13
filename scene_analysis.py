"""
Scene analysis: what police and responders need to know about an accident scene,
without identifying anyone.

Two sources, merged into one "scene" record:
  1. POLE HINT  (sent with the LoRa alert; the pole runs YOLO + tracking on-device)
       sc = {"v": [["car","red"], ["motorcycle","blue"]],   vehicles (type, colour)
             "p": 2, "d": 1,                                 people in view, people down
             "b": {"backpack": 1, "cell phone": 1},          belongings
             "f": {"cls": "truck", "col": "white", "dir": "S", "t": 1792600000}}  vehicle that LEFT
     Only the pole/camera sees motion, so "f" (hit-and-run) comes from tracking, never from a photo.
  2. PHOTO      (evidence snapshot, analysed on the laptop)
       YOLO (offline): vehicles + colour, people + posture (lying vs standing), belongings
       Gemini (if GEMINI_API_KEY): hazards from a fixed list, vehicle damage side, helmet use
       Plates: only when PLATE_READING=1. Stored separately, served to police only.

Every finding is AI-observed and must be verified on scene. Unknown is reported as unknown.
Never: faces, identities, names, ages, gender, fault or blame.
"""
import io
import json
import os
import re
import time

VEHICLES = {"car", "motorcycle", "bus", "truck", "bicycle"}
BELONGINGS = {"backpack", "handbag", "suitcase", "cell phone", "umbrella"}
HAZARDS = ["smoke", "fire", "fluid_leak", "debris", "lane_blocked", "overturned_vehicle"]
HAZARD_LABEL = {"smoke": "Smoke visible", "fire": "Fire", "fluid_leak": "Fluid leak",
                "debris": "Debris on road", "lane_blocked": "Lane blocked",
                "overturned_vehicle": "Vehicle overturned"}
FIRE_RISK = {"smoke", "fire", "fluid_leak"}
COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
COMPASS_LABEL = {"N": "north", "NE": "north-east", "E": "east", "SE": "south-east",
                 "S": "south", "SW": "south-west", "W": "west", "NW": "north-west"}
PLATE_RE = re.compile(r"([A-Z_]{2})\s?([\d_]{1,2})\s?([A-Z_]{0,3})\s?([\d_]{1,4})(?![\w])")

_yolo_model = None
_yolo_failed = False


def plates_enabled():
    return os.getenv("PLATE_READING", "0").strip().lower() in ("1", "true", "yes", "on")


def empty_scene():
    return {"vehicles": [], "people": {"count": None, "down": None},
            "belongings": [], "hazards": [], "hazards_assessed": False,
            "helmet_missing": None, "hit_and_run": None, "sources": [], "updated_at": time.time()}


# ------------------------------------------------------------------ pole hint
def from_pole_hint(sc, device_id=None, ts=None):
    """Compact pole summary -> scene record."""
    if not isinstance(sc, dict):
        return None
    s = empty_scene()
    s["sources"] = [f"pole:{device_id}" if device_id else "pole"]
    for v in sc.get("v") or []:
        if isinstance(v, (list, tuple)) and v:
            s["vehicles"].append({"type": str(v[0]), "colour": str(v[1]) if len(v) > 1 else None,
                                  "damage": None, "seen_by": device_id})
    if sc.get("p") is not None:
        s["people"]["count"] = int(sc["p"])
    if sc.get("d") is not None:
        s["people"]["down"] = int(sc["d"])
    for item, n in (sc.get("b") or {}).items():
        s["belongings"].append({"item": str(item), "count": int(n)})
    f = sc.get("f")
    if isinstance(f, dict) and f.get("cls"):
        d = str(f.get("dir") or "").upper()
        s["hit_and_run"] = {"vehicle": str(f["cls"]), "colour": f.get("col"),
                            "direction": d if d in COMPASS else None,
                            "at": float(f.get("t") or ts or time.time()), "seen_by": device_id}
    return s


# ------------------------------------------------------------------ photo: YOLO
def _yolo():
    global _yolo_model, _yolo_failed
    if _yolo_model is None and not _yolo_failed:
        try:
            from ultralytics import YOLO
            root_model = os.path.join(os.path.dirname(os.path.abspath(__file__)), "yolov8n.pt")
            default = root_model if os.path.exists(root_model) else "yolov8n.pt"
            _yolo_model = YOLO(os.getenv("SCENE_YOLO_MODEL", default))
        except Exception as e:
            print(f"[scene] YOLO unavailable ({e}); photo detections skipped")
            _yolo_failed = True
    return _yolo_model


def _load_image(img):
    from PIL import Image
    if isinstance(img, (bytes, bytearray)):
        return Image.open(io.BytesIO(img)).convert("RGB")
    return Image.open(img).convert("RGB")


def colour_name(crop):
    """Dominant body colour of a vehicle crop (centre 60%, ignores road-grey shadows)."""
    import colorsys
    w, h = crop.size
    c = crop.crop((int(w * .2), int(h * .2), int(w * .8), int(h * .8))).resize((24, 24))
    px = list(c.getdata())
    sat = [p for p in px if colorsys.rgb_to_hsv(*(v / 255 for v in p))[1] > .35 and max(p) > 50]
    if len(sat) < len(px) * .25:                      # mostly unsaturated: white / grey / black
        avg = sum(sum(p) / 3 for p in px) / len(px)
        return "white" if avg > 185 else "silver" if avg > 130 else "grey" if avg > 75 else "black"
    r = sum(p[0] for p in sat) / len(sat); g = sum(p[1] for p in sat) / len(sat); b = sum(p[2] for p in sat) / len(sat)
    hue = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)[0] * 360
    for limit, name in [(15, "red"), (40, "orange"), (65, "yellow"), (160, "green"), (255, "blue"), (290, "purple"), (335, "pink"), (361, "red")]:
        if hue < limit:
            return "brown" if name == "orange" and max(r, g, b) < 140 else name
    return None


def _yolo_scene(image):
    m = _yolo()
    if m is None:
        return None
    res = m.predict(image, conf=float(os.getenv("SCENE_CONF", "0.35")), verbose=False)[0]
    names = res.names
    s = empty_scene()
    s["sources"] = ["photo:yolo"]
    people = down = 0
    bel = {}
    crops = []
    for box, cls, conf in zip(res.boxes.xyxy.tolist(), res.boxes.cls.tolist(), res.boxes.conf.tolist()):
        n = names[int(cls)]
        x1, y1, x2, y2 = box
        if n in VEHICLES:
            crop = image.crop((int(x1), int(y1), int(x2), int(y2)))
            s["vehicles"].append({"type": n, "colour": colour_name(crop), "damage": None, "conf": round(conf, 2)})
            crops.append(crop)
        elif n == "person":
            people += 1
            if (x2 - x1) > 1.3 * (y2 - y1):          # wider than tall: lying on the road
                down += 1
        elif n in BELONGINGS:
            bel[n] = bel.get(n, 0) + 1
    s["people"] = {"count": people, "down": down}
    s["belongings"] = [{"item": k, "count": v} for k, v in bel.items()]
    s["_vehicle_crops"] = crops
    return s


# ------------------------------------------------------------------ photo: Gemini (hazards etc.)
SCENE_PROMPT = """You are assisting traffic police at a road-accident scene. Look ONLY at what is
visible in this photo. Return ONLY a raw JSON object:
{
 "hazards": [subset of %s, only those clearly visible],
 "vehicles": [{"type": "car|motorcycle|bus|truck|bicycle|auto-rickshaw|other", "colour": "...",
               "damage": "front|rear|left side|right side|roof|none visible|unknown", "overturned": true|false}],
 "people_visible": integer or null,
 "people_lying_on_road": integer or null,
 "two_wheeler_rider_without_helmet": true|false|null,
 "belongings": [{"item": "bag|phone|helmet|wallet|other", "count": integer}]%s
}
Rules: do not describe faces, identity, age, gender, ethnicity or clothing. Do not guess fault or
blame. If unsure, use null or leave a list empty. No markdown."""


def _gemini_scene(image, with_plates):
    key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not key or os.getenv("SCENE_LLM", "1") == "0":
        return None
    plate_field = (',\n "number_plates": [{"text": "plate text exactly as readable, use _ for unreadable '
                   'characters", "confidence": 0.0-1.0}]') if with_plates else ""
    prompt = SCENE_PROMPT % (json.dumps(HAZARDS), plate_field)
    try:
        from google import genai
        client = genai.Client(api_key=key)
        last = None
        for model in ["gemini-2.0-flash", "gemini-1.5-flash", "gemini-flash-latest"]:
            try:
                r = client.models.generate_content(model=model, contents=[prompt, image])
                t = r.text.strip()
                if t.startswith("```"):
                    t = t.split("```")[1].lstrip("json").strip()
                return json.loads(t)
            except Exception as e:
                last = e
        print(f"[scene] Gemini scene check failed: {last}")
    except Exception as e:
        print(f"[scene] Gemini unavailable: {e}")
    return None


def _ocr_plates(crops):
    """Optional offline plate OCR (pip install easyocr). Police-only, PLATE_READING=1."""
    try:
        import easyocr
        import numpy as np
    except ImportError:
        return []
    reader = easyocr.Reader(["en"], gpu=False, verbose=False)
    out = []
    for crop in crops:
        for _, text, conf in reader.readtext(np.array(crop)):
            norm = normalise_plate(text)
            if norm:
                out.append({"text": norm, "confidence": round(float(conf), 2)})
    return out


def normalise_plate(text):
    """Indian plate format (TN 22 AB 1234). Unreadable characters stay '_' and are never guessed."""
    t = re.sub(r"[^A-Z0-9_ ]", "", str(text).upper()).strip()
    m = PLATE_RE.search(t) if t else None
    if not m:
        return None
    state, dist, series, num = m.groups()
    if dist.isdigit():
        dist = dist.zfill(2)
    return " ".join(x for x in (state, dist, series, num) if x)


def analyze_photo(img, allow_plates=None):
    """Full photo analysis. Returns (public_scene, private) where private holds plates."""
    allow_plates = plates_enabled() if allow_plates is None else allow_plates
    try:
        image = _load_image(img)
    except Exception as e:
        return None, {}
    s = _yolo_scene(image) or empty_scene()
    crops = s.pop("_vehicle_crops", [])
    private = {}
    g = _gemini_scene(image, allow_plates)
    if g:
        s["sources"].append("photo:vision-llm")
        s["hazards"] = [h for h in (g.get("hazards") or []) if h in HAZARDS]
        s["hazards_assessed"] = True
        gv = [v for v in (g.get("vehicles") or []) if isinstance(v, dict)]
        if gv and len(gv) >= len(s["vehicles"]):
            s["vehicles"] = [{"type": v.get("type"), "colour": v.get("colour"), "damage": v.get("damage"),
                              "overturned": bool(v.get("overturned"))} for v in gv]
        elif gv:
            for v, extra in zip(s["vehicles"], gv):
                v["damage"] = extra.get("damage")
                v["overturned"] = bool(extra.get("overturned"))
        if any(v.get("overturned") for v in s["vehicles"]) and "overturned_vehicle" not in s["hazards"]:
            s["hazards"].append("overturned_vehicle")
        if g.get("people_visible") is not None:
            s["people"]["count"] = max(int(g["people_visible"]), s["people"]["count"] or 0)
        if g.get("people_lying_on_road") is not None:
            s["people"]["down"] = max(int(g["people_lying_on_road"]), s["people"]["down"] or 0)
        s["helmet_missing"] = g.get("two_wheeler_rider_without_helmet")
        if not s["belongings"]:
            s["belongings"] = [{"item": b.get("item"), "count": int(b.get("count") or 1)}
                               for b in (g.get("belongings") or []) if isinstance(b, dict) and b.get("item")]
        if allow_plates:
            private["plates"] = [{"text": normalise_plate(p.get("text")) or str(p.get("text")),
                                  "confidence": p.get("confidence")} for p in (g.get("number_plates") or [])
                                 if isinstance(p, dict) and p.get("text")]
    if allow_plates and not private.get("plates") and crops:
        private["plates"] = _ocr_plates(crops)
    if allow_plates:
        private["plates_status"] = "read" if private.get("plates") else "no plate readable"
    s["updated_at"] = time.time()
    return s, private


# ------------------------------------------------------------------ merge + text
def merge(*scenes):
    """Combine scenes from several poles/photos into one view of the same accident."""
    out = empty_scene()
    scenes = [s for s in scenes if s]
    if not scenes:
        return out
    best_v = max(scenes, key=lambda s: (len(s.get("vehicles") or []),
                                        sum(1 for v in s.get("vehicles") or [] if v.get("damage"))))
    out["vehicles"] = best_v.get("vehicles") or []
    for k in ("count", "down"):
        vals = [s["people"][k] for s in scenes if s.get("people", {}).get(k) is not None]
        out["people"][k] = max(vals) if vals else None
    bel = {}
    for s in scenes:
        for b in s.get("belongings") or []:
            bel[b["item"]] = max(bel.get(b["item"], 0), int(b.get("count") or 1))
    out["belongings"] = [{"item": k, "count": v} for k, v in bel.items()]
    out["hazards"] = sorted({h for s in scenes for h in s.get("hazards") or []}, key=HAZARDS.index)
    out["hazards_assessed"] = any(s.get("hazards_assessed") for s in scenes)
    hm = [s.get("helmet_missing") for s in scenes if s.get("helmet_missing") is not None]
    out["helmet_missing"] = any(hm) if hm else None
    hr = [s["hit_and_run"] for s in scenes if s.get("hit_and_run")]
    out["hit_and_run"] = sorted(hr, key=lambda h: h.get("at") or 0)[0] if hr else None
    out["sources"] = sorted({src for s in scenes for src in s.get("sources") or []})
    out["updated_at"] = time.time()
    return out


def merge_private(*privs):
    plates, seen = [], set()
    status = None
    for p in privs:
        if not p:
            continue
        status = status or p.get("plates_status")
        for pl in p.get("plates") or []:
            if pl.get("text") and pl["text"] not in seen:
                seen.add(pl["text"]); plates.append(pl)
    out = {"plates": plates}
    if plates:
        out["plates_status"] = "read"
    elif status:
        out["plates_status"] = status
    return out


def hit_and_run_text(hr):
    if not hr:
        return ""
    desc = " ".join(x for x in (hr.get("colour"), hr.get("vehicle")) if x) or "vehicle"
    where = f" heading {COMPASS_LABEL.get(hr.get('direction'), 'away')}" if hr.get("direction") else ""
    when = time.strftime(" at %H:%M", time.localtime(hr["at"])) if hr.get("at") else ""
    return f"Possible hit-and-run: {desc} left the scene{where}{when}"


def summary_lines(s):
    """Short factual lines for reports and SMS (no plates)."""
    if not s:
        return []
    lines = []
    if s.get("hit_and_run"):
        lines.append(hit_and_run_text(s["hit_and_run"]))
    if s.get("vehicles"):
        parts = []
        for v in s["vehicles"]:
            d = " ".join(x for x in (v.get("colour"), v.get("type")) if x)
            if v.get("overturned"):
                d += " (overturned)"
            elif v.get("damage") and v["damage"] not in ("unknown", "none visible"):
                d += f" ({v['damage']} damage)"
            parts.append(d)
        lines.append("Vehicles: " + ", ".join(parts))
    p = s.get("people") or {}
    if p.get("count") is not None:
        lines.append(f"People in view: {p['count']}" + (f", {p['down']} on the road" if p.get("down") else ""))
    if s.get("helmet_missing"):
        lines.append("Two-wheeler rider without helmet (head injury likely)")
    if s.get("belongings"):
        lines.append("Belongings at scene: " + ", ".join(f"{b['count']} {b['item']}" for b in s["belongings"]))
    if s.get("hazards"):
        lines.append("Hazards: " + ", ".join(HAZARD_LABEL.get(h, h) for h in s["hazards"]))
    return lines


def needs_fire_service(s):
    return bool(s and FIRE_RISK & set(s.get("hazards") or []))


SEV_RANK = {"moderate": 1, "severe": 2, "critical": 3}


def severity_from_scene(s):
    """Escalate-only hint: people lying on the road / overturned vehicle / no helmet."""
    if not s:
        return None
    down = (s.get("people") or {}).get("down") or 0
    if down >= 2:
        return "critical"
    if down >= 1 or s.get("helmet_missing") or "overturned_vehicle" in (s.get("hazards") or []):
        return "severe"
    return None


def escalate(current, hint):
    if hint and SEV_RANK.get(hint, 0) > SEV_RANK.get(current, 0):
        return hint
    return current


def compass_from_velocity(vx, vy, camera_heading_deg=0.0):
    """Image velocity -> compass. Up in the frame = the direction the camera faces."""
    import math
    if abs(vx) + abs(vy) < 1e-6:
        return None
    bearing = (math.degrees(math.atan2(vx, -vy)) + camera_heading_deg) % 360
    return COMPASS[int((bearing + 22.5) // 45) % 8]
