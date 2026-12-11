"""Weegschaal-API v1 voor de FV Scale: /api/scale/v1/...

Koppelen (geen login, alleen vanaf het lokale netwerk):
  GET  /discover                         herkenning: is dit een Filamentvoorraad-server?
  POST /pair/request                     {device_id, code, name, firmware, model} -> wacht op goedkeuring in de app
  GET  /pair/status?device_id=&code=     pending | approved (+ eenmalig token) | rejected | expired
Daarna met het token (X-API-Key of Authorization: Bearer):
  GET  /me                               eigen instellingen
  POST /heartbeat                        {firmware, ip, rssi, weight, stable, uptime}
  POST /weight                           {weight, stable}  live gewicht
  WS   /ws?token=...                     bidirectioneel kanaal (zie docs/WEEGSCHAAL-PROTOCOL.md)
  GET  /commands?wait=25                 long-poll terugval voor opdrachten
  POST /commands/{id}/ack                {ok, result}
  GET  /spools  /spools/{id}  /spools/by-tag/{uid}  /candidates
  POST /spools  /spools/{id}/measure  /spools/{id}/tag  /spools/{id}/copy
  PATCH /spools/{id}   DELETE /spools/{id}/tag
  GET  /filaments  /locations  /manufacturers  /printers
"""
import asyncio
import json
import logging

from fastapi import APIRouter, Body, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import colors, events, netcheck, notify, scalelink, services
from ..auth import Principal, api_token_lookup, get_principal, token_from_headers
from ..db import SessionLocal, get_db
from ..integrations.printers.hub import hub as printer_hub
from ..models import Filament, Location, Manufacturer, Printer, PrinterTray, Scale, ScaleCommand, Spool, utcnow
from ..version import __version__

log = logging.getLogger("scale-api")
router = APIRouter(prefix="/api/scale/v1", tags=["weegschaal (FV Scale)"])


# ====================================================================== hulpmiddelen
def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def require_local(request: Request) -> None:
    if not netcheck.is_local_request(_client_ip(request), request.headers):
        raise HTTPException(403, "Koppelen kan alleen vanaf het lokale netwerk "
                                 f"({netcheck.describe()}). Verbind de weegschaal rechtstreeks met de server.")


def current_scale(p: Principal = Depends(get_principal), db: Session = Depends(get_db)) -> Scale:
    sc = scalelink.scale_for_token(db, p.token_id)
    if not sc:
        raise HTTPException(403, "Dit token hoort niet bij een gekoppelde weegschaal")
    return sc


def _seen(db: Session, sc: Scale, request: Request | None = None, **fields) -> None:
    sc.last_seen_at = utcnow()
    if request is not None and request.client:
        sc.ip = request.client.host
    for k, v in fields.items():
        if v is not None and hasattr(sc, k):
            setattr(sc, k, v)
    db.commit()


def _actor(sc: Scale) -> str:
    return f"weegschaal:{sc.name or sc.key}"


def spool_brief(s: Spool) -> dict:
    """Compacte rolgegevens voor de weegschaal (klein houden: ESP32-geheugen)."""
    f = s.filament
    return {
        "id": s.id, "status": s.status, "remaining_weight": round(s.remaining_weight, 1),
        "initial_weight": s.initial_weight, "remaining_pct": round(100 * s.remaining_weight / s.initial_weight, 1)
        if s.initial_weight else 0, "tare": services.tare_for(s), "tag": s.external_id,
        "location_id": s.location_id, "location": s.location.name if s.location else None,
        "filament_id": f.id, "manufacturer": f.manufacturer.name, "material": f.material, "name": f.name,
        "color_hex": f.color_hex, "color_mode": f.color_mode or "single", "color_hexes": services.colors_of(f),
        "image_url": f"/media/filaments/{f.image}" if f.image else None, "diameter": f.diameter, "nozzle_temp": f.nozzle_temp, "bed_temp": f.bed_temp,
        "last_used_at": services._iso(s.last_used_at), "last_dried": json.loads(s.extra or "{}").get("last_dried"),
        "almost_empty": s.status in services.ACTIVE_STATUSES and s.remaining_weight < services.almost_empty_g(),
    }


def _spool(db: Session, sid: int) -> Spool:
    s = db.get(Spool, sid)
    if not s:
        raise HTTPException(404, "Rol niet gevonden")
    return s


def _norm_tag(uid: str | None) -> str:
    return "".join(c for c in (uid or "").upper() if c.isalnum())


def _find_by_tag(db: Session, uid: str) -> Spool | None:
    t = _norm_tag(uid)
    if not t:
        return None
    for s in db.scalars(select(Spool).where(Spool.external_id.is_not(None))).unique():
        if _norm_tag(s.external_id) == t:
            return s
    return None


# ====================================================================== koppelen (lokaal netwerk)
@router.get("/discover")
def discover(request: Request):
    local = netcheck.is_local_request(_client_ip(request), request.headers)
    return {"service": "filamentvoorraad", "name": "Filamentvoorraad", "version": __version__, "api": 1,
            "pairing": local, "ws": "/api/scale/v1/ws"}


@router.post("/pair/request")
def pair_request(request: Request, body: dict = Body(...), db: Session = Depends(get_db)):
    require_local(request)
    device_id = str(body.get("device_id") or "").strip()
    if not (6 <= len(device_id) <= 64):
        raise HTTPException(422, "device_id ontbreekt (bv. MAC-adres of chip-ID)")
    try:
        p = scalelink.request_pairing(db, device_id, body.get("code"), body.get("name") or "FV Scale",
                                      body.get("firmware"), body.get("model"), _client_ip(request))
    except ValueError as e:
        raise HTTPException(400, str(e))
    secs = max(0, int((services._aware(p.expires_at) - utcnow()).total_seconds()))
    return {"status": "pending", "expires_in": secs, "poll_interval": 2,
            "message": "Voer de code van het scherm in de app in: Weegschalen > Weegschaal toevoegen"}


@router.get("/pair/status")
def pair_status(request: Request, device_id: str, code: str, db: Session = Depends(get_db)):
    require_local(request)
    return scalelink.claim(db, device_id, code)


# ====================================================================== status / instellingen
@router.get("/me")
def me(request: Request, sc: Scale = Depends(current_scale), db: Session = Depends(get_db)):
    _seen(db, sc, request)
    return {**services.scale_out(sc), "server": {"name": "Filamentvoorraad", "version": __version__},
            "settings": {"almost_empty_g": services.almost_empty_g(), "notify_on_scale": sc.notify_on_scale}}


@router.post("/heartbeat")
def heartbeat(request: Request, body: dict = Body(default={}), sc: Scale = Depends(current_scale),
              db: Session = Depends(get_db)):
    _seen(db, sc, request, firmware=body.get("firmware"), rssi=body.get("rssi"), model=body.get("model"))
    if body.get("weight") is not None:
        sc.last_weight = round(float(body["weight"]), 1)
        sc.last_stable = bool(body.get("stable"))
        db.commit()
    events.scale_changed(sc.key)
    pending = db.scalar(select(func.count(ScaleCommand.id)).where(
        ScaleCommand.scale_id == sc.id, ScaleCommand.status == "pending")) or 0
    return {"ok": True, "server_time": utcnow().isoformat(), "pending_commands": pending,
            "websocket": scalelink.hub.connected(sc.id)}


@router.post("/weight")
def weight(body: dict = Body(...), sc: Scale = Depends(current_scale), db: Session = Depends(get_db)):
    sc.last_weight = round(float(body.get("weight", 0)), 1)
    sc.last_stable = bool(body.get("stable"))
    sc.last_seen_at = utcnow()
    db.commit()
    events.scale_changed(sc.key)
    return {"ok": True}


# ====================================================================== opdrachten (long-poll terugval)
@router.get("/commands")
async def commands(wait: int = 0, sc: Scale = Depends(current_scale)):
    wait = max(0, min(wait, 30))
    sid = sc.id

    def _take():
        with SessionLocal() as db:
            s = db.get(Scale, sid)
            s.last_seen_at = utcnow()
            db.commit()
            return scalelink.take_pending(db, sid)

    items = await asyncio.to_thread(_take)
    if not items and wait:
        ev = scalelink.hub.waiter(sid)
        ev.clear()
        try:
            await asyncio.wait_for(ev.wait(), timeout=wait)
        except asyncio.TimeoutError:
            pass
        items = await asyncio.to_thread(_take)
    return {"commands": items}


@router.post("/commands/{cid}/ack")
def command_ack(cid: int, body: dict = Body(default={}), sc: Scale = Depends(current_scale),
                db: Session = Depends(get_db)):
    c = scalelink.ack(db, sc.id, cid, bool(body.get("ok", True)), body.get("result"))
    if not c:
        raise HTTPException(404, "Opdracht niet gevonden")
    events.scale_changed(sc.key)
    return {"ok": True}


# ====================================================================== WebSocket
async def _ws_handle(db: Session, sc: Scale, msg: dict, ws: WebSocket) -> None:
    t = msg.get("type")
    if t == "ack":
        scalelink.ack(db, sc.id, int(msg.get("id", 0)), bool(msg.get("ok", True)), msg.get("result"))
        events.scale_changed(sc.key)
    elif t == "weight":
        sc.last_weight = round(float(msg.get("weight", 0)), 1)
        sc.last_stable = bool(msg.get("stable"))
        sc.last_seen_at = utcnow()
        db.commit()
        events.scale_changed(sc.key)
    elif t == "heartbeat":
        for k in ("firmware", "rssi", "model"):
            if msg.get(k) is not None:
                setattr(sc, k, msg[k])
        sc.last_seen_at = utcnow()
        db.commit()
        events.scale_changed(sc.key)
    elif t == "tag":
        s = _find_by_tag(db, msg.get("uid", ""))
        await ws.send_json({"type": "tag_result", "uid": msg.get("uid"), "ref": msg.get("ref"),
                            "spool": spool_brief(s) if s else None})
        events.publish_event("scale_tag_read", scale=sc.key, uid=msg.get("uid"), spool_id=s.id if s else None)
    elif t == "action":   # knop in een melding op het scherm van de weegschaal
        from .. import actions
        try:
            res = actions.run_notification_action(db, int(msg["notification_id"]), msg["action"], _actor(sc))
            await ws.send_json({"type": "action_result", "ok": True, "message": res, "ref": msg.get("ref")})
        except (ValueError, KeyError) as e:
            await ws.send_json({"type": "action_result", "ok": False, "message": str(e), "ref": msg.get("ref")})
    elif t == "ping":
        await ws.send_json({"type": "pong", "ref": msg.get("ref")})


@router.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    token = token_from_headers(ws.headers, ws.query_params)
    with SessionLocal() as db:
        t = api_token_lookup(db, token)
        sc = scalelink.scale_for_token(db, t.id if t else None)
        if not sc:
            await ws.close(code=4401)
            return
        sid = sc.id
        sc.last_seen_at = utcnow()
        if ws.client:
            sc.ip = ws.client.host
        db.commit()
        hello = {"type": "hello", "scale": services.scale_out(sc), "server": {"name": "Filamentvoorraad",
                 "version": __version__}}
    await ws.accept()
    scalelink.hub.add_socket(sid, ws)
    log.info("Weegschaal %s verbonden via WebSocket", sid)
    try:
        await ws.send_json(hello)
        await scalelink.hub.flush(sid)
        events.scale_changed(hello["scale"]["key"])
        while True:
            try:
                msg = await asyncio.wait_for(ws.receive_json(), timeout=90)
            except asyncio.TimeoutError:
                await ws.send_json({"type": "ping"})
                continue
            if not isinstance(msg, dict):
                continue
            with SessionLocal() as db:
                sc = db.get(Scale, sid)
                if not sc or not sc.token_id:
                    await ws.close(code=4401)
                    return
                try:
                    await _ws_handle(db, sc, msg, ws)
                except Exception as e:
                    log.exception("WS-bericht mislukt")
                    await ws.send_json({"type": "error", "message": str(e), "ref": msg.get("ref")})
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        scalelink.hub.remove_socket(sid, ws)
        with SessionLocal() as db:
            sc = db.get(Scale, sid)
            if sc:
                events.scale_changed(sc.key)
        log.info("Weegschaal %s verbroken", sid)


# ====================================================================== gegevens
@router.get("/spools")
def spools(q: str | None = None, material: str | None = None, tag: str | None = None, include_empty: bool = False,
           limit: int = 200, offset: int = 0, sc: Scale = Depends(current_scale), db: Session = Depends(get_db)):
    statuses = ("nieuw", "open", "leeg") if include_empty else services.ACTIVE_STATUSES
    rows = []
    for s in db.scalars(select(Spool).where(Spool.status.in_(statuses)).order_by(Spool.id)).unique():
        f = s.filament
        if material and services_family(f.material) != services_family(material):
            continue
        if tag and _norm_tag(s.external_id) != _norm_tag(tag):
            continue
        if q:
            hay = f"#{s.id} {f.manufacturer.name} {f.material} {f.name} {s.location.name if s.location else ''}".lower()
            if not all(w in hay for w in q.lower().split()):
                continue
        rows.append(spool_brief(s))
    return {"total": len(rows), "items": rows[offset: offset + max(1, min(limit, 500))]}


def services_family(m: str | None) -> str:
    from ..integrations.printers.hub import family
    return family(m)


@router.get("/spools/by-tag/{uid}")
def by_tag(uid: str, sc: Scale = Depends(current_scale), db: Session = Depends(get_db)):
    s = _find_by_tag(db, uid)
    if not s:
        raise HTTPException(404, "Geen rol met deze tag")
    events.publish_event("scale_tag_read", scale=sc.key, uid=uid, spool_id=s.id)
    return spool_brief(s)


@router.get("/spools/{sid}")
def get_spool(sid: int, sc: Scale = Depends(current_scale), db: Session = Depends(get_db)):
    return spool_brief(_spool(db, sid))


@router.get("/candidates")
def candidates(material: str | None = None, color_hex: str | None = None, limit: int = 8,
               sc: Scale = Depends(current_scale), db: Session = Depends(get_db)):
    """Passende rollen voor een onbekende tag (zonder koppeling), beste eerst."""
    out = []
    for s in db.scalars(select(Spool).where(Spool.status.in_(services.ACTIVE_STATUSES),
                                            Spool.external_id.is_(None))).unique():
        f = s.filament
        if material and services_family(f.material) != services_family(material):
            continue
        d = colors.distance(color_hex, f.color_hex) if color_hex else 0
        out.append((d, s))
    out.sort(key=lambda x: (round(x[0] / 25), 0 if x[1].status == "open" else 1, x[0]))
    return [{**spool_brief(s), "color_distance": round(d)} for d, s in out[:max(1, min(limit, 30))]]


@router.post("/spools/{sid}/measure")
def measure(sid: int, body: dict = Body(...), sc: Scale = Depends(current_scale), db: Session = Depends(get_db)):
    """Bruto gewicht (rol + spoel) opslaan. Optioneel ander spoelgewicht meesturen (tare)."""
    s = _spool(db, sid)
    if body.get("gross_weight") is None and body.get("remaining_weight") is None:
        raise HTTPException(422, "gross_weight of remaining_weight nodig")
    if body.get("tare") is not None:
        s.spool_weight = float(body["tare"])
        db.commit()
    if body.get("gross_weight") is not None:
        gross = float(body["gross_weight"])
        services.apply_gross_weight(db, s, gross, "weegschaal", _actor(sc))
        sc.last_weight, sc.last_stable = round(gross, 1), True
    else:
        services.set_remaining(db, s, float(body["remaining_weight"]), "weegschaal", _actor(sc))
    sc.last_seen_at = utcnow()
    sc.last_result = f"Rol #{s.id} gewogen: {s.remaining_weight:.0f} g over"
    db.commit()
    scalelink.weighed(db, s)
    notify.send(db, "scale_weighed", f"{services.spool_label(s)} gewogen",
                f"{s.remaining_weight:.0f} g filament over.", data={"spool_id": s.id, "scale": sc.key,
                                                                    "remaining_weight": s.remaining_weight})
    events.scale_changed(sc.key)
    return spool_brief(s)


@router.post("/spools/{sid}/tag")
def link_tag(sid: int, body: dict = Body(...), force: bool = False, sc: Scale = Depends(current_scale),
             db: Session = Depends(get_db)):
    """NFC-UID of Bambu tray-UUID aan een rol koppelen. 409 als een andere rol de tag al heeft."""
    s = _spool(db, sid)
    uid = (body.get("uid") or "").strip()
    if not uid:
        raise HTTPException(422, "uid ontbreekt")
    other = _find_by_tag(db, uid)
    if other and other.id != s.id:
        if not force:
            raise HTTPException(409, f"Tag hoort al bij rol #{other.id} ({services.spool_label(other)})")
        other.external_id = None
    s.external_id = uid
    db.commit()
    events.spool_changed(s.id)
    events.publish_event("spool_tag_linked", spool_id=s.id, uid=uid, scale=sc.key)
    return spool_brief(s)


@router.delete("/spools/{sid}/tag")
def unlink_tag(sid: int, sc: Scale = Depends(current_scale), db: Session = Depends(get_db)):
    s = _spool(db, sid)
    s.external_id = None
    db.commit()
    events.spool_changed(s.id)
    return spool_brief(s)


@router.patch("/spools/{sid}")
def patch_spool(sid: int, body: dict = Body(...), sc: Scale = Depends(current_scale), db: Session = Depends(get_db)):
    """location_id | location (naam), archived, last_dried (ISO), notes."""
    s = _spool(db, sid)
    if "location_id" in body or "location" in body:
        lid = body.get("location_id")
        if lid is None and body.get("location"):
            name = body["location"].strip()
            loc = db.scalar(select(Location).where(func.lower(Location.name) == name.lower()))
            if not loc:
                loc = Location(name=name, kind="opslag", sort=50)
                db.add(loc)
                db.flush()
            lid = loc.id
        services.move_spool(db, s, lid, _actor(sc))
    if "last_dried" in body:
        extra = json.loads(s.extra or "{}")
        extra["last_dried"] = body["last_dried"]
        s.extra = json.dumps(extra)
    if "notes" in body:
        s.notes = body["notes"]
    if "archived" in body:
        if body["archived"]:
            s.status = "archief"
        elif s.status == "archief":
            s.status = "leeg" if s.remaining_weight <= 0.5 else ("open" if s.remaining_weight < s.initial_weight - 0.5 else "nieuw")
    db.commit()
    events.spool_changed(s.id)
    services.after_spool_change(db, s)
    return spool_brief(s)


@router.post("/spools")
def create_spool(body: dict = Body(...), sc: Scale = Depends(current_scale), db: Session = Depends(get_db)):
    """Nieuwe rol: met filament_id, of met taggegevens (manufacturer, material, color_hex, color_name,
    net_weight, tray_uuid/uid, tray_info_idx, remain_pct). Optioneel gross_weight voor het restgewicht."""
    data = {"quantity": 1, "location_id": body.get("location_id")}
    if body.get("filament_id"):
        data["filament_id"] = int(body["filament_id"])
    else:
        data.update(manufacturer=body.get("manufacturer") or "Onbekend", material=body.get("material") or "PLA",
                    color_name=body.get("color_name") or colors.name_for(body.get("color_hex")),
                    color_hex=body.get("color_hex") or "#888888", bambu_info_idx=body.get("tray_info_idx"),
                    nozzle_temp=body.get("nozzle_temp"), bed_temp=body.get("bed_temp"))
    if body.get("net_weight"):
        data["net_weight"] = float(body["net_weight"])
    if body.get("gross_weight") is not None:
        data["gross_weight"] = float(body["gross_weight"])
    elif body.get("remain_pct") is not None and body.get("net_weight"):
        data["remaining_weight"] = float(body["net_weight"]) * float(body["remain_pct"]) / 100
    uid = body.get("tray_uuid") or body.get("uid")
    if uid:
        if _find_by_tag(db, uid):
            raise HTTPException(409, "Er bestaat al een rol met deze tag")
        data["external_id"] = uid
    try:
        s = services.quick_add(db, data, _actor(sc))[0]
    except ValueError as e:
        raise HTTPException(400, str(e))
    return spool_brief(s)


@router.post("/spools/{sid}/copy")
def copy_spool(sid: int, body: dict = Body(default={}), sc: Scale = Depends(current_scale),
               db: Session = Depends(get_db)):
    """'Nog zo'n rol': nieuwe rol van hetzelfde filament, optioneel met tag en gewogen bruto gewicht."""
    src = _spool(db, sid)
    data = {"filament_id": src.filament_id, "net_weight": src.initial_weight,
            "location_id": src.previous_location_id if src.location and src.location.kind in ("ams", "printer")
            else src.location_id, "supplier": src.supplier}
    if src.list_price_excl is not None:
        data.update(price=src.list_price_excl, prices_include_vat=False, vat_rate=src.vat_rate)
    if body.get("gross_weight") is not None:
        data["gross_weight"] = float(body["gross_weight"])
    uid = body.get("uid")
    if uid:
        if _find_by_tag(db, uid):
            raise HTTPException(409, "Er bestaat al een rol met deze tag")
        data["external_id"] = uid
    s = services.quick_add(db, data, _actor(sc))[0]
    return spool_brief(s)


@router.get("/filaments")
def filaments(material: str | None = None, sc: Scale = Depends(current_scale), db: Session = Depends(get_db)):
    out = []
    for f in db.scalars(select(Filament).where(Filament.archived.is_(False))).unique():
        if material and services_family(f.material) != services_family(material):
            continue
        out.append({"id": f.id, "manufacturer": f.manufacturer.name, "material": f.material, "name": f.name,
                    "color_hex": f.color_hex, "net_weight": f.net_weight, "spool_weight": f.spool_weight,
                    "tare": f.spool_weight if f.spool_weight is not None else f.manufacturer.empty_spool_weight})
    return out


@router.get("/manufacturers")
def manufacturers(sc: Scale = Depends(current_scale), db: Session = Depends(get_db)):
    return [{"id": m.id, "name": m.name, "empty_spool_weight": m.empty_spool_weight}
            for m in db.scalars(select(Manufacturer).order_by(Manufacturer.name))]


@router.get("/locations")
def locations(sc: Scale = Depends(current_scale), db: Session = Depends(get_db)):
    return [{"id": l.id, "name": l.name, "kind": l.kind}
            for l in db.scalars(select(Location).where(Location.kind.in_(("opslag", "droogbox")))
                                .order_by(Location.sort, Location.name))]


@router.get("/printers")
def printers(sc: Scale = Depends(current_scale), db: Session = Depends(get_db)):
    """Compact AMS-overzicht voor het scherm van de weegschaal."""
    out = []
    for p in db.scalars(select(Printer).order_by(Printer.sort, Printer.name)):
        live = printer_hub.live.get(p.id, {})
        trays = []
        for r in db.scalars(select(PrinterTray).where(PrinterTray.printer_id == p.id).order_by(PrinterTray.slot)):
            s = db.get(Spool, r.spool_id) if r.spool_id else None
            trays.append({"slot": r.slot, "empty": r.empty, "material": r.sub_brand or r.material,
                          "color_hex": r.color_hex, "spool_id": s.id if s else None,
                          "remaining_weight": round(s.remaining_weight) if s else None,
                          "active": live.get("active_slot") == r.slot})
        out.append({"id": p.id, "name": p.name, "online": bool(live.get("online")), "state": live.get("state_nl"),
                    "progress": live.get("progress"), "trays": trays})
    return out
