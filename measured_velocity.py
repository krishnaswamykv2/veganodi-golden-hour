"""Measured velocity for the collision-confidence gate.

The Kalman tracks (motion_forecast.py) are tuned to be smooth for TTC forecasting, so
after an abrupt stop their speed decays over ~1-2 s. The gate's "velocity collapse",
"post-impact stillness" and "direction change" signals then never fire inside the 1.5 s
confirmation window. The gate therefore gets the plain measured speed: centre
displacement over the last WINDOW_S seconds. Risk and TTC still use the Kalman tracks.

Set CCE_VELOCITY=kalman to go back to the old behaviour."""
import os
from collections import defaultdict, deque

WINDOW_S = float(os.getenv("CCE_VELOCITY_WINDOW_S", "0.2"))
MODE = os.getenv("CCE_VELOCITY", "measured").lower()


class MeasuredVelocity:
    def __init__(self, window_s=WINDOW_S):
        self.window_s = window_s
        self.points = defaultdict(lambda: deque(maxlen=64))

    def update(self, oid, t, cx, cy):
        """Add a centre position; returns (vx, vy) in px/s over the last window_s."""
        pts = self.points[oid]
        if pts and t <= pts[-1][0]:
            pts.pop()                      # same timestamp again: keep the newest
        pts.append((t, cx, cy))
        while len(pts) > 2 and t - pts[1][0] >= self.window_s:
            pts.popleft()                  # oldest point still at least window_s back
        t0, x0, y0 = pts[0]
        dt = t - t0
        if dt <= 0:
            return 0.0, 0.0
        return (cx - x0) / dt, (cy - y0) / dt
