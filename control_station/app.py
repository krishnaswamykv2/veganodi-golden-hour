"""
Veganodi Control Station (city command centre)

Pipeline:  MQTT (from zone gateways)  ->  validate  ->  dedupe  ->  cluster into incidents
           ->  operator desk (human confirms)  ->  city DB  ->  outputs (public map, SMS, ack to pole)

Run:  uvicorn app:app --host 0.0.0.0 --port 8100
      (the Veganodi responder backend / portals run on :8000; see portal_bridge.py)
"""
import asyncio
import json
import logging
import math
import os
import sqlite3
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

import paho.mqtt.client as mqtt
from fastapi import FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import notify
import portal_bridge
from masking import mask_phone
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # shared scene_analysis.py
import scene_analysis
import golden_hour
import pole_signs
import edar_export

# ---------------------------------------------------------------- config
CFG = {
    "MQTT_HOST": os.getenv("MQTT_HOST", "localhost"),
    "MQTT_PORT": int(os.getenv("MQTT_PORT", "1883")),
    "MQTT_USER": os.getenv("MQTT_USER", ""),
    "MQTT_PASS": os.getenv("MQTT_PASS", ""),
    "TOPIC_ROOT": os.getenv("TOPIC_ROOT", "veganodi"),
    "DB_PATH": os.getenv("DB_PATH", "veganodi.db"),
    "OPERATOR_KEY": os.getenv("OPERATOR_KEY", "circuit-solvers"),
    "INGEST_KEY": os.getenv("INGEST_KEY", "gateway-dev-key"),
    "MIN_CONF": float(os.getenv("MIN_CONF", "0.45")),           # drop events below this fused confidence
    "CLUSTER_RADIUS_M": float(os.getenv("CLUSTER_RADIUS_M", "300")),
    "CLUSTER_WINDOW_S": int(os.getenv("CLUSTER_WINDOW_S", "120")),
    "OFFLINE_AFTER_S": int(os.getenv("OFFLINE_AFTER_S", "180")),  # 3 missed 60 s heartbeats
    "MAX_CLOCK_SKEW_S": int(os.getenv("MAX_CLOCK_SKEW_S", "600")),
    "EVIDENCE_DIR": os.getenv("EVIDENCE_DIR", "evidence"),
    # append-only camera-to-desk timing log (kept across demo resets, read by eval/latency.py)
    "LATENCY_LOG": os.getenv("LATENCY_LOG", str(Path(__file__).resolve().parent.parent / "data" / "camera_to_desk.jsonl")),
    "MAX_IMAGE_BYTES": int(os.getenv("MAX_IMAGE_BYTES", str(3 * 1024 * 1024))),
    # camera-pipeline incidents (laptop / CCTV node) are imported into this desk's queue
    "CAMERA_CITY": os.getenv("CAMERA_CITY", "trichy"),
    "CAMERA_ZONE": os.getenv("CAMERA_ZONE", "cam-node"),
    "CAMERA_DEVICE": os.getenv("CAMERA_DEVICE", "CAM-NIT-TRICHY-04"),
    "PORTAL_SYNC_S": float(os.getenv("PORTAL_SYNC_S", "2")),
}
EVENT_TYPES = {"crash", "near_miss", "distress", "test"}
log = logging.getLogger("control")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
BASE = Path(__file__).parent

# ---------------------------------------------------------------- database
SCHEMA = """
CREATE TABLE IF NOT EXISTS devices(
  id TEXT PRIMARY KEY, city TEXT, zone TEXT, lat REAL, lon REAL,
  battery REAL, rssi REAL, fw TEXT, mode TEXT DEFAULT 'normal',
  last_seen REAL, status TEXT DEFAULT 'online');
CREATE TABLE IF NOT EXISTS incidents(
  id INTEGER PRIMARY KEY AUTOINCREMENT, city TEXT, zone TEXT, type TEXT,
  lat REAL, lon REAL, max_conf REAL, event_count INTEGER DEFAULT 1,
  device_ids TEXT, status TEXT DEFAULT 'pending',
  created_at REAL, updated_at REAL, handled_by TEXT, notes TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT, seq INTEGER, ts REAL,
  type TEXT, conf REAL, vision REAL, audio REAL, lat REAL, lon REAL,
  incident_id INTEGER, received_at REAL, raw TEXT,
  UNIQUE(device_id, seq));
CREATE TABLE IF NOT EXISTS commands(
  id INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT, cmd TEXT, args TEXT,
  sent_at REAL, acked_at REAL);
CREATE TABLE IF NOT EXISTS notifications(
  id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id INTEGER, role TEXT,
  phone TEXT, message TEXT, ok INTEGER, sent_at REAL);
CREATE INDEX IF NOT EXISTS ix_inc_status ON incidents(status, created_at);
CREATE TABLE IF NOT EXISTS evidence(
  id INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT, seq INTEGER, incident_id INTEGER,
  path TEXT, content_type TEXT, bytes INTEGER, captured_at REAL, received_at REAL,
  via TEXT DEFAULT 'wifi', portal_pushed INTEGER DEFAULT 0,
  UNIQUE(device_id, seq));
CREATE INDEX IF NOT EXISTS ix_evi_inc ON evidence(incident_id);
CREATE TABLE IF NOT EXISTS photo_scenes(
  evidence_id INTEGER PRIMARY KEY, scene TEXT, scene_private TEXT);
"""
_db_lock = threading.Lock()
_db: sqlite3.Connection


def db_init():
    global _db
    _db = sqlite3.connect(CFG["DB_PATH"], check_same_thread=False)
    _db.row_factory = sqlite3.Row
    _db.executescript(SCHEMA)
    # link to the responder portals (added for the portal bridge; safe on old DBs)
    for col in ("portal_ref TEXT", "portal_error TEXT", "evidence_count INTEGER DEFAULT 0",
                "source TEXT DEFAULT 'pole'", "portal_status TEXT",
                "scene TEXT", "scene_private TEXT", "sos_info TEXT", "triage TEXT",
                "confirmed_at REAL", "crash_at REAL", "portal_history TEXT",
                "sign_text TEXT", "upstream_sign TEXT", "upstream_pole TEXT", "run_mode TEXT"):
        try:
            _db.execute(f"ALTER TABLE incidents ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass
    _db.commit()


def q(sql, args=(), one=False):
    with _db_lock:
        cur = _db.execute(sql, args)
        _db.commit()
        rows = [dict(r) for r in cur.fetchall()]
        if one:
            return rows[0] if rows else None
        return rows if cur.description else cur.lastrowid


# ---------------------------------------------------------------- realtime fan-out
class Hub:
    def __init__(self):
        self.operators: set[WebSocket] = set()
        self.public: set[WebSocket] = set()

    async def send(self, msg: dict, public_msg: dict | None = None):
        for ws, payload in [(w, msg) for w in list(self.operators)] + \
                           [(w, public_msg) for w in list(self.public) if public_msg]:
            try:
                await ws.send_json(payload)
            except Exception:
                self.operators.discard(ws); self.public.discard(ws)


hub = Hub()
LOOP: asyncio.AbstractEventLoop | None = None


def public_view(inc: dict) -> dict:
    """What citizens see: confirmed/resolved incidents only, no device or operator detail."""
    return {k: inc[k] for k in ("id", "city", "zone", "type", "lat", "lon", "status", "created_at", "updated_at")}


# ---------------------------------------------------------------- ingest pipeline
def haversine_m(lat1, lon1, lat2, lon2):
    r = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


class Reject(Exception):
    pass


def validate(city: str, zone: str, dev: str, p: dict) -> dict:
    """Compact LoRa packet (as forwarded by the gateway) -> normalised event."""
    try:
        ev = {
            "device_id": str(p["dev"]), "seq": int(p["seq"]), "ts": float(p.get("ts") or time.time()),
            "type": str(p["type"]), "conf": float(p["conf"]),
            "vision": float(p.get("v", 0)), "audio": float(p.get("a", 0)),
            "lat": float(p["lat"]), "lon": float(p["lon"]),
        }
    except (KeyError, TypeError, ValueError) as e:
        raise Reject(f"malformed: {e}")
    if ev["device_id"] != dev:
        raise Reject("device id does not match topic")
    if ev["type"] not in EVENT_TYPES:
        raise Reject(f"unknown type {ev['type']}")
    if not (0 <= ev["conf"] <= 1 and -90 <= ev["lat"] <= 90 and -180 <= ev["lon"] <= 180):
        raise Reject("value out of range")
    if abs(ev["ts"] - time.time()) > CFG["MAX_CLOCK_SKEW_S"]:
        ev["ts"] = time.time()  # pole clock drifted; trust receive time instead of dropping
    ev.update(city=city, zone=zone)
    return ev


def touch_device(dev, city, zone, lat=None, lon=None, **extra):
    now = time.time()
    row = q("SELECT status FROM devices WHERE id=?", (dev,), one=True)
    if row is None:
        q("INSERT INTO devices(id,city,zone,lat,lon,last_seen,status) VALUES(?,?,?,?,?,?,'online')",
          (dev, city, zone, lat, lon, now))
        log.info("new device auto-registered: %s (%s/%s)", dev, city, zone)
    else:
        q("UPDATE devices SET city=?, zone=?, last_seen=?, status='online', lat=COALESCE(?,lat), lon=COALESCE(?,lon) WHERE id=?",
          (city, zone, now, lat, lon, dev))
    for k in ("battery", "rssi", "fw", "mode"):
        if extra.get(k) is not None:
            q(f"UPDATE devices SET {k}=? WHERE id=?", (extra[k], dev))
    return row is None or row["status"] == "offline"   # True if this changes what the desk shows


def ingest_event(city, zone, dev, payload: dict, rssi=None) -> dict:
    ev = validate(city, zone, dev, payload)
    changed = touch_device(dev, city, zone, ev["lat"], ev["lon"], rssi=rssi, battery=payload.get("bat"))
    if ev["conf"] < CFG["MIN_CONF"] and ev["type"] != "test":
        return {"result": "below_threshold", "device_changed": changed}

    now = time.time()
    try:
        eid = q("INSERT INTO events(device_id,seq,ts,type,conf,vision,audio,lat,lon,received_at,raw) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (dev, ev["seq"], ev["ts"], ev["type"], ev["conf"], ev["vision"], ev["audio"],
                 ev["lat"], ev["lon"], now, json.dumps(payload)))
    except sqlite3.IntegrityError:
        return {"result": "duplicate", "device_changed": changed}  # LoRa retransmit / multi-gateway copy

    # cluster: same city, still open, recent, close by  ->  same physical incident seen by several poles
    inc = None
    for c in q("SELECT * FROM incidents WHERE city=? AND status IN ('pending','confirmed') AND updated_at>?",
               (city, now - CFG["CLUSTER_WINDOW_S"])):
        if haversine_m(c["lat"], c["lon"], ev["lat"], ev["lon"]) <= CFG["CLUSTER_RADIUS_M"]:
            inc = c
            break
    if inc:
        devs = set(json.loads(inc["device_ids"])) | {dev}
        # escalate type: crash > distress > near_miss > test
        rank = {"test": 0, "near_miss": 1, "distress": 2, "crash": 3}
        typ = ev["type"] if rank[ev["type"]] > rank[inc["type"]] else inc["type"]
        q("UPDATE incidents SET event_count=event_count+1, max_conf=MAX(max_conf,?), device_ids=?, type=?, updated_at=? WHERE id=?",
          (ev["conf"], json.dumps(sorted(devs)), typ, now, inc["id"]))
        iid, new = inc["id"], False
    else:
        iid = q("INSERT INTO incidents(city,zone,type,lat,lon,max_conf,device_ids,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (city, zone, ev["type"], ev["lat"], ev["lon"], ev["conf"], json.dumps([dev]), now, now))
        new = True
    q("UPDATE events SET incident_id=? WHERE id=?", (iid, eid))
    if payload.get("sos") and new:
        q("UPDATE incidents SET sos_info=? WHERE id=?", (json.dumps({"kind": "pole_button", "from": "pole", "device": dev}), iid))
    hint = scene_analysis.from_pole_hint(payload.get("sc"), dev, ev["ts"])
    if hint:
        update_scene(iid, hint)
    # a photo for this (device, seq) may already be here: WiFi often beats LoRa
    if q("SELECT id FROM evidence WHERE device_id=? AND seq=? AND incident_id IS NULL", (dev, ev["seq"]), one=True):
        q("UPDATE evidence SET incident_id=? WHERE device_id=? AND seq=?", (iid, dev, ev["seq"]))
        _recount_evidence(iid)
        for ps in q("SELECT p.scene, p.scene_private FROM photo_scenes p JOIN evidence e ON e.id=p.evidence_id "
                    "WHERE e.device_id=? AND e.seq=?", (dev, ev["seq"])):
            update_scene(iid, json.loads(ps["scene"] or "null"), json.loads(ps["scene_private"] or "{}"))
    return {"result": "new_incident" if new else "merged", "incident_id": iid, "device_changed": changed}


_scene_lock = threading.Lock()


def update_scene(iid, new_scene=None, new_private=None):
    """Merge new scene facts into the incident. If it is already with responders, push the
    update; a newly seen hit-and-run also gets an SMS to police (patrol)."""
    with _scene_lock:
        row = q("SELECT * FROM incidents WHERE id=?", (iid,), one=True)
        if not row:
            return None
        old = json.loads(row.get("scene") or "null")
        old_priv = json.loads(row.get("scene_private") or "{}")
        merged = scene_analysis.merge(old, new_scene) if old else scene_analysis.merge(new_scene)
        priv = scene_analysis.merge_private(old_priv, new_private)
        same = old and {k: v for k, v in merged.items() if k != "updated_at"} == \
            {k: v for k, v in old.items() if k != "updated_at"} and priv == old_priv
        if same:
            return merged
        q("UPDATE incidents SET scene=?, scene_private=?, updated_at=? WHERE id=?",
          (json.dumps(merged), json.dumps(priv), time.time(), iid))
    new_hr = merged.get("hit_and_run") and not (old or {}).get("hit_and_run")
    if new_hr:
        log.warning("desk #%s: %s", iid, scene_analysis.hit_and_run_text(merged["hit_and_run"]))
    if row["status"] == "confirmed":
        if row.get("portal_ref"):
            _portal_quiet(portal_bridge.push_scene, row["portal_ref"], merged, priv)
        if new_hr:
            for n in notify.alert_update(row, {"police"}, scene_analysis.hit_and_run_text(merged["hit_and_run"])):
                q("INSERT INTO notifications(incident_id,role,phone,message,ok,sent_at) VALUES(?,?,?,?,?,?)",
                  (iid, n["role"], n["phone"], n["message"], int(n["ok"]), time.time()))
    broadcast_incident(iid, "hit_and_run" if new_hr else "scene")
    return merged


def _recount_evidence(iid):
    n = q("SELECT COUNT(*) n FROM evidence WHERE incident_id=?", (iid,), one=True)["n"]
    q("UPDATE incidents SET evidence_count=? WHERE id=?", (n, iid))


def handle_message(topic: str, payload: bytes):
    """topic: <root>/<city>/<zone>/<device>/<kind>   kind = evt | hb | cack"""
    parts = topic.split("/")
    if len(parts) != 5 or parts[0] != CFG["TOPIC_ROOT"]:
        return
    _, city, zone, dev, kind = parts
    try:
        p = json.loads(payload)
    except ValueError:
        log.warning("bad json on %s", topic); return
    rssi = p.get("rssi")  # gateways add link quality when forwarding
    try:
        if kind == "evt":
            out = ingest_event(city, zone, dev, p, rssi)
            log.info("evt %s seq=%s -> %s", dev, p.get("seq"), out["result"])
            if "incident_id" in out:
                broadcast_incident(out["incident_id"], out["result"])
                schedule(push_pending_evidence(out["incident_id"]))  # no-op unless already confirmed
            if out.get("device_changed"):
                broadcast_device(dev)
        elif kind == "hb":
            touch_device(dev, city, zone, p.get("lat"), p.get("lon"), battery=p.get("bat"), rssi=rssi,
                         fw=p.get("fw"), mode=p.get("mode"))
            broadcast_device(dev)
        elif kind == "cack":
            q("UPDATE commands SET acked_at=? WHERE id=? AND device_id=?", (time.time(), int(p["n"]), dev))
            schedule(hub.send({"kind": "command_ack", "device_id": dev, "command_id": int(p["n"])}))
    except Reject as e:
        log.warning("rejected %s: %s", topic, e)


def schedule(coro):
    if LOOP:
        asyncio.run_coroutine_threadsafe(coro, LOOP)


def broadcast_incident(iid: int, reason: str):
    inc = _desk_view(q("SELECT * FROM incidents WHERE id=?", (iid,), one=True))
    if not inc:
        return
    pub = {"kind": "incident", "incident": public_view(inc)} if inc["status"] in ("confirmed", "resolved") else None
    schedule(hub.send({"kind": "incident", "reason": reason, "incident": inc}, pub))


def broadcast_device(dev: str):
    d = q("SELECT * FROM devices WHERE id=?", (dev,), one=True)
    schedule(hub.send({"kind": "device", "device": d}))


# ---------------------------------------------------------------- MQTT (northbound from gateways, southbound commands)
mqttc = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"control-station-{os.getpid()}")


def on_connect(c, _u, _f, rc, _p):
    log.info("MQTT connected rc=%s", rc)
    root = CFG["TOPIC_ROOT"]
    for kind in ("evt", "hb", "cack"):
        c.subscribe(f"{root}/+/+/+/{kind}", qos=1)


mqttc.on_connect = on_connect
mqttc.on_message = lambda c, u, m: handle_message(m.topic, m.payload)


def send_command(dev: str, cmd: str, args: dict | None = None) -> int:
    d = q("SELECT * FROM devices WHERE id=?", (dev,), one=True)
    if not d:
        raise HTTPException(404, "unknown device")
    cid = q("INSERT INTO commands(device_id,cmd,args,sent_at) VALUES(?,?,?,?)",
            (dev, cmd, json.dumps(args or {}), time.time()))
    # keep it tiny: the gateway turns this into a LoRa downlink
    pkt = {"c": cmd, "n": cid, **(args or {})}
    mqttc.publish(f"{CFG['TOPIC_ROOT']}/{d['city']}/{d['zone']}/{dev}/cmd", json.dumps(pkt, separators=(",", ":")), qos=1)
    return cid


# ---------------------------------------------------------------- background: device health
async def health_loop():
    while True:
        cutoff = time.time() - CFG["OFFLINE_AFTER_S"]
        for d in q("SELECT id FROM devices WHERE status='online' AND last_seen<?", (cutoff,)):
            q("UPDATE devices SET status='offline' WHERE id=?", (d["id"],))
            log.warning("device offline: %s", d["id"])
            broadcast_device(d["id"])
        await asyncio.sleep(15)


# ---------------------------------------------------------------- responder portals sync
# The desk is the single owner of an incident's life. This loop pulls the responder side
# every few seconds and:
#   * imports camera-pipeline incidents into the desk queue (with their photo)
#   * mirrors the ambulance/hospital status onto the desk incident
#   * tells the poles "responders on scene", and resolves the desk incident when the
#     patient reaches hospital (poles get "clear")
STAGE_FOR_POLE = {"arrived_at_scene": "onscene", "en_route_to_hospital": "transporting"}


def _import_camera_incident(c: dict):
    if q("SELECT id FROM incidents WHERE portal_ref=? AND source='camera'", (c["incident_id"],), one=True):
        return None
    loc = c.get("location") or {}
    votes = c.get("collision_confidence_votes")
    # real consensus-gate votes (x/5); 0.8 only for old log entries without the field
    conf = round(min(1.0, votes / 5), 2) if isinstance(votes, (int, float)) else 0.8
    if isinstance(c.get("detection_confidence"), (int, float)):   # e.g. rider-down (no gate votes)
        conf = round(min(1.0, c["detection_confidence"]), 2)
    note = "Person down (rider/pedestrian), camera" if c.get("incident_type") == "rider_down" else ""
    now = time.time()
    iid = q("INSERT INTO incidents(city,zone,type,lat,lon,max_conf,device_ids,created_at,updated_at,"
            "source,portal_ref,notes) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (CFG["CAMERA_CITY"], CFG["CAMERA_ZONE"], "crash", loc.get("lat"), loc.get("lon"),
             conf, json.dumps([CFG["CAMERA_DEVICE"]]), now, now, "camera",
             c["incident_id"], note))
    if c.get("triage"):
        q("UPDATE incidents SET triage=? WHERE id=?", (json.dumps(c["triage"]), iid))
    if isinstance(c.get("crash_at"), (int, float)):
        q("UPDATE incidents SET crash_at=? WHERE id=?", (c["crash_at"], iid))
    run_mode = c.get("run_mode") or "unknown"
    q("UPDATE incidents SET run_mode=? WHERE id=?", (run_mode, iid))
    _log_latency(iid, c, run_mode, now)
    if c.get("scene"):
        q("UPDATE incidents SET scene=?, scene_private=? WHERE id=?",
          (json.dumps(c["scene"]), json.dumps(c.get("scene_private") or {}), iid))
    photo = c.get("photo_path")
    if photo:
        try:
            data, ctype = portal_bridge.evidence(photo)
            folder = BASE / CFG["EVIDENCE_DIR"]; folder.mkdir(exist_ok=True)
            rel = f"{CFG['EVIDENCE_DIR']}/camera_{iid}.jpg"
            (BASE / rel).write_bytes(data)
            q("INSERT OR IGNORE INTO evidence(device_id,seq,incident_id,path,content_type,bytes,captured_at,"
              "received_at,via,portal_pushed) VALUES(?,?,?,?,?,?,?,?,?,1)",
              (CFG["CAMERA_DEVICE"], -iid, iid, rel, ctype, len(data), now, now, "camera"))
            _recount_evidence(iid)
        except (portal_bridge.PortalError, OSError) as e:
            log.warning("camera photo for %s not fetched: %s", c["incident_id"], e)
    log.info("camera incident %s imported as desk #%s", c["incident_id"], iid)
    return iid


def _log_latency(iid, c, run_mode, desk_at):
    """One line per imported camera incident: gate confirmation -> desk queue."""
    if not isinstance(c.get("crash_at"), (int, float)):
        return
    rec = {"desk_id": iid, "incident_id": c["incident_id"], "run_mode": run_mode,
           "incident_type": c.get("incident_type") or "crash", "crash_at": c["crash_at"],
           "desk_at": desk_at, "latency_s": round(desk_at - c["crash_at"], 3)}
    try:
        p = Path(CFG["LATENCY_LOG"]); p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError as e:
        log.warning("latency log not written: %s", e)


def sync_from_portals():
    ov = portal_bridge.overview()
    changed = []
    for c in ov.get("pending_incidents", []):
        iid = _import_camera_incident(c)
        if iid:
            changed.append((iid, "new_incident"))
    by_ref = {r["portal_ref"]: r for r in q("SELECT id,portal_ref,portal_status,status,device_ids,scene FROM incidents "
                                             "WHERE portal_ref IS NOT NULL AND status IN ('confirmed','pending')")}
    for ref, sc in (ov.get("scenes") or {}).items():
        row = by_ref.get(ref)
        if not row:
            continue
        mine = json.loads(row.get("scene") or "null") or {}
        theirs = sc.get("scene") or {}
        if theirs.get("hit_and_run") and not mine.get("hit_and_run"):
            update_scene(row["id"], {**scene_analysis.empty_scene(), "hit_and_run": theirs["hit_and_run"],
                                     "sources": ["camera:tracking"]})
        if (theirs.get("people") or {}).get("down") and not (mine.get("people") or {}).get("down"):
            update_scene(row["id"], {**scene_analysis.empty_scene(), "people": theirs["people"],
                                     "sources": ["camera:rider_down"]})
    for live in ov.get("live_incidents", []):
        row = by_ref.get(live["incident_id"])
        if not row:
            continue
        st = live.get("workflow_status")
        if live.get("closed"):
            st = f"closed:{live.get('closed_reason')}"
        if st == row["portal_status"]:
            continue
        q("UPDATE incidents SET portal_status=?, portal_history=?, updated_at=? WHERE id=?",
          (st, json.dumps(live.get("history") or []), time.time(), row["id"]))
        devices = json.loads(row["device_ids"] or "[]")
        if st in STAGE_FOR_POLE:
            pole_cmd(devices, "ack", {"i": row["id"], "s": STAGE_FOR_POLE[st]})
        if st == "arrived_at_hospital" and row["status"] == "confirmed":
            q("UPDATE incidents SET status='resolved', handled_by=COALESCE(handled_by,'') || ' · auto: patient reached hospital', "
              "updated_at=? WHERE id=?", (time.time(), row["id"]))
            pole_cmd(devices, "clear", {"i": row["id"], "s": "resolved"})
            log.info("desk #%s auto-resolved (patient reached hospital)", row["id"])
            changed.append((row["id"], "resolve"))
        else:
            changed.append((row["id"], "portal_status"))
    return changed


async def portal_sync_loop():
    while True:
        try:
            for iid, reason in await asyncio.to_thread(sync_from_portals):
                broadcast_incident(iid, reason)
        except portal_bridge.PortalError:
            pass            # responder server offline; desk keeps working on its own
        except Exception as e:
            log.error("portal sync error: %s", e)
        await asyncio.sleep(CFG["PORTAL_SYNC_S"])


# ---------------------------------------------------------------- app
@asynccontextmanager
async def lifespan(_app):
    global LOOP
    LOOP = asyncio.get_running_loop()
    db_init()
    if CFG["MQTT_USER"]:
        mqttc.username_pw_set(CFG["MQTT_USER"], CFG["MQTT_PASS"])
    try:
        mqttc.connect_async(CFG["MQTT_HOST"], CFG["MQTT_PORT"], keepalive=30)
        mqttc.loop_start()   # reconnects on its own if the broker drops
    except Exception as e:
        log.error("MQTT unavailable (%s) — HTTP ingest still works", e)
    task = asyncio.create_task(health_loop())
    sync_task = asyncio.create_task(portal_sync_loop())
    yield
    task.cancel()
    sync_task.cancel()
    mqttc.loop_stop()


app = FastAPI(title="Veganodi Control Station", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")


def require_operator(key: str | None):
    if key != CFG["OPERATOR_KEY"]:
        raise HTTPException(401, "operator key required")


@app.get("/")
def root():
    return RedirectResponse("/operator")


@app.get("/operator")
def operator_page():
    return FileResponse(BASE / "static" / "operator.html")


@app.get("/map")
def public_page():
    return FileResponse(BASE / "static" / "public.html")


# -- public (no login)
@app.get("/api/public/incidents")
def public_incidents(hours: int = 24):
    rows = q("SELECT * FROM incidents WHERE status IN ('confirmed','resolved') AND created_at>? ORDER BY created_at DESC",
             (time.time() - hours * 3600,))
    return [public_view(r) for r in rows]


# -- operator
def _desk_view(inc):
    """Plates are police-only: the desk only learns whether one was read."""
    if not inc:
        return inc
    inc = dict(inc)
    priv = json.loads(inc.pop("scene_private", None) or "{}")
    inc["scene"] = json.loads(inc["scene"]) if inc.get("scene") else None
    inc["sos"] = json.loads(inc.pop("sos_info", None) or "null")
    inc["triage"] = json.loads(inc["triage"]) if inc.get("triage") else None
    inc["golden_hour"] = golden_hour.timeline(inc.get("crash_at") or inc.get("created_at"), inc.get("confirmed_at"),
                                              json.loads(inc.pop("portal_history", None) or "[]"))
    if inc["sos"] and inc["sos"].get("callback"):
        # screens show the masked number; the full one is kept only for the desk's call-back link
        inc["sos"]["callback_dial"] = inc["sos"]["callback"]
        inc["sos"]["callback"] = mask_phone(inc["sos"]["callback"])
    for n in inc.get("notifications") or []:
        n["phone"] = mask_phone(n.get("phone"))
    inc["plates_read"] = len(priv.get("plates") or [])
    inc["plates_status"] = priv.get("plates_status")
    return inc


@app.get("/api/incidents")
def list_incidents(x_operator_key: str = Header(None), status: str | None = None, city: str | None = None, limit: int = 200):
    require_operator(x_operator_key)
    sql, args = "SELECT * FROM incidents WHERE 1=1", []
    if status:
        sql += " AND status=?"; args.append(status)
    if city:
        sql += " AND city=?"; args.append(city)
    return [_desk_view(r) for r in q(sql + " ORDER BY created_at DESC LIMIT ?", (*args, limit))]


@app.get("/api/incidents/{iid}")
def incident_detail(iid: int, x_operator_key: str = Header(None)):
    require_operator(x_operator_key)
    inc = q("SELECT * FROM incidents WHERE id=?", (iid,), one=True)
    if not inc:
        raise HTTPException(404)
    inc["events"] = q("SELECT id,device_id,seq,ts,type,conf,vision,audio FROM events WHERE incident_id=? ORDER BY ts", (iid,))
    inc["notifications"] = q("SELECT role,phone,ok,sent_at FROM notifications WHERE incident_id=?", (iid,))
    inc["evidence"] = q("SELECT id,device_id,seq,bytes,captured_at,received_at,via,portal_pushed FROM evidence "
                        "WHERE incident_id=? ORDER BY captured_at", (iid,))
    return _desk_view(inc)


@app.get("/api/incidents/{iid}/edar-draft")
def edar_draft(iid: int, x_operator_key: str = Header(None)):
    """eDAR-style JSON draft (format-ready draft, not submitted to any government system)."""
    inc = incident_detail(iid, x_operator_key)
    body = edar_export.build_draft(inc, scene_analysis.summary_lines(inc.get("scene")))
    return Response(content=json.dumps(body, indent=2), media_type="application/json",
                    headers={"Content-Disposition": f"attachment; filename=veganodi_edar_draft_{iid}.json"})


class Decision(BaseModel):
    action: str            # confirm | reject | resolve
    operator: str = "operator"
    notes: str = ""


@app.post("/api/incidents/{iid}/decision")
async def decide(iid: int, d: Decision, x_operator_key: str = Header(None)):
    require_operator(x_operator_key)
    inc = q("SELECT * FROM incidents WHERE id=?", (iid,), one=True)
    if not inc:
        raise HTTPException(404)
    allowed = {"confirm": ("pending",), "reject": ("pending",), "resolve": ("confirmed",)}
    if d.action not in allowed or inc["status"] not in allowed[d.action]:
        raise HTTPException(409, f"cannot {d.action} an incident that is {inc['status']}")
    new_status = {"confirm": "confirmed", "reject": "rejected", "resolve": "resolved"}[d.action]
    q("UPDATE incidents SET status=?, handled_by=?, notes=?, updated_at=? WHERE id=?",
      (new_status, d.operator, d.notes, time.time(), iid))
    if d.action == "confirm":
        q("UPDATE incidents SET confirmed_at=? WHERE id=?", (time.time(), iid))   # Golden Hour clock

    devices = json.loads(inc["device_ids"])
    is_camera = inc.get("source") == "camera"
    portal = None
    if d.action == "confirm":
        # tell the poles help is on the way (speaker/strobe can switch message), and alert responders
        pole_cmd(devices, "ack", {"i": iid, "s": "dispatched"})
        sent = []
        scene_now = json.loads(inc.get("scene") or "null")
        sos = json.loads(inc.get("sos_info") or "null") or {}
        extra_roles = {"medical": {"ambulance"}, "fire": {"fire", "ambulance"}}.get(sos.get("kind"), set())
        for n in await asyncio.to_thread(notify.dispatch, {**inc, "status": new_status}, scene_now, extra_roles):
            q("INSERT INTO notifications(incident_id,role,phone,message,ok,sent_at) VALUES(?,?,?,?,?,?)",
              (iid, n["role"], n["phone"], n["message"], int(n["ok"]), time.time()))
            if n["ok"]:
                sent.append(n["role"])
        if is_camera:
            portal = await release_camera_incident(iid, d.operator, d.notes)
        else:
            portal = await forward_to_portals(iid, d.operator, d.notes, sent)
    elif d.action == "reject":
        pole_cmd(devices, "clear", {"i": iid})  # stop on-site alarm for a false positive
        if is_camera and inc.get("portal_ref"):
            await asyncio.to_thread(_portal_quiet, portal_bridge.decide_camera_incident,
                                    inc["portal_ref"], False, d.operator, d.notes or "rejected on desk")
    elif d.action == "resolve":
        pole_cmd(devices, "clear", {"i": iid, "s": "resolved"})
        if inc.get("portal_ref"):
            r = await asyncio.to_thread(_portal_quiet, portal_bridge.close_incident,
                                        inc["portal_ref"], "resolved", d.operator, d.notes)
            portal = {"ok": r is not None, "closed": inc["portal_ref"]}
    broadcast_incident(iid, d.action)
    return {"ok": True, "status": new_status, "portal": portal}


def pole_cmd(devices, cmd, args):
    """Send a command to every real pole of an incident (camera nodes are not poles)."""
    if args and args.get("i") is not None:
        _set_signs(args["i"], devices, cmd, args.get("s"))
    for dev in devices:
        if q("SELECT id FROM devices WHERE id=?", (dev,), one=True):
            send_command(dev, cmd, args)


def _set_signs(iid, devices, cmd, stage):
    """Record the (simulated) sign text at the scene pole and on one upstream pole."""
    up_text = pole_signs.upstream_sign(cmd, stage)
    up_id = pole_signs.upstream_id(devices)
    old = q("SELECT upstream_sign FROM incidents WHERE id=?", (iid,), one=True)
    q("UPDATE incidents SET sign_text=?, upstream_sign=?, upstream_pole=? WHERE id=?",
      (pole_signs.scene_sign(cmd, stage), up_text, up_id, iid))
    if old is not None and (old.get("upstream_sign") or "") != up_text:
        log.info("upstream pole %s (simulated) for #%s: %s", up_id, iid, up_text or "(blank)")


def _portal_quiet(fn, *args):
    try:
        return fn(*args)
    except portal_bridge.PortalError as e:
        log.error("portal call failed: %s", e)
        return None


async def release_camera_incident(iid: int, operator: str, notes: str = "") -> dict:
    inc = q("SELECT * FROM incidents WHERE id=?", (iid,), one=True)
    try:
        await asyncio.to_thread(portal_bridge.decide_camera_incident, inc["portal_ref"], True, operator,
                                notes or None, iid)
    except portal_bridge.PortalError as e:
        q("UPDATE incidents SET portal_error=? WHERE id=?", (str(e), iid))
        return {"ok": False, "error": str(e)}
    q("UPDATE incidents SET portal_error=NULL WHERE id=?", (iid,))
    return {"ok": True, "portal_incident_id": inc["portal_ref"]}


async def forward_to_portals(iid: int, operator: str, notes: str = "", alerts_sent=None) -> dict | None:
    """Hand a confirmed crash/distress to the responder portals. Never blocks the
    confirm itself: if the portal backend is down, the error is stored and the
    operator can retry from the desk."""
    inc = q("SELECT * FROM incidents WHERE id=?", (iid,), one=True)
    if inc.get("source") == "camera":
        return await release_camera_incident(iid, operator, notes)
    if alerts_sent is None:
        alerts_sent = [n["role"] for n in q("SELECT role FROM notifications WHERE incident_id=? AND ok=1", (iid,))]
    try:
        out = await asyncio.to_thread(portal_bridge.forward_incident, inc, operator, notes, alerts_sent)
    except portal_bridge.PortalError as e:
        log.error("portal forward failed for #%s: %s", iid, e)
        q("UPDATE incidents SET portal_error=? WHERE id=?", (str(e), iid))
        return {"ok": False, "error": str(e)}
    if out is None:
        return {"ok": True, "skipped": f"{inc['type']} is not sent to responders"}
    q("UPDATE incidents SET portal_ref=?, portal_error=NULL WHERE id=?", (out["incident_id"], iid))
    log.info("incident #%s forwarded to portals as %s", iid, out["incident_id"])
    pushed = await push_pending_evidence(iid)
    return {"ok": True, "portal_incident_id": out["incident_id"], "evidence_sent": pushed}


async def push_pending_evidence(iid: int) -> int:
    """Send every not-yet-sent photo of this incident to the responder server (police evidence)."""
    inc = q("SELECT portal_ref FROM incidents WHERE id=?", (iid,), one=True)
    if not inc or not inc["portal_ref"]:
        return 0
    sent = 0
    for e in q("SELECT * FROM evidence WHERE incident_id=? AND portal_pushed=0 ORDER BY captured_at", (iid,)):
        try:
            data = (BASE / e["path"]).read_bytes()
            await asyncio.to_thread(portal_bridge.push_evidence, inc["portal_ref"], data, e["content_type"],
                                    e["device_id"], e["seq"], e["captured_at"])
            q("UPDATE evidence SET portal_pushed=1 WHERE id=?", (e["id"],))
            sent += 1
        except (portal_bridge.PortalError, OSError) as ex:
            log.error("evidence %s not sent to portals: %s", e["id"], ex)
    return sent


@app.post("/api/incidents/{iid}/forward")
async def retry_forward(iid: int, x_operator_key: str = Header(None)):
    """Retry sending a confirmed incident to the portals (e.g. the portal server was offline)."""
    require_operator(x_operator_key)
    inc = q("SELECT * FROM incidents WHERE id=?", (iid,), one=True)
    if not inc:
        raise HTTPException(404)
    if inc["status"] not in ("confirmed", "resolved"):
        raise HTTPException(409, "only confirmed incidents go to responders")
    out = await forward_to_portals(iid, inc.get("handled_by") or "operator", inc.get("notes") or "")
    broadcast_incident(iid, "forward")
    return out


# -- responder portals (proxied; the desk is the only place that can approve)
def _portal(fn, *args):
    try:
        return fn(*args)
    except portal_bridge.PortalError as e:
        raise HTTPException(e.status if 400 <= e.status < 600 else 502, str(e))


@app.get("/api/portal/overview")
async def portal_overview(x_operator_key: str = Header(None)):
    require_operator(x_operator_key)
    return await asyncio.to_thread(_portal, portal_bridge.overview)


class PortalDecision(BaseModel):
    operator: str = "operator"
    note: str | None = None


@app.post("/api/portal/steps/{rid}/{action}")
async def portal_step(rid: str, action: str, d: PortalDecision, x_operator_key: str = Header(None)):
    require_operator(x_operator_key)
    if action not in ("approve", "deny"):
        raise HTTPException(400, "action must be approve or deny")
    return await asyncio.to_thread(_portal, portal_bridge.decide_step, rid, action == "approve", d.operator, d.note)


@app.post("/api/portal/incidents/{pid}/{action}")
async def portal_camera_incident(pid: str, action: str, d: PortalDecision, x_operator_key: str = Header(None)):
    """Camera-pipeline incidents (not from poles) are held on the responder side until released here."""
    require_operator(x_operator_key)
    if action not in ("release", "reject"):
        raise HTTPException(400, "action must be release or reject")
    return await asyncio.to_thread(_portal, portal_bridge.decide_camera_incident, pid, action == "release", d.operator, d.note)


class AutoApprove(BaseModel):
    enabled: bool


@app.post("/api/portal/auto-approve")
async def portal_auto_approve(a: AutoApprove, x_operator_key: str = Header(None)):
    require_operator(x_operator_key)
    return await asyncio.to_thread(_portal, portal_bridge.set_auto_approve, a.enabled)


@app.get("/api/portal/evidence/{filename}")
async def portal_evidence(filename: str, key: str = Query("")):
    """Evidence photo for the desk (<img> cannot send headers, so the key goes in the query)."""
    require_operator(key)
    body, ctype = await asyncio.to_thread(_portal, portal_bridge.evidence, filename)
    return Response(content=body, media_type=ctype)


@app.get("/api/devices")
def list_devices(x_operator_key: str = Header(None)):
    require_operator(x_operator_key)
    return q("SELECT * FROM devices ORDER BY city, zone, id")


class Command(BaseModel):
    cmd: str               # ack | clear | mode | test | reboot
    args: dict = {}


@app.post("/api/devices/{dev}/command")
def device_command(dev: str, c: Command, x_operator_key: str = Header(None)):
    require_operator(x_operator_key)
    if c.cmd not in {"ack", "clear", "mode", "test", "reboot"}:
        raise HTTPException(400, "unknown command")
    return {"command_id": send_command(dev, c.cmd, c.args)}


@app.get("/api/summary")
def summary(x_operator_key: str = Header(None)):
    """Multi-city view: one row per city."""
    require_operator(x_operator_key)
    day = time.time() - 86400
    cities = {r["city"] for r in q("SELECT DISTINCT city FROM devices UNION SELECT DISTINCT city FROM incidents")}
    out = []
    for c in sorted(cities):
        out.append({
            "city": c,
            "devices_online": q("SELECT COUNT(*) n FROM devices WHERE city=? AND status='online'", (c,), one=True)["n"],
            "devices_total": q("SELECT COUNT(*) n FROM devices WHERE city=?", (c,), one=True)["n"],
            "pending": q("SELECT COUNT(*) n FROM incidents WHERE city=? AND status='pending'", (c,), one=True)["n"],
            "active": q("SELECT COUNT(*) n FROM incidents WHERE city=? AND status='confirmed'", (c,), one=True)["n"],
            "last_24h": q("SELECT COUNT(*) n FROM incidents WHERE city=? AND created_at>? AND status!='rejected'", (c, day), one=True)["n"],
        })
    return out


@app.get("/api/stats/blackspots")
def blackspots(x_operator_key: str = Header(None), days: int = 30):
    """Incident history per device — feeds the 'reports' output and black-spot ranking."""
    require_operator(x_operator_key)
    rows = q("SELECT device_ids, type FROM incidents WHERE status IN ('confirmed','resolved') AND created_at>?",
             (time.time() - days * 86400,))
    counts: dict[str, int] = {}
    for r in rows:
        for dev in json.loads(r["device_ids"]):
            counts[dev] = counts.get(dev, 0) + 1
    return sorted(({"device_id": k, "incidents": v} for k, v in counts.items()), key=lambda x: -x["incidents"])


# -- citizen SOS (relayed by the responder server from the Citizen portal)
SOS_TYPE = {"accident": "crash", "medical": "distress", "danger": "distress", "fire": "crash"}


class SOSIngest(BaseModel):
    token: str
    kind: str
    lat: float
    lon: float
    accuracy_m: float | None = None
    note: str | None = None
    callback: str | None = None
    photo_b64: str | None = None


CITY_CENTRES = {"chennai": (13.0827, 80.2707), "coimbatore": (11.0168, 76.9558), "trichy": (10.7905, 78.7047)}


def _nearest_area(lat, lon):
    """City of the nearest pole (within 30 km), else the nearest known city centre (within 80 km)."""
    best = None
    for d in q("SELECT city, zone, lat, lon FROM devices WHERE lat IS NOT NULL"):
        km = haversine_m(lat, lon, d["lat"], d["lon"]) / 1000
        if km <= 30 and (best is None or km < best[0]):
            best = (km, d["city"])
    if best:
        return best[1]
    city, (clat, clon) = min(CITY_CENTRES.items(), key=lambda kv: haversine_m(lat, lon, *kv[1]))
    return city if haversine_m(lat, lon, clat, clon) <= 80_000 else "unknown"


@app.post("/api/sos/ingest")
async def sos_ingest(s: SOSIngest, x_control_key: str = Header(None)):
    import base64
    if x_control_key != portal_bridge.CONTROL_KEY:
        raise HTTPException(401)
    now = time.time()
    typ = SOS_TYPE.get(s.kind, "distress")
    city = _nearest_area(s.lat, s.lon)
    dev = f"SOS-{s.token[:6].upper()}"
    info = {"kind": s.kind, "from": "citizen", "note": s.note, "callback": s.callback,
            "accuracy_m": s.accuracy_m, "token": s.token}
    iid = q("INSERT INTO incidents(city,zone,type,lat,lon,max_conf,device_ids,created_at,updated_at,source,sos_info,notes) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (city, "citizen-sos", typ, s.lat, s.lon, 0.5, json.dumps([dev]), now, now, "citizen_sos",
             json.dumps(info), ""))
    if s.kind == "fire":
        update_scene(iid, {**scene_analysis.empty_scene(), "hazards": ["fire"], "hazards_assessed": True,
                           "sources": ["citizen:sos"]})
    if s.photo_b64:
        try:
            data = base64.b64decode(s.photo_b64)
            folder = BASE / CFG["EVIDENCE_DIR"]; folder.mkdir(exist_ok=True)
            rel = f"{CFG['EVIDENCE_DIR']}/sos_{iid}.jpg"
            (BASE / rel).write_bytes(data)
            q("INSERT INTO evidence(device_id,seq,incident_id,path,content_type,bytes,captured_at,received_at,via) "
              "VALUES(?,?,?,?,?,?,?,?,?)", (dev, -iid, iid, rel,
                                           "image/png" if data.startswith(b"\x89PNG") else "image/jpeg",
                                           len(data), now, now, "citizen"))
            _recount_evidence(iid)
            scene, priv = await asyncio.to_thread(scene_analysis.analyze_photo, data)
            if scene:
                await asyncio.to_thread(update_scene, iid, scene, priv)
        except Exception as e:
            log.warning("SOS photo not stored: %s", e)
    log.warning("citizen SOS (%s) -> desk #%s", s.kind, iid)
    broadcast_incident(iid, "new_incident")
    return {"incident_id": iid}


@app.get("/api/sos/{iid}/status")
def sos_status(iid: int, x_control_key: str = Header(None)):
    """What the citizen sees about their SOS. Nothing about responders' identities."""
    if x_control_key != portal_bridge.CONTROL_KEY:
        raise HTTPException(401)
    inc = q("SELECT status, portal_status FROM incidents WHERE id=?", (iid,), one=True)
    if not inc:
        raise HTTPException(404)
    msg = {
        "pending": "The control room has your SOS and is checking it now.",
        "confirmed": "Help is on the way. Stay safe and keep your phone with you.",
        "resolved": "Responders have handled this incident.",
        "rejected": "The control room could not verify this SOS. If you still need help, call 112 now.",
    }.get(inc["status"], "The control room has your SOS.")
    stage = {"ambulance_accepted": "An ambulance has accepted.", "en_route_to_scene": "An ambulance is on the way.",
             "arrived_at_scene": "Responders have reached the location."}.get(inc.get("portal_status") or "")
    return {"status": inc["status"], "message": msg, "progress": stage}


# -- one reset for the whole demo (called by the responder server's "Reset demo")
@app.post("/api/admin/reset")
async def admin_reset(x_control_key: str = Header(None), x_operator_key: str = Header(None)):
    if x_control_key != portal_bridge.CONTROL_KEY and x_operator_key != CFG["OPERATOR_KEY"]:
        raise HTTPException(401)
    for t in ("incidents", "events", "evidence", "notifications", "commands"):
        q(f"DELETE FROM {t}")
    folder = BASE / CFG["EVIDENCE_DIR"]
    if folder.exists():
        for f in folder.iterdir():
            try:
                f.unlink()
            except OSError:
                pass
    schedule(hub.send({"kind": "reset"}, {"kind": "reset"}))
    log.info("demo reset: desk incidents, events and evidence cleared (poles kept)")
    return {"ok": True}


# -- evidence photos (pole uploads over WiFi; the alert itself comes over LoRa/MQTT)
IMAGE_TYPES = {b"\xff\xd8\xff": "image/jpeg", b"\x89PNG": "image/png"}


def _sniff_image(data: bytes) -> str | None:
    for magic, ctype in IMAGE_TYPES.items():
        if data.startswith(magic):
            return ctype
    return None


@app.post("/api/ingest/{city}/{zone}/{dev}/image")
async def ingest_image(city: str, zone: str, dev: str, request: Request, seq: int = Query(...),
                       ts: float | None = Query(None), x_ingest_key: str = Header(None)):
    """Raw JPEG/PNG body. `seq` is the same sequence number as the LoRa event it belongs to,
    so the photo and the alert are joined whichever arrives first.
        curl -X POST --data-binary @snap.jpg -H "Content-Type: image/jpeg" \
             -H "X-Ingest-Key: gateway-dev-key" \
             "http://<desk>:8100/api/ingest/chennai/gst-road/CHN-GST-P01/image?seq=276"
    """
    if x_ingest_key != CFG["INGEST_KEY"]:
        raise HTTPException(401)
    data = await request.body()
    if not data:
        raise HTTPException(400, "empty body")
    if len(data) > CFG["MAX_IMAGE_BYTES"]:
        raise HTTPException(413, f"image larger than {CFG['MAX_IMAGE_BYTES']} bytes")
    ctype = _sniff_image(data)
    if not ctype:
        raise HTTPException(415, "only JPEG or PNG")
    if q("SELECT id FROM evidence WHERE device_id=? AND seq=?", (dev, seq), one=True):
        return {"result": "duplicate"}

    folder = BASE / CFG["EVIDENCE_DIR"]
    folder.mkdir(exist_ok=True)
    ext = "jpg" if ctype == "image/jpeg" else "png"
    safe_dev = "".join(ch for ch in dev if ch.isalnum() or ch in "-_")
    rel = f"{CFG['EVIDENCE_DIR']}/{safe_dev}_{seq}.{ext}"
    (BASE / rel).write_bytes(data)

    ev = q("SELECT incident_id FROM events WHERE device_id=? AND seq=?", (dev, seq), one=True)
    iid = ev["incident_id"] if ev else None
    now = time.time()
    q("INSERT INTO evidence(device_id,seq,incident_id,path,content_type,bytes,captured_at,received_at) "
      "VALUES(?,?,?,?,?,?,?,?)", (dev, seq, iid, rel, ctype, len(data), ts or now, now))
    log.info("evidence %s seq=%s (%d bytes) -> incident %s", dev, seq, len(data), iid or "waiting for LoRa event")
    eid = q("SELECT id FROM evidence WHERE device_id=? AND seq=?", (dev, seq), one=True)["id"]
    scene, priv = await asyncio.to_thread(scene_analysis.analyze_photo, data)
    if scene:
        q("INSERT OR REPLACE INTO photo_scenes(evidence_id,scene,scene_private) VALUES(?,?,?)",
          (eid, json.dumps(scene), json.dumps(priv or {})))
        if iid:
            await asyncio.to_thread(update_scene, iid, scene, priv)
    if iid:
        _recount_evidence(iid)
        broadcast_incident(iid, "evidence")
        await push_pending_evidence(iid)   # already confirmed? police get it now
    return {"result": "attached" if iid else "waiting_for_event", "incident_id": iid}


@app.get("/api/evidence/{eid}")
def get_evidence(eid: int, key: str = Query(""), x_operator_key: str = Header(None)):
    """Desk-only. <img> tags cannot send headers, so the key may come as ?key=."""
    require_operator(x_operator_key or key)
    e = q("SELECT * FROM evidence WHERE id=?", (eid,), one=True)
    if not e:
        raise HTTPException(404)
    return FileResponse(BASE / e["path"], media_type=e["content_type"])


# -- HTTP ingest: for a gateway that forwards over HTTP instead of MQTT, or for testing
@app.post("/api/ingest/{city}/{zone}/{dev}/{kind}")
async def http_ingest(city: str, zone: str, dev: str, kind: str, payload: dict, x_ingest_key: str = Header(None)):
    if x_ingest_key != CFG["INGEST_KEY"]:
        raise HTTPException(401)
    await asyncio.to_thread(handle_message, f"{CFG['TOPIC_ROOT']}/{city}/{zone}/{dev}/{kind}", json.dumps(payload).encode())
    return {"ok": True}


# -- websockets
@app.websocket("/ws/operator")
async def ws_operator(ws: WebSocket, key: str = Query("")):
    if key != CFG["OPERATOR_KEY"]:
        await ws.close(code=4401); return
    await ws.accept(); hub.operators.add(ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        hub.operators.discard(ws)


@app.websocket("/ws/public")
async def ws_public(ws: WebSocket):
    await ws.accept(); hub.public.add(ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        hub.public.discard(ws)
