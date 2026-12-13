"""Impact Speed Triage: RED / AMBER / GREEN / UNKNOWN with a confidence score.

Runs once, when the consensus gate confirms a crash, on the last ~1.5 s of both tracks
(frozen at that moment): closing speed (km/h), impact angle and road-user types.
Thresholds and their sources: config/triage_thresholds.json.

This is a dispatch-support estimate, never a medical diagnosis. It may only RAISE the
existing severity (RED -> critical, AMBER -> severe); GREEN and UNKNOWN never lower it.
Status: software-tested on synthetic tracks; thresholds not validated on real crashes."""
import json
import math
import os

from speed_estimator import velocity_at

CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config", "triage_thresholds.json")
VULNERABLE = {"person", "bicycle", "motorcycle"}
MOTOR = {"car", "motorcycle", "bus", "truck"}
DISCLAIMER = "Dispatch-support estimate from camera tracks, not a medical diagnosis."
SEVERITY_HINT = {"RED": "critical", "AMBER": "severe"}
_cfg_cache = None


def load_config(path=CONFIG_FILE):
    global _cfg_cache
    if path == CONFIG_FILE and _cfg_cache is not None:
        return _cfg_cache
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    cfg = {k: v["value"] for k, v in raw.items() if isinstance(v, dict) and "value" in v}
    if path == CONFIG_FILE:
        _cfg_cache = cfg
    return cfg


def severity_hint(tier):
    """Raise-only hint for the existing severity (None = no change)."""
    return SEVERITY_HINT.get(tier)


def ambulance_for(tier):
    if tier == "RED":
        return "ALS", "RED impact tier: Advanced Life Support recommended"
    if tier == "UNKNOWN":
        return "BLS", "Triage unknown: desk to decide (BLS shown as default)"
    return "BLS", f"{tier} impact tier: Basic Life Support"


def _angle_deg(va, vb):
    ma, mb = math.hypot(*va), math.hypot(*vb)
    if ma < 1e-6 or mb < 1e-6:
        return None
    c = (va[0] * vb[0] + va[1] * vb[1]) / (ma * mb)
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def _result(tier, confidence, reasons, **kw):
    amb, amb_reason = ambulance_for(tier)
    out = {"tier": tier, "confidence": round(confidence, 2), "reasons": reasons,
           "ambulance": amb, "ambulance_reason": amb_reason, "disclaimer": DISCLAIMER,
           "status": "software-tested (synthetic); thresholds not validated on real crashes"}
    out.update(kw)
    return out


def assess(samples_a, samples_b, class_a, class_b, calibrated, cce_votes=None, cfg=None):
    """samples_*: [(t, x_m, y_m), ...] from SpeedEstimator.window (same frames for both)."""
    cfg = cfg or load_config()
    speed_label = "km/h" if calibrated else "km/h (uncalibrated)"
    users = [class_a, class_b]
    base = {"road_users": users, "calibrated": bool(calibrated), "speed_label": speed_label,
            "window_s": cfg["window_s"], "closing_speed_kmh": None, "angle_deg": None, "impact_type": None}

    tb = {round(s[0], 3): i for i, s in enumerate(samples_b)}
    common = [(i, tb[round(s[0], 3)]) for i, s in enumerate(samples_a) if round(s[0], 3) in tb]
    span = (samples_a[common[-1][0]][0] - samples_a[common[0][0]][0]) if common else 0.0
    if len(common) < cfg["min_samples"] or span < cfg["min_span_s"]:
        base["samples"] = len(common)
        return _result("UNKNOWN", 0.0, [f"Too little track history ({len(common)} samples, {span:.2f} s)"], **base)

    best = None
    for ia, ib in common:
        if ia == 0 or ib == 0:
            continue
        va, vb = velocity_at(samples_a, ia), velocity_at(samples_b, ib)
        _, xa, ya = samples_a[ia]
        _, xb, yb = samples_b[ib]
        rx, ry = xb - xa, yb - ya
        dist = math.hypot(rx, ry)
        rvx, rvy = vb[0] - va[0], vb[1] - va[1]
        closing = -(rx * rvx + ry * rvy) / dist if dist > 1e-6 else math.hypot(rvx, rvy)
        if best is None or closing > best[0]:
            best = (closing, va, vb)
    closing_ms, va, vb = best
    kmh = max(0.0, closing_ms) * 3.6
    angle = _angle_deg(va, vb)
    base.update(closing_speed_kmh=round(kmh, 1), angle_deg=round(angle) if angle is not None else None,
                samples=len(common))

    if kmh > cfg["max_plausible_kmh"]:
        return _result("UNKNOWN", 0.0, [f"Closing speed {kmh:.0f} {speed_label} is implausible (tracking error)"], **base)

    vulnerable = bool(VULNERABLE & set(users)) and bool(MOTOR & set(users))
    slow = cfg["stationary_ms"]
    if vulnerable:
        impact = "vulnerable road user hit"
        if kmh >= cfg["vulnerable_red_kmh"]:
            tier = "RED"
        elif kmh >= cfg["vulnerable_amber_kmh"]:
            tier = "AMBER"
        else:
            tier = cfg["vulnerable_floor_tier"]
        rule = f"RED >= {cfg['vulnerable_red_kmh']} km/h, AMBER >= {cfg['vulnerable_amber_kmh']} km/h, never GREEN"
    else:
        if math.hypot(*va) < slow or math.hypot(*vb) < slow or angle is None:
            impact, red = "into stationary", cfg["stationary_red_kmh"]
        elif angle > cfg["head_on_min_deg"]:
            impact, red = "head-on", cfg["head_on_red_kmh"]
        elif angle >= cfg["side_min_deg"]:
            impact, red = "side", cfg["side_red_kmh"]
        else:
            impact, red = "rear-end", cfg["rear_red_kmh"]
        tier = "RED" if kmh >= red else "AMBER" if kmh >= cfg["vehicle_amber_kmh"] else "GREEN"
        rule = f"RED >= {red} km/h, AMBER >= {cfg['vehicle_amber_kmh']} km/h"
    base["impact_type"] = impact

    coverage = min(1.0, span / cfg["window_s"])
    gate = min(1.0, (cce_votes or 0) / 5)
    confidence = 0.5 * coverage + 0.5 * gate
    reasons = [f"Closing speed {kmh:.0f} {speed_label}, {impact} ({rule})"]
    if not calibrated:
        confidence *= cfg["uncalibrated_factor"]
        reasons.append("No camera calibration: speed is a rough estimate, confidence reduced")
    if confidence < cfg["min_confidence"]:
        reasons.append(f"Confidence {confidence:.2f} below {cfg['min_confidence']}: tier withheld")
        return _result("UNKNOWN", confidence, reasons, **base)
    return _result(tier, confidence, reasons, **base)


def assess_pair(speeds, id_a, id_b, class_a, class_b, t_end, cce_votes=None, cfg=None):
    """Freeze the last window of both tracks from a SpeedEstimator and assess them."""
    cfg = cfg or load_config()
    ppm = None if speeds.calibrated else speeds.pair_ppm(id_a, id_b)
    wa = speeds.window(id_a, t_end, cfg["window_s"], ppm)
    wb = speeds.window(id_b, t_end, cfg["window_s"], ppm)
    return assess(wa, wb, class_a, class_b, speeds.calibrated, cce_votes, cfg)


def unknown(reason="No camera tracks for this incident"):
    """Triage record for incidents without tracks (pole, SOS, Force collision)."""
    return _result("UNKNOWN", 0.0, [reason], road_users=[], calibrated=False, speed_label="km/h",
                   window_s=None, closing_speed_kmh=None, angle_deg=None, impact_type=None)
