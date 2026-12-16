"""Home Assistant-API (alleen lezen) voor sensoren, zoals de luchtvochtigheid in een droogbox.

- Home Assistant-add-on: gaat automatisch via de Supervisor (homeassistant_api in config.yaml).
- Proxmox/Docker: vul bij Instellingen → Home Assistant het adres en een langdurig toegangstoken in.
"""
import json
import logging
import os
import urllib.error
import urllib.request

from . import appsettings

log = logging.getLogger("ha")


class HAError(Exception):
    pass


def _base() -> tuple[str, str] | None:
    tok = os.getenv("SUPERVISOR_TOKEN")
    if tok:
        return "http://supervisor/core/api", tok
    url = (appsettings.get("hass_api_url") or "").strip().rstrip("/")
    tok = (appsettings.get("hass_api_token") or "").strip()
    if not url or not tok:
        return None
    return (url if url.endswith("/api") else url + "/api"), tok


def configured() -> bool:
    return _base() is not None


def _get(path: str, timeout: float = 8):
    b = _base()
    if not b:
        raise HAError("Home Assistant is niet ingesteld")
    req = urllib.request.Request(b[0] + path, headers={"Authorization": f"Bearer {b[1]}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        raise HAError("Token geweigerd door Home Assistant" if e.code == 401 else f"Home Assistant gaf fout {e.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise HAError(f"Home Assistant niet bereikbaar ({getattr(e, 'reason', e)})") from None


def test() -> dict:
    d = _get("/")
    return {"ok": True, "message": d.get("message", "API running") if isinstance(d, dict) else "ok"}


def sensors() -> list[dict]:
    """Sensoren voor luchtvochtigheid en temperatuur."""
    out = []
    for s in _get("/states", timeout=12) or []:
        eid = s.get("entity_id", "")
        if not eid.startswith("sensor."):
            continue
        a = s.get("attributes") or {}
        dc, unit = a.get("device_class"), a.get("unit_of_measurement")
        kind = "humidity" if dc == "humidity" or unit == "%" and "humid" in eid else "temperature" if dc == "temperature" or unit in ("°C", "°F") else None
        if not kind:
            continue
        out.append({"entity_id": eid, "name": a.get("friendly_name") or eid, "kind": kind, "state": s.get("state"), "unit": unit})
    out.sort(key=lambda x: (x["kind"], x["name"].lower()))
    return out


def value(entity_id: str) -> float | None:
    d = _get(f"/states/{entity_id}")
    try:
        return float(d.get("state"))
    except (TypeError, ValueError, AttributeError):
        return None


def poll_dryboxes() -> int:
    """Lees de sensoren van alle droogboxen en waarschuw als de luchtvochtigheid te hoog is."""
    if not configured():
        return 0
    from sqlalchemy import or_, select

    from . import notify
    from .db import SessionLocal
    from .models import Location, utcnow
    n = 0
    with SessionLocal() as db:
        for loc in db.scalars(select(Location).where(or_(Location.humidity_entity.is_not(None), Location.temp_entity.is_not(None)))):
            try:
                if loc.humidity_entity:
                    loc.humidity = value(loc.humidity_entity)
                if loc.temp_entity:
                    loc.temperature = value(loc.temp_entity)
                loc.sensor_at = utcnow()
                n += 1
            except HAError as e:
                log.info("Sensor %s lezen mislukt: %s", loc.name, e)
                continue
            limit = loc.humidity_max or 0
            if limit and loc.humidity is not None:
                if loc.humidity > limit and not loc.humid_alerted:
                    loc.humid_alerted = True
                    notify.send(db, "drybox", f"{loc.name}: luchtvochtigheid {loc.humidity:.0f}%",
                                f"Hoger dan {limit:.0f}%. Tijd om het droogmiddel te vervangen of de rollen te drogen.", level="warn",
                                actions=[{"id": "open", "label": "Bekijken", "url": "#/locaties"}], event_type="drybox_humid")
                elif loc.humidity <= limit - 2 and loc.humid_alerted:
                    loc.humid_alerted = False
        db.commit()
    return n
