"""Shared fixtures. The desk is started in-process against a temp database, with the
responder server and MQTT broker pointed at dead ports so tests never touch a running demo."""
import importlib
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "control_station"))
sys.path.insert(0, str(Path(__file__).resolve().parent))


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "desk.db"))
    monkeypatch.setenv("EVIDENCE_DIR", str(tmp_path / "evidence"))
    monkeypatch.setenv("VEGANODI_URL", "http://127.0.0.1:9")   # responder server: offline
    monkeypatch.setenv("MQTT_HOST", "127.0.0.1")
    monkeypatch.setenv("MQTT_PORT", "9")                       # broker: offline
    monkeypatch.setenv("PORTAL_SYNC_S", "3600")
    monkeypatch.setenv("SMS_PROVIDER", "console")
    monkeypatch.setenv("LATENCY_LOG", str(tmp_path / "camera_to_desk.jsonl"))
    for mod in ("app", "portal_bridge", "notify"):
        sys.modules.pop(mod, None)
    app_mod = importlib.import_module("app")
    from fastapi.testclient import TestClient
    with TestClient(app_mod.app) as client:
        client.mod = app_mod
        yield client
    app_mod.mqttc.loop_stop()


def pole_event(dev, seq, typ="crash", conf=0.9, lat=12.9500, lon=80.1400):
    return {"dev": dev, "seq": seq, "ts": time.time(), "type": typ, "conf": conf, "lat": lat, "lon": lon}


OP = {"X-Operator-Key": "circuit-solvers"}
INGEST = {"X-Ingest-Key": "gateway-dev-key"}
