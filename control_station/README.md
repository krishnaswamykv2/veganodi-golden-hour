# Veganodi Control Station

Layer 3 of the Veganodi workflow: the city command centre. Takes events from the zone gateways over MQTT, validates and de-duplicates them, merges reports from neighbouring poles into one incident, puts it in front of a human operator, and on confirmation fans out to the public map, SMS to responders, and an `ack` back to the poles.

```
gateway --MQTT--> ingest (validate, dedupe, cluster) --> SQLite --> operator desk (/operator)
                                                                   | confirm
                                     public map (/map) <-----------+----> SMS (notify.py)
                                     poles <--MQTT cmd-- ack / clear / mode / test
```

## Run it

```bash
pip install -r requirements.txt
# any MQTT broker: mosquitto on the Pi/laptop, or for dev: pip install amqtt && amqtt
uvicorn app:app --host 0.0.0.0 --port 8100
python simulator.py --scenario demo      # fake poles until the hardware is ready
```

- Operator desk: http://localhost:8100/operator (default key `circuit-solvers`; set `OPERATOR_KEY` before the demo)
- Public map: http://localhost:8100/map (no login, confirmed incidents only, no device details)

## Contract with the gateway (please keep this stable)

Topics: `veganodi/<city>/<zone>/<device_id>/<kind>`

| kind | direction | payload |
|---|---|---|
| `evt` | pole → station | `{"dev","seq","ts","type","conf","v","a","lat","lon","bat","rssi"}` |
| `hb`  | pole → station | `{"dev","lat","lon","bat","fw","mode","rssi"}` every ~60 s |
| `cmd` | station → pole | `{"c":"ack|clear|mode|test|reboot","n":<cmd id>, ...args}` |
| `cack`| pole → station | `{"n":<cmd id>}` |

- `type`: `crash` · `near_miss` · `distress` · `test`
- optional `sc` (scene summary from the pole's own YOLO + tracking):
  `{"v":[["car","red"],["motorcycle","blue"]], "p":2, "d":1, "b":{"backpack":1}, "f":{"cls":"truck","col":"white","dir":"S","t":<unix>}}`
  `v` vehicles (type, colour) · `p` people in view · `d` people down · `b` belongings · `f` a vehicle that **left the scene** after impact (hit-and-run; send it in a follow-up `evt` with a new `seq` when tracking sees it).
- `conf` is the fused score from the pole (0–1); `v` = YOLO vision score, `a` = sound-AI score.
- `seq` must increase per device and **stay the same on LoRa retransmits** — that's how duplicates are dropped.
- `ts` in Unix seconds; if the pole clock is off by >10 min the station uses receive time instead.
- `rssi` is added by the gateway when it forwards.
- Gateway without MQTT? POST the same JSON to `/api/ingest/<city>/<zone>/<dev>/<kind>` with header `X-Ingest-Key`.

### Evidence photo (WiFi)

The alert goes over **LoRa** (small and reliable). The pole's snapshot goes over **WiFi** (or 4G), straight to the desk:

```
POST /api/ingest/<city>/<zone>/<dev>/image?seq=<same seq as the evt>&ts=<unix s>
Headers: X-Ingest-Key: <key>     Content-Type: image/jpeg     Body: raw JPEG/PNG (≤ 3 MB)
curl -X POST --data-binary @snap.jpg -H "Content-Type: image/jpeg" -H "X-Ingest-Key: gateway-dev-key" \
     "http://<desk-ip>:8100/api/ingest/chennai/gst-road/CHN-GST-P01/image?seq=276"
```

Either one may arrive first; the desk joins them by `(dev, seq)`. Photos appear in the incident panel (📷 on the queue card).
On **Confirm** they are sent to the responder server: the Police portal gets every photo, and the first photo feeds damage
assessment (escalate-only severity + hospital re-match). Photos that arrive after confirmation are forwarded automatically.
Citizens never see photos.

On-pole behaviour for commands: `ack` → switch speaker/strobe to "help is coming" (`s` = `dispatched`, `onscene` or `transporting`, so the message can change as responders progress), `clear` → stop alarm (false positive, or `s`=`resolved`), `mode` → `normal|silent|maintenance`, `test` → send a `test` event.

## Tuning (env vars)

| var | default | meaning |
|---|---|---|
| `MIN_CONF` | 0.45 | events below this never reach the desk |
| `CLUSTER_RADIUS_M` | 300 | reports within this distance… |
| `CLUSTER_WINDOW_S` | 120 | …and this time window merge into one incident |
| `OFFLINE_AFTER_S` | 180 | pole marked offline after this long without a message |
| `MQTT_HOST` / `MQTT_PORT` / `MQTT_USER` / `MQTT_PASS` | localhost / 1883 | broker |
| `SMS_PROVIDER` | console | `console` logs only; `webhook` POSTs to `SMS_WEBHOOK_URL` |

## SMS

`notify.py` is the plug point. On confirm it reads `contacts.json` (gitignored; when absent it uses `contacts.example.json`, which has fake `+91-90000-0000X` numbers) (zone-specific + city-wide `*`), picks roles by type (crash → ambulance, police, traffic; distress → police; near miss → traffic) and sends one message each with a Google Maps link. To use a real gateway, either set `SMS_PROVIDER=webhook` or add a `_send_<provider>` function. Every send is logged against the incident and shown on the desk.

## API (operator endpoints need `X-Operator-Key`)

`GET /api/incidents` · `GET /api/incidents/{id}` · `POST /api/incidents/{id}/decision` `{action: confirm|reject|resolve}` · `GET /api/devices` · `POST /api/devices/{id}/command` · `GET /api/summary` (multi-city) · `GET /api/stats/blackspots` · `GET /api/public/incidents` · WebSockets `/ws/operator?key=` and `/ws/public`

## Connection to the responder portals

The Veganodi server (`../server.py`, port 8000) runs the Police / Ambulance / Hospital / Citizen
portals; `portal_bridge.py` connects the two.

- **First command is yours.** **Confirm** a `crash` or `distress` here, and it is sent to the portals: a local ambulance is assigned and a trauma-capable hospital chosen. `near_miss` / `test` stay on the desk.
- Camera-pipeline incidents (Command Center / Force collision) are held under **🚑 Responder Updates** until you **Release** them.
- After that, responders move on their own. Every step shows up live under **🚑 Responder Updates**, and key milestones beep and toast.
- If the portal server was down when you confirmed, open the incident and press **Retry send**.

| var | default | meaning |
|---|---|---|
| `VEGANODI_URL` | http://localhost:8000 | responder backend |
| `CONTROL_KEY` | circuit-solvers | shared secret; must match `CONTROL_KEY` on server.py |

### Lifecycle (desk is the owner)
- A background sync (every `PORTAL_SYNC_S`, default 2 s) imports camera-pipeline incidents into the queue and mirrors ambulance status onto each desk incident.
- Patient reaches hospital → desk incident becomes **resolved** automatically. **Mark Resolved** on the desk closes the responder job.
- `POST /api/admin/reset` (operator or control key) clears incidents/events/evidence; the responder server's *Reset demo* calls it.

### Scene (AI-observed)
Each incident gets a **Scene** card: vehicles, people on the road, belongings, hazards and a possible hit-and-run.
It merges the pole's `sc` summary with an analysis of every evidence photo (YOLO offline; Gemini adds hazards,
damage side and helmet use when `GEMINI_API_KEY` is set, otherwise hazards show "not assessed").
- People down raises severity (escalate-only). Smoke, fire or a fluid leak adds **Fire & Rescue** to the SMS.
- A hit-and-run seen after confirmation sends police a follow-up SMS and updates the Police portal.
- **Number plates are off by default** (`PLATE_READING=1` to enable). The desk only sees that a plate was read;
  the text is served by the responder server to the Police portal only (`X-Police-Key`, env `POLICE_KEY`).
