

import argparse
import itertools
import json
import os
import shutil
import time
from datetime import datetime

from motion_forecast import TrackManager
from risk_engine import scene_understanding, fuzzy_risk, StateManager, CLASS_WEIGHT
from collision_confidence import CollisionConfidenceEstimator
from response_planner import ResponsePlanner
from emergency_call import place_emergency_call
from llm_engine import generate_incident_reports
from damage_assessment import assess_vehicle_damage
import scene_analysis
from risk_engine import FRAME_WIDTH, FRAME_HEIGHT
from frame_grouping import FrameGrouper, frame_inputs
import measured_velocity
from speed_estimator import SpeedEstimator
import triage as impact_triage
from rider_down import RiderDownWatcher



CAMERA_LAT = 10.7597
CAMERA_LON = 78.8147
EVIDENCE_DIR = "incident_evidence"
STALE_FRAME_S = 10.0   # latest_frame.jpg older than this is not used as evidence

EMERGENCY_CONTACT_NUMBER = "+919000000000"
ACTIVITY_LOG_FILE = "activity_log.jsonl"


def log_activity(event_type, message, incident_id=None):
   
    entry = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "event_type": event_type,   # e.g. "collision_confirmed", "dispatch",
                                     # "emergency_call", "llm_reports"
        "message": message,
        "incident_id": incident_id,
    }
    try:
        with open(ACTIVITY_LOG_FILE, "a") as f:
            f.write(json.dumps(entry) + "\n")
    except OSError:
        pass  # never let logging itself break the pipeline


def capture_evidence_photo(incident_id):
    
    os.makedirs(EVIDENCE_DIR, exist_ok=True)
    src = "latest_frame.jpg"
    if not os.path.exists(src):
        return None
    if time.time() - os.path.getmtime(src) > STALE_FRAME_S:
        return None            # left over from an earlier run: not evidence of this crash
    dest = os.path.join(EVIDENCE_DIR, f"incident_{incident_id}.jpg")
    shutil.copyfile(src, dest)
    return dest


# Who alerts responders?
#   desk (default): the Control Station desk is the single dispatch channel. It sends SMS
#                   when the operator confirms/releases, so no call or dispatch here.
#   standalone:     this pipeline calls/dispatches by itself (no Control Station running).
DISPATCH_MODE = os.getenv("DISPATCH_MODE", "desk").lower()

CONFIRM_COOLDOWN_S = float(os.getenv("CONFIRM_COOLDOWN_S", "60"))  # same pair, same crash
SCENE_UPDATES_FILE = "scene_updates.jsonl"   # append-only; server.py merges it into incidents
CAMERA_HEADING_DEG = float(os.getenv("CAMERA_HEADING_DEG", "0"))  # compass direction the camera faces


def append_scene_update(incident_id, **fields):
    """Late scene facts (e.g. hit-and-run seen seconds after impact) from this process.
    Append-only so it never races with the API server rewriting incidents_log.jsonl."""
    try:
        with open(SCENE_UPDATES_FILE, "a") as f:
            f.write(json.dumps({"incident_id": incident_id, "at": time.time(), **fields}) + "\n")
    except OSError:
        pass


class FleeWatcher:
    """After a confirmed collision, watch the vehicles involved. A vehicle that keeps moving
    and leaves the frame instead of stopping is flagged as a possible hit-and-run."""
    WATCH_S = 10.0          # how long after impact we keep watching
    GONE_S = 1.2            # unseen this long = left the frame
    MIN_SPEED = 60.0        # px/s while leaving (a stopped vehicle drifts < this)
    EDGE = 0.15             # last seen within 15% of a frame edge

    def __init__(self):
        self.watches = []

    def start(self, incident_id, ids, metas, colours, t0):
        self.watches.append({"incident_id": incident_id, "t0": t0, "done": False,
                             "objs": {oid: {"meta": metas[oid], "colour": colours.get(oid), "last": None}
                                      for oid in ids if metas[oid].get("class_name") in scene_analysis.VEHICLES}})

    def update(self, track_manager, timestamp):
        for w in self.watches:
            if w["done"] or timestamp - w["t0"] > self.WATCH_S:
                w["done"] = True
                continue
            for oid, o in w["objs"].items():
                tr = track_manager.get(oid)
                seen = track_manager.last_seen.get(oid)
                if tr is not None and seen is not None and timestamp - seen <= self.GONE_S:
                    x, y = tr.position(); vx, vy = tr.velocity()
                    o["last"] = (x, y, vx, vy, seen)
                    continue
                if not o["last"] or timestamp - w["t0"] < 1.5:
                    continue
                x, y, vx, vy, seen = o["last"]
                speed = (vx * vx + vy * vy) ** 0.5
                near_edge = (x < FRAME_WIDTH * self.EDGE or x > FRAME_WIDTH * (1 - self.EDGE) or
                             y < FRAME_HEIGHT * self.EDGE or y > FRAME_HEIGHT * (1 - self.EDGE))
                if speed >= self.MIN_SPEED and near_edge:
                    hr = {"vehicle": o["meta"].get("class_name"), "colour": o["colour"],
                          "direction": scene_analysis.compass_from_velocity(vx, vy, CAMERA_HEADING_DEG),
                          "at": seen, "seen_by": "camera"}
                    append_scene_update(w["incident_id"], hit_and_run=hr)
                    log_activity("hit_and_run", scene_analysis.hit_and_run_text(hr), w["incident_id"])
                    print(f"    !!! {scene_analysis.hit_and_run_text(hr)} !!!")
                    w["done"] = True
                    break
        self.watches = [w for w in self.watches if not w["done"]]


FLEE = FleeWatcher()


def _vehicle_colours_from_photo(photo_path, bboxes):
    """Colour of each involved vehicle, from the evidence frame (bboxes are in detector pixels)."""
    out = {}
    if not photo_path or not os.path.exists(photo_path):
        return out
    try:
        from PIL import Image
        img = Image.open(photo_path).convert("RGB")
        sx, sy = img.size[0] / FRAME_WIDTH, img.size[1] / FRAME_HEIGHT
        for oid, (x1, y1, x2, y2) in bboxes.items():
            crop = img.crop((int(x1 * sx), int(y1 * sy), int(x2 * sx), int(y2 * sy)))
            if crop.size[0] > 4 and crop.size[1] > 4:
                out[oid] = scene_analysis.colour_name(crop)
    except Exception:
        pass
    return out


def dispatch_to_medical_department(incident, photo_path, lat, lon):
   
    maps_link = f"https://www.google.com/maps?q={lat},{lon}"
    packet = {
        "location": {"lat": lat, "lon": lon, "maps_link": maps_link},
        "photo_evidence": photo_path or "(no frame captured)",
        "severity": incident["severity"],
        "recommended_hospital": incident["recommended_hospital"]["name"],
        "hospital_eta_min": incident["recommended_hospital"]["eta_min"],
        "timestamp": datetime.now().isoformat(timespec="seconds"),
    }
    print("    ---- SIMULATED DISPATCH TO MEDICAL DEPARTMENT ----")
    print(f"    Location: {lat}, {lon}  ->  {maps_link}")
    print(f"    Photo evidence: {packet['photo_evidence']}")
    print(f"    Severity: {packet['severity']}  |  "
          f"Recommended: {packet['recommended_hospital']} "
          f"(ETA {packet['hospital_eta_min']} min)")
    print("    (This is a simulated packet — wire this function to a real")
    print("     SMS/email/hospital API, e.g. smtplib or Twilio, to make it live)")
    print("    ---------------------------------------------------\n")
    return packet


def handle_confirmed_collision(planner, meta_a, meta_b, features, cce_votes,
                                incident_lat=None, incident_lon=None,
                                severity_override=None, capture_photo=True,
                                extra=None, incident_id=None, report_context=None, triage=None):
    """extra: additional fields stored on the incident log entry (e.g. source pole info).
    capture_photo=False for incidents that did not come from this camera."""
    lat = incident_lat if incident_lat is not None else CAMERA_LAT
    lon = incident_lon if incident_lon is not None else CAMERA_LON

    incident_id = incident_id or datetime.now().strftime("%Y%m%d_%H%M%S")

    
    photo_path = capture_evidence_photo(incident_id) if capture_photo else None
    damage_result = assess_vehicle_damage(photo_path)
    log_activity(
        "damage_assessment",
        f"Damage level: {damage_result['damage_level']} "
        f"(source: {damage_result.get('_source', 'unknown')})",
        incident_id,
    )

    scene, scene_private = (None, {})
    if photo_path:
        scene, scene_private = scene_analysis.analyze_photo(photo_path)
        if scene:
            log_activity("scene", "; ".join(scene_analysis.summary_lines(scene)) or "No scene details detected",
                         incident_id)
    scene_hint = scene_analysis.severity_from_scene(scene)
    if extra and extra.get("scene"):
        scene_hint = scene_analysis.escalate(scene_hint, scene_analysis.severity_from_scene(extra["scene"]))
    # Impact Speed Triage: raise-only, like the scene hint (RED -> critical, AMBER -> severe)
    triage = triage or impact_triage.unknown()
    scene_hint = scene_analysis.escalate(scene_hint, impact_triage.severity_hint(triage["tier"]))
    log_activity("triage", f"Impact triage {triage['tier']} (confidence {triage['confidence']:.2f}"
                 + (f", {triage['closing_speed_kmh']:.0f} {triage['speed_label']}" if triage.get("closing_speed_kmh") is not None else "")
                 + f") - {triage['ambulance']} recommended", incident_id)

    peak_speed = features.get("relative_speed", 0.0)
    incident = planner.plan(
        incident_lat=lat, incident_lon=lon,
        class_a=meta_a.get("class_name", "person"),
        class_b=meta_b.get("class_name", "person"),
        peak_relative_speed=peak_speed,
        cce_votes=cce_votes,
        damage_assessment=damage_result,
        severity_override=severity_override,
    )
    escalated = scene_analysis.escalate(incident["severity"], scene_hint)
    if escalated != incident["severity"]:
        log_activity("response_planner",
                     f"Severity raised {incident['severity'].upper()} → {escalated.upper()} from scene "
                     f"(scene: people down / overturned / no helmet; or impact triage {triage['tier']})", incident_id)
        incident = planner.plan(incident_lat=lat, incident_lon=lon,
                                class_a=meta_a.get("class_name", "person"), class_b=meta_b.get("class_name", "person"),
                                peak_relative_speed=peak_speed, cce_votes=cce_votes,
                                damage_assessment=damage_result, severity_override=escalated)

    print("\n    ========== RESPONSE PLANNER ==========")
    print(f"    Severity: {incident['severity']}")
    print(f"    Recommended hospital: {incident['recommended_hospital']['name']} "
          f"(ETA {incident['recommended_hospital']['eta_min']} min, "
          f"trauma_center={incident['recommended_hospital']['trauma_center']}, "
          f"icu={incident['recommended_hospital']['icu']})")
    nearest = incident['nearest_hospital_by_distance_only']
    if nearest['name'] != incident['recommended_hospital']['name']:
        print(f"    (Nearest-by-distance-only would have been: {nearest['name']}, "
              f"ETA {nearest['eta_min']} min, trauma_center={nearest['trauma_center']} "
              f"— capability-aware routing chose better)")
    print("    =======================================\n")
    log_activity(
        "response_planner",
        f"Severity {incident['severity'].upper()} — recommended "
        f"{incident['recommended_hospital']['name']} "
        f"(ETA {incident['recommended_hospital']['eta_min']} min)",
        incident_id,
    )

    if DISPATCH_MODE == "standalone":
        dispatch_packet = dispatch_to_medical_department(incident, photo_path, lat, lon)
        log_activity(
            "dispatch",
            f"Simulated dispatch sent to medical department — location {lat}, {lon}",
            incident_id,
        )
        call_result = place_emergency_call(EMERGENCY_CONTACT_NUMBER, incident)
        call_mode = call_result.get("mode", "unknown")
        if call_mode == "live":
            log_activity("emergency_call", f"Live call placed to {EMERGENCY_CONTACT_NUMBER}", incident_id)
        elif call_mode == "dry_run":
            log_activity("emergency_call", f"[MOCK] Automated voice call triggered (Twilio not configured)", incident_id)
        else:
            log_activity("emergency_call", f"Call attempt failed or errored: {call_result.get('error', 'unknown')}", incident_id)
    else:
        dispatch_packet = {"timestamp": datetime.now().isoformat(timespec="seconds")}
        log_activity("dispatch", "Responder alerts are sent by the Control Station when it confirms", incident_id)

    
    tracking_notes = {
        "ghost_tracked_object_a": bool(features.get("is_ghost_a", False)),
        "ghost_tracked_object_b": bool(features.get("is_ghost_b", False)),
        "near_blind_spot": features.get("blind_spot_factor", 1.0) > 1.0,
    }

    
    incident_for_reports = dict(incident)
    incident_for_reports["timestamp"] = dispatch_packet["timestamp"]
    incident_for_reports["location"] = {"lat": lat, "lon": lon}
    incident_for_reports["tracking_notes"] = tracking_notes
    incident_for_reports["photo_path"] = photo_path
    if report_context:
        incident_for_reports["source_context"] = report_context
    merged_scene = scene_analysis.merge(scene, (extra or {}).get("scene"))
    if scene or (extra or {}).get("scene"):
        incident_for_reports["scene_facts"] = scene_analysis.summary_lines(merged_scene)
    reports = generate_incident_reports(incident_for_reports)
    report_source = reports.pop("_source", "unknown")
    print("    ========== LLM COMMUNICATION ENGINE ==========")
    print(f"    (source: {report_source})")
    for key, text in reports.items():
        print(f"    [{key}] {text}")
    print("    ================================================\n")
    log_activity(
        "llm_reports",
        f"Generated 4 role reports (source: {report_source})",
        incident_id,
    )

    
    log_entry = {
        "incident_id": incident_id,
        "timestamp": dispatch_packet["timestamp"],
        "severity": incident["severity"],
        "object_classes": incident["object_classes"],
        "recommended_hospital": incident["recommended_hospital"],
        "nearest_hospital_by_distance_only": incident["nearest_hospital_by_distance_only"],
        "location": {"lat": lat, "lon": lon},
        "photo_path": photo_path,
        "reports": reports,
        "reports_source": report_source,
        "tracking_notes": tracking_notes,
        "damage_assessment": damage_result,
        # consensus-gate result, so the desk shows the real confidence (votes / 5)
        "collision_confidence_votes": cce_votes,
        "collision_confidence": round(min(1.0, cce_votes / 5), 2),
        "triage": triage,
        "crash_at": time.time(),      # epoch: when this pipeline confirmed the crash (Golden Hour clock start)
        "run_mode": os.environ.get("VEGANODI_RUN_MODE", "unknown"),   # demo / live / replay (set by start_all.py)
    }
    if extra:
        log_entry.update(extra)
    if scene or (extra or {}).get("scene"):
        log_entry["scene"] = merged_scene
        log_entry["scene_private"] = scene_analysis.merge_private(scene_private, (extra or {}).get("scene_private"))
    with open("incidents_log.jsonl", "a") as f:
        f.write(json.dumps(log_entry) + "\n")

    incident["incident_id"] = incident_id
    incident["photo_path_saved"] = photo_path
    return incident


def _handle_rider_down(info, track_manager, critical_latch, planner, timestamp):
    """A person lying still after vehicle contact / an abrupt track end. If the person is
    part of a crash confirmed in the last minute, it is added to that incident (people down,
    raise-only); otherwise it becomes its own incident."""
    oid = info["object_id"]
    print(f"    !!! {info['label']}: object {oid}, still {info['still_for_s']} s after {info['trigger']} !!!")
    linked = critical_latch.get(("incident", oid))
    if linked and timestamp - linked[1] < CONFIRM_COOLDOWN_S:
        append_scene_update(linked[0], rider_down=info)
        log_activity("rider_down", f"{info['label']} still on the road {info['still_for_s']:.0f} s after the crash",
                     linked[0])
        return
    if planner is None:
        return
    log_activity("rider_down", f"{info['label']} after {info['trigger'].replace('_', ' ')} "
                 f"(confidence {info['confidence']:.2f})")
    scene = scene_analysis.empty_scene()
    scene["people"] = {"count": 1, "down": 1}
    scene["sources"] = ["camera:rider_down"]
    meta_p = track_manager.get_meta(oid) or {"class_name": "person", "confidence": 0.8}
    meta_o = {"class_name": info.get("trigger_class") or "unknown", "confidence": 0.5}
    handle_confirmed_collision(
        planner, meta_p, meta_o, {"relative_speed": 0.0}, 0,
        extra={"incident_type": "rider_down", "rider_down": info, "scene": scene,
               "collision_confidence_votes": None, "collision_confidence": info["confidence"],
               "detection_confidence": info["confidence"]},
        triage=impact_triage.unknown("Person down without a tracked impact speed"))


def _pair_speeds(cce, id_a, id_b):
    """km/h for status.json; labelled uncalibrated when there is no homography."""
    sp = getattr(cce, "speeds", None)
    if sp is None:
        return {}
    (vax, vay), (vbx, vby) = sp.velocity_ms(id_a), sp.velocity_ms(id_b)
    return {"speed_kmh_a": sp.speed_kmh(id_a), "speed_kmh_b": sp.speed_kmh(id_b),
            "relative_kmh": round(((vax - vbx) ** 2 + (vay - vby) ** 2) ** 0.5 * 3.6, 1),
            "speed_calibrated": sp.calibrated, "speed_unit": sp.label}


def process_frame(track_manager, state_manager, cce, bbox_lookup, detections, timestamp, critical_latch, critical_streak, planner=None):
    
    LATCH_SECONDS = 1.5
    CRITICAL_STREAK_REQUIRED = 3   # consecutive critical readings needed before
                                    # we trust it — filters out single-frame
                                    # jitter, especially at close range where
                                    # TTC is naturally noisy
    MIN_BBOX_AREA = 2500       # px^2 (e.g. 50x50) — smaller boxes are treated
                               # as too distant/unreliable to score for risk;
                               # tune this against your camera's resolution
    MAX_SIZE_RATIO = 6.0       # if one box is this many times larger than the
                               # other, they're very unlikely to be at the same
                               # real-world depth (a fix for the no-depth-sensor
                               # limitation of a single monocular camera)

    def bbox_area(bbox):
        x1, y1, x2, y2 = bbox
        return max(0.0, x2 - x1) * max(0.0, y2 - y1)

    frame_status = {"timestamp": timestamp, "frame_id": detections[0].get("frame_id") if detections else None, "pairs": []}

    track_manager.update(detections, timestamp)
    FLEE.update(track_manager, timestamp)
    if not hasattr(cce, "rider"):
        cce.rider = RiderDownWatcher()
    for info in cce.rider.update(detections, bbox_lookup, timestamp):
        _handle_rider_down(info, track_manager, critical_latch, planner, timestamp)
    active_ids = track_manager.active_ids()

    for oid in active_ids:
        if oid in bbox_lookup:
            track = track_manager.get(oid)
            vx, vy = track.velocity()
            if measured_velocity.MODE != "kalman":
                # the gate needs the real (unsmoothed) speed; see measured_velocity.py
                if not hasattr(cce, "measured"):
                    cce.measured = measured_velocity.MeasuredVelocity()
                b = bbox_lookup[oid]
                vx, vy = cce.measured.update(oid, timestamp, (b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
            cce.update_history(oid, timestamp, bbox_lookup[oid], vx, vy)
            if not hasattr(cce, "speeds"):
                cce.speeds = SpeedEstimator()       # km/h (homography, or labelled "uncalibrated")
            cce.speeds.update(oid, timestamp, bbox_lookup[oid], track_manager.get_meta(oid).get("class_name"))

    def latest_bbox(oid):
       
        if oid in bbox_lookup:
            return bbox_lookup[oid]
        hist = cce.tracker.get(oid)
        return hist[-1]["bbox"] if hist else None

    for id_a, id_b in itertools.combinations(active_ids, 2):
        
        bbox_a_latest = latest_bbox(id_a)
        bbox_b_latest = latest_bbox(id_b)
        if bbox_a_latest and bbox_b_latest:
            area_a = bbox_area(bbox_a_latest)
            area_b = bbox_area(bbox_b_latest)
            if area_a < MIN_BBOX_AREA or area_b < MIN_BBOX_AREA:
                continue
            size_ratio = max(area_a, area_b) / max(min(area_a, area_b), 1.0)
            if size_ratio > MAX_SIZE_RATIO:
                continue

        track_a = track_manager.get_view(id_a, timestamp)
        track_b = track_manager.get_view(id_b, timestamp)
        meta_a = track_manager.get_meta(id_a)
        meta_b = track_manager.get_meta(id_b)

        features = scene_understanding(track_a, track_b)

        class_weight_avg = (
            CLASS_WEIGHT.get(meta_a.get("class_name"), 0.6)
            + CLASS_WEIGHT.get(meta_b.get("class_name"), 0.6)
        ) / 2.0
        confidence_avg = (
            meta_a.get("confidence", 0.8) + meta_b.get("confidence", 0.8)
        ) / 2.0

        risk = fuzzy_risk(features, class_weight_avg, confidence_avg)
        tier = state_manager.route(id_a, id_b, meta_a, meta_b, features, risk)

        frame_status["pairs"].append({
            "object_a": id_a, "object_b": id_b,
            "class_a": meta_a.get("class_name"), "class_b": meta_b.get("class_name"),
            "risk": round(risk, 3), "tier": tier, "ttc": round(features["ttc"], 2),
            **_pair_speeds(cce, id_a, id_b),
        })

    
        pair_key = (id_a, id_b)
        if tier == "critical":
            critical_streak[pair_key] = critical_streak.get(pair_key, 0) + 1
        else:
            critical_streak[pair_key] = 0

        sustained_critical = critical_streak.get(pair_key, 0) >= CRITICAL_STREAK_REQUIRED

        if sustained_critical:
            critical_latch[pair_key] = timestamp + LATCH_SECONDS

        still_in_window = critical_latch.get(pair_key, -1) >= timestamp
        # one crash = one incident: a pair already confirmed is not re-confirmed for a while
        done_at = critical_latch.get(("confirmed",) + pair_key)
        if done_at is not None and timestamp - done_at < CONFIRM_COOLDOWN_S:
            still_in_window = False
        if still_in_window and id_a in bbox_lookup and id_b in bbox_lookup:
            confirmed, votes, signals = cce.evaluate(
                id_a, id_b, bbox_lookup[id_a], bbox_lookup[id_b], features
            )
            print(f"    -> Collision Confidence Estimator: {votes}/5 signals "
                  f"{'CONFIRMED' if confirmed else '(not yet confirmed)'} {signals}")
            if confirmed:
                print(f"    >>> COLLISION CONFIRMED between {id_a} and {id_b} <<<")
                log_activity(
                    "collision_confirmed",
                    f"Collision confirmed between {meta_a.get('class_name','object')} {id_a} "
                    f"and {meta_b.get('class_name','object')} {id_b} ({votes}/5 signals)",
                )
                del critical_latch[pair_key]  # stop re-confirming the same event
                critical_latch[("confirmed",) + pair_key] = timestamp
                if planner is not None:
                    tri = None
                    if getattr(cce, "speeds", None) is not None:
                        tri = impact_triage.assess_pair(cce.speeds, id_a, id_b, meta_a.get("class_name"),
                                                        meta_b.get("class_name"), timestamp, votes)
                    inc = handle_confirmed_collision(planner, meta_a, meta_b, features, votes, triage=tri)
                    boxes = {oid: bbox_lookup[oid] for oid in (id_a, id_b) if oid in bbox_lookup}
                    colours = _vehicle_colours_from_photo(inc.get("photo_path_saved"), boxes)
                    for oid in (id_a, id_b):       # lets a later rider-down join this incident
                        critical_latch[("incident", oid)] = (inc["incident_id"], timestamp)
                    FLEE.start(inc["incident_id"], (id_a, id_b),
                               {id_a: meta_a, id_b: meta_b}, colours, timestamp)

    
    try:
        with open("status.json", "w") as f:
            json.dump(frame_status, f)
    except OSError:
        pass  


def run_live(jsonl_path, poll_interval=0.05):
    """Tails a growing JSONL file written by perception.py's --out flag."""
    track_manager = TrackManager()
    state_manager = StateManager()
    cce = CollisionConfidenceEstimator()
    planner = ResponsePlanner()
    critical_latch = {}
    critical_streak = {}

    print(f"Watching {jsonl_path} for new detections... (Ctrl+C to stop)")
    print("(Press Ctrl+C then run with --force-collision if you need a manual demo trigger)")
    grouper = FrameGrouper()
    idle_s = 0.0
    partial = ""

    def run(records):
        detections, bbox_lookup, ts = frame_inputs(records)
        process_frame(
            track_manager, state_manager, cce, bbox_lookup,
            detections=detections, timestamp=ts,
            critical_latch=critical_latch, critical_streak=critical_streak,
            planner=planner,
        )

    with open(jsonl_path, "r") as f:
        while True:
            line = f.readline()
            if not line:
                time.sleep(poll_interval)
                idle_s += poll_interval
                if idle_s >= 0.5:          # no new lines: the buffered frame is complete
                    done = grouper.flush()
                    if done:
                        run(done)
                    idle_s = 0.0
                continue
            idle_s = 0.0
            partial += line
            if not partial.endswith("\n"):  # line still being written
                continue
            line, partial = partial, ""
            if not line.strip():
                continue
            done = grouper.add(json.loads(line))
            if done:
                run(done)


def demo_frames(fps=30.0, pre_s=1.4, post_s=12.5):
    """Synthetic pedestrian hit (simulated data, 1920x1080 pixel scale, 30 fps).
    A car at ~960 px/s (about 12 m/s at ~80 px/m) hits a pedestrian crossing the road.
    After impact the car brakes to a stop in 0.2 s, the pedestrian is pushed ~1.5 m and
    then lies still (box wider than tall) for the rest of the clip. Yields
    (detections, bbox_lookup, timestamp) exactly like a grouped perception frame."""
    dt = 1.0 / fps
    cx, cy, cvx = 1500 - 960 * pre_s, 600.0, 960.0          # car
    px, py = 1500 + 70.0, 600 + 130 * pre_s                   # pedestrian
    pvx, pvy = -50.0, -130.0                                   # crossing, ~1.4 m/s
    hit = None
    for i in range(int((pre_s + post_s) * fps)):
        t = round(i * dt, 3)
        car = [cx - 110, cy - 60, cx + 110, cy + 60]
        lying = hit is not None and t - hit > 0.3
        pw, ph = (85, 30) if lying else (30, 85)
        ped = [px - pw, py - ph, px + pw, py + ph]
        yield ([{"object_id": 1, "class_name": "person", "confidence": 0.9, "center": [px, py], "bbox": ped},
                {"object_id": 2, "class_name": "car", "confidence": 0.95, "center": [cx, cy], "bbox": car}],
               {1: ped, 2: car}, t)
        if hit is None and car[2] >= ped[0] + 10 and abs(py - cy) < 80:
            hit = t
        if hit is None:
            cx += cvx * dt; px += pvx * dt; py += pvy * dt
        else:
            k = t - hit
            cx += max(0.0, 960 * (1 - k / 0.2)) * dt          # hard stop
            px += max(0.0, 700 * (1 - k / 0.4)) * dt          # pedestrian pushed forward


def run_demo():

    track_manager = TrackManager()
    state_manager = StateManager(ledger_path="near_miss_ledger_demo.csv")
    cce = CollisionConfidenceEstimator()
    planner = ResponsePlanner()
    critical_latch = {}
    critical_streak = {}

    print("Running synthetic demo (simulated data): a car hits a pedestrian who is crossing,")
    print("then the pedestrian stays down. The real consensus gate decides; no Force collision.\n")

    for n, (detections, bbox_lookup, t) in enumerate(demo_frames()):
        if n % 10 == 0:
            p, c = detections[0]["center"], detections[1]["center"]
            print(f"t={t:5.2f}s  person=({p[0]:6.1f},{p[1]:6.1f})  car_x={c[0]:6.1f}")
        process_frame(track_manager, state_manager, cce, bbox_lookup, detections, t,
                       critical_latch, critical_streak, planner=planner)

    print("\nDemo complete. Check near_miss_ledger_demo.csv for logged near-misses.")


def run_force_collision():
    
    planner = ResponsePlanner()
    print("Manually triggering a confirmed-collision scenario (demo safety net)...\n")
    meta_a = {"class_name": "person", "confidence": 0.9}
    meta_b = {"class_name": "car", "confidence": 0.9}
    features = {"relative_speed": 220.0}
    handle_confirmed_collision(planner, meta_a, meta_b, features, cce_votes=4)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Veganodi core intelligence")
    parser.add_argument("--demo", action="store_true", help="run synthetic self-test, no camera needed")
    parser.add_argument("--jsonl", default=None, help="path to detections.jsonl produced by perception.py")
    parser.add_argument("--force-collision", action="store_true",
                         help="manually trigger the Response Planner for a demo safety net")
    args = parser.parse_args()

    if args.force_collision:
        run_force_collision()
    elif args.demo:
        run_demo()
    elif args.jsonl:
        run_live(args.jsonl)
    else:
        print("Specify --demo to test without a camera, or --jsonl <file> for live mode.")
