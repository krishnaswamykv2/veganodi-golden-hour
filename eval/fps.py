"""Detector + tracker throughput (YOLOv8n + ByteTrack, same settings as perception.py)
on THIS machine. Usage: python -m eval.fps --source clip.mp4 [--frames 300]
Without --source, the first video in data/clips/ is used; with none, the metric is skipped.
Measured on the machine that runs it (a laptop here), not on a Raspberry Pi CM4."""
import argparse
import platform
import time

from eval.common import DATA, ROOT, ok, skipped

NAME = "Detection + tracking FPS"
VIDEO_EXT = (".mp4", ".avi", ".mov", ".mkv")


def _device():
    import torch
    return f"CUDA ({torch.cuda.get_device_name(0)})" if torch.cuda.is_available() else f"CPU only (torch {torch.__version__})"


def find_video(data=DATA):
    folder = data / "clips"
    vids = sorted(p for p in folder.glob("*") if p.suffix.lower() in VIDEO_EXT) if folder.exists() else []
    return vids[0] if vids else None


def run(source=None, frames=300, data=DATA, imgsz=None, model_path=None):
    """imgsz None = Ultralytics default (640, as perception.py uses). model_path: .pt file or exported model folder."""
    source = source or find_video(data)
    if not source:
        return skipped(NAME, "no video given (--source) and none in data/clips/")
    from pathlib import Path
    if not Path(source).exists():
        return skipped(NAME, f"video {source} not found")
    model_path = Path(model_path) if model_path else ROOT / "yolov8n.pt"
    if not model_path.exists():
        return skipped(NAME, f"{model_path.name} not found")
    from ultralytics import YOLO
    from perception import RELEVANT_CLASSES
    model = YOLO(str(model_path), task="detect")
    extra = {"imgsz": imgsz} if imgsz else {}
    stream = model.track(source=str(source), conf=0.35, **extra, classes=list(RELEVANT_CLASSES), tracker="bytetrack.yaml",
                         stream=True, persist=True, verbose=False)
    n, t0, warm = 0, None, 5
    for _ in stream:
        n += 1
        if n == warm:
            t0 = time.perf_counter()
        if n >= frames + warm:
            break
    if t0 is None or n <= warm:
        return skipped(NAME, f"video {Path(source).name} has too few frames")
    fps = (n - warm) / (time.perf_counter() - t0)
    out = ok(NAME, [f"{fps:.1f} FPS over {n - warm} frames of {Path(source).name} (first {warm} frames as warm-up)",
                     f"Machine: {platform.platform()} · {platform.processor() or 'unknown CPU'} · PyTorch device: {_device()}",
                     "Measured on this computer, not on a Raspberry Pi CM4 (CM4 FPS not measured yet)."])
    out.update(fps=round(fps, 2), frames=n - warm, imgsz=imgsz or 640, model=model_path.name)
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--source")
    ap.add_argument("--frames", type=int, default=300)
    ap.add_argument("--imgsz", type=int)
    ap.add_argument("--model")
    ap.add_argument("--json", action="store_true", help="print the result as one JSON line")
    a = ap.parse_args()
    if a.json:
        import json
        r = run(a.source, a.frames, imgsz=a.imgsz, model_path=a.model)
        print(json.dumps({k: v for k, v in r.items() if k != "lines"} | {"line": r["lines"][0]}))
        raise SystemExit(0)
    print("\n".join(run(a.source, a.frames)["lines"]))
