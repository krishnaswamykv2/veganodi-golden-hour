"""
Responder alerts (SMS) — plug point for the SMS/communication work.

dispatch(incident) is called once, when an operator CONFIRMS an incident.
It looks up who to alert for that city/zone in contacts.json and sends one SMS each.

Providers (env SMS_PROVIDER):
  console  (default) — just logs the message; use for demos without credit
  webhook            — POSTs {"to", "message", "incident_id"} as JSON to SMS_WEBHOOK_URL
                       (point it at your own SMS gateway, a GSM modem script, Twilio function, etc.)
Add another provider by writing a function with the same signature as _send_console.
"""
import json
import logging
import os
import urllib.request
from pathlib import Path

from masking import mask_phone

log = logging.getLogger("notify")
# Real numbers go in contacts.json (gitignored); without it the fake-number example is used.
_HERE = Path(__file__).parent
CONTACTS_FILE = Path(os.getenv("CONTACTS_FILE") or (_HERE / "contacts.json" if (_HERE / "contacts.json").exists()
                                                     else _HERE / "contacts.example.json"))
PROVIDER = os.getenv("SMS_PROVIDER", "console")
WEBHOOK_URL = os.getenv("SMS_WEBHOOK_URL", "")
PUBLIC_MAP_URL = os.getenv("PUBLIC_MAP_URL", "http://localhost:8100/map")

LABEL = {"crash": "ROAD ACCIDENT", "distress": "DISTRESS CALL", "near_miss": "NEAR MISS", "test": "TEST"}


def contacts_for(city: str, zone: str) -> list[dict]:
    try:
        book = {k: v for k, v in json.loads(CONTACTS_FILE.read_text()).items() if not k.startswith("_")}
    except (OSError, ValueError) as e:
        log.error("contacts file unreadable: %s", e)
        return []
    city_book = book.get(city, {})
    # zone-specific contacts first, then city-wide ("*")
    return city_book.get(zone, []) + city_book.get("*", [])


def format_message(inc: dict) -> str:
    maps = f"https://maps.google.com/?q={inc['lat']:.5f},{inc['lon']:.5f}"
    return (f"VEGANODI {LABEL.get(inc['type'], inc['type'].upper())} #{inc['id']} "
            f"{inc['city']}/{inc['zone']} conf {inc['max_conf']:.0%}. "
            f"Location: {maps}")


def _send_console(to: str, message: str, inc: dict) -> bool:
    log.info("SMS -> %s: %s", mask_phone(to), message)
    return True


def _send_webhook(to: str, message: str, inc: dict) -> bool:
    body = json.dumps({"to": to, "message": message, "incident_id": inc["id"]}).encode()
    req = urllib.request.Request(WEBHOOK_URL, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return 200 <= r.status < 300
    except Exception as e:
        log.error("SMS webhook failed for %s: %s", mask_phone(to), e)
        return False


PROVIDERS = {"console": _send_console, "webhook": _send_webhook}


def _scene_bits(scene):
    """Very short scene summary for SMS (no plates)."""
    if not scene:
        return ""
    bits = []
    hr = scene.get("hit_and_run")
    if hr:
        bits.append("HIT-AND-RUN " + " ".join(x for x in (hr.get("colour"), hr.get("vehicle"), hr.get("direction")) if x))
    down = (scene.get("people") or {}).get("down")
    if down:
        bits.append(f"{down} down")
    if scene.get("hazards"):
        bits.append("/".join(h.replace("_", " ") for h in scene["hazards"]))
    return (" | " + "; ".join(bits)) if bits else ""


def dispatch(inc: dict, scene: dict | None = None, extra_roles: set | None = None) -> list[dict]:
    send = PROVIDERS.get(PROVIDER, _send_console)
    msg = format_message(inc) + _scene_bits(scene)
    results = []
    roles = {"crash": {"ambulance", "police", "traffic"}, "distress": {"police"},
             "near_miss": {"traffic"}, "test": set()}.get(inc["type"], {"police"})
    if scene and set(scene.get("hazards") or []) & {"smoke", "fire", "fluid_leak"}:
        roles = roles | {"fire"}             # fire risk at the scene -> fire service too
    roles = roles | (extra_roles or set())
    for c in contacts_for(inc["city"], inc["zone"]):
        if c["role"] not in roles:
            continue
        ok = send(c["phone"], msg, inc)
        results.append({"role": c["role"], "phone": c["phone"], "message": msg, "ok": ok})
    if not results:
        log.warning("no contacts for %s/%s type %s", inc["city"], inc["zone"], inc["type"])
    return results


def alert_update(inc: dict, roles: set, text: str) -> list[dict]:
    """Follow-up SMS after dispatch, e.g. a hit-and-run seen after impact (police patrol)."""
    send = PROVIDERS.get(PROVIDER, _send_console)
    msg = f"VEGANODI UPDATE #{inc['id']} {inc['city']}/{inc['zone']}: {text}"
    out = []
    for c in contacts_for(inc["city"], inc["zone"]):
        if c["role"] in roles:
            out.append({"role": c["role"], "phone": c["phone"], "message": msg, "ok": send(c["phone"], msg, inc)})
    return out
