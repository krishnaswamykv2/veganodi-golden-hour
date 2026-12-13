"""Synthetic perception output (same JSON lines perception.py writes) for a head-on
car-car crash: approach at speed, overlap, recoil, then stillness. Used by tests and
for checking the camera -> Control Station path without a video. Simulated data."""
import json


def crash_records(fps=30.0, seconds=4.0):
    dt = 1.0 / fps
    ax, bx, y = 300.0, 1100.0, 500.0
    avx, bvx = 450.0, -450.0
    hit_frame = None
    out = []
    for i in range(int(seconds * fps)):
        fid = i + 1
        if hit_frame is None and (bx - ax) <= 110:
            hit_frame = fid
        if hit_frame is not None:
            k = fid - hit_frame
            avx, bvx = (-60.0, 60.0) if k < 3 else (0.0, 0.0)   # recoil, then stop
        ax += avx * dt
        bx += bvx * dt
        for oid, x in ((1, ax), (2, bx)):
            bbox = [x - 70, y - 45, x + 70, y + 45]
            out.append({"frame_id": fid, "timestamp": round(i * dt, 3), "fps": fps, "object_id": oid,
                        "class_name": "car", "confidence": 0.9, "bbox": [round(v, 1) for v in bbox],
                        "center": [round(x, 1), y]})
    return out


if __name__ == "__main__":
    import sys
    with open(sys.argv[1], "w") as f:
        for r in crash_records():
            f.write(json.dumps(r) + "\n")
