"""Shared helpers for eval/. Every metric returns
{"name": str, "status": "ok" | "skipped", "lines": [markdown lines]}.
A metric whose data file is missing is skipped and computes nothing."""
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
RESULTS = ROOT / "results"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def skipped(name, reason):
    return {"name": name, "status": "skipped", "lines": [f"SKIPPED: {reason}. No number reported."]}


def ok(name, lines):
    return {"name": name, "status": "ok", "lines": lines}


def resolve(path, base=ROOT):
    p = Path(path)
    return p if p.is_absolute() else base / p


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def read_jsonl(path):
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return out
