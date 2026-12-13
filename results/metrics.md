# VegaNodi evaluation results

Generated 2026-12-13T12:51:12 by `eval/run_all.py` on Windows-11-10.0.26300-SP0.
Numbers come only from the data files named below; a metric without data is SKIPPED, not estimated.

## Speed error (km/h)

SKIPPED: speed_truth.csv not found in data/. No number reported.

## Collision gate precision / recall

SKIPPED: clip_labels.csv not found in data/. No number reported.

## Detection + tracking FPS

28.6 FPS over 222 frames of accident.mp4 (first 5 frames as warm-up)
Machine: Windows-11-10.0.26300-SP0 · Intel64 Family 6 Model 183 Stepping 1, GenuineIntel · PyTorch device: CPU only (torch 2.14.1+cpu)
Measured on this computer, not on a Raspberry Pi CM4 (CM4 FPS not measured yet).

## Camera-to-desk latency

All runs: n 10 · median 0.64 s · p90 0.76 s · min 0.04 s · max 4.10 s

| Run mode | Latency |
|---|---|
| demo | n 10 · median 0.64 s · p90 0.76 s · min 0.04 s · max 4.10 s |

Source: `data/camera_to_desk.jsonl`, local runs on this laptop (desk, responder server and pipeline on one machine).
Measured from gate confirmation to desk queue; includes the desk's portal-sync poll interval.

## FPS benchmark (3 configurations)

CPU-only laptop (Windows-11-10.0.26300-SP0 · Intel64 Family 6 Model 183 Stepping 1, GenuineIntel), no GPU used, no other Python/Node (VegaNodi) processes running (desktop apps such as the browser were open), Windows Energy Saver off. Video `accident.mp4`; each configuration run 3 times in a fresh process; median reported. Generated 2026-12-13T12:49:09 by `eval/fps_bench.py`.

| Config | Median FPS | Runs (FPS) | CPU clock during runs (% of base) |
|---|---|---|---|
| (a) current settings: yolov8n.pt, imgsz 640 (Ultralytics default) | 27.8 | 27.0, 27.9, 27.8 | 176, 175, 175 |
| (b) yolov8n.pt, imgsz 320 | 51.6 | 51.6, 54.0, 49.6 | 167, 161, 172 |
| (c) yolov8n NCNN export, imgsz 320 | 50.2 | 47.9, 50.2, 50.4 | 183, 183, 179 |

Collision gate at low frame rates: the synthetic head-on crash (tests/synthetic_crash.py) generated at the given frame rate and replayed through the unchanged gate (synthetic data only, not real footage):

| Frame rate | Frames | Confirmations | Votes |
|---|---|---|---|
| 27.8 fps | 111 | 1 | [4] |
| 6.0 fps | 24 | 1 | [4] |

For comparison: with Windows Energy Saver on (CPU held near 68% of base clock), configuration (a) measured 6.0-7.1 FPS on the same clip. An earlier single run at 12:05 measured 34.8 FPS; the Energy Saver and laptop power-mode state at that time were not recorded, so the gap to the 27.8 FPS median is unexplained.

## SMS delivery rate

SKIPPED: real SMS is not built (console/webhook providers only, no delivery reports). No number reported.

## LoRa delivery rate

SKIPPED: edge pole firmware and LoRa gateway are in progress; only the MQTT simulator runs. No number reported.
