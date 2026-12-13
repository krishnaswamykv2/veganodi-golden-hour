# Evaluation data (inputs for `eval/`)

No data files are shipped. Each metric is skipped until its file exists. Paths inside the
CSVs are relative to this `data/` folder (or absolute).

Make a detections file from a video with the real perception step:
`.\venv\Scripts\python.exe perception.py --source data\clips\clip1.mp4 --out data\det\clip1.jsonl`

| File | Columns | Used by |
|---|---|---|
| `clip_labels.csv` | `clip,detections_jsonl,crash` (crash = 1 or 0, labelled by a person watching the clip) | `eval/precision_recall.py` |
| `speed_truth.csv` | `clip,detections_jsonl,object_id,t_start_s,t_end_s,true_kmh` (true speed measured independently: radar gun, or known distance / time) | `eval/speed_error.py` |
| `clips/*.mp4` | any test video | `eval/fps.py` |

Latency reads the Control Station database (`control_station/veganodi.db`) after demo/replay runs.
