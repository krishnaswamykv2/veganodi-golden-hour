"""Rider-down / pedestrian-down detection from camera tracks.

Fires once for a person whose box is lying (wider than tall) and not moving for HOLD_S
seconds, when that started shortly after a trigger:
  * new vehicle contact: the person's box overlaps a vehicle box that was apart from it
    in the previous NEW_CONTACT_S seconds (a rider sitting on their own motorcycle is
    never "apart", so riding along never counts), or
  * abrupt track end: a person / two-wheeler track vanished away from the frame edge
    close to where this person now lies (e.g. a rider whose upright track ended when
    they fell, re-detected as a new lying track).
Heuristic, dispatch-support only. Status: software-tested on synthetic tracks."""
import math

from collision_confidence import bbox_iou
from risk_engine import FRAME_HEIGHT, FRAME_WIDTH

VEHICLES = {"car", "motorcycle", "bicycle", "bus", "truck"}
ENDERS = {"person", "motorcycle", "bicycle"}

HOLD_S = 10.0             # lying and still this long -> incident
TRIGGER_BEFORE_S = 6.0    # trigger may come up to this long before lying began
TRIGGER_AFTER_S = 2.0     # ... or this long after
LYING_RATIO = 1.3         # width > 1.3 x height = lying (same rule as scene_analysis)
STILL_FRAC = 0.25         # centre moved less than 0.25 x box width = still
CONTACT_IOU = 0.02
NEW_CONTACT_S = 2.0
ABRUPT_GAP_S = 0.5        # unseen this long = track ended
EDGE = 0.15               # ended within 15 % of a frame edge = left the frame, not abrupt
NEAR_WIDTHS = 2.0
CONFIDENCE = {"vehicle_contact": 0.7, "abrupt_track_end": 0.6}
LABEL = "Person down (rider/pedestrian)"


def _centre(b):
    return (b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0


def _width(b):
    return max(1.0, b[2] - b[0])


class RiderDownWatcher:
    def __init__(self, frame_w=FRAME_WIDTH, frame_h=FRAME_HEIGHT):
        self.frame_w, self.frame_h = frame_w, frame_h
        self.last = {}            # oid -> (t, bbox, class)
        self.ended = set()
        self.abrupt_ends = []     # (t, centre, width, class, oid)
        self.apart_at = {}        # (person, vehicle) -> last time they did not overlap
        self.contacts = {}        # person -> [(t, vehicle oid, vehicle class)]
        self.lying = {}           # person -> {"since", "c0"}
        self.fired = set()

    def _near_edge(self, c):
        x, y = c
        return (x < self.frame_w * EDGE or x > self.frame_w * (1 - EDGE) or
                y < self.frame_h * EDGE or y > self.frame_h * (1 - EDGE))

    def update(self, detections, bbox_lookup, t):
        """Returns a list of rider-down findings (usually empty)."""
        seen = {}
        for d in detections:
            oid = d["object_id"]
            b = bbox_lookup.get(oid) or d.get("bbox")
            if b is None:
                continue
            seen[oid] = (b, d.get("class_name"))
            self.last[oid] = (t, b, d.get("class_name"))
            self.ended.discard(oid)

        # tracks that ended abruptly (not at the frame edge)
        for oid, (lt, b, cls) in list(self.last.items()):
            if oid in seen or oid in self.ended or t - lt < ABRUPT_GAP_S:
                continue
            self.ended.add(oid)
            c = _centre(b)
            if cls in ENDERS and not self._near_edge(c):
                self.abrupt_ends.append((lt, c, _width(b), cls, oid))
            if t - lt > 60:
                self.last.pop(oid, None)
        self.abrupt_ends = [e for e in self.abrupt_ends if t - e[0] <= 60]

        persons = [o for o, (_, c) in seen.items() if c == "person"]
        vehicles = [o for o, (_, c) in seen.items() if c in VEHICLES]
        for p in persons:
            for v in vehicles:
                key = (p, v)
                if bbox_iou(seen[p][0], seen[v][0]) > CONTACT_IOU:
                    apart = self.apart_at.get(key)
                    if apart is not None and t - apart <= NEW_CONTACT_S:
                        lst = self.contacts.setdefault(p, [])
                        if not lst or t - lst[-1][0] > 1.0:
                            lst.append((t, v, seen[v][1]))
                else:
                    self.apart_at[key] = t

        found = []
        for p in persons:
            b = seen[p][0]
            w, h = b[2] - b[0], b[3] - b[1]
            c = _centre(b)
            if w <= LYING_RATIO * h:
                self.lying.pop(p, None)
                continue
            st = self.lying.get(p)
            if st is None or math.dist(c, st["c0"]) >= STILL_FRAC * _width(b):
                self.lying[p] = st = {"since": t, "c0": c}
            if p in self.fired or t - st["since"] < HOLD_S:
                continue
            trig = self._trigger(p, st["since"], c, _width(b))
            if trig:
                self.fired.add(p)
                kind, at, other_cls = trig
                found.append({"object_id": p, "trigger": kind, "trigger_class": other_cls,
                              "trigger_at": at, "lying_since": st["since"],
                              "still_for_s": round(t - st["since"], 1), "at": t,
                              "confidence": CONFIDENCE[kind], "label": LABEL,
                              "status": "software-tested (synthetic)"})
        return found

    def _trigger(self, p, since, c, width):
        lo, hi = since - TRIGGER_BEFORE_S, since + TRIGGER_AFTER_S
        for at, _v, vcls in reversed(self.contacts.get(p, [])):
            if lo <= at <= hi:
                return "vehicle_contact", at, vcls
        for at, ec, ew, ecls, eoid in reversed(self.abrupt_ends):
            if eoid != p and lo <= at <= hi and math.dist(c, ec) <= NEAR_WIDTHS * max(width, ew):
                return "abrupt_track_end", at, ecls
        return None
