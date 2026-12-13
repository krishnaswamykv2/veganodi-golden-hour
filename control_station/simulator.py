"""
Fake pole devices + zone gateway, so the control station can be demoed before the hardware is on the pole.

Publishes exactly what the real gateway should publish:
  veganodi/<city>/<zone>/<dev>/hb    every HB seconds
  veganodi/<city>/<zone>/<dev>/evt   detections
and answers commands on   .../cmd   with   .../cack

For crash / distress events it also uploads an evidence snapshot over WiFi (HTTP) to the desk,
exactly as the real pole should: POST <desk>/api/ingest/<city>/<zone>/<dev>/image?seq=<same seq>.
Sometimes the photo lands before the LoRa alert, sometimes after; the desk joins them by seq.

  python simulator.py                 # random scenarios forever
  python simulator.py --scenario demo # scripted 60 s demo for judges
"""
import argparse
import os
import io
import json
import random
import threading
import time
import urllib.request

import paho.mqtt.client as mqtt
import pole_signs

ROOT = "veganodi"
# poles along GST Road near Pallavaram / Chromepet, plus a couple in Coimbatore for the multi-city view
POLES = [
    ("chennai", "gst-road", "CHN-GST-P01", 12.9675, 80.1491),
    ("chennai", "gst-road", "CHN-GST-P02", 12.9662, 80.1480),
    ("chennai", "gst-road", "CHN-GST-P03", 12.9605, 80.1433),
    ("chennai", "gst-road", "CHN-GST-P04", 12.9516, 80.1403),
    ("chennai", "airport", "CHN-APT-P01", 12.9810, 80.1610),
    ("chennai", "airport", "CHN-APT-P02", 12.9845, 80.1650),
    ("coimbatore", "avinashi-rd", "CBE-AVN-P01", 11.0168, 76.9558),
    ("coimbatore", "avinashi-rd", "CBE-AVN-P02", 11.0230, 76.9700),
]
seq = {p[2]: random.randint(100, 900) for p in POLES}
WIFI = {"url": "http://localhost:8100", "key": os.getenv("INGEST_KEY", "gateway-dev-key"), "on": True}


def make_snapshot(p, typ, s):
    """A clearly-labelled SIMULATED evidence frame (no real people or plates)."""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    w, h = 640, 480
    img = Image.new("RGB", (w, h), (34, 38, 44))
    d = ImageDraw.Draw(img)
    d.polygon([(220, 0), (420, 0), (640, 480), (0, 480)], fill=(58, 60, 64))          # road
    for y in range(20, 480, 60):
        d.rectangle([316, y, 324, y + 30], fill=(230, 210, 90))                       # lane marks
    if typ == "crash":
        d.rectangle([210, 250, 330, 330], fill=(200, 60, 50), outline=(0, 0, 0), width=3)   # car A
        d.polygon([(300, 230), (430, 260), (410, 340), (290, 320)], fill=(60, 110, 200), outline=(0, 0, 0))  # car B
        for i in range(9):                                                             # debris
            x, y = random.randint(250, 420), random.randint(320, 380)
            d.rectangle([x, y, x + 6, y + 4], fill=(180, 180, 180))
    else:
        d.ellipse([300, 260, 330, 290], fill=(220, 190, 160))
        d.rectangle([302, 290, 328, 350], fill=(90, 140, 90))
    d.rectangle([0, 0, w, 34], fill=(0, 0, 0))
    d.text((10, 10), f"SIMULATED EVIDENCE  {p[2]}  seq {s}  {time.strftime('%H:%M:%S')}", fill=(255, 255, 255))
    d.rectangle([0, h - 26, w, h], fill=(0, 0, 0))
    d.text((10, h - 19), f"{p[0]}/{p[1]}  {typ.upper()}  (demo image, not real footage)", fill=(255, 200, 80))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=70)
    return buf.getvalue()


def upload_snapshot(p, typ, s, delay):
    time.sleep(delay)
    data = make_snapshot(p, typ, s)
    if not data:
        print("  (pip install pillow to simulate WiFi snapshots)")
        return
    url = f"{WIFI['url']}/api/ingest/{p[0]}/{p[1]}/{p[2]}/image?seq={s}&ts={int(time.time())}"
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "image/jpeg", "X-Ingest-Key": WIFI["key"]})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            print(f"  {p[2]} WiFi snapshot seq={s} ({len(data)//1024} KB) -> {json.loads(r.read()).get('result')}")
    except Exception as e:
        print(f"  {p[2]} WiFi snapshot failed: {e}")
mode = {p[2]: "normal" for p in POLES}


def topic(p, kind):
    return f"{ROOT}/{p[0]}/{p[1]}/{p[2]}/{kind}"


def heartbeat(c, p):
    c.publish(topic(p, "hb"), json.dumps({
        "dev": p[2], "lat": p[3], "lon": p[4], "bat": round(random.uniform(3.7, 4.1), 2),
        "fw": "0.3.1", "mode": mode[p[2]], "rssi": random.randint(-115, -80)}), qos=1)


def scene_hint(typ):
    """What the pole's own YOLO + tracking would summarise (sent with the LoRa alert)."""
    if typ == "crash":
        return {"v": random.choice([[["car", "red"], ["motorcycle", "blue"]], [["car", "white"], ["car", "silver"]],
                                    [["bus", "orange"], ["motorcycle", "black"]]]),
                "p": random.randint(1, 3), "d": random.randint(0, 2),
                "b": random.choice([{"backpack": 1, "cell phone": 1}, {"handbag": 1}, {}])}
    if typ == "distress":
        return {"p": 1, "d": random.choice([0, 1])}
    return None


def event(c, p, typ, vision, audio, resend=False, sc=None, sos=False):
    if not resend:
        seq[p[2]] += 1
    # fused confidence: same rule the pole should run (weighted, with agreement bonus)
    conf = min(1.0, 0.6 * vision + 0.4 * audio + (0.1 if vision > 0.5 and audio > 0.5 else 0))
    pkt = {"dev": p[2], "seq": seq[p[2]], "ts": int(time.time()), "type": typ,
           "conf": round(conf, 2), "v": round(vision, 2), "a": round(audio, 2),
           "lat": p[3] + random.uniform(-0.0002, 0.0002), "lon": p[4] + random.uniform(-0.0002, 0.0002),
           "bat": 3.9, "rssi": random.randint(-115, -80)}
    if sos:                                  # physical SOS button on the pole: certain, no AI score
        pkt.update(sos=1, conf=1.0, v=0.0, a=0.0)
    hint = sc if sc is not None else (scene_hint(typ) if not resend and not sos else None)
    if hint:
        pkt["sc"] = hint
    if WIFI["on"] and not resend and typ in ("crash", "distress"):
        # WiFi photo: random order relative to the LoRa alert (-1 s before … +3 s after)
        delay = random.choice([0.0, 1.5, 3.0])
        threading.Thread(target=upload_snapshot, args=(p, typ, seq[p[2]], delay), daemon=True).start()
    c.publish(topic(p, "evt"), json.dumps(pkt), qos=1)
    print(f"  {p[2]} {typ} conf={pkt['conf']}{' (LoRa resend)' if resend else ''}"
          f"{' · HIT-AND-RUN ' + json.dumps(hint['f']) if hint and hint.get('f') else ''}")


def on_message(c, _u, m):
    _, city, zone, dev, _k = m.topic.split("/")
    cmd = json.loads(m.payload)
    print(f"  <- {dev} got command {cmd}")
    if cmd["c"] in ("ack", "clear") and "i" in cmd:
        print(f"     {dev} sign (simulated): {pole_signs.scene_sign(cmd['c'], cmd.get('s')) or '(blank)'}")
    if cmd["c"] == "mode":
        mode[dev] = cmd.get("m", "normal")
    c.publish(f"{ROOT}/{city}/{zone}/{dev}/cack", json.dumps({"n": cmd["n"]}), qos=1)
    if cmd["c"] == "test":
        p = next(x for x in POLES if x[2] == dev)
        event(c, p, "test", 0.9, 0.9)


def hb_loop(c, every):
    first = True
    while True:
        for p in POLES:
            # CHN-APT-P02 checks in once, then goes silent -> desk marks it offline after OFFLINE_AFTER_S
            if p[2] != "CHN-APT-P02" or first:
                heartbeat(c, p)
        first = False
        time.sleep(every)


def demo(c):
    gst = [p for p in POLES if p[1] == "gst-road"]
    time.sleep(3)
    print("1) crash between P01 and P02 — both poles see it, one packet is retransmitted")
    event(c, gst[0], "crash", 0.92, 0.81)
    time.sleep(1.5)
    event(c, gst[0], "crash", 0.92, 0.81, resend=True)   # duplicate -> must be dropped
    event(c, gst[1], "crash", 0.78, 0.70)                # second pole -> merged into same incident
    time.sleep(5)
    print("1b) a white truck that was involved drives off — pole tracking flags a possible hit-and-run")
    event(c, gst[0], "crash", 0.88, 0.60, sc={"v": [["car", "red"], ["motorcycle", "blue"]], "p": 2, "d": 1,
                                              "b": {"backpack": 1, "cell phone": 1},
                                              "f": {"cls": "truck", "col": "white", "dir": "S", "t": int(time.time())}})
    time.sleep(6)
    print("2) low-confidence noise — should never reach the desk")
    event(c, gst[3], "near_miss", 0.2, 0.3)
    time.sleep(4)
    print("3) horn + scream at airport road — distress, operator should reject or confirm")
    event(c, POLES[4], "distress", 0.35, 0.88)
    time.sleep(8)
    print("3b) a bystander presses the SOS button on the airport-road pole")
    event(c, POLES[5], "distress", 0, 0, sos=True)
    time.sleep(4)
    print("4) near miss in Coimbatore — multi-city view")
    event(c, POLES[6], "near_miss", 0.71, 0.55)


def random_loop(c):
    while True:
        time.sleep(random.uniform(15, 40))
        p = random.choice(POLES[:-1])
        typ = random.choices(["crash", "near_miss", "distress"], [2, 5, 1])[0]
        event(c, p, typ, random.uniform(0.3, 0.98), random.uniform(0.3, 0.95))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="localhost"); ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--hb", type=int, default=30, help="heartbeat seconds")
    ap.add_argument("--scenario", choices=["demo", "random"], default="random")
    ap.add_argument("--desk", default="http://localhost:8100", help="Control Station URL for WiFi snapshots")
    ap.add_argument("--ingest-key", default=os.getenv("INGEST_KEY", "gateway-dev-key"))
    ap.add_argument("--no-wifi", action="store_true", help="LoRa alerts only, no evidence photos")
    a = ap.parse_args()
    WIFI.update(url=a.desk.rstrip("/"), key=a.ingest_key, on=not a.no_wifi)
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="veganodi-sim")
    c.on_message = on_message
    c.connect(a.host, a.port, 30)
    c.subscribe(f"{ROOT}/+/+/+/cmd", qos=1)
    c.loop_start()
    threading.Thread(target=hb_loop, args=(c, a.hb), daemon=True).start()
    if a.scenario == "demo":
        demo(c)
        print("demo events sent; heartbeats continue (Ctrl+C to stop)")
        while True:
            time.sleep(60)
    random_loop(c)
