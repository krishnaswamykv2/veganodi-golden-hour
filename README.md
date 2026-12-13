# VegaNodi – Golden Hour

Entry for the **IIT Madras CoERS Road Safety Hackathon 2027**, Theme 3: *Emergency Care that Saves Crash Victims*.
This is a prototype. It is not a certified or deployed emergency-response system.

Every feature is labelled **hardware-tested**, **software-tested**, **simulated** or **proposed**. Nothing here is connected to 108, 112 ERSS, eDAR or PM-RAHAT. Exports to those systems are format-ready drafts only.

---

## Problem

After a road crash, the golden-hour clock only starts once a bystander notices the crash, decides it is serious, finds the right number and describes where they are. Each step costs minutes. Nobody watches the road for the crash itself. Responders often arrive without knowing how hard the impact was, or whether a pedestrian or rider is lying on the road. Nobody records how long each stage of the response took.

## Solution

VegaNodi watches the road with a camera (and, in progress, with roadside poles). It confirms a crash only when several independent signals agree. A human operator at a Control Station checks every alert before anyone is dispatched. The system also does the following:

- It estimates impact severity from the tracked speeds and gives a confidence and an UNKNOWN state. This is a dispatch-support estimate, never a diagnosis.
- It routes to a hospital that can take the patient, using live capacity.
- It alerts responders and shows a Golden Hour clock from crash to hospital, built only from recorded timestamps.

## How it works

```
camera ─► perception.py (YOLOv8n + ByteTrack) ─► core_intelligence.py
            Kalman forecast · TTC · fuzzy risk · 4-of-5 consensus gate · km/h speeds
            Impact Speed Triage (RED/AMBER/GREEN/UNKNOWN) · rider-down · scene analysis
                                   │ held until released
roadside poles ─LoRa/MQTT─► Control Station desk (:8100) ◄──────┘
   (simulated)               de-dup · multi-pole merge · photo join · human confirm/reject
                             SMS (console/webhook) · pole sign text · eDAR-style draft
                                   │ confirm
                                   ▼
                   responder server (:8000) ─► portals (:5173)
                   Command Center · Ambulance · Police · Hospital · Public & SOS
```

1. **Detect.** YOLOv8n and ByteTrack track people and vehicles. A Kalman filter forecasts their motion, and a fuzzy engine scores risk from time-to-collision (TTC), closing speed and heading.
2. **Confirm.** The collision gate fires only when at least 4 of 5 signals agree: speed, overlap, velocity collapse, stillness and direction change.
3. **Triage.** The last ~1.5 s of both tracks is frozen. The system works out closing speed, angle and road-user types, then gives a tier with a confidence (thresholds in `config/triage_thresholds.json`). Severity is raise-only. A RED tier recommends an ALS ambulance.
4. **Human in the loop.** The desk operator confirms or rejects. Confirming sends SMS, releases the incident to the portals, and switches the poles' sign text.
5. **Respond.** The nearest free ambulance is assigned, a capability- and capacity-matched hospital is chosen, police get a case file, and the Golden Hour clock runs until arrival at hospital.

## Setup and run (Windows, PowerShell)

You need Python 3.10+ (tested on Windows 11 with Python 3.14 and 3.15), Node.js 18+, Git, and internet access for the first install.

```powershell
git clone https://github.com/krishnaswamykv2/veganodi-golden-hour.git
cd veganodi-golden-hour
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
.\venv\Scripts\python.exe -m pip install -r control_station\requirements.txt

# one-time: download the YOLOv8n weights (about 6 MB, from Ultralytics) into the repo folder
.\venv\Scripts\python.exe -c "from ultralytics import YOLO; YOLO('yolov8n.pt')"

# everything: synthetic demo crash + simulated roadside poles
.\venv\Scripts\python.exe start_all.py --mode demo --with-poles

# replay a video file through the full camera pipeline
.\venv\Scripts\python.exe start_all.py --mode replay --source clip.mp4 --with-poles

# live camera
.\venv\Scripts\python.exe start_all.py --mode live --source 0

# tests and evaluation
.\venv\Scripts\python.exe -m pytest tests -q
.\venv\Scripts\python.exe -m eval.run_all --video <your-clip.mp4>           # rewrites results/metrics.md
.\venv\Scripts\python.exe -m eval.fps_bench --source <your-clip.mp4>        # FPS: imgsz 640 / 320 / NCNN
```

Evaluation notes:
- The test clip behind the published FPS figures (`accident.mp4`) is **not included** in this repository. Use your own clip.
- `eval.run_all` without `--video` reports the single FPS run as SKIPPED in the rewritten `results/metrics.md`.
- The NCNN configuration needs `pip install ncnn pnnx`; these are not in `requirements.txt`.
- Each demo or replay run appends its camera-to-desk timing to `data/camera_to_desk.jsonl`.

The first run installs the website packages (`npm install` in `frontend/`). Optional: `GEMINI_API_KEY` for AI reports and chat. Without it, template reports are used. Never commit `.env`.

| Page | URL | Key |
|---|---|---|
| Control Station desk | http://localhost:8100/operator | `circuit-solvers` |
| Command Center | http://localhost:5173/#/command | |
| Ambulance | http://localhost:5173/#/ambulance | |
| Police | http://localhost:5173/#/police | `police-demo` |
| Hospital | http://localhost:5173/#/hospital | |
| Public and SOS | http://localhost:5173/#/citizen | |

**The keys above are demo-only defaults and are public in this repository.** Override them with environment variables before any real use. Set them in the same PowerShell window before starting:

```powershell
$env:OPERATOR_KEY = "<your-desk-key>"       # Control Station desk login
$env:CONTROL_KEY  = "<your-control-key>"    # desk <-> responder server (both servers read it)
$env:POLICE_KEY   = "<your-police-key>"     # Police portal
$env:INGEST_KEY   = "<your-gateway-key>"    # pole gateway -> desk (the pole simulator reads it too)
.\venv\Scripts\python.exe start_all.py --mode demo --with-poles
```

SMS contacts: `control_station/contacts.example.json` holds **fake** numbers (`+91-90000-0000X`). For real numbers, copy it to `control_station/contacts.json`, which is gitignored and used when present. SMS is printed to the console unless `SMS_PROVIDER=webhook` is set.

## Components

| Component | Files | Status |
|---|---|---|
| Detection + tracking | `perception.py` (YOLOv8n, ByteTrack) | software-tested |
| Forecast, risk, consensus gate | `motion_forecast.py`, `risk_engine.py`, `collision_confidence.py`, `core_intelligence.py` | software-tested |
| km/h speeds | `speed_estimator.py` (homography, else "uncalibrated" estimate) | software-tested |
| Impact Speed Triage | `triage.py`, `config/triage_thresholds.json` | software-tested on synthetic tracks; thresholds not validated |
| Rider / pedestrian down | `rider_down.py` | software-tested on synthetic tracks |
| Scene intelligence | `scene_analysis.py` (people down, vehicles, hazards, helmet, hit-and-run, plates police-only) | software-tested |
| Hospital routing | `response_planner.py`, `hospital_capacity.py` | software-tested (demo hospitals) |
| Golden Hour clock | `golden_hour.py` | software-tested |
| Control Station desk | `control_station/app.py`, `static/operator.html` | software-tested |
| Pole sign text + upstream pole | `control_station/pole_signs.py` | simulated |
| eDAR-style JSON draft | `control_station/edar_export.py` | software-tested; format-ready draft, not submitted |
| SMS | `control_station/notify.py` (console / webhook) | software-tested; no real SMS gateway |
| Portals | `server.py`, `frontend/` | software-tested |
| AI reports and chat | `llm_engine.py` (Gemini, template fallback) | software-tested |
| Evaluation | `eval/` | software-tested |

## Results

From [`results/metrics.md`](results/metrics.md) (generated 2026-12-13). Latency samples are in `data/camera_to_desk.jsonl`, one line per camera incident with its run mode. The scripts only report numbers they have data for:

| Metric | Result |
|---|---|
| Speed error vs ground truth | **Not measured.** No `data/speed_truth.csv` yet |
| Collision gate precision / recall, false alarms per hour | **Not measured.** No labelled clip set (`data/clip_labels.csv`) yet |
| Detection + tracking FPS (YOLOv8n + ByteTrack), CPU-only laptop (Intel i7-14650HX, no GPU), median of 3 runs on one test clip (`accident.mp4`, 222 frames) | (a) current settings, imgsz 640: **27.8 FPS**. (b) imgsz 320: **51.6 FPS**. (c) NCNN export, imgsz 320: **50.2 FPS**. **Not measured on a Raspberry Pi CM4** |
| Camera-to-desk latency (gate confirmation → desk queue) | **n = 10** demo runs: median **0.64 s**, p90 0.76 s, min 0.04 s, max 4.10 s. All demo mode; all components on one laptop, so no network delay. Replay and live not measured |
| SMS / LoRa delivery rate | **Not measurable.** Real SMS and LoRa firmware are not built |

Other checks, from development runs (notes not published) and the tests:

- **Full-stack replay of one real test clip** (`accident.mp4`, 226 frames). The gate confirmed the motorcycle-vs-car crash at 4/5 and the crash reached the desk with a photo. This was a single clip and a single run, so it shows nothing about precision or recall.
- **Demo mode.** The synthetic pedestrian hit confirms through the real gate: 4/5, RED, about 41 km/h, uncalibrated.
- **Tests.** 49 pytest tests pass (`tests/`). They run on synthetic tracks, not real footage.

**Known gaps and failures, stated plainly:**

- No precision or recall has been measured. One real clip is not an evaluation.
- The triage thresholds come from the literature (below) but have not been validated on this system.
- No camera calibration file exists yet, so every km/h value is labelled "uncalibrated" and is a rough estimate.
- The gate, risk and TTC still work in px/s, not metres.
- **FPS depends heavily on the laptop's power state.** With Windows Energy Saver on, the CPU stayed near 68% of its base clock and (a) dropped to 6.0–7.1 FPS on the same clip. An earlier single run measured 34.8 FPS against today's 27.8 FPS median; that gap is unexplained because the power mode at the time was not recorded.
- At imgsz 640 the laptop runs just under real-time video (30 fps). imgsz 320 nearly doubles throughput, but its detection accuracy (especially small or distant road users) has **not** been compared with 640.
- NCNN gave no speed gain over PyTorch on this x86 CPU (50.2 vs 51.6 FPS at imgsz 320). NCNN is meant for ARM boards like the CM4, where it has not been measured.
- The collision gate still confirms the synthetic crash (4/5) when the track data is generated at 6.0 FPS and at 27.8 FPS, with thresholds unchanged. This is synthetic data only; real low-frame-rate footage has not been tested.
- Latency is mostly the desk polling the responder server every 2 s. The cause of the 4.10 s outlier was not investigated. All runs were on one machine, so LoRa, cellular and network delays are not included.
- Hospitals, ambulances and patrols are demo data.

## Hardware and integration status

| Item | Status |
|---|---|
| Camera AI pipeline on a laptop | built, software-tested |
| Edge pole firmware (CM4 + UNO), LoRa gateway | in progress, not hardware-tested |
| Roadside poles in the demo | simulated (`control_station/simulator.py` over MQTT) |
| Pole sign text (ACCIDENT AHEAD - SLOW DOWN, etc.), upstream warning pole | simulated; no physical sign built |
| Real SMS (MSG91 with DLT registration, or SIM800L/GSM) | proposed; only the console and webhook providers exist |
| SMS retries and delivery reports | proposed |
| V2X | simulated, standalone file, not wired in |
| 108 / 112 ERSS / eDAR / PM-RAHAT | not integrated; the eDAR-style JSON is a format-ready draft |
| Face and plate blur in stored photos | proposed (photos are stored unblurred today) |
| Model on Raspberry Pi CM4 (NCNN/ONNX) | NCNN export works and runs on the laptop (software-tested); CM4 not measured (proposed) |

## Triage threshold sources

These are copied from `config/triage_thresholds.json`. A note says only what the source says. Mapping the sources to RED, AMBER and GREEN tiers is the team's choice.

| Threshold | Value | Source |
|---|---|---|
| Vulnerable road user vs vehicle → RED | 30 km/h | Tingvall C, Haworth N (1999), *Vision Zero – an ethical approach to safety and mobility*, MUARC, https://www.monash.edu/muarc/research/our-publications/papers/visionzero : pedestrian tolerance is exceeded above approximately 30 km/h. Rosén E, Sander U (2009), *Accid Anal Prev* 41(3):536-542, doi:10.1016/j.aap.2009.02.002: fatality risk at 50 km/h is more than twice that at 40 km/h and more than five times that at 30 km/h |
| Vulnerable road user → AMBER | 20 km/h | Team choice, not from source |
| Vulnerable road user never GREEN | – | Team choice, not from source. For context, CDC 2011 field triage (Sasser SM et al., *MMWR* 2012;61(RR-1)) lists "Auto v. pedestrian/bicyclist thrown, run over, or with significant (>20 mph) impact" and "Motorcycle crash >20 mph". That guideline is superseded by ACS 2021 (Newgard CD et al., *J Trauma Acute Care Surg* 2022;93(2), doi:10.1097/TA.0000000000003627), which lists "Pedestrian/bicycle rider thrown, run over, or with significant impact" and "Rider separated from transport vehicle with significant impact", with no speed figure |
| Head-on → RED | 70 km/h | European Commission, European Road Safety Observatory, *Designing to keep injury severity low*, safe-speed table, https://road-safety.transport.ec.europa.eu/european-road-safety-observatory/statistics-and-analysis-archive/roads/designing-keep-injury-severity-low_en |
| Side impact → RED | 50 km/h | Same ERSO safe-speed table |
| Rear-end → RED | 70 km/h | Team choice, not from source |
| All other thresholds (angles, AMBER for vehicles, sample counts, confidence) | – | Team choice, not from source |

## Prior work and what was added for this hackathon

This entry builds on two earlier team builds:

- **NIT Trichy 36-hour AI Hackathon prototype** (team H26SCT03). Software for prediction and response planning: YOLOv8n + ByteTrack tracking, Kalman forecast, fuzzy risk, the 4-of-5 consensus gate, capability-aware hospital routing and Gemini reports.
- **Hacktoberfest Hack Day Chennai build** (team Circuit Solvers). The Control Station desk, the five portals, the pole simulator and the edge pole design.

**Added for IIT Madras CoERS 2027** (git log from 2026-12-12 onward):

- Camera path fixed end to end: whole-frame grouping, video-clock replay mode (`--mode replay`), and real gate confidence on the desk.
- The demo crash confirms through the real consensus gate.
- Phone numbers masked on the desk (API, UI, SMS logs).
- Track speeds in km/h from a homography, labelled "uncalibrated" without one.
- Impact Speed Triage: RED/AMBER/GREEN/UNKNOWN with a confidence, raise-only, and an ALS/BLS recommendation, with cited thresholds.
- Rider-down and pedestrian-down detection from camera tracks.
- Golden Hour clock and triage on the desk, hospital and ambulance cards.
- The police report mentions an evidence photo only when one exists.
- Pole sign text per response stage, plus one simulated upstream warning pole.
- Per-incident eDAR-style JSON draft export.
- `eval/` scripts and `results/metrics.md`.
- Pytest suite, from 0 to 49 tests.
- FPS benchmark (`eval/fps_bench.py`): imgsz 640 vs 320 vs NCNN export, 3 runs each, with the CPU clock recorded.
- Camera-to-desk latency log with the run mode (demo / live / replay) recorded for each incident.

**Team for this entry:** submitted solo by **Krishnaswamy K V**.

## Credits

- [Ultralytics YOLOv8](https://github.com/ultralytics/ultralytics) (AGPL-3.0) and ByteTrack (Zhang Y et al., 2022)
- FastAPI, SQLite, paho-mqtt / amqtt, React + Vite, Leaflet, OpenStreetMap / OSRM (road routes when online), fpdf2, Google Gemini (optional)
- The papers and guidelines listed under *Triage threshold sources*
