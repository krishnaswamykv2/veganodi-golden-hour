"""Track speeds in km/h for triage and display.

Calibrated: camera_calibration.json (made with calibration_tool.py) maps the ground point of
each box (bottom-centre [cx, y2], the calibration convention) to metres on the road plane.

Uncalibrated fallback (no or broken calibration file): pixels-per-metre is estimated per
object from its box height and a typical real height for its class. This is a rough
estimate; every speed it produces is labelled "uncalibrated".

The collision gate, risk and TTC keep working in px/s; this module only adds km/h."""
import math
from collections import defaultdict, deque
from statistics import median

from calibration_utils import DEFAULT_CALIBRATION_FILE, load_calibration, pixel_to_world

# typical real heights (m) of the box, used only when uncalibrated (rough assumption)
TYPICAL_HEIGHT_M = {"person": 1.7, "car": 1.5, "motorcycle": 1.2, "bicycle": 1.2, "bus": 3.0, "truck": 3.0}
DEFAULT_HEIGHT_M = 1.5
HISTORY_S = 3.0
VELOCITY_STEP_S = 0.2


class SpeedEstimator:
    def __init__(self, calibration_file=DEFAULT_CALIBRATION_FILE):
        self.H, _meta = load_calibration(calibration_file)
        self.calibrated = self.H is not None
        self.points = defaultdict(deque)          # oid -> (t, x_m, y_m)
        self.ppm = defaultdict(lambda: deque(maxlen=30))
        self.classes = {}

    @property
    def label(self):
        return "km/h" if self.calibrated else "km/h (uncalibrated)"

    def _ground(self, oid, bbox, class_name):
        """Metres when calibrated; raw ground pixels otherwise (scaled later by ppm)."""
        x1, y1, x2, y2 = bbox
        gx, gy = (x1 + x2) / 2.0, y2
        if self.calibrated:
            return pixel_to_world(gx, gy, self.H)
        h_px = max(1.0, y2 - y1)
        # a lying person is wider than tall: use the longer side as its body length
        if class_name == "person":
            h_px = max(h_px, x2 - x1)
        self.ppm[oid].append(h_px / TYPICAL_HEIGHT_M.get(class_name, DEFAULT_HEIGHT_M))
        return gx, gy

    def ppm_of(self, oid):
        """Estimated pixels per metre of one object (uncalibrated mode only)."""
        return median(self.ppm[oid]) if self.ppm.get(oid) else None

    def pair_ppm(self, *oids):
        vals = [p for p in (self.ppm_of(o) for o in oids) if p]
        return sum(vals) / len(vals) if vals else None

    def update(self, oid, t, bbox, class_name=None):
        if class_name:
            self.classes[oid] = class_name
        x, y = self._ground(oid, bbox, self.classes.get(oid))
        pts = self.points[oid]
        if pts and t <= pts[-1][0]:
            pts.pop()
        pts.append((t, x, y))
        while pts and t - pts[0][0] > HISTORY_S:
            pts.popleft()

    def _metres(self, oid, pts, ppm=None):
        if self.calibrated:
            return list(pts)
        ppm = ppm or self.ppm_of(oid) or 1.0
        return [(t, x / ppm, y / ppm) for t, x, y in pts]

    def window(self, oid, t_end, span_s=1.5, ppm=None):
        """Frozen copy of the last span_s seconds of ground positions (t, x_m, y_m).
        Uncalibrated: pass one shared ppm for both objects of a pair (pair_ppm), so their
        relative positions use the same scale."""
        pts = [p for p in self.points.get(oid, ()) if t_end - span_s <= p[0] <= t_end]
        return self._metres(oid, pts, ppm)

    def velocity_ms(self, oid):
        pts = self._metres(oid, self.points.get(oid, ()))
        return velocity_at(pts, len(pts) - 1)

    def speed_kmh(self, oid):
        vx, vy = self.velocity_ms(oid)
        return round(math.hypot(vx, vy) * 3.6, 1)


def velocity_at(samples, i, step_s=VELOCITY_STEP_S):
    """(vx, vy) in m/s at samples[i], from the displacement over the previous step_s."""
    if not samples or i <= 0:
        return 0.0, 0.0
    t, x, y = samples[i]
    j = i
    while j > 0 and t - samples[j][0] < step_s:
        j -= 1
    t0, x0, y0 = samples[j]
    dt = t - t0
    if dt <= 0:
        return 0.0, 0.0
    return (x - x0) / dt, (y - y0) / dt
