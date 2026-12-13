"""Roadside sign text for the pole display (SIMULATED: no hardware sign is built yet).

The LoRa command stays tiny (stage code only); the pole maps the code to text.
One simulated upstream pole per incident warns approaching traffic from confirm
until the incident is cleared or resolved."""

SIGN_FOR_STAGE = {
    "dispatched": "ACCIDENT AHEAD - SLOW DOWN",
    "onscene": "RESPONDERS ON SCENE - KEEP LEFT",
    "transporting": "AMBULANCE LEAVING - GIVE WAY",
    "resolved": "",
}
UPSTREAM_WARNING = "ACCIDENT AHEAD - SLOW DOWN"


def scene_sign(cmd: str, stage: str | None) -> str:
    """Text on the pole at the scene after a command (clear -> blank)."""
    if cmd == "clear":
        return ""
    return SIGN_FOR_STAGE.get(stage or "", "")


def upstream_sign(cmd: str, stage: str | None) -> str:
    """The upstream pole warns while the incident is active (confirmed, not cleared)."""
    if cmd == "clear" or stage == "resolved":
        return ""
    return UPSTREAM_WARNING if stage in SIGN_FOR_STAGE else ""


def upstream_id(devices: list) -> str:
    return f"{devices[0] if devices else 'POLE'}-UP"
